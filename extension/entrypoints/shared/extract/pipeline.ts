/**
 * 6-stage job extraction pipeline (Fixes 3, 5, 7):
 * 1. Find intended job via adapter
 * 2. Bounded event-driven wait & safe description-only expansion
 * 3. Re-read live URL + DOM and re-verify identity after expansion (prevent A/B cross-pairing!)
 * 4. Extract structured fields & reconcile JSON-LD with visible DOM without hiding contradictions
 * 5. Validate completeness & checkpoints
 * 6. Derive plain text AND sanitized HTML from the SAME cleaned DOM clone, then emit CapturePayload
 */

import {
	CAPTURE_SCHEMA_VERSION,
	type CapturePayload,
	type JobCardRef,
	type PageEnumeration,
	generateRequestId,
} from "../contract";
import {
	cleanSafeUrl,
	htmlFromPlainText,
	normalizePlainText,
	sanitizePostingHtml,
} from "../sanitize";
import { type AdapterSelection, selectAdapter } from "./adapters";
import { type CompletenessResult, assessCompleteness } from "./completeness";
import { extractStructuredJobFields } from "./fields";
import { extractJobPostingSchemas, matchJobPostingSchema } from "./jsonld";

export interface PipelineSuccess {
	ok: true;
	payload: CapturePayload;
	completeness: CompletenessResult;
	jobKey: string;
}

export interface PipelineFailure {
	ok: false;
	completeness: CompletenessResult;
	embeddedFrameUrl?: string;
	embeddedFrameSandboxed?: boolean;
	adapter: string;
}

export type PipelineResult = PipelineSuccess | PipelineFailure;

const NOISE_SELECTOR = [
	"nav",
	"header",
	"footer",
	"aside",
	"script",
	"style",
	"noscript",
	"form",
	"iframe",
	"[hidden]",
	'[aria-hidden="true"]',
	'[role="navigation"]',
	'[role="banner"]',
	'[role="complementary"]',
	'[role="search"]',
	'[aria-label*="similar jobs" i]',
	'[aria-label*="recommended" i]',
	'[class*="similar-jobs"]',
	'[class*="recommended"]',
	'[class*="chat-widget"]',
	'[class*="cookie"]',
	'[class*="account-menu"]',
	'[class*="profile-card"]',
	'[class*="user-info"]',
	'[class*="applicant-info"]',
	'[class*="candidate-profile"]',
	'[class*="messaging"]',
	'[data-account-info]',
	'[class*="advertisement"]',
	'[data-testid*="ad-"]',
	"#rolequarry-chrome-status-host",
].join(",");

const FORBIDDEN_CARD_CONTROL_RE =
	/\b(?:dismiss|hide|not interested|save|unsave|bookmark|apply|easy apply|quick apply|follow|unfollow|share|report|flag|more options|menu|actions|block|feedback|message|connect)\b/i;

const FORBIDDEN_CARD_HREF_RE =
	/\/(?:company|school|in|feed|messaging|login|signup|uas\/login|apply|easy-apply)(?:\/|\?|$)/i;

function isStyleHidden(el: Element): boolean {
	const style = (el.getAttribute("style") ?? "").toLowerCase();
	return (
		/display\s*:\s*none/.test(style) || /visibility\s*:\s*hidden/.test(style)
	);
}

/**
 * Produce one noise-stripped clone used as the single source of truth for BOTH
 * `full_text` and `sanitized_html` so removed widgets never leak between them.
 */
export function cloneWithoutNoise(el: Element): HTMLElement {
	const clone = el.cloneNode(true) as HTMLElement;
	for (const noisy of clone.querySelectorAll(NOISE_SELECTOR)) {
		noisy.remove();
	}
	for (const styled of Array.from(clone.querySelectorAll("[style]"))) {
		if (isStyleHidden(styled)) {
			styled.remove();
		}
	}
	// Preserve readable text inside accessible open shadow roots.
	const origNodes = el.querySelectorAll("*");
	const cloneNodes = clone.querySelectorAll("*");
	for (let i = 0; i < Math.min(origNodes.length, cloneNodes.length); i += 1) {
		const orig = origNodes[i];
		const targetClone = cloneNodes[i];
		const shadow = orig?.shadowRoot;
		if (shadow && targetClone) {
			const frag = el.ownerDocument.createElement("div");
			frag.innerHTML = shadow.innerHTML;
			for (const noisy of frag.querySelectorAll(NOISE_SELECTOR)) noisy.remove();
			for (const styled of Array.from(frag.querySelectorAll("[style]"))) {
				if (isStyleHidden(styled)) styled.remove();
			}
			targetClone.append(frag);
		}
	}
	return clone;
}

