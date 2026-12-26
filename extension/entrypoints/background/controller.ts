/**
 * Core background service-worker controller for RoleQuarry for Chrome (Fixes 4 & 7).
 *
 * Manages one-click single saves, embedded-frame extraction after explicit permission,
 * Save All batch orchestration with trusted permission recovery, strict batch locking,
 * search-navigation detection, per-tab feedback, temporary tab ownership, cancellation,
 * and live-only error handling with zero persistent job queues or automatic retries.
 */

import {
	type BadgeState,
	type CaptureReceipt,
	type JobCardRef,
	type PageEnumeration,
	type PendingPermissionView,
	type PermissionDecision,
	type PermissionRequestKind,
	type SaveAllSummary,
	generateRequestId,
	isLoopbackHost,
	parseHubConfigUrl,
} from "../shared/contract";
import type { PipelineResult } from "../shared/extract/pipeline";
import {
	type HubClientDeps,
	submitCapture,
	testHubConnection,
} from "../shared/hub_client";
import { cleanSafeUrl } from "../shared/sanitize";
import { ensureTrustedStorageAccess, loadSettings } from "../shared/storage";
import type { ToastAction, ToastState } from "../shared/toast";
import { clearTabBadge, setTabBadge } from "./badge";

export const SAVE_ALL_MENU_ID = "rolequarry-save-all";

const SELECTION_ONLY_QUERY_PARAMS = new Set([
	"currentjobid",
	"vjk",
	"jk",
	"jl",
	"joblistingid",
	"selectedjobid",
	"gh_jid",
	"trk",
	"refid",
	"trackingid",
	"ebp",
	"recommendedflavor",
	"view",
	"position",
	"pagenum",
]);

const DECOY_FRAME_HOST_RE =
	/(?:googletagmanager\.com|google-analytics\.com|doubleclick\.net|googlesyndication\.com|facebook\.com|facebook\.net|intercom\.io|drift\.com|zendesk\.com|hubspot\.com|livechatinc\.com|hotjar\.com|segment\.com|recaptcha\.net|hcaptcha\.com|challenges\.cloudflare\.com|youtube\.com|vimeo\.com|maps\.google\.com|ads\.|analytics\.|pixel\.|chat\.)/i;

const JOB_FRAME_URL_HINT_RE =
	/(?:greenhouse\.io|icims\.com|lever\.co|ashbyhq\.com|myworkdayjobs|workday|smartrecruiters|jobvite|taleo|oraclecloud|successfactors|bamboohr|ultipro|dayforce|workable|recruitee|jazzhr|teamtailor|applytojob|careers|jobs|opening|posting|requisition|ats|board|embed)/i;

export interface ActiveBatch {
	operationId: string;
	sourceTabId: number;
	sourceUrl: string;
	cancelled: boolean;
	cancelReason: string;
	tempTabIds: Set<number>;
	deniedOrigins: Set<string>;
}

interface PendingPermissionEntry {
	view: PendingPermissionView;
	operationId: string;
	sourceTabId: number;
	sourceUrl: string;
	expectedJobId: string;
	promptTabId?: number;
	timer: ReturnType<typeof setTimeout>;
	resolve: (decision: PermissionDecision) => void;
}

export interface ProbedFrameResult {
	frameId: number;
	documentId?: string;
	url: string;
	origin: string;
	isTop: boolean;
	title: string;
	h1: string;
	textLength: number;
	hasJsonLd: boolean;
	hasJobKeywords: boolean;
}

export interface ControllerDeps {
	hubDeps?: HubClientDeps;
	pacingMs?: number;
	tabLoadTimeoutMs?: number;
	permissionTimeoutMs?: number;
	frameRetryMs?: number;
}

export function isSupportedPageUrl(url: string | undefined): boolean {
	if (!url) return false;
	try {
		const parsed = new URL(url);
		if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
			return false;
		}
		if (
			parsed.hostname === "chromewebstore.google.com" ||
			parsed.hostname === "chrome.google.com"
		) {
			return false;
		}
		return true;
	} catch {
		return false;
	}
}

export function validateJobTargetUrl(rawUrl: string):
	| {
			ok: true;
			safeUrl: string;
			host: string;
			exactOrigin: string;
			originPattern: string;
	  }
	| { ok: false; reason: string } {
	const safeUrl = cleanSafeUrl(rawUrl);
	if (!safeUrl) {
		return { ok: false, reason: "Job destination URL is invalid or unsafe." };
	}
	try {
		const parsed = new URL(safeUrl);
		const loopback = isLoopbackHost(parsed.hostname);
		if (
			parsed.protocol !== "https:" &&
			!(parsed.protocol === "http:" && loopback)
		) {
			return {
				ok: false,
				reason: "Only HTTPS job detail URLs (or local loopback test URLs) are permitted.",
			};
		}
		if (
			parsed.hostname === "chromewebstore.google.com" ||
			parsed.hostname === "chrome.google.com"
		) {
			return { ok: false, reason: "Unsupported browser store host." };
		}
		return {
			ok: true,
			safeUrl,
			host: parsed.hostname,
			exactOrigin: parsed.origin,
			originPattern: `${parsed.protocol}//${parsed.hostname}/*`,
		};
	} catch {
		return { ok: false, reason: "Job destination URL could not be parsed." };
	}
}

/**
 * Detect user-initiated search/filter/pagination changes on the same pathname
 * while permitting legitimate in-page split-pane job selection param changes.
 */
export function isSearchQueryChanged(beforeUrl: URL, afterUrl: URL): boolean {
	const normalizeParams = (u: URL): string => {
		const pairs: [string, string][] = [];
		for (const [k, v] of u.searchParams.entries()) {
			if (SELECTION_ONLY_QUERY_PARAMS.has(k.toLowerCase())) continue;
			pairs.push([k.toLowerCase(), v]);
		}
		pairs.sort((a, b) =>
			a[0] === b[0] ? a[1].localeCompare(b[1]) : a[0].localeCompare(b[0]),
		);
		return pairs.map(([k, v]) => `${k}=${v}`).join("&");
	};
	return normalizeParams(beforeUrl) !== normalizeParams(afterUrl);
}

