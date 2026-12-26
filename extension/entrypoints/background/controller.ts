/**
 * Core background service-worker controller for RoleQuarry for Chrome.
 *
 * Manages one-click single saves, Save All batch orchestration, context menus,
 * per-tab feedback, temporary tab ownership, cancellation, and live-only error
 * handling with zero persistent job queues or automatic background retries.
 */

import {
	type BadgeState,
	type JobCardRef,
	type PageEnumeration,
	type SaveAllSummary,
	generateRequestId,
} from "../shared/contract";
import type { PipelineResult } from "../shared/extract/pipeline";
import {
	type HubClientDeps,
	submitCapture,
	testHubConnection,
} from "../shared/hub_client";
import { ensureTrustedStorageAccess, loadSettings } from "../shared/storage";
import type { ToastAction, ToastState } from "../shared/toast";
import { clearTabBadge, setTabBadge } from "./badge";

export const SAVE_ALL_MENU_ID = "rolequarry-save-all";

export interface ActiveBatch {
	operationId: string;
	sourceTabId: number;
	sourceUrl: string;
	cancelled: boolean;
	cancelReason: string;
	tempTabIds: Set<number>;
}

export interface ControllerDeps {
	hubDeps?: HubClientDeps;
	pacingMs?: number;
	tabLoadTimeoutMs?: number;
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

export class CaptureController {
	private readonly activeSingleTabs = new Set<number>();
	private readonly activeBatches = new Map<number, ActiveBatch>();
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

	async injectCaptureScript(tabId: number): Promise<void> {
		try {
			const ping = await chrome.tabs.sendMessage(tabId, { type: "RQ_PING" });
			if (ping && (ping as { ok?: boolean }).ok) {
				return;
			}
		} catch {
			// Script not yet injected into this tab; proceed to inject on demand.
		}
		await chrome.scripting.executeScript({
			target: { tabId },
			files: ["capture.js"],
		});
	}

	async sendToast(
		tabId: number,
		state: ToastState,
		operationId = "",
	): Promise<void> {
		try {
			await this.injectCaptureScript(tabId);
			await chrome.tabs.sendMessage(tabId, {
				type: "RQ_SHOW_TOAST",
				state,
				operationId,
			});
		} catch {
			// Non-injectable tabs still receive toolbar badge & accessible title feedback.
		}
	}

	async handleActionClick(tab: chrome.tabs.Tab): Promise<void> {
		const tabId = tab.id;
		if (tabId === undefined) return;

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

		if (this.activeSingleTabs.has(tabId) || this.activeBatches.has(tabId)) {
			return;
		}
		this.activeSingleTabs.add(tabId);

		try {
			await setTabBadge(tabId, "saving", "Extracting job details");
			await this.sendToast(tabId, {
				status: "saving",
				headline: "Saving job to RoleQuarry…",
				detail: "Extracting full job description and verifying posting identity.",
			});

			await this.injectCaptureScript(tabId);
			const extracted = (await chrome.tabs.sendMessage(tabId, {
				type: "RQ_EXTRACT_CURRENT",
			})) as PipelineResult;

			if (!extracted?.ok) {
				const failure = extracted?.completeness;
				const checkpoint = failure?.checkpoint ?? "none";
				const badgeState: BadgeState =
					checkpoint === "not_job" || checkpoint === "ambiguous_selection"
						? "no_job"
						: "incomplete";
				const actions: ToastAction[] = [];
				if (extracted?.embeddedFrameUrl) {
					try {
						const frameUrl = new URL(extracted.embeddedFrameUrl);
						actions.push({
							id: "grant_origin",
							label: `Grant access to ${frameUrl.hostname}`,
							origin: `${frameUrl.protocol}//${frameUrl.hostname}/*`,
						});
					} catch {
						// Ignore malformed frame URL.
					}
				}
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
					actions,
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
				const detail =
					submit.receipt.active_eligible === false && submit.receipt.eligibility_reason
						? `Archived in Job History (${submit.receipt.eligibility_reason.replaceAll("_", " ")}).`
						: submit.receipt.assessment_state === "pending"
							? "Both profile assessments are running in RoleQuarry."
							: "Stored with both profile assessments in RoleQuarry.";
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
			this.activeSingleTabs.delete(tabId);
		}
	}

	async handleSaveAll(tab: chrome.tabs.Tab): Promise<SaveAllSummary | null> {
		const tabId = tab.id;
		if (tabId === undefined) return null;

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
		if (this.activeBatches.has(tabId) || this.activeSingleTabs.has(tabId)) {
			return null;
		}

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

		const operationId = generateRequestId();
		const batch: ActiveBatch = {
			operationId,
			sourceTabId: tabId,
			sourceUrl: tab.url ?? "",
			cancelled: false,
			cancelReason: "",
			tempTabIds: new Set<number>(),
		};
		this.activeBatches.set(tabId, batch);

		const summary: SaveAllSummary = {
			total: 0,
			duplicatesSkipped: 0,
			saved: 0,
			updated: 0,
			alreadySaved: 0,
			incomplete: 0,
			failed: 0,
			unconfirmed: 0,
			unattempted: 0,
			cancelled: false,
			scopeNote: "",
		};

		try {
			await this.injectCaptureScript(tabId);
			const enumerated = (await chrome.tabs.sendMessage(tabId, {
				type: "RQ_ENUMERATE_RESULTS",
			})) as PageEnumeration;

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
						detail: `${summary.saved} new · ${summary.updated} updated · ${summary.alreadySaved} unchanged · ${summary.incomplete + summary.failed} skipped`,
						actions: [{ id: "cancel_batch", label: "Cancel" }],
						persistent: true,
					},
					operationId,
				);

				let extracted: PipelineResult;
				try {
					extracted = await this.extractBatchItem(batch, jobRef);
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
						summary.stopReason = "Permission denied for detail tab origin";
						summary.unattempted = enumerated.jobs.length - idx - 1;
						break;
					}
					continue;
				}