function plainTextFromCleanClone(cleanClone: HTMLElement): string {
	const work = cleanClone.cloneNode(true) as HTMLElement;
	for (const br of work.querySelectorAll("br")) {
		br.replaceWith("\n");
	}
	for (const block of work.querySelectorAll(
		"p, li, h1, h2, h3, h4, h5, h6, tr, blockquote, section, article, dt, dd",
	)) {
		block.append("\n");
	}
	for (const cell of work.querySelectorAll("th, td")) {
		cell.append(" | ");
	}
	return normalizePlainText(work.textContent ?? "");
}

function resolveRelativeDate(
	raw: string,
	observedAt: Date,
): {
	iso: string;
	basis:
		| "structured"
		| "explicit_text"
		| "relative_observed"
		| "unreliable"
		| "missing";
	uncertain: boolean;
} {
	const text = raw.trim();
	if (!text) {
		return { iso: "", basis: "missing", uncertain: false };
	}
	const explicitIso = /\b(\d{4}-\d{2}-\d{2})\b/.exec(text);
	if (explicitIso?.[1]) {
		return { iso: explicitIso[1], basis: "explicit_text", uncertain: false };
	}
	const namedDate = /\b([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})\b/.exec(text);
	if (namedDate?.[1]) {
		const parsed = Date.parse(namedDate[1]);
		if (!Number.isNaN(parsed)) {
			return {
				iso: new Date(parsed).toISOString().slice(0, 10),
				basis: "explicit_text",
				uncertain: false,
			};
		}
	}
	if (/\b(?:30\+|more than \d+|recently|a while ago)\b/i.test(text)) {
		return { iso: "", basis: "unreliable", uncertain: true };
	}
	if (/\b(?:today|just now|hours? ago|minutes? ago)\b/i.test(text)) {
		return {
			iso: observedAt.toISOString().slice(0, 10),
			basis: "relative_observed",
			uncertain: false,
		};
	}
	if (/\byesterday\b/i.test(text)) {
		const d = new Date(observedAt.getTime() - 86_400_000);
		return {
			iso: d.toISOString().slice(0, 10),
			basis: "relative_observed",
			uncertain: false,
		};
	}
	const rel = /\b(\d{1,2})\s+(day|week|month)s?\s+ago\b/i.exec(text);
	if (rel?.[1] && rel[2]) {
		const qty = Number(rel[1]);
		const unit = rel[2].toLowerCase();
		if (unit === "month" && qty >= 2) {
			return { iso: "", basis: "unreliable", uncertain: true };
		}
		const days = unit === "day" ? qty : unit === "week" ? qty * 7 : qty * 30;
		const d = new Date(observedAt.getTime() - days * 86_400_000);
		return {
			iso: d.toISOString().slice(0, 10),
			basis: "relative_observed",
			uncertain: unit === "month",
		};
	}
	return { iso: "", basis: "unreliable", uncertain: true };
}

async function waitForDomSettle(
	target: Element | null,
	maxWaitMs: number,
): Promise<void> {
	if (!target || maxWaitMs <= 0 || typeof MutationObserver === "undefined") {
		return;
	}
	await new Promise<void>((resolve) => {
		let settledTimer: ReturnType<typeof setTimeout> | undefined;
		const done = () => {
			observer.disconnect();
			if (settledTimer) clearTimeout(settledTimer);
			clearTimeout(hardTimer);
			resolve();
		};
		const observer = new MutationObserver(() => {
			if (settledTimer) clearTimeout(settledTimer);
			settledTimer = setTimeout(done, 120);
		});
		observer.observe(target, {
			childList: true,
			subtree: true,
			characterData: true,
		});
		settledTimer = setTimeout(done, 150);
		const hardTimer = setTimeout(done, maxWaitMs);
	});
}