/** Honest user-facing detail message for every possible hub assessment_state (Fix 2 & Fix 4). */
export function formatAssessmentDetail(receipt: CaptureReceipt): string {
	if (receipt.active_eligible === false && receipt.eligibility_reason) {
		return `Archived in Job History (${receipt.eligibility_reason.replaceAll("_", " ")}).`;
	}
	switch (receipt.assessment_state) {
		case "ready":
			return "Stored with both profile assessments complete in RoleQuarry.";
		case "pending":
			return "Saved to RoleQuarry; profile assessments are running.";
		case "partial":
			return "Saved to RoleQuarry; partial profile assessment completed.";
		case "failed":
			return "Saved to RoleQuarry; automated assessment failed (posting remains readable on the hub).";
		case "unavailable":
			return "Saved to RoleQuarry; profile assessments are unavailable (check hub profile configuration).";
	}
}

/** Pure frame probe serialized into accessible frames via chrome.scripting.executeScript. */
export function probeFrameInPage(): Omit<ProbedFrameResult, "frameId" | "documentId"> {
	const text = (document.body?.textContent || "").trim();
	const sample = text.slice(0, 6000);
	return {
		url: window.location.href,
		origin: window.location.origin,
		isTop: window === window.top,
		title: document.title || "",
		h1: document.querySelector("h1")?.textContent?.replace(/\s+/g, " ").trim() || "",
		textLength: text.length,
		hasJsonLd: Boolean(document.querySelector('script[type="application/ld+json"]')),
		hasJobKeywords:
			/\b(?:responsibilities|qualifications|requirements|apply now|job description|what you(?:'ll| will) do|experience|compensation|salary)\b/i.test(
				sample,
			),
	};
}

export function rankJobFrames(frames: ProbedFrameResult[]): ProbedFrameResult[] {
	const candidates = frames.filter((f) => {
		if (f.frameId === 0 || f.isTop) return false;
		if (!f.url || !/^https?:\/\//i.test(f.url)) return false;
		if (DECOY_FRAME_HOST_RE.test(f.url)) return false;
		return (
			f.textLength >= 80 &&
			(f.hasJsonLd || f.hasJobKeywords || JOB_FRAME_URL_HINT_RE.test(f.url))
		);
	});
	const score = (f: ProbedFrameResult): number =>
		(f.hasJsonLd ? 10 : 0) +
		(JOB_FRAME_URL_HINT_RE.test(f.url) ? 5 : 0) +
		(f.hasJobKeywords ? 4 : 0) +
		(f.h1 ? 2 : 0) +
		Math.min(Math.floor(f.textLength / 200), 5);
	return candidates.sort((a, b) => score(b) - score(a));
}

export class CaptureController {
	private readonly activeSingleTabs = new Set<number>();
	private readonly activeBatches = new Map<number, ActiveBatch>();
	private readonly pendingPermissions = new Map<string, PendingPermissionEntry>();
	private readonly deps: ControllerDeps;

	constructor(deps: ControllerDeps = {}) {
		this.deps = deps;
	}

	async registerContextMenus(): Promise<void> {
		await ensureTrustedStorageAccess();
		await new Promise<void>((resolve) => {
			chrome.contextMenus.removeAll(() => {
				chrome.contextMenus.create(
					{
						id: SAVE_ALL_MENU_ID,
						title: "Save All jobs on this page",
						contexts: ["action"],
					},
					() => {
						// Access lastError so Chrome never logs an unchecked duplicate-id error.
						void chrome.runtime.lastError;
						resolve();
					},
				);
			});
		});
	}

	async injectCaptureScript(tabId: number, frameId?: number): Promise<void> {
		const msgOpts =
			frameId !== undefined ? { frameId } : undefined;
		try {
			const ping = msgOpts
				? await chrome.tabs.sendMessage(tabId, { type: "RQ_PING" }, msgOpts)
				: await chrome.tabs.sendMessage(tabId, { type: "RQ_PING" });
			if (ping && (ping as { ok?: boolean }).ok) {
				return;
			}
		} catch {
			// Script not yet injected into this tab/frame; proceed to inject on demand.
		}
		const target: chrome.scripting.InjectionTarget =
			frameId !== undefined ? { tabId, frameIds: [frameId] } : { tabId };
		await chrome.scripting.executeScript({
			target,
			files: ["capture.js"],
		});
	}

	async sendToast(
		tabId: number,
		state: ToastState,
		operationId = "",
	): Promise<void> {
		try {
			await this.injectCaptureScript(tabId, 0);
			await chrome.tabs.sendMessage(
				tabId,
				{
					type: "RQ_SHOW_TOAST",
					state,
					operationId,
				},
				{ frameId: 0 },
			);
		} catch {
			// Non-injectable tabs still receive toolbar badge & accessible title feedback.
		}
	}

	private async hasOriginPermission(originPattern: string): Promise<boolean> {
		if (typeof chrome?.permissions?.contains !== "function") {
			return true;
		}
		try {
			return await chrome.permissions.contains({ origins: [originPattern] });
		} catch {
			return false;
		}
	}

	private async probeAccessibleJobFrames(
		tabId: number,
	): Promise<ProbedFrameResult[]> {
		if (typeof chrome?.scripting?.executeScript !== "function") {
			return [];
		}
		try {
			const results = (await chrome.scripting.executeScript({
				target: { tabId, allFrames: true },
				func: probeFrameInPage,
			})) as Array<{
				frameId?: number;
				documentId?: string;
				result?: Omit<ProbedFrameResult, "frameId" | "documentId">;
			}> | undefined;
			if (!Array.isArray(results)) return [];
			const mapped: ProbedFrameResult[] = [];
			for (const entry of results) {
				if (entry?.result && typeof entry.frameId === "number") {
					mapped.push({
						frameId: entry.frameId,
						documentId: entry.documentId,
						...entry.result,
					});
				}
			}
			return rankJobFrames(mapped);
		} catch {
			return [];
		}
	}

	private async extractFromTargetFrame(
		tabId: number,
		frame: ProbedFrameResult,
		parentUrl: string,
	): Promise<PipelineResult> {
		await this.injectCaptureScript(tabId, frame.frameId);
		const msgOpts: chrome.tabs.MessageSendOptions = frame.documentId
			? { frameId: frame.frameId, documentId: frame.documentId }
			: { frameId: frame.frameId };
		return (await chrome.tabs.sendMessage(
			tabId,
			{
				type: "RQ_EXTRACT_CURRENT",
				parentUrl,
			},
			msgOpts,
		)) as PipelineResult;
	}

	private async requestHostPermissionForOperation(params: {
		kind: PermissionRequestKind;
		operationId: string;
		sourceTabId: number;
		sourceUrl: string;
		expectedJobId: string;
		jobTitle: string;
		targetHost: string;
		targetOrigin: string;
		targetUrl: string;
		reason: string;
	}): Promise<PermissionDecision> {
		const token = generateRequestId();
		let sourceHost = "";
		try {
			sourceHost = new URL(params.sourceUrl).hostname;
		} catch {
			sourceHost = "";
		}
		const timeoutMs = this.deps.permissionTimeoutMs ?? 120_000;
		const view: PendingPermissionView = {
			token,
			kind: params.kind,
			targetHost: params.targetHost,
			targetOrigin: params.targetOrigin,
			targetUrl: params.targetUrl,
			jobTitle: params.jobTitle,
			reason: params.reason,
			sourceHost,
			expiresAt: Date.now() + timeoutMs,
		};

		const decisionPromise = new Promise<PermissionDecision>((resolve) => {
			const timer = setTimeout(() => {
				this.finishPendingPermission(token, "cancelled");
			}, timeoutMs);
			this.pendingPermissions.set(token, {
				view,
				operationId: params.operationId,
				sourceTabId: params.sourceTabId,
				sourceUrl: params.sourceUrl,
				expectedJobId: params.expectedJobId,
				timer,
				resolve,
			});
		});

		// Surface discoverable action on originating tab in case user switches back or closes prompt tab.
		const toastActions: ToastAction[] = [
			{
				id: "open_permission_prompt",
				label: `Review & grant access to ${params.targetHost}`,
				token,
			},
		];
		if (params.kind === "iframe_capture" && params.targetUrl) {
			toastActions.push({
				id: "open_direct_link",
				label: "Open direct job link ↗",
				href: params.targetUrl,
			});
		} else if (params.kind === "batch_detail_origin") {
			toastActions.push({ id: "cancel_batch", label: "Cancel" });
		}
		await setTabBadge(
			params.sourceTabId,
			"incomplete",
			`Permission required for ${params.targetHost}`,
		);
		await this.sendToast(
			params.sourceTabId,
			{
				status: "incomplete",
				headline: `Permission needed for ${params.targetHost}`,
				detail: params.reason,
				actions: toastActions,
				persistent: true,
			},
			params.operationId,
		);

		await this.openOrFocusPermissionTab(token);
		const decision = await decisionPromise;

		if (decision === "granted") {
			// Verify the grant actually took effect and wasn't immediately revoked.
			const verified = await this.hasOriginPermission(params.targetOrigin);
			return verified ? "granted" : "denied";
		}
		return decision;
	}

	private async openOrFocusPermissionTab(token: string): Promise<void> {
		const entry = this.pendingPermissions.get(token);
		if (!entry) return;
		if (
			entry.promptTabId !== undefined &&
			typeof chrome.tabs?.update === "function"
		) {
			try {
				await chrome.tabs.update(entry.promptTabId, { active: true });
				return;
			} catch {
				entry.promptTabId = undefined;
			}
		}
		try {
			const promptUrl = chrome.runtime.getURL(
				`permission.html?token=${encodeURIComponent(token)}`,
			);
			const created = await chrome.tabs.create({
				url: promptUrl,
				active: true,
			});
			if (created?.id !== undefined) {
				entry.promptTabId = created.id;
			}
		} catch {
			// User can still open via the toast action if tab creation failed.
		}
	}

	private finishPendingPermission(
		token: string,
		decision: PermissionDecision,
	): boolean {
		const entry = this.pendingPermissions.get(token);
		if (!entry) return false;
		clearTimeout(entry.timer);
		this.pendingPermissions.delete(token);
		const promptTabId = entry.promptTabId;
		entry.promptTabId = undefined;
		if (promptTabId !== undefined && typeof chrome.tabs?.remove === "function") {
			void chrome.tabs.remove(promptTabId).catch(() => {});
		}
		entry.resolve(decision);
		return true;
	}

	private cleanupPendingPermissionsForOperation(operationId: string): void {
		for (const [token, entry] of Array.from(this.pendingPermissions.entries())) {
			if (entry.operationId === operationId) {
				this.finishPendingPermission(token, "cancelled");
			}
		}
	}

	private async verifyTabStillMatches(
		tabId: number,
		expectedUrl: string,
	): Promise<boolean> {
		if (typeof chrome.tabs?.get !== "function") return true;
		try {
			const liveTab = await chrome.tabs.get(tabId);
			if (!liveTab) return false;
			if (!liveTab.url || !expectedUrl) return true;
			const before = new URL(expectedUrl);
			const after = new URL(liveTab.url);
			return (
				before.origin === after.origin &&
				before.pathname === after.pathname &&
				!isSearchQueryChanged(before, after)
			);
		} catch {
			return false;
		}
	}

	/** Fix 7: Complete embedded-frame discovery, optional permission request, and targeted frame extraction. */
	private async tryEmbeddedFrameCapture(
		tabId: number,
		tabUrl: string,
		topResult: Extract<PipelineResult, { ok: false }>,
		operationId: string,
		hubExactOrigin: string,
	): Promise<
		| { kind: "extracted"; result: Extract<PipelineResult, { ok: true }> }
		| {
				kind: "failed";
				headline: string;
				detail: string;
				directUrl?: string;
		  }
		| { kind: "not_applicable" }
	> {
		let parentOrigin = "";
		try {
			parentOrigin = new URL(tabUrl).origin;
		} catch {
			parentOrigin = "";
		}

		// Step A: Probe already-accessible child frames (same-origin OR previously granted cross-origin).
		const existingFrames = await this.probeAccessibleJobFrames(tabId);
		for (const frame of existingFrames) {
			const sameOrigin = frame.origin === parentOrigin;
			const frameCheck = validateJobTargetUrl(frame.url);
			if (!frameCheck.ok || frameCheck.exactOrigin === hubExactOrigin) continue;
			const allowed =
				sameOrigin || (await this.hasOriginPermission(frameCheck.originPattern));
			if (!allowed) continue;

			try {
				const frameExtracted = await this.extractFromTargetFrame(
					tabId,
					frame,
					tabUrl,
				);
				if (frameExtracted.ok) {
					return { kind: "extracted", result: frameExtracted };
				}
			} catch {
				// Try next candidate or cross-origin permission flow.
			}
		}

		// Step B: Handle cross-origin embedded job iframe discovered in top document.
		const embeddedUrl = topResult.embeddedFrameUrl;
		if (!embeddedUrl) {
			return { kind: "not_applicable" };
		}

		const targetInfo = validateJobTargetUrl(embeddedUrl);
		if (!targetInfo.ok || targetInfo.exactOrigin === hubExactOrigin) {
			return {
				kind: "failed",
				headline: "Embedded job frame uses an unsupported destination.",
				detail: targetInfo.ok
					? "Refused to treat the RoleQuarry hub origin as an embedded job frame."
					: targetInfo.reason,
			};
		}

		if (topResult.embeddedFrameSandboxed) {
			return {
				kind: "failed",
				headline: "Embedded job frame is sandboxed by this site.",
				detail:
					"Chrome blocks reading sandboxed frames directly. Open the direct job link and click the RoleQuarry icon there.",
				directUrl: targetInfo.safeUrl,
			};
		}

		const alreadyGranted = await this.hasOriginPermission(
			targetInfo.originPattern,
		);
		if (!alreadyGranted) {
			const decision = await this.requestHostPermissionForOperation({
				kind: "iframe_capture",
				operationId,
				sourceTabId: tabId,
				sourceUrl: tabUrl,
				expectedJobId: "",
				jobTitle: "",
				targetHost: targetInfo.host,
				targetOrigin: targetInfo.originPattern,
				targetUrl: targetInfo.safeUrl,
				reason: `This posting is rendered inside an embedded frame hosted on ${targetInfo.host}. Grant optional host access to read the job details from that frame without leaving this page.`,
			});
			if (decision !== "granted") {
				return {
					kind: "failed",
					headline:
						decision === "cancelled"
							? `Cancelled host access request for ${targetInfo.host}.`
							: `Host access to ${targetInfo.host} was not granted.`,
					detail:
						"Open the direct job link in a tab and click the RoleQuarry toolbar icon to save it instead.",
					directUrl: targetInfo.safeUrl,
				};
			}
		}

		// Re-check initiating tab before re-resolving frames (never act on navigated/closed tab!).
		const tabValid = await this.verifyTabStillMatches(tabId, tabUrl);
		if (!tabValid) {
			return {
				kind: "failed",
				headline: "The originating job page changed before frame capture finished.",
				detail: "Return to the job posting and click the RoleQuarry icon again.",
				directUrl: targetInfo.safeUrl,
			};
		}

		// Re-resolve frames after permission grant (handles delayed frame load & changing frameId/redirect).
		const retryWindowMs = this.deps.frameRetryMs ?? 1000;
		const deadline = Date.now() + retryWindowMs;
		let candidateFrames = await this.probeAccessibleJobFrames(tabId);
		while (candidateFrames.length === 0 && Date.now() < deadline) {
			await new Promise((r) => setTimeout(r, 120));
			candidateFrames = await this.probeAccessibleJobFrames(tabId);
		}

		if (candidateFrames.length === 0) {
			return {
				kind: "failed",
				headline: `Could not access the embedded job frame on ${targetInfo.host}.`,
				detail:
					"The frame may have redirected to another unapproved origin, remained empty, or been blocked by site framing rules. Open the direct job link and save it directly.",
				directUrl: targetInfo.safeUrl,
			};
		}

		for (const frame of candidateFrames) {
			const liveInfo = validateJobTargetUrl(frame.url);
			if (!liveInfo.ok || liveInfo.exactOrigin === hubExactOrigin) continue;
			const liveAllowed =
				frame.origin === parentOrigin ||
				(await this.hasOriginPermission(liveInfo.originPattern));
			if (!liveAllowed) {
				// Frame redirected to a different unapproved origin — NEVER inject!
				return {
					kind: "failed",
					headline: `Embedded frame redirected to unapproved host ${liveInfo.host}.`,
					detail:
						"Open the direct job link and click the RoleQuarry icon there to save it safely.",
					directUrl: liveInfo.safeUrl,
				};
			}
			try {
				const frameExtracted = await this.extractFromTargetFrame(
					tabId,
					frame,
					tabUrl,
				);
				if (frameExtracted.ok) {
					return { kind: "extracted", result: frameExtracted };
				}
			} catch {
				// Try next valid frame if multiple frames exist.
			}
		}

		return {
			kind: "failed",
			headline: `Embedded job frame on ${targetInfo.host} did not contain a complete posting.`,
			detail:
				"Open the direct job link, confirm the full description is visible, and click Save again.",
			directUrl: targetInfo.safeUrl,
		};
	}

	async handleActionClick(tab: chrome.tabs.Tab): Promise<void> {
		const tabId = tab.id;
		if (tabId === undefined) return;

		// Acquire single-tab lock synchronously BEFORE any await to prevent double-click races!
		if (this.activeSingleTabs.has(tabId) || this.activeBatches.has(tabId)) {
			return;
		}
		this.activeSingleTabs.add(tabId);
		const operationId = generateRequestId();

		try {
			const settings = await loadSettings();
			if (!settings) {
				await setTabBadge(
					tabId,
					"connection_failed",
					"Configure your RoleQuarry hub first",
				);
				await chrome.runtime.openOptionsPage();
				return;
			}

			if (!isSupportedPageUrl(tab.url)) {
				await setTabBadge(
					tabId,
					"no_job",
					"Open a job posting web page to save",
				);
				return;
			}

			const hubParsed = parseHubConfigUrl(settings.hubUrl);
			const hubExactOrigin = hubParsed.ok ? hubParsed.origin : "";

			await setTabBadge(tabId, "saving", "Extracting job details");
			await this.sendToast(tabId, {
				status: "saving",
				headline: "Saving job to RoleQuarry…",
				detail: "Extracting full job description and verifying posting identity.",
			});

			await this.injectCaptureScript(tabId, 0);
			let extracted = (await chrome.tabs.sendMessage(
				tabId,
				{ type: "RQ_EXTRACT_CURRENT" },
				{ frameId: 0 },
			)) as PipelineResult;

			if (!extracted?.ok) {
				// Attempt Fix 7 embedded-frame extraction (same-origin or cross-origin with permission flow).
				const frameOutcome = await this.tryEmbeddedFrameCapture(
					tabId,
					tab.url ?? "",
					extracted,
					operationId,
					hubExactOrigin,
				);
				if (frameOutcome.kind === "extracted") {
					extracted = frameOutcome.result;
				} else if (frameOutcome.kind === "failed") {
					const actions: ToastAction[] = frameOutcome.directUrl
						? [
								{
									id: "open_direct_link",
									label: "Open direct job link ↗",
									href: frameOutcome.directUrl,
								},
							]
						: [];
					await setTabBadge(tabId, "incomplete", frameOutcome.headline);
					await this.sendToast(tabId, {
						status: "incomplete",
						headline: frameOutcome.headline,
						detail: frameOutcome.detail,
						actions,
						persistent: true,
					});
					return;
				}
			}

			if (!extracted?.ok) {
				const failure = extracted?.completeness;
				const checkpoint = failure?.checkpoint ?? "none";
				const badgeState: BadgeState =
					checkpoint === "not_job" || checkpoint === "ambiguous_selection"
						? "no_job"
						: "incomplete";
				await setTabBadge(
					tabId,
					badgeState,
					failure?.failureReason || "No complete job posting found",
				);
				await this.sendToast(tabId, {
					status: badgeState,
					headline: failure?.failureReason || "No complete job posting found.",
					detail:
						failure?.nextAction ||
						"Open a full job detail page and click the icon again.",
					persistent: true,
				});
				return;
			}

			const submit = await submitCapture(
				settings.hubUrl,
				settings.apiKey,
				extracted.payload,
				this.deps.hubDeps,
			);

			if (submit.kind === "confirmed") {
				const badge: BadgeState =
					submit.receipt.result === "saved"
						? "saved"
						: submit.receipt.result === "updated"
							? "updated"
							: "already_saved";
				const headline =
					submit.receipt.result === "saved"
						? `Saved “${extracted.payload.job.title}”`
						: submit.receipt.result === "updated"
							? `Updated “${extracted.payload.job.title}” (v${submit.receipt.version})`
							: `Already saved “${extracted.payload.job.title}”`;
				const detail = formatAssessmentDetail(submit.receipt);
				await setTabBadge(tabId, badge, extracted.payload.job.title);
				await this.sendToast(tabId, {
					status: badge,
					headline,
					detail,
					jobKey: extracted.jobKey,
					actions: [
						{
							id: "open_hub",
							label: "Open in RoleQuarry ↗",
							href: submit.detailUrl,
						},
					],
				});
				return;
			}

			if (submit.kind === "unconfirmed") {
				await setTabBadge(tabId, "unconfirmed", submit.message);
				await this.sendToast(tabId, {
					status: "unconfirmed",
					headline: "Unconfirmed — no receipt received",
					detail: `${submit.message} ${submit.recovery}`,
					persistent: true,
				});
				return;
			}

			const rejectedBadge: BadgeState =
				submit.code === "incomplete_capture" ? "incomplete" : "connection_failed";
			const actions: ToastAction[] =
				submit.status === 401 || submit.code === "permission_missing"
					? [{ id: "open_options", label: "Open Settings" }]
					: [];
			await setTabBadge(tabId, rejectedBadge, submit.message);
			await this.sendToast(tabId, {
				status: rejectedBadge,
				headline: submit.message,
				detail: submit.recovery,
				actions,
				persistent: true,
			});
		} catch (error) {
			const msg =
				error instanceof Error ? error.message : "Unexpected capture error.";
			await setTabBadge(tabId, "connection_failed", msg);
			await this.sendToast(tabId, {
				status: "connection_failed",
				headline: "Could not save this page",
				detail: `${msg} Retry manually when ready.`,
				persistent: true,
			});
		} finally {
			this.cleanupPendingPermissionsForOperation(operationId);
			this.activeSingleTabs.delete(tabId);
		}
	}

	async handleSaveAll(tab: chrome.tabs.Tab): Promise<SaveAllSummary | null> {
		const tabId = tab.id;
		if (tabId === undefined) return null;

		// Fix 4: Acquire batch lock SYNCHRONOUSLY before any await to stop overlapping rapid clicks!
		if (this.activeBatches.has(tabId) || this.activeSingleTabs.has(tabId)) {
			return null;
		}
		const operationId = generateRequestId();
		const batch: ActiveBatch = {
			operationId,
			sourceTabId: tabId,
			sourceUrl: tab.url ?? "",
			cancelled: false,
			cancelReason: "",
			tempTabIds: new Set<number>(),
			deniedOrigins: new Set<string>(),
		};
		this.activeBatches.set(tabId, batch);

		const summary: SaveAllSummary = {
			total: 0,
			duplicatesSkipped: 0,
			saved: 0,
			updated: 0,
			alreadySaved: 0,
			incomplete: 0,
			skipped: 0,
			failed: 0,
			unconfirmed: 0,
			unattempted: 0,
			cancelled: false,
			scopeNote: "",
		};

		try {
			const settings = await loadSettings();
			if (!settings) {
				await setTabBadge(tabId, "connection_failed", "Configure hub first");
				await chrome.runtime.openOptionsPage();
				return null;
			}
			if (!isSupportedPageUrl(tab.url)) {
				await setTabBadge(tabId, "no_job", "Open a job search results page");
				return null;
			}

			const hubParsed = parseHubConfigUrl(settings.hubUrl);
			const hubExactOrigin = hubParsed.ok ? hubParsed.origin : "";

			// Live connection check FIRST — open ZERO tabs if hub is offline or unauthorized!
			await setTabBadge(tabId, "saving", "Checking RoleQuarry hub connection");
			const check = await testHubConnection(
				settings.hubUrl,
				settings.apiKey,
				this.deps.hubDeps,
			);
			if (!check.ok) {
				await setTabBadge(tabId, "connection_failed", check.message);
				await this.sendToast(tabId, {
					status: "connection_failed",
					headline: "Save All aborted — hub unavailable",
					detail: `${check.message} No job tabs were opened.`,
					actions: [{ id: "open_options", label: "Open Settings" }],
					persistent: true,
				});
				return null;
			}

			if (batch.cancelled) {
				summary.cancelled = true;
				summary.stopReason = batch.cancelReason || "Cancelled before enumeration";
				return summary;
			}

			await this.injectCaptureScript(tabId, 0);
			const enumerated = (await chrome.tabs.sendMessage(
				tabId,
				{ type: "RQ_ENUMERATE_RESULTS" },
				{ frameId: 0 },
			)) as PageEnumeration;

			summary.total = enumerated.jobs.length;
			summary.duplicatesSkipped = enumerated.duplicateCount;
			summary.scopeNote = enumerated.scopeNote;

			if (enumerated.jobs.length === 0) {
				await setTabBadge(tabId, "no_job", "No results found to save");
				await this.sendToast(tabId, {
					status: "no_job",
					headline: "No distinct job listings found on this page",
					detail: enumerated.scopeNote,
					persistent: true,
				});
				return summary;
			}

			const pacingMs = this.deps.pacingMs ?? 250;
			let consecutiveMismatches = 0;

			for (let idx = 0; idx < enumerated.jobs.length; idx += 1) {
				if (batch.cancelled) {
					summary.cancelled = true;
					summary.stopReason = batch.cancelReason || "Cancelled by user";
					summary.unattempted = enumerated.jobs.length - idx;
					break;
				}

				const jobRef = enumerated.jobs[idx];
				if (!jobRef) continue;
				await chrome.action.setBadgeText({
					tabId,
					text: `${idx + 1}/${enumerated.jobs.length}`,
				});
				await this.sendToast(
					tabId,
					{
						status: "saving",
						headline: `Save All: ${idx + 1} of ${enumerated.jobs.length}`,
						progressText: jobRef.title,
						detail: `${summary.saved} new · ${summary.updated} updated · ${summary.alreadySaved} unchanged · ${summary.incomplete + summary.skipped + summary.failed} skipped`,
						actions: [{ id: "cancel_batch", label: "Cancel" }],
						persistent: true,
					},
					operationId,
				);

				let itemOutcome:
					| { kind: "extracted"; result: PipelineResult }
					| { kind: "skipped"; reason: string }
					| { kind: "cancelled"; reason: string };
				try {
					itemOutcome = await this.extractBatchItem(
						batch,
						jobRef,
						hubExactOrigin,
					);
				} catch (err) {
					if (batch.cancelled) {
						summary.cancelled = true;
						summary.stopReason = batch.cancelReason || "Cancelled";
						summary.unattempted = enumerated.jobs.length - idx;
						break;
					}
					summary.failed += 1;
					const msg = err instanceof Error ? err.message : "";
					if (/permission/i.test(msg)) {
						summary.stopReason = msg;
						summary.unattempted = enumerated.jobs.length - idx - 1;
						break;
					}
					continue;
				}

				if (itemOutcome.kind === "cancelled" || batch.cancelled) {
					summary.cancelled = true;
					summary.stopReason =
						batch.cancelReason ||
						(itemOutcome.kind === "cancelled" ? itemOutcome.reason : "Cancelled by user");
					summary.unattempted = enumerated.jobs.length - idx;
					break;
				}

				if (itemOutcome.kind === "skipped") {
					summary.skipped += 1;
					continue;
				}

				const extracted = itemOutcome.result;
				if (!extracted.ok) {
					if (
						extracted.completeness.checkpoint === "challenge" ||
						extracted.completeness.checkpoint === "login_wall"
					) {
						summary.failed += 1;
						summary.stopReason =
							extracted.completeness.checkpoint === "challenge"
								? "Site verification challenge intervened; batch paused to avoid hammering site."
								: "Board sign-in session expired; batch paused.";
						summary.unattempted = enumerated.jobs.length - idx - 1;
						break;
					}
					if (extracted.completeness.checkpoint === "id_mismatch") {
						consecutiveMismatches += 1;
						summary.incomplete += 1;
						if (consecutiveMismatches >= 3) {
							summary.stopReason =
								"Repeated detail-panel identity mismatches detected; stopped to avoid saving wrong jobs.";
							summary.unattempted = enumerated.jobs.length - idx - 1;
							break;
						}
						continue;
					}
					consecutiveMismatches = 0;
					summary.incomplete += 1;
					continue;
				}
				consecutiveMismatches = 0;

				// Re-check cancellation right before submitting so a cancelled item is never uploaded!
				if (batch.cancelled) {
					summary.cancelled = true;
					summary.stopReason = batch.cancelReason || "Cancelled by user";
					summary.unattempted = enumerated.jobs.length - idx;
					break;
				}

				const submit = await submitCapture(
					settings.hubUrl,
					settings.apiKey,
					extracted.payload,
					this.deps.hubDeps,
				);

				if (submit.kind === "confirmed") {
					if (submit.receipt.result === "saved") summary.saved += 1;
					else if (submit.receipt.result === "updated") summary.updated += 1;
					else summary.alreadySaved += 1;
				} else if (submit.kind === "unconfirmed") {
					summary.unconfirmed += 1;
					summary.stopReason =
						"Hub connection interrupted before receipt arrived; stopped without queuing or retrying.";
					summary.unattempted = enumerated.jobs.length - idx - 1;
					break;
				} else {
					// Fix 4: Stop on ANY HTTP 429 even when Retry-After header is absent!
					if (submit.status === 429) {
						summary.failed += 1;
						summary.stopReason = submit.retryAfterSeconds
							? `Hub rate limited requests (Retry-After ${submit.retryAfterSeconds}s).`
							: "Hub rate limited requests; stopped batch cleanly. Retry manually later.";
						summary.unattempted = enumerated.jobs.length - idx - 1;
						break;
					}
					if (
						submit.status === 401 ||
						submit.status === 403 ||
						submit.status >= 500 ||
						submit.status === 0
					) {
						summary.failed += 1;
						summary.stopReason = submit.message;
						summary.unattempted = enumerated.jobs.length - idx - 1;
						break;
					}
					if (submit.code === "incomplete_capture") {
						summary.incomplete += 1;
					} else {
						summary.failed += 1;
					}
				}

				if (pacingMs > 0 && idx < enumerated.jobs.length - 1 && !batch.cancelled) {
					await new Promise((r) => setTimeout(r, pacingMs));
				}
			}

			const confirmedTotal =
				summary.saved + summary.updated + summary.alreadySaved;
			const finalBadge: BadgeState =
				summary.unconfirmed > 0
					? "unconfirmed"
					: confirmedTotal === 0 && (summary.failed > 0 || Boolean(summary.stopReason))
						? "connection_failed"
						: confirmedTotal === 0
							? "incomplete"
							: "saved";
			const breakdown = [
				`${summary.saved} new`,
				`${summary.updated} updated`,
				`${summary.alreadySaved} already saved`,
				summary.incomplete ? `${summary.incomplete} incomplete` : "",
				summary.skipped ? `${summary.skipped} skipped` : "",
				summary.failed ? `${summary.failed} failed` : "",
				summary.unconfirmed ? `${summary.unconfirmed} unconfirmed` : "",
				summary.unattempted ? `${summary.unattempted} unattempted` : "",
				summary.duplicatesSkipped
					? `${summary.duplicatesSkipped} duplicate cards skipped`
					: "",
			]
				.filter(Boolean)
				.join(" · ");

			await setTabBadge(tabId, finalBadge, breakdown);
			await this.sendToast(tabId, {
				status: finalBadge,
				headline: summary.stopReason
					? `Save All stopped (${confirmedTotal}/${summary.total} confirmed)`
					: `Save All finished (${confirmedTotal}/${summary.total} confirmed)`,
				progressText: breakdown,
				detail: summary.stopReason || summary.scopeNote,
				actions: [
					{
						id: "open_hub",
						label: "Open RoleQuarry ↗",
						href: settings.hubUrl,
					},
				],
				persistent: true,
			});

			return summary;
		} finally {
			this.cleanupPendingPermissionsForOperation(operationId);
			await this.cleanupTempTabs(batch);
			this.activeBatches.delete(tabId);
		}
	}

	private async extractBatchItem(
		batch: ActiveBatch,
		jobRef: JobCardRef,
		hubExactOrigin: string,
	): Promise<
		| { kind: "extracted"; result: PipelineResult }
		| { kind: "skipped"; reason: string }
		| { kind: "cancelled"; reason: string }
	> {
		// Prefer in-page split-pane selection when supported on the same results tab.
		if (jobRef.panelSelectable && jobRef.cardSelector) {
			const res = (await chrome.tabs.sendMessage(
				batch.sourceTabId,
				{
					type: "RQ_SELECT_AND_EXTRACT",
					cardSelector: jobRef.cardSelector,
					expectedJobId: jobRef.id,
				},
				{ frameId: 0 },
			)) as PipelineResult;
			if (
				res &&
				(res.ok ||
					res.completeness.checkpoint === "challenge" ||
					res.completeness.checkpoint === "login_wall")
			) {
				return { kind: "extracted", result: res };
			}
		}

		// Validate destination URL and keep hub access strictly distinct from job-site access.
		const targetInfo = validateJobTargetUrl(jobRef.url);
		if (!targetInfo.ok) {
			return { kind: "skipped", reason: targetInfo.reason };
		}
		if (hubExactOrigin && targetInfo.exactOrigin === hubExactOrigin) {
			return {
				kind: "skipped",
				reason: "Skipped link pointing to the RoleQuarry hub itself.",
			};
		}

		// Never repeatedly prompt for a host the user already denied/skipped in this run.
		if (batch.deniedOrigins.has(targetInfo.originPattern)) {
			return {
				kind: "skipped",
				reason: `Skipped ${targetInfo.host} (host access previously declined).`,
			};
		}

		let hasAccess = await this.hasOriginPermission(targetInfo.originPattern);
		if (!hasAccess) {
			const decision = await this.requestHostPermissionForOperation({
				kind: "batch_detail_origin",
				operationId: batch.operationId,
				sourceTabId: batch.sourceTabId,
				sourceUrl: batch.sourceUrl,
				expectedJobId: jobRef.id,
				jobTitle: jobRef.title,
				targetHost: targetInfo.host,
				targetOrigin: targetInfo.originPattern,
				targetUrl: targetInfo.safeUrl,
				reason: `Save All needs temporary host access to ${targetInfo.host} to open and read full job details for “${jobRef.title}” and other listings on this host.`,
			});
			if (decision === "cancelled") {
				batch.cancelled = true;
				batch.cancelReason = `Cancelled at host permission prompt for ${targetInfo.host}`;
				return { kind: "cancelled", reason: batch.cancelReason };
			}
			if (decision === "denied" || decision === "skipped") {
				batch.deniedOrigins.add(targetInfo.originPattern);
				return {
					kind: "skipped",
					reason: `Skipped ${targetInfo.host} (${decision}).`,
				};
			}

			// Re-verify originating results tab is still alive and unchanged after returning from prompt!
			const sourceStillValid = await this.verifyTabStillMatches(
				batch.sourceTabId,
				batch.sourceUrl,
			);
			if (!sourceStillValid || batch.cancelled) {
				batch.cancelled = true;
				batch.cancelReason =
					batch.cancelReason ||
					"Source results tab changed while awaiting host permission";
				return { kind: "cancelled", reason: batch.cancelReason };
			}
			hasAccess = await this.hasOriginPermission(targetInfo.originPattern);
			if (!hasAccess) {
				batch.deniedOrigins.add(targetInfo.originPattern);
				return {
					kind: "skipped",
					reason: `Host access to ${targetInfo.host} is no longer granted.`,
				};
			}
		}

		const created = await chrome.tabs.create({
			url: targetInfo.safeUrl,
			active: false,
		});
		const tempId = created.id;
		if (tempId === undefined) {
			throw new Error("Could not create temporary detail tab");
		}
		batch.tempTabIds.add(tempId);

		try {
			await this.waitForTabComplete(
				tempId,
				this.deps.tabLoadTimeoutMs ?? 12_000,
			);
			if (batch.cancelled) {
				return {
					kind: "cancelled",
					reason: batch.cancelReason || "Cancelled",
				};
			}

			// Fix 4: Guard against cross-origin redirects & mid-run permission revocation!
			let finalPattern = targetInfo.originPattern;
			if (typeof chrome.tabs?.get === "function") {
				const liveTemp = await chrome.tabs.get(tempId).catch(() => null);
				if (liveTemp?.url) {
					const loadedInfo = validateJobTargetUrl(liveTemp.url);
					if (!loadedInfo.ok || loadedInfo.exactOrigin === hubExactOrigin) {
						return {
							kind: "skipped",
							reason: "Detail tab navigated to an unsupported destination.",
						};
					}
					finalPattern = loadedInfo.originPattern;
				}
			}
			const stillPermitted = await this.hasOriginPermission(finalPattern);
			if (!stillPermitted) {
				batch.deniedOrigins.add(finalPattern);
				return {
					kind: "skipped",
					reason: `Detail tab redirected or lost host permission for ${finalPattern}; refused injection.`,
				};
			}

			await this.injectCaptureScript(tempId, 0);
			const result = (await chrome.tabs.sendMessage(
				tempId,
				{
					type: "RQ_EXTRACT_CURRENT",
					expectedJobId: jobRef.id,
				},
				{ frameId: 0 },
			)) as PipelineResult;
			return { kind: "extracted", result };
		} finally {
			batch.tempTabIds.delete(tempId);
			await chrome.tabs.remove(tempId).catch(() => {});
		}
	}

	private waitForTabComplete(tabId: number, timeoutMs: number): Promise<void> {
		return new Promise<void>((resolve, reject) => {
			let settled = false;
			const finish = (err?: Error) => {
				if (settled) return;
				settled = true;
				clearTimeout(timer);
				chrome.tabs.onUpdated.removeListener(onUpdated);
				chrome.tabs.onRemoved.removeListener(onRemoved);
				if (err) reject(err);
				else resolve();
			};
			const timer = setTimeout(() => finish(), timeoutMs);
			const onUpdated = (
				updatedId: number,
				changeInfo: { status?: string; url?: string },
				tab?: chrome.tabs.Tab,
			) => {
				if (updatedId !== tabId || changeInfo.status !== "complete") return;
				const urlNow = tab?.url ?? changeInfo.url ?? "";
				if (!urlNow || /^https?:\/\//i.test(urlNow)) {
					finish();
				}
			};
			const onRemoved = (removedId: number) => {
				if (removedId === tabId) {
					finish(new Error("Temporary tab closed before load completed"));
				}
			};
			chrome.tabs.onUpdated.addListener(onUpdated);
			chrome.tabs.onRemoved.addListener(onRemoved);
			if (typeof chrome.tabs.get === "function") {
				chrome.tabs
					.get(tabId)
					.then((t) => {
						if (
							t?.status === "complete" &&
							t.url &&
							/^https?:\/\//i.test(t.url)
						) {
							finish();
						}
					})
					.catch(() => {});
			}
		});
	}

	private async cleanupTempTabs(batch: ActiveBatch): Promise<void> {
		for (const tempId of Array.from(batch.tempTabIds)) {
			batch.tempTabIds.delete(tempId);
			await chrome.tabs.remove(tempId).catch(() => {});
		}
	}

	cancelBatch(operationId: string, reason = "Cancelled by user"): boolean {
		let matched = false;
		for (const batch of this.activeBatches.values()) {
			if (batch.operationId === operationId) {
				batch.cancelled = true;
				batch.cancelReason = reason;
				matched = true;
			}
		}
		this.cleanupPendingPermissionsForOperation(operationId);
		return matched;
	}

	handleTabRemoved(tabId: number): void {
		// If the user manually closed an active permission prompt tab, unblock the caller cleanly.
		for (const [token, entry] of Array.from(this.pendingPermissions.entries())) {
			if (entry.promptTabId === tabId) {
				entry.promptTabId = undefined;
				this.finishPendingPermission(token, "cancelled");
			} else if (entry.sourceTabId === tabId) {
				this.finishPendingPermission(token, "cancelled");
			}
		}

		const batch = this.activeBatches.get(tabId);
		if (batch) {
			batch.cancelled = true;
			batch.cancelReason = "Source results tab was closed";
			void this.cleanupTempTabs(batch);
		}
	}

	handleTabUpdated(
		tabId: number,
		changeInfo: { url?: string; status?: string },
	): void {
		if (!changeInfo.url) return;
		const batch = this.activeBatches.get(tabId);
		if (batch) {
			try {
				const before = new URL(batch.sourceUrl);
				const after = new URL(changeInfo.url);
				if (
					before.origin !== after.origin ||
					before.pathname !== after.pathname
				) {
					batch.cancelled = true;
					batch.cancelReason = "Source tab navigated away during Save All";
					this.cleanupPendingPermissionsForOperation(batch.operationId);
				} else if (isSearchQueryChanged(before, after)) {
					batch.cancelled = true;
					batch.cancelReason =
						"Source tab search or filter changed during Save All";
					this.cleanupPendingPermissionsForOperation(batch.operationId);
				}
			} catch {
				// Ignore non-parseable URLs.
			}
			return;
		}
		void clearTabBadge(tabId).catch(() => {});
	}

	handleRuntimeMessage(
		message: unknown,
		sender: chrome.runtime.MessageSender,
		sendResponse: (response?: unknown) => void,
	): boolean {
		if (sender.id !== chrome.runtime.id) {
			return false;
		}
		if (!message || typeof message !== "object") {
			return false;
		}
		const msg = message as Record<string, unknown>;

		if (msg.type === "RQ_CANCEL_BATCH" && typeof msg.operationId === "string") {
			const cancelled = this.cancelBatch(msg.operationId, "Cancelled by user");
			sendResponse({ ok: cancelled });
			return false;
		}
		if (msg.type === "RQ_OPEN_OPTIONS") {
			void chrome.runtime.openOptionsPage();
			sendResponse({ ok: true });
			return false;
		}
		if (
			msg.type === "RQ_OPEN_PERMISSION_PROMPT" &&
			typeof msg.token === "string"
		) {
			const entry = this.pendingPermissions.get(msg.token);
			if (!entry || Date.now() > entry.view.expiresAt) {
				sendResponse({ ok: false, expired: true });
				return false;
			}
			// Only the originating tab (or trusted extension page) may reopen its bound prompt.
			if (
				sender.tab?.id !== undefined &&
				sender.tab.id !== entry.sourceTabId
			) {
				sendResponse({ ok: false });
				return false;
			}
			void this.openOrFocusPermissionTab(msg.token);
			sendResponse({ ok: true });
			return false;
		}

		// Trusted extension permission.html page queries & decisions ONLY.
		const permBaseUrl = chrome.runtime.getURL("permission.html");
		const fromPermPage =
			!sender.tab ||
			(typeof sender.url === "string" && sender.url.startsWith(permBaseUrl));

		if (
			msg.type === "RQ_GET_PERMISSION_REQUEST" &&
			typeof msg.token === "string"
		) {
			if (!fromPermPage) {
				sendResponse({ ok: false });
				return false;
			}
			const entry = this.pendingPermissions.get(msg.token);
			if (!entry || Date.now() > entry.view.expiresAt) {
				sendResponse({ ok: false, expired: true });
				return false;
			}
			sendResponse({ ok: true, request: entry.view });
			return false;
		}

		if (
			msg.type === "RQ_PERMISSION_DECISION" &&
			typeof msg.token === "string" &&
			(msg.decision === "granted" ||
				msg.decision === "denied" ||
				msg.decision === "skipped" ||
				msg.decision === "cancelled")
		) {
			if (!fromPermPage) {
				sendResponse({ ok: false });
				return false;
			}
			const ok = this.finishPendingPermission(
				msg.token,
				msg.decision as PermissionDecision,
			);
			sendResponse({ ok, expired: !ok });
			return false;
		}

		return false;
	}
}
