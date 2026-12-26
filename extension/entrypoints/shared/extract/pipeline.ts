/**
 * 6-stage job extraction pipeline:
 * 1. Find intended job via adapter
 * 2. Bounded event-driven wait & safe description-only expansion
 * 3. Re-verify identity after expansion (prevent A/B cross-pairing!)
 * 4. Extract fields & reconcile JSON-LD with visible DOM without hiding contradictions
 * 5. Validate completeness & checkpoints
 * 6. Sanitize HTML, normalize text, and emit versioned CapturePayload
 */

import {
	CAPTURE_SCHEMA_VERSION,
	type CapturePayload,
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
	'[class*="advertisement"]',
	'[data-testid*="ad-"]',
	"#rolequarry-chrome-status-host",
].join(",");

function cloneWithoutNoise(el: Element): HTMLElement {
	const clone = el.cloneNode(true) as HTMLElement;
	for (const noisy of clone.querySelectorAll(NOISE_SELECTOR)) {
		noisy.remove();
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
			targetClone.append(frag);
		}
	}
	return clone;
}

function elementToPlainText(el: Element): string {
	const clone = cloneWithoutNoise(el);
	for (const br of clone.querySelectorAll("br")) {
		br.replaceWith("\n");
	}
	for (const block of clone.querySelectorAll(
		"p, li, h1, h2, h3, h4, h5, h6, tr, blockquote, section, article, dt, dd",
	)) {
		block.append("\n");
	}
	for (const cell of clone.querySelectorAll("th, td")) {
		cell.append(" | ");
	}
	return normalizePlainText(clone.textContent ?? "");
}

function resolveRelativeDate(
	raw: string,
	observedAt: Date,
): {
	iso: string;
	basis: "structured" | "explicit_text" | "relative_observed" | "unreliable" | "missing";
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

function extractSponsorshipExcerpt(text: string): string {
	const m =
		/[^.!?\n]*(?:\bh-?1b\b|visa\s+sponsor\w*|sponsorship|authorized\s+to\s+work|citizenship\s+required|green\s+card|security\s+clearance)[^.!?\n]*[.!?]?/i.exec(
			text,
		);
	return m ? m[0].replace(/\s+/g, " ").trim().slice(0, 380) : "";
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
		observer.observe(target, { childList: true, subtree: true, characterData: true });
		settledTimer = setTimeout(done, 150);
		const hardTimer = setTimeout(done, maxWaitMs);
	});
}