function getLiveUrl(doc: Document, fallbackUrl: string): URL {
	try {
		const liveHref = doc.defaultView?.location?.href;
		if (liveHref && /^https?:\/\//i.test(liveHref)) {
			return new URL(liveHref);
		}
	} catch {
		// Fall back to explicit URL passed by caller (e.g. jsdom unit tests).
	}
	return new URL(fallbackUrl);
}

export async function runExtractionPipeline(
	doc: Document,
	pageUrlString: string,
	options: {
		expectedJobId?: string;
		now?: Date;
		maxExpandWaitMs?: number;
		parentUrl?: string;
	} = {},
): Promise<PipelineResult> {
	const t0 = Date.now();
	const now = options.now ?? new Date();
	const initialUrl = new URL(pageUrlString);
	const adapter = selectAdapter(initialUrl, doc);

	// Stage 1: Find intended job
	const initial: AdapterSelection = adapter.inspect({ doc, url: initialUrl });
	const selectionMs = Date.now() - t0;

	// Stage 2: Bounded event-driven wait & safe description-only expansion
	const tExpand = Date.now();
	const maxWait = options.maxExpandWaitMs ?? 1200;
	if (initial.expandButton) {
		initial.expandButton.click();
		await waitForDomSettle(
			initial.detailRoot ?? initial.descriptionEl,
			maxWait,
		);
	} else if (initial.hasLoadingIndicator) {
		await waitForDomSettle(initial.detailRoot, maxWait);
	}
	const expansionMs = Date.now() - tExpand;

	// Stage 3: Re-read LIVE URL + DOM after expansion & re-verify active job identity
	const tExtract = Date.now();
	const liveUrl = getLiveUrl(doc, pageUrlString);
	const after = adapter.inspect({ doc, url: liveUrl });
	const expectedIsUrl = Boolean(
		options.expectedJobId && /^https?:\/\//i.test(options.expectedJobId),
	);
	const intendedId = expectedIsUrl
		? initial.selectedJobId || after.selectedJobId
		: options.expectedJobId || initial.selectedJobId || after.selectedJobId;
	const detailId = after.detailJobId;

	let expectedUrlMismatch = false;
	if (expectedIsUrl && options.expectedJobId) {
		try {
			const expU = new URL(options.expectedJobId);
			expectedUrlMismatch =
				expU.origin !== liveUrl.origin ||
				expU.pathname.replace(/\/+$/, "") !== liveUrl.pathname.replace(/\/+$/, "");
		} catch {
			expectedUrlMismatch = true;
		}
	}

	const idMismatch = expectedUrlMismatch
		? true
		: !expectedIsUrl && options.expectedJobId
			? Boolean(!detailId || options.expectedJobId !== detailId)
			: Boolean(
					intendedId && after.selectedJobId && intendedId !== after.selectedJobId,
				) ||
				Boolean(intendedId && detailId && intendedId !== detailId) ||
				Boolean(detailId.startsWith("mismatch:"));

	// Stage 4: Extract structured fields & reconcile DOM + JobPosting JSON-LD
	const warnings: string[] = [...after.confidenceIssues];
	const schemas = extractJobPostingSchemas(doc, liveUrl.href);
	const schemaMatch = matchJobPostingSchema(schemas, {
		selectedJobId: intendedId,
		canonicalUrl: after.canonicalUrl,
		visibleTitle: after.title,
	});
	warnings.push(...schemaMatch.warnings);
	const schema = schemaMatch.matched;

	// Use ONE cleaned DOM clone for BOTH plain text and sanitized HTML!
	const domCleanClone = after.descriptionEl
		? cloneWithoutNoise(after.descriptionEl)
		: null;
	const domText = domCleanClone ? plainTextFromCleanClone(domCleanClone) : "";
	const domHtmlRaw = domCleanClone ? domCleanClone.innerHTML : "";

	// Prefer full rendered DOM when structured metadata is absent, stale, or abbreviated.
	const schemaText = schema?.descriptionText ?? "";
	const useDomDescription =
		domText.length > 0 &&
		(domText.length >= schemaText.length * 0.85 ||
			schemaText.endsWith("...") ||
			schemaText.endsWith("…"));
	const fullText = useDomDescription ? domText : schemaText || domText;
	const rawHtmlForSanitize = useDomDescription
		? domHtmlRaw
		: schema?.descriptionHtml || domHtmlRaw;

	const title = after.title || schema?.title || "";
	const employer = after.employer || schema?.employer || "";

	const structuredFields = extractStructuredJobFields({
		detailRoot: after.detailRoot,
		title,
		employer,
		locations: after.locations,
		workMode: after.workMode,
		employmentType: after.employmentType,
		salaryText: after.salaryText,
		fullText,
		schema,
	});
	warnings.push(...structuredFields.warnings);

	if (
		after.workMode &&
		schema?.workMode &&
		after.workMode.toLowerCase() !== schema.workMode.toLowerCase()
	) {
		warnings.push(
			`Work mode differs between page (${after.workMode}) and structured metadata (${schema.workMode}).`,
		);
	}

	let datePosted = schema?.datePosted || after.datePostedIso || "";
	let datePostedBasis:
		| "structured"
		| "explicit_text"
		| "relative_observed"
		| "unreliable"
		| "missing" = datePosted ? "structured" : "missing";
	let datePostedUncertain = false;
	const datePostedRaw = after.datePostedRaw || datePosted;
	if (!datePosted && after.datePostedRaw) {
		const resolved = resolveRelativeDate(after.datePostedRaw, now);
		datePosted = resolved.iso;
		datePostedBasis = resolved.basis;
		datePostedUncertain = resolved.uncertain;
	}

	// Stage 5: Completeness & checkpoint check
	const completeness = assessCompleteness({
		title,
		employer,
		fullText,
		pageText: (doc.body?.textContent ?? "").slice(0, 3000),
		pageTitle: doc.title ?? "",
		url: liveUrl.href,
		selectedJobId: intendedId,
		detailJobId: idMismatch
			? `mismatch:${detailId || "unverified"}`
			: detailId || intendedId,
		hasLoadingIndicator: after.hasLoadingIndicator,
		hasUnexpandedDescription: Boolean(after.expandButton),
		hasMultipleUnselectedCards: after.hasMultipleUnselectedCards,
		isGenericFallback: after.isGenericFallback && !schema,
		hasJobEvidence: after.hasJobEvidence || Boolean(schema),
	});

	if (!completeness.complete) {
		return {
			ok: false,
			completeness,
			embeddedFrameUrl: after.embeddedFrameUrl || undefined,
			embeddedFrameSandboxed: after.embeddedFrameSandboxed,
			adapter: after.adapter,
		};
	}

	// Stage 6: Sanitize HTML, URLs and build versioned CapturePayload
	const originalUrl = cleanSafeUrl(liveUrl.href, undefined, warnings);
	const canonicalUrl =
		cleanSafeUrl(
			after.canonicalUrl || schema?.url || liveUrl.href,
			liveUrl.href,
			warnings,
		) || originalUrl;
	const applyUrl = cleanSafeUrl(
		after.applyUrl || schema?.applyUrl || "",
		liveUrl.href,
		warnings,
	);
	const sanitizedHtml =
		sanitizePostingHtml(rawHtmlForSanitize, canonicalUrl, warnings) ||
		htmlFromPlainText(fullText);
	const extractionMs = Date.now() - tExtract;

	const jobId = intendedId || schema?.jobId || "";
	const requisitionId = after.requisitionId || schema?.requisitionId || "";

	const alternateUrls: string[] = [];
	const pushAlt = (rawUrl: string | undefined) => {
		const cleaned = cleanSafeUrl(rawUrl, liveUrl.href, warnings);
		if (
			cleaned &&
			cleaned !== canonicalUrl &&
			cleaned !== originalUrl &&
			!alternateUrls.includes(cleaned)
		) {
			alternateUrls.push(cleaned);
		}
	};
	pushAlt(schema?.url);
	const safeParentUrl = options.parentUrl
		? cleanSafeUrl(options.parentUrl, undefined, warnings)
		: "";
	if (safeParentUrl) {
		pushAlt(safeParentUrl);
	}

	const payload: CapturePayload = {
		schema_version: CAPTURE_SCHEMA_VERSION,
		request_id: generateRequestId(),
		captured_at: now.toISOString().replace(/\.\d{3}Z$/, "Z"),
		source: {
			site: after.site,
			tenant: after.tenant,
			job_id: jobId,
			requisition_id: requisitionId,
			original_url: originalUrl,
			canonical_url: canonicalUrl,
			apply_url: applyUrl,
			alternate_urls: alternateUrls,
		},
		job: {
			title,
			employer,
			hiring_organization: structuredFields.hiringOrganization,
			staffing_agency: structuredFields.staffingAgency,
			department: structuredFields.department,
			team: structuredFields.team,
			job_family: structuredFields.jobFamily,
			seniority: structuredFields.seniority,
			employment_type: structuredFields.employmentType,
			contract_duration: structuredFields.contractDuration,
			schedule: structuredFields.schedule,
			locations: structuredFields.locations,
			work_mode: structuredFields.workMode,
			attendance_days: structuredFields.attendanceDays,
			time_zones: structuredFields.timeZones,
			geographic_restrictions: structuredFields.geographicRestrictions,
			relocation: structuredFields.relocation,
			travel: structuredFields.travel,
			salary_text: structuredFields.salaryText,
			salary_min: structuredFields.salaryMin,
			salary_max: structuredFields.salaryMax,
			currency: structuredFields.currency,
			pay_period: structuredFields.payPeriod,
			equity_text: structuredFields.equityText,
			bonus_text: structuredFields.bonusText,
			benefits_text: structuredFields.benefitsText,
			sponsorship_text: structuredFields.sponsorshipText,
			authorization_text: structuredFields.authorizationText,
			clearance_text: structuredFields.clearanceText,
			citizenship_text: structuredFields.citizenshipText,
			date_posted: datePosted,
			date_posted_raw: datePostedRaw,
			date_posted_basis: datePostedBasis,
			date_posted_uncertain: datePostedUncertain,
			repost_text: after.repostText,
			valid_through: schema?.validThrough ?? null,
			closed:
				/\b(?:no longer accepting applications|this (?:job|position|posting) (?:is closed|has expired|is no longer available))\b/i.test(
					fullText,
				),
			full_text: fullText,
			sanitized_html: sanitizedHtml,
		},
		extraction: {
			adapter:
				schema && after.adapter === "generic-fallback"
					? "generic-jobposting"
					: after.adapter,
			adapter_version: after.adapterVersion,
			method: schema && domText ? "json-ld+dom" : schema ? "json-ld" : "dom",
			complete: true,
			confidence: completeness.confidence,
			warnings: [...new Set([...warnings, ...completeness.warnings])],
			evidence: structuredFields.evidence,
			timing_ms: {
				selection: selectionMs,
				expansion: expansionMs,
				extraction: extractionMs,
			},
			...(safeParentUrl
				? { parent_url: safeParentUrl, frame_url: originalUrl }
				: {}),
		},
	};

	const jobKey = `${after.site}:${jobId || canonicalUrl}`;
	return { ok: true, payload, completeness, jobKey };
}