				if (!extracted.ok) {
					if (extracted.completeness.checkpoint === "challenge") {
						summary.failed += 1;
						summary.stopReason =
							"Site verification challenge intervened; batch paused to avoid hammering site.";
						summary.unattempted = enumerated.jobs.length - idx - 1;
						break;
					}
					summary.incomplete += 1;
					continue;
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
					if (submit.status === 429 && submit.retryAfterSeconds) {
						summary.failed += 1;
						summary.stopReason = `Hub rate limited requests (Retry-After ${submit.retryAfterSeconds}s).`;
						summary.unattempted = enumerated.jobs.length - idx - 1;
						break;
					}
					if (submit.status === 401 || submit.status >= 500 || submit.status === 0) {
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

			const confirmedTotal = summary.saved + summary.updated + summary.alreadySaved;
			const finalBadge: BadgeState =
				summary.unconfirmed > 0
					? "unconfirmed"
					: summary.stopReason && confirmedTotal === 0
						? "connection_failed"
						: confirmedTotal > 0
							? "saved"
							: "incomplete";
			const breakdown = [
				`${summary.saved} new`,
				`${summary.updated} updated`,
				`${summary.alreadySaved} already saved`,
				summary.incomplete ? `${summary.incomplete} incomplete` : "",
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
			await this.cleanupTempTabs(batch);
			this.activeBatches.delete(tabId);
		}
	}

	private async extractBatchItem(
		batch: ActiveBatch,
		jobRef: JobCardRef,
	): Promise<PipelineResult> {
		// Prefer in-page split-pane selection when supported on the same results tab.
		if (jobRef.panelSelectable && jobRef.cardSelector) {
			const res = (await chrome.tabs.sendMessage(batch.sourceTabId, {
				type: "RQ_SELECT_AND_EXTRACT",
				cardSelector: jobRef.cardSelector,
				expectedJobId: jobRef.id,
			})) as PipelineResult;
			if (res && (res.ok || res.completeness.checkpoint === "challenge")) {
				return res;
			}
		}

		// Fallback: open temporary extension-owned background tab only if authorized for origin.
		const targetUrl = new URL(jobRef.url);
		const targetOrigin = `${targetUrl.protocol}//${targetUrl.hostname}/*`;
		const hasAccess =
			typeof chrome.permissions?.contains === "function"
				? await chrome.permissions.contains({ origins: [targetOrigin] })
				: true;
		if (!hasAccess) {
			throw new Error(`Missing host permission for ${targetOrigin}`);
		}

		const created = await chrome.tabs.create({
			url: jobRef.url,
			active: false,
		});
		const tempId = created.id;
		if (tempId === undefined) {
			throw new Error("Could not create temporary detail tab");
		}
		batch.tempTabIds.add(tempId);

		try {
			await this.waitForTabComplete(tempId, this.deps.tabLoadTimeoutMs ?? 12_000);
			if (batch.cancelled) {
				throw new Error("Cancelled");
			}
			await this.injectCaptureScript(tempId);
			return (await chrome.tabs.sendMessage(tempId, {
				type: "RQ_EXTRACT_CURRENT",
				expectedJobId: jobRef.id,
			})) as PipelineResult;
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
						if (t?.status === "complete" && t.url && /^https?:\/\//i.test(t.url)) {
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
		for (const batch of this.activeBatches.values()) {
			if (batch.operationId === operationId) {
				batch.cancelled = true;
				batch.cancelReason = reason;
				return true;
			}
		}
		return false;
	}

	handleTabRemoved(tabId: number): void {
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
				// Cancel Save All if user navigated away to a different page/search path.
				if (before.origin !== after.origin || before.pathname !== after.pathname) {
					batch.cancelled = true;
					batch.cancelReason = "Source tab navigated away during Save All";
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
		// Must call chrome.permissions.request synchronously before any await so user gesture propagates!
		if (
			msg.type === "RQ_GRANT_ORIGIN_RETRY" &&
			typeof msg.origin === "string" &&
			/^https:\/\/[^/*]+\/\*$/.test(msg.origin)
		) {
			chrome.permissions
				.request({ origins: [msg.origin] })
				.then((granted) => sendResponse({ granted }))
				.catch(() => sendResponse({ granted: false }));
			return true;
		}
		return false;
	}
}