export async function runExtractionPipeline(
	doc: Document,
	pageUrlString: string,
	options: {
		expectedJobId?: string;
		now?: Date;
		maxExpandWaitMs?: number;
	} = {},
): Promise<PipelineResult> {
	const t0 = Date.now();
	const now = options.now ?? new Date();
	const url = new URL(pageUrlString);
	const adapter = selectAdapter(url, doc);

	// Stage 1: Find intended job
	const initial: AdapterSelection = adapter.inspect({ doc, url });
	const selectionMs = Date.now() - t0;

	// Stage 2: Bounded event-driven wait & safe description-only expansion
	const tExpand = Date.now();
	const maxWait = options.maxExpandWaitMs ?? 1200;
	if (initial.expandButton) {
		initial.expandButton.click();
		await waitForDomSettle(initial.detailRoot ?? initial.descriptionEl, maxWait);
	} else if (initial.hasLoadingIndicator) {
		await waitForDomSettle(initial.detailRoot, maxWait);
	}
	const expansionMs = Date.now() - tExpand;

	// Stage 3: Re-verify active job identity after expansion
	const tExtract = Date.now();
	const after = adapter.inspect({ doc, url });
	const intendedId = options.expectedJobId || initial.selectedJobId || after.selectedJobId;
	const detailId = after.detailJobId || after.selectedJobId;

	const idMismatch = options.expectedJobId
		? Boolean(detailId && options.expectedJobId !== detailId)
		: Boolean(intendedId && after.selectedJobId && intendedId !== after.selectedJobId) ||
			Boolean(intendedId && detailId && intendedId !== detailId);

	// Stage 4: Extract fields from DOM + JobPosting JSON-LD reconciliation
	const warnings: string[] = [...after.confidenceIssues];
	const schemas = extractJobPostingSchemas(doc, url.href);
	const schemaMatch = matchJobPostingSchema(schemas, {
		selectedJobId: intendedId,
		canonicalUrl: after.canonicalUrl,
		visibleTitle: after.title,
	});
	warnings.push(...schemaMatch.warnings);
	const schema = schemaMatch.matched;

	const domCleanClone = after.descriptionEl ? cloneWithoutNoise(after.descriptionEl) : null;
	const domText = after.descriptionEl ? elementToPlainText(after.descriptionEl) : "";
	const domHtmlRaw = domCleanClone ? domCleanClone.innerHTML : "";

	// Prefer full rendered DOM when structured metadata is absent, stale, or abbreviated.
	const schemaText = schema?.descriptionText ?? "";
	const useDomDescription =
		domText.length > 0 &&
		(domText.length >= schemaText.length * 0.85 || schemaText.endsWith("...") || schemaText.endsWith("…"));
	const fullText = useDomDescription ? domText : schemaText || domText;
	const rawHtmlForSanitize = useDomDescription
		? domHtmlRaw
		: schema?.descriptionHtml || domHtmlRaw;

	const title = after.title || schema?.title || "";
	const employer = after.employer || schema?.employer || "";
	const locations =
		after.locations.length > 0 ? after.locations : schema?.locations ?? [];

	const workMode = after.workMode || schema?.workMode || "";
	if (
		after.workMode &&
		schema?.workMode &&
		after.workMode.toLowerCase() !== schema.workMode.toLowerCase()
	) {
		warnings.push(
			`Work mode differs between page (${after.workMode}) and structured metadata (${schema.workMode}).`,
		);
	}

	const employmentType = after.employmentType || schema?.employmentType || "";
	const salaryText = after.salaryText || schema?.salaryText || "";
	const sponsorshipExcerpt = extractSponsorshipExcerpt(fullText);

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
		url: url.href,
		selectedJobId: intendedId,
		detailJobId: idMismatch ? `mismatch:${detailId}` : detailId,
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
			adapter: after.adapter,
		};
	}

	// Stage 6: Sanitize HTML, URLs and build versioned CapturePayload
	const originalUrl = cleanSafeUrl(url.href, undefined, warnings);
	const canonicalUrl =
		cleanSafeUrl(after.canonicalUrl || schema?.url || url.href, url.href, warnings) ||
		originalUrl;
	const applyUrl = cleanSafeUrl(after.applyUrl || schema?.applyUrl || "", url.href, warnings);
	const sanitizedHtml =
		sanitizePostingHtml(rawHtmlForSanitize, canonicalUrl, warnings) ||
		htmlFromPlainText(fullText);
	const extractionMs = Date.now() - tExtract;

	const jobId = intendedId || schema?.jobId || "";
	const requisitionId = after.requisitionId || schema?.requisitionId || "";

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
			alternate_urls:
				schema?.url && schema.url !== canonicalUrl && schema.url !== originalUrl
					? [schema.url]
					: [],
		},
		job: {
			title,
			employer,
			hiring_organization: schema?.hiringOrganization || employer,
			staffing_agency: "",
			department: schema?.department || "",
			team: "",
			job_family: "",
			seniority: "",
			employment_type: employmentType,
			schedule: "",
			locations,
			work_mode: workMode,
			attendance_days:
				/\b(\d\s+days?\s+(?:a|per)\s+week\s+(?:in[- ]office|on[- ]site|onsite|in\s+the\s+office))\b/i.exec(
					fullText,
				)?.[1] ?? "",
			time_zones: "",
			geographic_restrictions: schema?.geographicRestrictions || "",
			relocation: /\b(relocation[^.!?\n]{0,80})/i.exec(fullText)?.[1]?.trim() ?? "",
			travel: /\b(travel\s+(?:up to\s+)?\d+%[^.!?\n]{0,60})/i.exec(fullText)?.[1]?.trim() ?? "",
			salary_text: salaryText,
			salary_min: schema?.salaryMin ?? null,
			salary_max: schema?.salaryMax ?? null,
			currency: schema?.currency ?? (salaryText.includes("$") ? "USD" : ""),
			pay_period: schema?.payPeriod ?? "",
			equity_text: "",
			bonus_text: "",
			benefits_text: "",
			sponsorship_text: sponsorshipExcerpt,
			authorization_text: "",
			clearance_text: /\b((?:active\s+)?(?:security|secret|top secret|ts\/sci|public trust)\s+clearance[^.!?\n]{0,60})/i.exec(
				fullText,
			)?.[1]?.trim() ?? "",
			citizenship_text: "",
			date_posted: datePosted,
			date_posted_raw: datePostedRaw,
			date_posted_basis: datePostedBasis,
			date_posted_uncertain: datePostedUncertain,
			repost_text: after.repostText,
			valid_through: schema?.validThrough ?? null,
			closed: /\b(?:no longer accepting applications|this (?:job|position|posting) (?:is closed|has expired|is no longer available))\b/i.test(
				fullText,
			),
			full_text: fullText,
			sanitized_html: sanitizedHtml,
		},
		extraction: {
			adapter: schema && after.adapter === "generic-fallback" ? "generic-jobposting" : after.adapter,
			adapter_version: after.adapterVersion,
			method: schema && domText ? "json-ld+dom" : schema ? "json-ld" : "dom",
			complete: true,
			confidence: completeness.confidence,
			warnings: [...new Set([...warnings, ...completeness.warnings])],
			evidence: sponsorshipExcerpt ? { sponsorship: sponsorshipExcerpt } : {},
			timing_ms: {
				selection: selectionMs,
				expansion: expansionMs,
				extraction: extractionMs,
			},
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

/**
 * Click a specific results card inside a split-pane board and wait for the detail panel
 * to match the expected job ID before extracting.
 */
export async function selectCardAndExtract(
	doc: Document,
	pageUrlString: string,
	cardSelector: string,
	expectedJobId: string,
	maxWaitMs = 4000,
): Promise<PipelineResult> {
	const card = doc.querySelector<HTMLElement>(cardSelector);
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
	const clickTarget = card.querySelector<HTMLElement>("a, button") ?? card;
	clickTarget.scrollIntoView?.({ block: "nearest" });
	clickTarget.click();

	const deadline = Date.now() + maxWaitMs;
	const url = new URL(pageUrlString);
	const adapter = selectAdapter(url, doc);
	while (Date.now() < deadline) {
		const check = adapter.inspect({ doc, url: new URL(doc.defaultView?.location.href || pageUrlString) });
		if (
			check.detailJobId === expectedJobId &&
			!check.hasLoadingIndicator &&
			(check.descriptionEl?.textContent?.trim().length ?? 0) > 40
		) {
			break;
		}
		await new Promise((r) => setTimeout(r, 80));
	}

	return runExtractionPipeline(
		doc,
		doc.defaultView?.location.href || pageUrlString,
		{ expectedJobId },
	);
}