export function enumerateResultsPage(
	doc: Document,
	pageUrlString: string,
): PageEnumeration {
	const url = new URL(pageUrlString);
	const adapter = selectAdapter(url, doc);
	if (!adapter.enumerateResults) {
		return {
			site: adapter.site,
			adapter: adapter.id,
			scopeNote: `Save All is not supported for listing enumeration on ${adapter.id}.`,
			uncertainCount: true,
			duplicateCount: 0,
			jobs: [],
		};
	}
	const result = adapter.enumerateResults({ doc, url });
	return {
		site: adapter.site,
		adapter: adapter.id,
		...result,
	};
}

function findResultsScrollContainer(doc: Document): HTMLElement | null {
	const explicit = doc.querySelector<HTMLElement>(
		".jobs-search-results-list, .scaffold-layout__list, [data-testid='job-results-list'], [class*='jobs-search-results-list']",
	);
	if (explicit && explicit.scrollHeight > explicit.clientHeight + 20) {
		return explicit;
	}
	// Fallback: walk up from the first detected card to find the scrollable list container.
	const firstCard = doc.querySelector<HTMLElement>(
		'[componentkey^="job-card-component-ref-"], [data-occludable-job-id], .job_seen_beacon, li[data-test="jobListing"]',
	);
	let curr = firstCard?.parentElement ?? null;
	while (curr && curr !== doc.body && curr !== doc.documentElement) {
		if (curr.scrollHeight > curr.clientHeight + 20) {
			return curr;
		}
		curr = curr.parentElement;
	}
	return null;
}

/**
 * Incrementally collect stable JobCardRefs while scrolling through a finite or
 * virtualized results list (Fix 3). Never silently truncates at 12 steps, never
 * clicks Next, detects infinite feeds, and restores scroll position when practical.
 */
export async function enumerateResultsIncrementally(
	doc: Document,
	pageUrlString: string,
	options: {
		stepDelayMs?: number;
		maxSteps?: number;
		maxElapsedMs?: number;
	} = {},
): Promise<PageEnumeration> {
	const stepDelayMs = options.stepDelayMs ?? 80;
	const maxSteps = options.maxSteps ?? 80;
	const maxElapsedMs = options.maxElapsedMs ?? 8000;
	const startedAt = Date.now();

	const firstPass = enumerateResultsPage(doc, pageUrlString);
	const ordered = new Map<string, JobCardRef>();
	let maxDuplicatesSeen = firstPass.duplicateCount;
	for (const job of firstPass.jobs) {
		if (!ordered.has(job.id)) {
			ordered.set(job.id, job);
		}
	}

	const container = findResultsScrollContainer(doc);
	if (!container) {
		return {
			...firstPass,
			jobs: Array.from(ordered.values()),
			duplicateCount: maxDuplicatesSeen,
		};
	}

	const originalTop = container.scrollTop;
	let uncertainCount = firstPass.uncertainCount;
	let extraScopeNote = "";
	let prevScrollHeight = container.scrollHeight;
	let growthCycles = 0;
	let reachedBottom = false;

	try {
		const stepSize = Math.max(Math.floor(container.clientHeight * 0.75), 280);
		let currentTop = 0;
		container.scrollTop = 0;
		// Dispatch scroll event so virtualized lists (React/jsdom tests) mount top items.
		container.dispatchEvent(new Event("scroll"));
		if (stepDelayMs > 0) {
			await new Promise((r) => setTimeout(r, stepDelayMs));
		}

		for (let step = 0; step < maxSteps; step += 1) {
			const pass = enumerateResultsPage(doc, pageUrlString);
			maxDuplicatesSeen = Math.max(maxDuplicatesSeen, pass.duplicateCount);
			for (const job of pass.jobs) {
				if (!ordered.has(job.id)) {
					ordered.set(job.id, job);
				}
			}

			if (container.scrollHeight > prevScrollHeight + 40) {
				growthCycles += 1;
				prevScrollHeight = container.scrollHeight;
			}

			// Detect unbounded infinite scroll feed: freeze the loaded set cleanly!
			if (growthCycles >= 6 && ordered.size >= 80) {
				uncertainCount = true;
				extraScopeNote =
					" Infinite scroll detected; frozen to currently loaded results.";
				break;
			}

			if (currentTop + container.clientHeight >= container.scrollHeight - 10) {
				reachedBottom = true;
				break;
			}

			if (Date.now() - startedAt >= maxElapsedMs) {
				uncertainCount = true;
				extraScopeNote =
					" Enumeration time limit reached before end of scroll container; count may be partial.";
				break;
			}

			currentTop = Math.min(
				container.scrollHeight - container.clientHeight,
				currentTop + stepSize,
			);
			container.scrollTop = currentTop;
			container.dispatchEvent(new Event("scroll"));
			if (stepDelayMs > 0) {
				await new Promise((r) => setTimeout(r, stepDelayMs));
			}
		}

		// Final pass at bottom to ensure tail items are collected.
		const finalPass = enumerateResultsPage(doc, pageUrlString);
		maxDuplicatesSeen = Math.max(maxDuplicatesSeen, finalPass.duplicateCount);
		for (const job of finalPass.jobs) {
			if (!ordered.has(job.id)) {
				ordered.set(job.id, job);
			}
		}

		if (!reachedBottom && !extraScopeNote) {
			uncertainCount = true;
			extraScopeNote =
				" Scroll limit reached before end of results list; count may be partial.";
		}
	} finally {
		container.scrollTop = originalTop;
		container.dispatchEvent(new Event("scroll"));
	}

	const jobs = Array.from(ordered.values());
	const baseNote =
		firstPass.scopeNote.replace(
			/\(\d+ distinct (?:cards|jobs) detected/,
			`(${jobs.length} distinct jobs detected`,
		) || `Detected ${jobs.length} distinct jobs on current page.`;

	return {
		site: firstPass.site,
		adapter: firstPass.adapter,
		scopeNote: `${baseNote}${extraScopeNote}`,
		uncertainCount: uncertainCount || jobs.length === 0,
		duplicateCount: maxDuplicatesSeen,
		jobs,
	};
}

function isForbiddenCardControl(el: Element): boolean {
	const label = [
		el.textContent ?? "",
		el.getAttribute("aria-label") ?? "",
		el.getAttribute("title") ?? "",
		el.getAttribute("data-control-name") ?? "",
	]
		.join(" ")
		.replace(/\s+/g, " ")
		.trim();
	if (FORBIDDEN_CARD_CONTROL_RE.test(label)) {
		return true;
	}
	if (el.tagName === "A") {
		const href = el.getAttribute("href") ?? "";
		if (!href || href.startsWith("javascript:") || FORBIDDEN_CARD_HREF_RE.test(href)) {
			return true;
		}
	}
	return false;
}

/**
 * Positively match the job-opening control inside a result card (Fix 3).
 * Never blindly clicks the first nested button/link (which may be Dismiss, Save,
 * Apply, Follow, or a company profile link).
 */
export function findSafeCardOpenControl(
	card: HTMLElement,
	expectedJobId?: string,
): HTMLElement {
	// 1. Positive match for explicit job-opening anchors inside the card.
	const positiveAnchorSelectors = [
		'a[href*="/jobs/view/"]',
		'a[href*="currentJobId="]',
		'a[href*="viewjob"]',
		'a[href*="jk="]',
		'a[href*="jl="]',
		'a[href*="jobListingId="]',
		'a[href*="/job-listing/"]',
		"a.job-card-container__link",
		"a.job-card-list__title",
		"a.jcs-JobTitle",
		'a[data-test="job-title"]',
		"h2 a[href]",
		"h3 a[href]",
	];
	for (const sel of positiveAnchorSelectors) {
		const candidates = card.querySelectorAll<HTMLElement>(sel);
		for (const candidate of candidates) {
			if (isForbiddenCardControl(candidate)) continue;
			if (expectedJobId && candidate.tagName === "A") {
				const href = (candidate as HTMLAnchorElement).getAttribute("href");
				if (href?.includes(expectedJobId)) {
					return candidate;
				}
			}
			return candidate;
		}
	}

	// 2. Modern interactive card itself (e.g. LinkedIn div[role="button"][componentkey^="job-card-component-ref-"])
	if (
		card.getAttribute("role") === "button" ||
		(card.getAttribute("componentkey") ?? "").startsWith(
			"job-card-component-ref-",
		) ||
		card.getAttribute("tabindex") === "0"
	) {
		return card;
	}

	// 3. Explicit title element if clickable and safe.
	const titleEl = card.querySelector<HTMLElement>(
		'[data-test="job-title"], .job-card-list__title, h2.jobTitle, h3',
	);
	if (titleEl && !isForbiddenCardControl(titleEl)) {
		return titleEl;
	}

	// 4. Fallback to the card container itself — NEVER an arbitrary nested button!
	return card;
}

async function locateCardInList(
	doc: Document,
	cardSelector: string,
	expectedJobId: string,
): Promise<HTMLElement | null> {
	const direct = doc.querySelector<HTMLElement>(cardSelector);
	if (direct) return direct;

	// Check if a virtualized list recycled the card out of view; scan scroll container.
	const container = findResultsScrollContainer(doc);
	if (!container) return null;

	const stepSize = Math.max(Math.floor(container.clientHeight * 0.75), 280);
	for (let pos = 0; pos <= container.scrollHeight; pos += stepSize) {
		container.scrollTop = pos;
		container.dispatchEvent(new Event("scroll"));
		await new Promise((r) => setTimeout(r, 40));
		const found = doc.querySelector<HTMLElement>(cardSelector);
		if (found) return found;
		// Also try matching by job ID link if class/attr rerendered.
		if (expectedJobId) {
			const byLink = doc
				.querySelector<HTMLAnchorElement>(
					`a[href*="/jobs/view/${CSS.escape(expectedJobId)}"], a[href*="jk=${CSS.escape(expectedJobId)}"], a[href*="jl=${CSS.escape(expectedJobId)}"]`,
				)
				?.closest<HTMLElement>(
					'[componentkey^="job-card-component-ref-"], [data-occludable-job-id], [data-job-id], .job_seen_beacon, li[data-test="jobListing"], li',
				);
			if (byLink) return byLink;
		}
		if (pos + container.clientHeight >= container.scrollHeight) break;
	}
	return null;
}

/**
 * Click a specific results card inside a split-pane board and wait for the detail panel
 * to settle and independently verify the expected job ID & content before extracting (Fix 3).
 * Never falls through and saves stale job A text when transitioning to job B.
 */
export async function selectCardAndExtract(
	doc: Document,
	pageUrlString: string,
	cardSelector: string,
	expectedJobId: string,
	maxWaitMs = 4000,
): Promise<PipelineResult> {
	const card = await locateCardInList(doc, cardSelector, expectedJobId);
	if (!card) {
		return {
			ok: false,
			adapter: "panel-select",
			completeness: {
				complete: false,
				confidence: "low",
				checkpoint: "none",
				missingFields: ["job card"],
				warnings: [`Could not locate job card for ${expectedJobId}.`],
				failureReason: "Job card is no longer present in the results list.",
				nextAction: "Reload the results page and retry Save All.",
			},
		};
	}

	const initialUrl = getLiveUrl(doc, pageUrlString);
	const adapter = selectAdapter(initialUrl, doc);
	const beforeClick = adapter.inspect({ doc, url: initialUrl });
	const prevDetailId = beforeClick.detailJobId;
	const prevDescSample = (beforeClick.descriptionEl?.textContent ?? "")
		.replace(/\s+/g, " ")
		.trim();
	const switchingFromDifferentJob = Boolean(
		prevDetailId && prevDetailId !== expectedJobId,
	);

	const clickTarget = findSafeCardOpenControl(card, expectedJobId);
	clickTarget.scrollIntoView?.({ block: "nearest" });
	clickTarget.click();

	const deadline = Date.now() + maxWaitMs;
	let matched = false;
	while (Date.now() < deadline) {
		const liveUrl = getLiveUrl(doc, pageUrlString);
		const check = adapter.inspect({ doc, url: liveUrl });
		const curDescSample = (check.descriptionEl?.textContent ?? "")
			.replace(/\s+/g, " ")
			.trim();
		const contentChangedOrSameJob =
			!switchingFromDifferentJob ||
			!prevDescSample ||
			curDescSample !== prevDescSample;
		if (
			check.detailJobId === expectedJobId &&
			!check.hasLoadingIndicator &&
			curDescSample.length > 40 &&
			contentChangedOrSameJob
		) {
			matched = true;
			break;
		}
		await new Promise((r) => setTimeout(r, 70));
	}

	if (!matched) {
		const finalCheck = adapter.inspect({
			doc,
			url: getLiveUrl(doc, pageUrlString),
		});
		const detailStillStale =
			finalCheck.detailJobId !== expectedJobId || finalCheck.hasLoadingIndicator ||
			(switchingFromDifferentJob && prevDescSample.length > 0 &&
				(finalCheck.descriptionEl?.textContent ?? "").replace(/\s+/g, " ").trim() === prevDescSample);
		if (detailStillStale) {
			return {
				ok: false,
				adapter: adapter.id,
				completeness: {
					complete: false,
					confidence: "low",
					checkpoint: "id_mismatch",
					missingFields: ["matching detail panel"],
					warnings: [
						`Timed out waiting for detail panel to switch to job ${expectedJobId} (observed: ${finalCheck.detailJobId || "none"}).`,
					],
					failureReason:
						"The detail panel did not finish updating to the selected job.",
					nextAction:
						"Open the posting directly or retry Save All once the page settles.",
				},
			};
		}
	}

	return runExtractionPipeline(doc, getLiveUrl(doc, pageUrlString).href, {
		expectedJobId,
	});
}
