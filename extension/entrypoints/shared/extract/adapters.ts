/**
 * Modular site adapters for major job boards, ATS platforms, and general career sites.
 *
 * Each adapter reports recognition evidence, selected job identity, safe description
 * expansion controls, field selectors, and finite results-page enumeration without
 * ever clicking Apply, Save, Sign in, Dismiss, or pagination Next links.
 */

import type { JobCardRef } from "../contract";
import { cleanSafeUrl } from "../sanitize";

export interface AdapterContext {
	doc: Document;
	url: URL;
}

export interface AdapterSelection {
	adapter: string;
	adapterVersion: string;
	site: string;
	tenant: string;
	recognition: string;
	selectedJobId: string;
	detailJobId: string;
	requisitionId: string;
	canonicalUrl: string;
	applyUrl: string;
	title: string;
	employer: string;
	locations: string[];
	workMode: string;
	employmentType: string;
	salaryText: string;
	datePostedRaw: string;
	datePostedIso: string;
	repostText: string;
	descriptionEl: Element | null;
	detailRoot: Element | null;
	expandButton: HTMLElement | null;
	hasLoadingIndicator: boolean;
	hasMultipleUnselectedCards: boolean;
	isGenericFallback: boolean;
	hasJobEvidence: boolean;
	embeddedFrameUrl: string;
	embeddedFrameSandboxed?: boolean;
	selectedCardTitle?: string;
	selectedCardEmployer?: string;
	confidenceIssues: string[];
}

export interface SiteAdapter {
	id: string;
	version: string;
	site: string;
	matches(url: URL, doc: Document): boolean;
	inspect(ctx: AdapterContext): AdapterSelection;
	enumerateResults?(ctx: AdapterContext): {
		scopeNote: string;
		uncertainCount: boolean;
		duplicateCount: number;
		jobs: JobCardRef[];
	};
}

const DECOY_IFRAME_HOST_RE =
	/(?:googletagmanager\.com|google-analytics\.com|doubleclick\.net|googlesyndication\.com|facebook\.com|facebook\.net|intercom\.io|drift\.com|zendesk\.com|hubspot\.com|livechatinc\.com|hotjar\.com|segment\.com|recaptcha\.net|hcaptcha\.com|challenges\.cloudflare\.com|youtube\.com|vimeo\.com|maps\.google\.com|ads\.|analytics\.|pixel\.|chat\.)/i;

const JOB_IFRAME_HINT_RE =
	/(?:greenhouse\.io|icims\.com|lever\.co|ashbyhq\.com|myworkdayjobs|workday|smartrecruiters|jobvite|taleo|oraclecloud|successfactors|bamboohr|ultipro|dayforce|workable|recruitee|jazzhr|teamtailor|applytojob|careers|jobs|opening|posting|requisition|ats|board|embed)/i;

function queryText(root: ParentNode, selectors: string[]): string {
	for (const sel of selectors) {
		const el = root.querySelector(sel);
		const text = el?.textContent?.replace(/\s+/g, " ").trim();
		if (text) return text;
	}
	return "";
}

function queryFirst(root: ParentNode, selectors: string[]): Element | null {
	for (const sel of selectors) {
		const el = root.querySelector(sel);
		if (el) return el;
	}
	return null;
}

function normalizeTitleCompare(s: string): string {
	return s
		.toLowerCase()
		.replace(/\s*-\s*job post$/i, "")
		.replace(/[^a-z0-9]+/g, " ")
		.trim();
}

function titlesClearlyConflict(cardTitle: string, detailTitle: string): boolean {
	const a = normalizeTitleCompare(cardTitle);
	const b = normalizeTitleCompare(detailTitle);
	if (!a || !b || a.length < 4 || b.length < 4) return false;
	if (a === b || a.includes(b) || b.includes(a)) return false;
	const aWords = new Set(a.split(" ").filter((w) => w.length > 2));
	const bWords = new Set(b.split(" ").filter((w) => w.length > 2));
	if (aWords.size === 0 || bWords.size === 0) return false;
	let overlap = 0;
	for (const w of aWords) {
		if (bWords.has(w)) overlap += 1;
	}
	const ratio = overlap / Math.min(aWords.size, bWords.size);
	return ratio < 0.4;
}

/** Only match explicit description expanders scoped inside a description container. */
function findSafeExpandButton(
	container: Element | null,
	allowCompactMore = false,
): HTMLElement | null {
	if (!container) return null;
	const candidates = container.querySelectorAll<HTMLElement>(
		'button, [role="button"]',
	);
	for (const btn of candidates) {
		if (
			btn.hasAttribute("disabled") ||
			btn.getAttribute("aria-expanded") === "true" ||
			btn.closest("nav, header, footer, aside, form")
		) {
			continue;
		}
		const text = (btn.textContent || btn.getAttribute("aria-label") || "")
			.replace(/\s+/g, " ")
			.trim();
		// Never click Apply, Save, Sign in, Dismiss, Hide, Follow, Share, Report, Show less, or nav actions.
		if (
			/(?:apply|save|sign in|log in|share|report|follow|dismiss|hide|next|previous|message|show less|see less|collapse|less)/i.test(
				text,
			)
		) {
			continue;
		}
		if (
			/^(?:see more|show more|read more|expand description|more description|show full description|show full job description)$/i.test(
				text,
			)
		) {
			return btn;
		}
		if (allowCompactMore && /^(?:…|\.{3})?\s*more$/i.test(text)) {
			return btn;
		}
	}
	return null;
}

function hasSpinner(root: ParentNode | null): boolean {
	if (!root) return false;
	return Boolean(
		root.querySelector(
			'[aria-busy="true"], .artdeco-loader, .skeleton, [data-testid*="skeleton"], [class*="loading-spinner"], [class*="LoadingSpinner"]',
		),
	);
}

export function detectEmbeddedJobIframe(
	doc: Document,
	pageOrigin: string,
): { url: string; sandboxed: boolean } {
	const iframes = doc.querySelectorAll("iframe[src]");
	for (const frame of iframes) {
		if (
			frame.hasAttribute("hidden") ||
			frame.getAttribute("aria-hidden") === "true"
		) {
			continue;
		}
		const widthAttr = frame.getAttribute("width");
		const heightAttr = frame.getAttribute("height");
		if (widthAttr === "0" || heightAttr === "0") continue;
		const style = (frame.getAttribute("style") ?? "").toLowerCase();
		if (
			/display\s*:\s*none/.test(style) ||
			/visibility\s*:\s*hidden/.test(style)
		) {
			continue;
		}

		const src = frame.getAttribute("src") ?? "";
		if (!src || /^(?:about:|javascript:|data:)/i.test(src.trim())) continue;
		try {
			const parsed = new URL(src, pageOrigin);
			if (parsed.protocol !== "https:" && parsed.protocol !== "http:") continue;
			if (parsed.origin === pageOrigin) continue;
			if (DECOY_IFRAME_HOST_RE.test(parsed.href)) continue;

			const hintText = [
				parsed.href,
				frame.getAttribute("title") ?? "",
				frame.getAttribute("name") ?? "",
				frame.getAttribute("id") ?? "",
			].join(" ");
			if (JOB_IFRAME_HINT_RE.test(hintText)) {
				const sandboxAttr = frame.getAttribute("sandbox");
				const sandboxed =
					sandboxAttr !== null &&
					!/\ballow-same-origin\b/i.test(sandboxAttr);
				return { url: cleanSafeUrl(parsed.href), sandboxed };
			}
		} catch {
			// Ignore invalid iframe src.
		}
	}
	return { url: "", sandboxed: false };
}

function extractCanonicalLink(doc: Document, pageUrl: string): string {
	const link = doc.querySelector<HTMLLinkElement>('link[rel="canonical"]');
	return link?.href ? cleanSafeUrl(link.href, pageUrl) : "";
}

/** Collect open shadow root children as readable fallback DOM when light DOM is sparse. */
export function findElementIncludingShadow(
	root: Document | ShadowRoot | Element,
	selectors: string[],
): Element | null {
	for (const sel of selectors) {
		const hit = root.querySelector(sel);
		if (hit) return hit;
	}
	const walker = root.querySelectorAll("*");
	for (const el of walker) {
		if (el.shadowRoot) {
			const hit = findElementIncludingShadow(el.shadowRoot, selectors);
			if (hit) return hit;
		}
	}
	return null;
}

function parseRelativeOrTextDate(text: string): { raw: string; repost: string } {
	const repostMatch =
		/\b(reposted\s+(?:\d+\+?\s+(?:minute|hour|day|week|month)s?\s+ago|today|yesterday|just now))/i.exec(
			text,
		);
	const postedMatch =
		/\b((?:posted\s+)?(?:\d+\+?\s+(?:minute|hour|day|week|month)s?\s+ago|today|yesterday|just now|posted\s+on\s+[A-Za-z]+\s+\d{1,2},?\s+\d{4}|posted\s+\d{4}-\d{2}-\d{2}))/i.exec(
			text,
		);
	return {
		raw: postedMatch?.[1]?.trim() ?? repostMatch?.[1]?.trim() ?? "",
		repost: repostMatch?.[1]?.trim() ?? "",
	};
}

function extractWorkMode(text: string): string {
	if (/\bhybrid\b/i.test(text)) return "Hybrid";
	if (/\b(?:on[- ]site|onsite|in[- ]person|in[- ]office)\b/i.test(text)) {
		return "On-site";
	}
	if (/\bremote\b/i.test(text)) return "Remote";
	return "";
}

function extractSalarySnippet(text: string): string {
	const m =
		/(?:(?:US|C|CA|A|AU)?[$€£]|(?:USD|CAD|AUD|EUR|GBP)\s*)\s?\d[\d,]*(?:\.\d{2})?(?:\s*[kK])?(?:\s*(?:-|–|—|to)\s*(?:(?:US|C|CA|A|AU)?[$€£]|(?:USD|CAD|AUD|EUR|GBP)\s*)?\s?\d[\d,]*(?:\.\d{2})?(?:\s*[kK])?)?(?:\s*(?:USD|CAD|AUD|EUR|GBP))?(?:\s*(?:\/|\bper\b)\s*(?:yr|year|hr|hour|month|annum))?/i.exec(
			text,
		);
	if (!m) return "";
	const raw = m[0].trim();
	if (!/(?:-|–|—|to|\/|per|annually|hourly|k\b|,\d{3})/i.test(raw)) {
		return "";
	}
	return raw;
}

// ---------------------------------------------------------------------------
// LinkedIn helpers (legacy + modern componentkey layouts)
// ---------------------------------------------------------------------------

const LINKEDIN_CARD_SELECTOR = [
	"[data-occludable-job-id]",
	".job-card-container[data-job-id]",
	"li.jobs-search-results__list-item",
	'div[role="button"][componentkey^="job-card-component-ref-"]',
	'[componentkey^="job-card-component-ref-"]',
].join(", ");

const LINKEDIN_RECOMMENDATION_ANCESTOR =
	'[data-testid="recommendations"], .jobs-similar-jobs, [aria-label*="similar jobs" i], [aria-label*="people also viewed" i], [aria-label*="recommended for you" i]';

export function extractLinkedInJobId(el: Element | null): string {
	if (!el) return "";
	const directAttr =
		el.getAttribute("data-occludable-job-id") ||
		el.getAttribute("data-job-id") ||
		"";
	if (/^\d{1,15}$/.test(directAttr.trim())) {
		return directAttr.trim();
	}

	const ck =
		el.getAttribute("componentkey") ||
		el
			.closest('[componentkey^="job-card-component-ref-"]')
			?.getAttribute("componentkey") ||
		el
			.querySelector('[componentkey^="job-card-component-ref-"]')
			?.getAttribute("componentkey") ||
		"";
	const ckMatch = /^job-card-component-ref-.*?(\d{3,15})$/.exec(ck.trim());
	if (ckMatch?.[1]) {
		return ckMatch[1];
	}

	const urn =
		el.getAttribute("data-entity-urn") ||
		el.querySelector("[data-entity-urn]")?.getAttribute("data-entity-urn") ||
		"";
	const urnMatch = /urn:li:(?:fsd_)?jobPosting:(\d{3,15})/i.exec(urn);
	if (urnMatch?.[1]) {
		return urnMatch[1];
	}

	const viewLink = el.querySelector<HTMLAnchorElement>(
		'a[href*="/jobs/view/"], a[href*="currentJobId="]',
	);
	if (viewLink?.href) {
		const pathHit = /\/jobs\/view\/(?:[^/?#]*-)?(\d{3,15})/.exec(viewLink.href);
		if (pathHit?.[1]) return pathHit[1];
		try {
			const qId = new URL(viewLink.href).searchParams.get("currentJobId") ?? "";
			if (/^\d{3,15}$/.test(qId.trim())) return qId.trim();
		} catch {
			// Ignore invalid href.
		}
	}
	return "";
}

function findLinkedInCards(root: ParentNode): HTMLElement[] {
	const raw = Array.from(root.querySelectorAll<HTMLElement>(LINKEDIN_CARD_SELECTOR));
	const filtered: HTMLElement[] = [];
	for (const el of raw) {
		if (el.closest(LINKEDIN_RECOMMENDATION_ANCESTOR)) continue;
		// Avoid double-counting nested job-card elements inside an outer card container.
		const parentCard = el.parentElement?.closest<HTMLElement>(LINKEDIN_CARD_SELECTOR);
		if (parentCard && raw.includes(parentCard)) {
			continue;
		}
		filtered.push(el);
	}
	return filtered;
}

function extractLinkedInCardSummary(card: Element, id: string): {
	title: string;
	employer: string;
} {
	const title = queryText(card, [
		".job-card-list__title",
		".job-card-container__link",
		'a[href*="/jobs/view/"]',
		"h3",
		"strong",
	]);
	const employer = queryText(card, [
		".job-card-container__primary-description",
		".artdeco-entity-lockup__subtitle",
		'[data-testid="company-name"]',
	]);
	if (title) {
		return { title, employer };
	}

	// Modern componentkey cards may contain plain <p>/<span> elements without conventional anchors.
	const paragraphs = card.querySelectorAll("p");
	const visibleTitle = paragraphs[0]?.querySelector('span[aria-hidden="true"]')?.textContent?.trim();
	if (visibleTitle) {
		return { title: visibleTitle, employer: employer || paragraphs[1]?.textContent?.trim() || "" };
	}
	const NOISE_LABEL_RE =
		/^(?:promoted|viewed|applied|saved|easy apply|actively recruiting|be an early applicant|top applicant|dismiss|hide|save|\d+\s+(?:minute|hour|day|week|month)s?\s+ago)$/i;
	const lines: string[] = [];
	for (const node of card.querySelectorAll("p, span, div")) {
		if (node.children.length > 0) continue;
		if (node.closest("button:not([componentkey^='job-card-component-ref-'])")) continue;
		const text = node.textContent?.replace(/\s+/g, " ").trim() ?? "";
		if (!text || text.length < 2 || NOISE_LABEL_RE.test(text)) continue;
		if (!lines.includes(text)) lines.push(text);
		if (lines.length >= 3) break;
	}
	const ariaLabel = card.getAttribute("aria-label")?.trim() ?? "";
	return {
		title: lines[0] || ariaLabel || `LinkedIn Job ${id}`,
		employer: employer || lines[1] || "",
	};
}

function escapeAttr(val: string): string {
	return val.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
}

function buildLinkedInCardSelector(card: Element, id: string): string {
	const esc = escapeAttr(id);
	if (card.hasAttribute("data-occludable-job-id")) {
		return `[data-occludable-job-id="${esc}"]`;
	}
	if (card.hasAttribute("data-job-id")) {
		return `[data-job-id="${esc}"]`;
	}
	const ck = card.getAttribute("componentkey") ?? "";
	if (ck.startsWith("job-card-component-ref-")) {
		return `[componentkey^="job-card-component-ref-"][componentkey$="${esc}"]`;
	}
	return `[componentkey^="job-card-component-ref-"][componentkey$="${esc}"], [data-occludable-job-id="${esc}"], [data-job-id="${esc}"]`;
}

function findAboutTheJobHeading(root: ParentNode): Element | null {
	const candidates = root.querySelectorAll(
		'h1, h2, h3, h4, [role="heading"], p, span, strong',
	);
	for (const el of candidates) {
		if (el.closest(LINKEDIN_RECOMMENDATION_ANCESTOR)) continue;
		const text = el.textContent?.replace(/\s+/g, " ").trim() ?? "";
		if (/^about the job$/i.test(text)) {
			return el;
		}
	}
	return null;
}

function findLinkedInDetailRoot(doc: Document, hasSplitCards: boolean): Element | null {
	const explicit = queryFirst(doc, [
		".jobs-search__job-details--wrapper",
		".jobs-details__main-content",
		".job-view-layout",
		"[data-job-details-id]",
		'[data-testid="job-details"]',
		'[componentkey*="job-details"]',
		'[componentkey*="JobDetails"]',
		".scaffold-layout__detail",
	]);
	if (explicit) return explicit;

	// Locate detail pane around the "About the job" heading without swallowing the results list.
	const aboutHeading = findAboutTheJobHeading(doc);
	if (aboutHeading) {
		// The detail header and About section can be separate items in a virtual
		// column. A different column contains the search results and ads.
		const column = aboutHeading.closest('[data-testid="lazy-column"]');
		if (column?.querySelector('a[href*="/jobs/view/"]') && !column.querySelector(LINKEDIN_CARD_SELECTOR)) {
			return column;
		}
		let curr: Element | null = aboutHeading.parentElement;
		let best: Element | null = curr;
		while (curr && curr !== doc.body && curr !== doc.documentElement) {
			const nestedCards = findLinkedInCards(curr);
			if (nestedCards.length > 1) {
				break;
			}
			best = curr;
			if (curr.querySelector("h1, h2, a[href*='/jobs/view/']")) {
				// Keep climbing one more level only if it still doesn't include the card list.
				const parent = curr.parentElement;
				if (
					parent &&
					parent !== doc.body &&
					findLinkedInCards(parent).length === 0 &&
					parent.tagName !== "MAIN"
				) {
					best = parent;
				}
				break;
			}
			curr = curr.parentElement;
		}
		if (best) return best;
	}

	// Only fall back to <main> on standalone detail pages (never when <main> contains results cards!).
	if (!hasSplitCards) {
		return doc.querySelector("main");
	}
	return null;
}

function findLinkedInDescriptionEl(detailRoot: Element | null): Element | null {
	if (!detailRoot) return null;
	const explicit = queryFirst(detailRoot, [
		"#job-details",
		".jobs-description-content__text",
		".jobs-description__content",
		".show-more-less-html__markup",
		'[data-testid="job-description"]',
		'[data-testid="expandable-text-box"]',
	]);
	if (explicit) return explicit;

	const aboutHeading = findAboutTheJobHeading(detailRoot);
	if (aboutHeading) {
		const parent = aboutHeading.parentElement;
		if (parent?.textContent?.trim() === aboutHeading.textContent?.trim() &&
			parent.nextElementSibling && parent.parentElement !== detailRoot &&
			!parent.parentElement?.querySelector(LINKEDIN_CARD_SELECTOR)) {
			// Keep adjacent posting benefits along with the body, but exclude the
			// match summary, profile widgets and other sections in the column.
			return parent.parentElement;
		}
		if (parent && parent !== detailRoot && findLinkedInCards(parent).length === 0) {
			const parentText = (parent.textContent ?? "").replace(/\s+/g, " ").trim();
			if (parentText.length > 30) {
				return parent;
			}
		}
		if (aboutHeading.nextElementSibling) {
			return aboutHeading.nextElementSibling;
		}
	}
	return null;
}

function extractLinkedInDetailJobId(
	detailRoot: Element | null,
	pathId: string,
): string {
	if (pathId) return pathId;
	if (!detailRoot) return "";

	const attrId =
		detailRoot.getAttribute("data-job-details-id") ||
		detailRoot
			.querySelector("[data-job-details-id]")
			?.getAttribute("data-job-details-id") ||
		"";
	if (/^\d{6,15}$/.test(attrId.trim())) {
		return attrId.trim();
	}

	const ck = detailRoot.getAttribute("componentkey") ?? "";
	// A virtual column key can be a UUID ending in digits, not a job ID.
	const ckMatch = /^(?:job-details?[-_:])?(\d{6,15})$/i.exec(ck.trim());
	if (ckMatch?.[1]) {
		return ckMatch[1];
	}

	// Inspect detail links strictly outside any job card or similar-jobs section.
	for (const anchor of detailRoot.querySelectorAll<HTMLAnchorElement>(
		'a[href*="/jobs/view/"], a[href*="currentJobId="]',
	)) {
		if (
			anchor.closest(LINKEDIN_CARD_SELECTOR) ||
			anchor.closest(LINKEDIN_RECOMMENDATION_ANCESTOR)
		) {
			continue;
		}
		const m = /\/jobs\/view\/(?:[^/?#]*-)?(\d{6,15})/.exec(anchor.href);
		if (m?.[1]) return m[1];
		try {
			const q = new URL(anchor.href).searchParams.get("currentJobId") ?? "";
			if (/^\d{6,15}$/.test(q.trim())) return q.trim();
		} catch {
			// Ignore invalid href.
		}
	}

	return "";
}

/** 1. LinkedIn Jobs adapter (single detail + legacy/componentkey split panes + Save All). */
const linkedinAdapter: SiteAdapter = {
	id: "linkedin",
	version: "2",
	site: "linkedin",
	matches: (url) =>
		/(?:^|\.)linkedin\.com$/i.test(url.hostname) && /\/jobs/i.test(url.pathname),
	inspect({ doc, url }) {
		const pathId =
			/\/jobs\/view\/(?:[^/?#]*-)?(\d{6,15})/.exec(url.pathname)?.[1] ?? "";
		const rawQueryId = url.searchParams.get("currentJobId")?.trim() ?? "";
		const queryId = /^\d{6,15}$/.test(rawQueryId) ? rawQueryId : "";

		const allCards = findLinkedInCards(doc);
		const hasSplitCards = allCards.length > 0 && !pathId;

		let activeCard: Element | null = queryFirst(doc, [
			"[data-occludable-job-id].jobs-search-results-list__list-item--active",
			".job-card-container--active",
			".jobs-search-results__list-item[aria-current='page']",
			"[data-job-id][aria-current='true']",
			".scaffold-layout__list-item .job-card-list--is-active",
			'[componentkey^="job-card-component-ref-"][aria-current="true"]',
			'[componentkey^="job-card-component-ref-"][aria-current="page"]',
			'[componentkey^="job-card-component-ref-"][aria-selected="true"]',
			'[componentkey^="job-card-component-ref-"][aria-pressed="true"]',
			'[componentkey^="job-card-component-ref-"][data-selected="true"]',
			'[componentkey^="job-card-component-ref-"].selected',
		]);

		// If LinkedIn marks selection via currentJobId rather than aria-current, match the card by ID.
		if (!activeCard && queryId) {
			activeCard =
				allCards.find((card) => extractLinkedInJobId(card) === queryId) ?? null;
		}

		const cardJobId = extractLinkedInJobId(activeCard);
		const activeCardSummary =
			activeCard && cardJobId
				? extractLinkedInCardSummary(activeCard, cardJobId)
				: { title: "", employer: "" };

		const detailRoot = findLinkedInDetailRoot(doc, hasSplitCards);
		const explicitDetailId = extractLinkedInDetailJobId(detailRoot, pathId);

		const selectedJobId = pathId || cardJobId || queryId || explicitDetailId;
		const canonicalUrl = selectedJobId
			? `https://www.linkedin.com/jobs/view/${selectedJobId}`
			: cleanSafeUrl(url.href);

		const title = detailRoot
			? queryText(detailRoot, [
					".job-details-jobs-unified-top-card__job-title h1",
					".job-details-jobs-unified-top-card__job-title",
					".t-24.job-details-jobs-unified-top-card__job-title",
					".jobs-unified-top-card__job-title",
					'a[href*="/jobs/view/"]',
					"h1",
					"h2",
				])
			: "";
		const employer = detailRoot
			? queryText(detailRoot, [
					".job-details-jobs-unified-top-card__company-name a",
					".job-details-jobs-unified-top-card__company-name",
					".jobs-unified-top-card__company-name",
					'[data-testid="company-name"]',
					'a[href*="/company/"]',
				])
			: "";
		const columnMeta = detailRoot?.matches('[data-testid="lazy-column"]')
			? Array.from(detailRoot.querySelectorAll("p")).find((p) =>
					/·.*(?:\bago\b|applicants?|clicked apply|just now|yesterday|today)/i.test(p.textContent ?? ""),
				)?.textContent?.trim() ?? ""
			: "";
		const metaText = columnMeta || (detailRoot
			? queryText(detailRoot, [
					".job-details-jobs-unified-top-card__primary-description-container",
					".jobs-unified-top-card__primary-description",
					".job-details-jobs-unified-top-card__tertiary-description-container",
					".job-details-preferences-and-skills",
					'[data-testid="job-details-meta"]',
				])
			: "");
		const locText = detailRoot
			? queryText(detailRoot, [
					".job-details-jobs-unified-top-card__bullet",
					".tvm__text--low-emphasis",
					'[data-testid="job-location"]',
				])
			: "";
		const locations = locText
			? [locText.split("·")[0]?.trim() ?? ""].filter(Boolean)
			: metaText
				? [metaText.split("·")[0]?.trim() ?? ""].filter(Boolean)
				: [];

		const descriptionEl = findLinkedInDescriptionEl(detailRoot);
		const expandScope =
			descriptionEl?.closest(
				'.jobs-description, .jobs-box--fadein, [data-testid="expandable-text-box"]',
			) ?? descriptionEl;

		const applyLink = detailRoot?.querySelector<HTMLAnchorElement>(
			'a.jobs-apply-button[href], a[data-tracking-control-name*="apply"][href]',
		);
		const applyUrl = applyLink?.href
			? cleanSafeUrl(applyLink.href, url.href)
			: "";
		const dateInfo = parseRelativeOrTextDate(
			metaText || (detailRoot?.textContent ?? "").slice(0, 600),
		);

		// Determine verified detailJobId without blindly aliasing selectedJobId on a stale swap!
		let detailJobId = explicitDetailId;
		const confidenceIssues: string[] = [];
		if (!detailJobId && selectedJobId && detailRoot && descriptionEl) {
			if (
				activeCardSummary.title &&
				title &&
				titlesClearlyConflict(activeCardSummary.title, title)
			) {
				detailJobId = "mismatch:title-conflict";
				confidenceIssues.push(
					`Detail title ("${title}") conflicts with selected card ("${activeCardSummary.title}").`,
				);
			} else if (title) {
				// Detail panel omits explicit job-id attribute, but its title agrees with the selected card.
				detailJobId = selectedJobId;
			}
		}

		const chips = columnMeta && detailRoot
			? Array.from(detailRoot.querySelectorAll('a[href*="/jobs/search"]'), a => a.textContent?.trim() ?? "")
			: [];
		const headerText = chips.length ? chips.join(" ") : (detailRoot?.textContent ?? "").slice(0, 800);
		const displayedPay = chips.find((value) => /[$£€]\s*\d/.test(value));
		const recognition = pathId
			? "linkedin-detail-url"
			: allCards.some((c) =>
						(c.getAttribute("componentkey") ?? "").startsWith(
							"job-card-component-ref-",
						),
					)
				? "linkedin-componentkey-split-pane"
				: "linkedin-split-pane";

		return {
			adapter: "linkedin",
			adapterVersion: "2",
			site: "linkedin",
			tenant: "",
			recognition,
			selectedJobId,
			detailJobId,
			requisitionId: "",
			canonicalUrl,
			applyUrl,
			title,
			employer,
			locations,
			workMode: extractWorkMode(`${metaText} ${headerText}`),
			employmentType:
				/\b(full-time|part-time|contract|temporary|internship)\b/i.exec(
					`${metaText} ${headerText}`,
				)?.[1] ?? "",
			salaryText: displayedPay || extractSalarySnippet(`${metaText} ${headerText}`),
			datePostedRaw: dateInfo.raw,
			datePostedIso: "",
			repostText: dateInfo.repost,
			descriptionEl,
			detailRoot,
			expandButton: findSafeExpandButton(expandScope, true),
			hasLoadingIndicator: hasSpinner(detailRoot),
			hasMultipleUnselectedCards: allCards.length > 1 && !selectedJobId,
			isGenericFallback: false,
			hasJobEvidence: Boolean(title || descriptionEl),
			embeddedFrameUrl: "",
			selectedCardTitle: activeCardSummary.title,
			selectedCardEmployer: activeCardSummary.employer,
			confidenceIssues,
		};
	},
	enumerateResults({ doc, url }) {
		const seen = new Set<string>();
		const jobs: JobCardRef[] = [];
		let duplicateCount = 0;

		const listRoot =
			doc.querySelector(
				".jobs-search-results-list, .scaffold-layout__list-container, ul.scaffold-layout__list-container, [data-testid='job-results-list']",
			) ??
			doc.querySelector("main") ??
			doc;
		const cards = findLinkedInCards(listRoot);

		for (const card of cards) {
			const id = extractLinkedInJobId(card);
			if (!id) continue;
			if (seen.has(id)) {
				duplicateCount += 1;
				continue;
			}
			seen.add(id);
			const summary = extractLinkedInCardSummary(card, id);
			jobs.push({
				id,
				site: "linkedin",
				title: summary.title,
				employer: summary.employer,
				url: cleanSafeUrl(
					`https://www.linkedin.com/jobs/view/${id}`,
					url.href,
				),
				panelSelectable: true,
				cardSelector: buildLinkedInCardSelector(card, id),
			});
		}

		const headerCountText = queryText(doc, [
			".jobs-search-results-list__subtitle",
			".results-context-header__job-count",
		]);
		return {
			scopeNote: headerCountText
				? `Current LinkedIn results page (${jobs.length} distinct cards detected; page header: ${headerCountText}).`
				: `Current LinkedIn results page (${jobs.length} distinct cards detected).`,
			uncertainCount: jobs.length === 0,
			duplicateCount,
			jobs,
		};
	},
};

// ---------------------------------------------------------------------------
// Indeed helpers
// ---------------------------------------------------------------------------

function extractIndeedJobId(el: Element | null, baseUrl: string): string {
	if (!el) return "";
	const direct =
		el.getAttribute("data-jk")?.trim() ||
		el.querySelector("[data-jk]")?.getAttribute("data-jk")?.trim() ||
		"";
	if (direct) return direct;

	const idAttr = el.getAttribute("id") ?? "";
	const idMatch = /^job_([A-Za-z0-9_-]{8,32})$/.exec(idAttr);
	if (idMatch?.[1]) return idMatch[1];

	const link = el.querySelector<HTMLAnchorElement>(
		'a[href*="jk="], a[href*="vjk="]',
	);
	if (link?.href) {
		try {
			const u = new URL(link.href, baseUrl);
			return (
				u.searchParams.get("jk")?.trim() ||
				u.searchParams.get("vjk")?.trim() ||
				""
			);
		} catch {
			// Ignore invalid href.
		}
	}
	return "";
}

function indeedCards(doc: Document): HTMLElement[] {
	const cards = doc.querySelectorAll<HTMLElement>(
		'.job_seen_beacon, [data-testid="slider_item"], #mosaic-provider-jobcards [data-testid="jobcard-compact-main-content"]',
	);
	return Array.from(cards).filter((card) => {
		if (card.closest('[hidden], [aria-hidden="true"]')) return false;
		const title = card.querySelector('a.jcs-JobTitle') ?? card;
		return typeof title.checkVisibility !== "function" || title.checkVisibility({visibilityProperty: true});
	});
}

/** 2. Indeed adapter (single + split-pane + Save All). */
const indeedAdapter: SiteAdapter = {
	id: "indeed",
	version: "2",
	site: "indeed",
	matches: (url) => /(?:^|\.)indeed\.com$/i.test(url.hostname),
	inspect({ doc, url }) {
		const isStandalone = url.pathname.includes("/viewjob");
		const jk =
			url.searchParams.get("jk")?.trim() ||
			url.searchParams.get("vjk")?.trim() ||
			"";
		const allCards = indeedCards(doc);
		const activeCard = queryFirst(doc, [
			".job_seen_beacon[aria-current='true']",
			".job_seen_beacon[aria-selected='true']",
			".vjs-highlight[data-jk]",
			".vjs-highlight",
			"[data-jk].selected",
			"a[data-jk][aria-current='true']",
		]);
		const cardJk = extractIndeedJobId(activeCard, url.href);
		const activeCardTitle = activeCard
			? queryText(activeCard, ["h2.jobTitle", "a.jcs-JobTitle", "[data-jk]"])
			: "";

		const explicitDetailRoot = queryFirst(doc, [
			'[data-testid="viewjob-main-content"]',
			".jobsearch-ViewJobLayout",
			".jobsearch-RightPane",
			"#jobsearch-ViewjobPaneWrapper",
			'[data-testid="jobsearch-JobComponent"]',
			"#viewJobSSRRoot",
			".fastviewjob",
		]);
		const detailRoot =
			explicitDetailRoot ??
			(isStandalone || allCards.length <= 1
				? doc.querySelector("main")
				: doc.querySelector("#jobDescriptionText")?.parentElement ?? null);

		const detailJkAttr =
			detailRoot?.getAttribute("data-jk")?.trim() ||
			detailRoot
				?.querySelector("[data-jk]:not(.job_seen_beacon [data-jk])")
				?.getAttribute("data-jk")
				?.trim() ||
			"";
		const detailViewLink = detailRoot?.querySelector<HTMLAnchorElement>(
			'a[href*="/viewjob"][href*="jk="]',
		);
		let detailLinkJk = "";
		if (detailViewLink?.href) {
			try {
				detailLinkJk =
					new URL(detailViewLink.href, url.href).searchParams.get("jk")?.trim() ?? "";
			} catch {
				// Ignore invalid link.
			}
		}

		const selectedJobId = cardJk || jk || detailJkAttr || detailLinkJk;
		const canonicalUrl = selectedJobId
			? `https://www.indeed.com/viewjob?jk=${encodeURIComponent(selectedJobId)}`
			: cleanSafeUrl(url.href);

		const info = detailRoot?.querySelector('[data-testid="company-info-metadata"]');
		const metadataRows = Array.from(info?.firstElementChild?.children ?? [])
			.map((node) => node.textContent?.trim() ?? "").filter(Boolean);
		const title = detailRoot
			? queryText(detailRoot, [
					'[data-testid="vj-job-title"]',
					".jobsearch-JobInfoHeader-title",
					'[data-testid="jobsearch-JobInfoHeader-title"]',
					"h1",
					"h2",
				])
					.replace(/\s*-\s*job post$/i, "")
					.trim()
			: "";
		const employer = detailRoot
			? queryText(detailRoot, [
					'[data-testid="inlineHeader-companyName"]',
					'[data-company-name="true"]',
					".jobsearch-InlineCompanyRating-companyHeader",
				]) || metadataRows[0] || ""
			: "";
		const location = detailRoot
			? queryText(detailRoot, [
					'[data-testid="inlineHeader-companyLocation"]',
					'[data-testid="job-location"]',
					".jobsearch-JobInfoHeader-subtitle > div:nth-child(2)",
				]) || (metadataRows.length > 1 ? metadataRows.at(-1) ?? "" : "")
			: "";
		const newDetails = detailRoot?.querySelector('[data-testid="viewjob-job-content"]');
		const metaText = detailRoot
			? queryText(detailRoot, [
					"#salaryInfoAndJobType",
					'[data-testid="jobsearch-JobMetadataFooter"]',
					".jobsearch-JobMetadataHeader-item",
				]) || newDetails?.textContent?.split("Full job description")[0] || ""
			: "";
		const descriptionEl = detailRoot
			? queryFirst(detailRoot, [
					"#jobDescriptionText",
					".simple-job-description-html",
					".jobsearch-jobDescriptionText",
					'[data-testid="jobDescriptionText"]',
				])
			: null;
		const dateInfo = parseRelativeOrTextDate(metaText);

		let detailJobId = detailJkAttr || detailLinkJk || (isStandalone ? jk : "");
		const confidenceIssues: string[] = [];
		if (!detailJobId && selectedJobId && detailRoot && descriptionEl) {
			if (
				activeCardTitle &&
				title &&
				titlesClearlyConflict(activeCardTitle, title)
			) {
				detailJobId = "mismatch:title-conflict";
				confidenceIssues.push(
					`Indeed detail title ("${title}") conflicts with selected card ("${activeCardTitle}").`,
				);
			} else if (title) {
				detailJobId = selectedJobId;
			}
		}

		return {
			adapter: "indeed",
			adapterVersion: "2",
			site: "indeed",
			tenant: "",
			recognition: isStandalone ? "indeed-viewjob" : "indeed-split-pane",
			selectedJobId,
			detailJobId,
			requisitionId: "",
			canonicalUrl,
			applyUrl: cleanSafeUrl(
				detailRoot?.querySelector<HTMLAnchorElement>(
					'a[href*="applystart"], #applyButtonLinkContainer a[href]',
				)?.href,
				url.href,
			),
			title,
			employer,
			locations: location ? [location] : [],
			workMode: extractWorkMode(`${location} ${metaText}`),
			employmentType:
				/\b(full-time|part-time|contract|temporary|internship)\b/i.exec(
					metaText,
				)?.[1] ?? "",
			salaryText: extractSalarySnippet(metaText),
			datePostedRaw: dateInfo.raw,
			datePostedIso: "",
			repostText: dateInfo.repost,
			descriptionEl,
			detailRoot,
			expandButton: findSafeExpandButton(descriptionEl),
			hasLoadingIndicator: hasSpinner(detailRoot),
			hasMultipleUnselectedCards: allCards.length > 1 && !selectedJobId,
			isGenericFallback: false,
			hasJobEvidence: Boolean(title || descriptionEl),
			embeddedFrameUrl: "",
			selectedCardTitle: activeCardTitle,
			confidenceIssues,
		};
	},
	enumerateResults({ doc, url }) {
		const seen = new Set<string>();
		const jobs: JobCardRef[] = [];
		let duplicateCount = 0;
		const cards = indeedCards(doc);
		const seenElements = new Set<Element>();
		for (const card of cards) {
			if (seenElements.has(card)) continue;
			if (
				card.closest(
					'[data-testid="recommendations"], [aria-label*="recommended" i], [class*="related-jobs"]',
				)
			) {
				continue;
			}
			seenElements.add(card);
			const id = extractIndeedJobId(card, url.href);
			if (!id) continue;
			if (seen.has(id)) {
				duplicateCount += 1;
				continue;
			}
			seen.add(id);
			jobs.push({
				id,
				site: "indeed",
				title:
					queryText(card, [
						"h2.jobTitle a",
						"h2.jobTitle",
						"a.jcs-JobTitle",
						"[data-jk]",
					]) || `Indeed Job ${id}`,
				employer: queryText(card, [
					'[data-testid="company-name"]',
					".companyName",
				]),
				url: cleanSafeUrl(
					`https://www.indeed.com/viewjob?jk=${encodeURIComponent(id)}`,
					url.href,
				),
				panelSelectable: true,
				cardSelector: `[data-jk="${CSS.escape(id)}"]`,
			});
		}
		return {
			scopeNote: `Current Indeed results page (${jobs.length} distinct jobs detected).`,
			uncertainCount: jobs.length === 0,
			duplicateCount,
			jobs,
		};
	},
};

// ---------------------------------------------------------------------------
// Glassdoor helpers
// ---------------------------------------------------------------------------

function extractGlassdoorJobId(el: Element | null, baseUrl: string): string {
	if (!el) return "";
	const direct =
		el.getAttribute("data-jobid")?.trim() ||
		el.getAttribute("data-id")?.trim() ||
		el.querySelector("[data-jobid]")?.getAttribute("data-jobid")?.trim() ||
		"";
	if (/^\d{6,15}$/.test(direct)) return direct;

	const link = el.querySelector<HTMLAnchorElement>(
		'a[href*="jl="], a[href*="jobListingId="], a[href*="/job-listing/"]',
	);
	if (link?.href) {
		try {
			const u = new URL(link.href, baseUrl);
			const q =
				u.searchParams.get("jl")?.trim() ||
				u.searchParams.get("jobListingId")?.trim() ||
				"";
			if (q) return q;
		} catch {
			// Ignore invalid href.
		}
	}
	return "";
}

/** 3. Glassdoor adapter (single + split-pane + Save All). */
const glassdoorAdapter: SiteAdapter = {
	id: "glassdoor",
	version: "2",
	site: "glassdoor",
	matches: (url) => /(?:^|\.)glassdoor\.com$/i.test(url.hostname),
	inspect({ doc, url }) {
		const isStandalone = /\/job-listing\//i.test(url.pathname);
		const jl =
			url.searchParams.get("jl")?.trim() ||
			url.searchParams.get("jobListingId")?.trim() ||
			"";
		const allCards = Array.from(
			doc.querySelectorAll<HTMLElement>(
				'li[data-test="jobListing"], li[data-jobid], [data-test="job-card-wrapper"]',
			),
		);
		const activeCard = queryFirst(doc, [
			'[data-jobid][aria-selected="true"]',
			'[data-jobid][data-selected="true"]',
			"[data-jobid].selected",
			'li[data-test="jobListing"][data-selected="true"]',
			'li[data-test="jobListing"][aria-selected="true"]',
			'[class*="JobCard_selected"]',
		]);
		const cardId = extractGlassdoorJobId(activeCard, url.href);
		const activeCardTitle = activeCard
			? queryText(activeCard, [
					'[data-test="job-title"]',
					'[class*="JobCard_jobTitle"]',
					"a",
				])
			: "";

		const explicitDetailRoot = queryFirst(doc, [
			'[data-test="job-details"]',
			'[data-testid="job-details"]',
			'[class*="JobDetails_jobDetailsContainer"]',
			"#JDCol",
		]);
		const detailRoot =
			explicitDetailRoot ??
			(isStandalone || allCards.length <= 1 ? doc.querySelector("main") : null);

		const detailAttrId =
			/^jd-job-title-(\d+)$/.exec(detailRoot?.querySelector('h1[id^="jd-job-title-"]')?.id ?? "")?.[1] ||
			detailRoot?.getAttribute("data-jobid")?.trim() ||
			detailRoot?.getAttribute("data-id")?.trim() ||
			"";
		const detailPermalinkEl = detailRoot?.querySelector<HTMLAnchorElement>(
			'a[href*="/job-listing/"][href*="jl="], a[href*="jobListingId="]',
		);
		let detailLinkId = "";
		if (detailPermalinkEl?.href) {
			try {
				const u = new URL(detailPermalinkEl.href, url.href);
				detailLinkId =
					u.searchParams.get("jl")?.trim() ||
					u.searchParams.get("jobListingId")?.trim() ||
					"";
			} catch {
				// Ignore invalid link.
			}
		}

		const selectedJobId = cardId || jl || detailAttrId || detailLinkId;
		// Preserve full Glassdoor job-listing permalink when available so reopening returns directly to the job.
		const cardPermalink = activeCard
			?.querySelector<HTMLAnchorElement>('a[href*="/job-listing/"]')
			?.getAttribute("href");
		const detailPermalinkAttr = detailPermalinkEl?.getAttribute("href");
		const canonicalUrl =
			(isStandalone ? cleanSafeUrl(url.href) : "") ||
			(detailPermalinkAttr ? cleanSafeUrl(detailPermalinkAttr, url.href) : "") ||
			(cardPermalink ? cleanSafeUrl(cardPermalink, url.href) : "") ||
			(selectedJobId
				? `https://www.glassdoor.com/job-listing/?jl=${encodeURIComponent(selectedJobId)}`
				: cleanSafeUrl(url.href));

		const title = detailRoot
			? queryText(detailRoot, [
					'[data-test="job-title"]',
					'[class*="JobDetails_jobTitle"]',
					"h1",
					"h2",
				])
			: "";
		const employer = detailRoot
			? queryText(detailRoot, [
					'[data-test="employer-name"]',
					'[class*="EmployerProfile_employerNameHeading"]',
					'[class*="EmployerProfile_employerName"]',
					'[class*="EmployerProfile_compactEmployerName"]',
				])
			: "";
		const location = detailRoot
			? queryText(detailRoot, [
					'[data-test="location"]',
					'[data-test="emp-location"]',
					'[class*="JobDetails_location"]',
				])
			: "";
		const salary = detailRoot
			? queryText(detailRoot, [
					'[data-test="detailSalary"]',
					'[data-test="salary-estimate"]',
					'[class*="SalaryEstimate_salaryRange"]',
				])
			: "";
		const descriptionEl = detailRoot
			? queryFirst(detailRoot, [
					'[data-test="jobDescriptionContent"]',
					'[class*="JobDetails_jobDescription"]',
					".jobDescriptionContent",
				])
			: null;

		let detailJobId = detailAttrId || detailLinkId || (isStandalone ? jl : "");
		const confidenceIssues: string[] = [];
		if (!detailJobId && selectedJobId && detailRoot && descriptionEl) {
			if (
				activeCardTitle &&
				title &&
				titlesClearlyConflict(activeCardTitle, title)
			) {
				detailJobId = "mismatch:title-conflict";
				confidenceIssues.push(
					`Glassdoor detail title ("${title}") conflicts with selected card ("${activeCardTitle}").`,
				);
			} else if (title) {
				detailJobId = selectedJobId;
			}
		}

		return {
			adapter: "glassdoor",
			adapterVersion: "2",
			site: "glassdoor",
			tenant: "",
			recognition: isStandalone ? "glassdoor-detail" : "glassdoor-jobs",
			selectedJobId,
			detailJobId,
			requisitionId: "",
			canonicalUrl,
			applyUrl: cleanSafeUrl(
				detailRoot?.querySelector<HTMLAnchorElement>(
					'a[data-test="apply-button"][href], a[class*="ApplyButton"][href]',
				)?.href,
				url.href,
			),
			title,
			employer,
			locations: location ? [location] : [],
			workMode: extractWorkMode(location),
			employmentType: "",
			salaryText:
				salary ||
				extractSalarySnippet(detailRoot?.textContent?.slice(0, 600) ?? ""),
			datePostedRaw: parseRelativeOrTextDate(
				detailRoot?.textContent?.slice(0, 800) ?? "",
			).raw,
			datePostedIso: "",
			repostText: "",
			descriptionEl,
			detailRoot,
			expandButton: findSafeExpandButton(descriptionEl?.parentElement ?? descriptionEl, true),
			hasLoadingIndicator: hasSpinner(detailRoot),
			hasMultipleUnselectedCards: allCards.length > 1 && !selectedJobId,
			isGenericFallback: false,
			hasJobEvidence: Boolean(title || descriptionEl),
			embeddedFrameUrl: "",
			selectedCardTitle: activeCardTitle,
			confidenceIssues,
		};
	},
	enumerateResults({ doc, url }) {
		const seen = new Set<string>();
		const jobs: JobCardRef[] = [];
		let duplicateCount = 0;
		const cards = doc.querySelectorAll<HTMLElement>(
			'li[data-test="jobListing"], li[data-jobid], [data-test="job-card-wrapper"]',
		);
		const seenElements = new Set<Element>();
		for (const card of cards) {
			if (seenElements.has(card)) continue;
			if (card.matches('[data-test="job-card-wrapper"]') && card.parentElement?.closest('li[data-jobid], li[data-test="jobListing"]')) continue;
			if (
				card.closest(
					'[data-test="recommended-jobs"], [aria-label*="recommended" i], [class*="SimilarJobs"]',
				)
			) {
				continue;
			}
			seenElements.add(card);
			const id = extractGlassdoorJobId(card, url.href);
			if (!id) continue;
			if (seen.has(id)) {
				duplicateCount += 1;
				continue;
			}
			seen.add(id);
			const link = card.querySelector<HTMLAnchorElement>(
				'a[href*="/job-listing/"], a[href*="jl="], a[href*="jobListingId="]',
			);
			const linkHref = link?.getAttribute("href");
			const cardUrl = linkHref
				? cleanSafeUrl(linkHref, url.href)
				: cleanSafeUrl(
						`https://www.glassdoor.com/job-listing/?jl=${encodeURIComponent(id)}`,
						url.href,
					);
			jobs.push({
				id,
				site: "glassdoor",
				title:
					queryText(card, [
						'[data-test="job-title"]',
						'[class*="JobCard_jobTitle"]',
						"a",
					]) || `Glassdoor Job ${id}`,
				employer: queryText(card, [
					'[data-test="employer-name"]',
					'[class*="EmployerProfile_compactEmployerName"]',
				]),
				url: cardUrl,
				panelSelectable: true,
				cardSelector: card.hasAttribute("data-jobid")
					? `[data-jobid="${CSS.escape(id)}"]`
					: `[data-id="${CSS.escape(id)}"], [data-jobid="${CSS.escape(id)}"]`,
			});
		}
		return {
			scopeNote: `Current Glassdoor results page (${jobs.length} distinct jobs detected).`,
			uncertainCount: jobs.length === 0,
			duplicateCount,
			jobs,
		};
	},
};

/** 4. ATS Platform Adapters (Workday, Greenhouse, Lever, Ashby, SmartRecruiters, iCIMS, Oracle, Taleo, SAP SF, Workable, Jobvite + opportunistic ATS). */
interface AtsSpec {
	id: string;
	site: string;
	match: (url: URL, doc: Document) => boolean;
	tenant: (url: URL) => string;
	jobId: (url: URL, doc: Document) => string;
	reqId?: (url: URL, doc: Document) => string;
	titleSelectors: string[];
	employerSelectors: string[];
	locationSelectors: string[];
	descriptionSelectors: string[];
	applySelectors: string[];
	listLinkSelector?: string;
}

function firstLabel(host: string): string {
	return host.split(".")[0]?.toLowerCase() || "";
}

function pathPart(pathname: string, index: number): string {
	return pathname.split("/").filter(Boolean)[index] || "";
}

const ATS_SPECS: AtsSpec[] = [
	{
		id: "workday",
		site: "workday",
		match: (u) =>
			/myworkdayjobs\.com$/i.test(u.hostname) ||
			/myworkdaysite\.com$/i.test(u.hostname),
		tenant: (u) => firstLabel(u.hostname),
		jobId: (u, d) =>
			/_([A-Za-z0-9-]+)\/?$/.exec(u.pathname)?.[1] ||
			queryText(d, ['[data-automation-id="requisitionId"]']) ||
			u.pathname.split("/").filter(Boolean).pop() ||
			"",
		reqId: (_u, d) =>
			queryText(d, [
				'[data-automation-id="requisitionId"] dd',
				'[data-automation-id="requisitionId"]',
			]),
		titleSelectors: [
			'[data-automation-id="jobPostingHeader"]',
			"h2[data-automation-id]",
			"h1",
		],
		employerSelectors: [
			'meta[property="og:site_name"]',
			'[data-automation-id="companyName"]',
		],
		locationSelectors: [
			'[data-automation-id="locations"] dd',
			'[data-automation-id="locations"]',
		],
		descriptionSelectors: [
			'[data-automation-id="jobPostingDescription"]',
			'[data-automation-id="job-posting-details"]',
		],
		applySelectors: ['a[data-automation-id="adventureButton"]'],
		listLinkSelector: 'a[data-automation-id="jobTitle"][href]',
	},
	{
		id: "greenhouse",
		site: "greenhouse",
		match: (u) =>
			/(?:boards|job-boards)\.greenhouse\.io$/i.test(u.hostname) ||
			u.searchParams.has("gh_jid"),
		tenant: (u) =>
			/(?:boards|job-boards)\.greenhouse\.io$/i.test(u.hostname)
				? pathPart(u.pathname, 0).toLowerCase()
				: u.hostname.replace(/^www\./, "").toLowerCase(),
		jobId: (u) =>
			u.searchParams.get("gh_jid") ||
			/\/jobs\/(\d+)/.exec(u.pathname)?.[1] ||
			"",
		titleSelectors: [".app-title", ".job__title h1", "h1"],
		employerSelectors: [".company-name", 'meta[property="og:site_name"]'],
		locationSelectors: [".location", ".job__location"],
		descriptionSelectors: ["#content", ".job__description", ".content"],
		applySelectors: ["#apply_button", 'a[href*="#app"]'],
		listLinkSelector: '.opening a[href*="/jobs/"], a[href*="gh_jid="]',
	},
	{
		id: "lever",
		site: "lever",
		match: (u) => /(?:^|\.)lever\.co$/i.test(u.hostname),
		tenant: (u) => pathPart(u.pathname, 0).toLowerCase(),
		jobId: (u) => pathPart(u.pathname, 1),
		titleSelectors: [".posting-headline h2", "h1", "h2"],
		employerSelectors: [
			'meta[property="og:site_name"]',
			".main-header-logo img[alt]",
		],
		locationSelectors: [".posting-categories .location", ".sort-by-location"],
		descriptionSelectors: [
			'[data-qa="job-description"]',
			".posting-page .section-wrapper.page-full-width",
			".content",
		],
		applySelectors: ['a.postings-btn[href*="/apply"]'],
		listLinkSelector: "a.posting-title[href]",
	},
	{
		id: "ashby",
		site: "ashby",
		match: (u) => /(?:^|\.)ashbyhq\.com$/i.test(u.hostname),
		tenant: (u) => pathPart(u.pathname, 0).toLowerCase(),
		jobId: (u) => pathPart(u.pathname, 1),
		titleSelectors: [".ashby-job-posting-heading", "h1"],
		employerSelectors: ['meta[property="og:site_name"]'],
		locationSelectors: [
			".ashby-job-posting-brief-details",
			'[class*="location"]',
		],
		descriptionSelectors: [
			'[data-testid="job-posting-description"]',
			".ashby-job-posting-brief-description",
			"main",
		],
		applySelectors: ['a[href*="/application"]'],
		listLinkSelector: 'a[href*="ashbyhq.com/"]',
	},
	{
		id: "smartrecruiters",
		site: "smartrecruiters",
		match: (u) => /(?:^|\.)smartrecruiters\.com$/i.test(u.hostname),
		tenant: (u) => pathPart(u.pathname, 0).toLowerCase(),
		jobId: (u) => pathPart(u.pathname, 1).split("-")[0] || "",
		titleSelectors: ["h1.job-title", "h1"],
		employerSelectors: [
			".header-logo img[alt]",
			'meta[property="og:site_name"]',
		],
		locationSelectors: ["spl-job-location", ".job-location"],
		descriptionSelectors: [".job-sections", '[itemprop="description"]', "main"],
		applySelectors: ["a#st-apply[href]"],
		listLinkSelector: "a.link--block[href]",
	},
	{
		id: "icims",
		site: "icims",
		match: (u) => /(?:^|\.)icims\.com$/i.test(u.hostname),
		tenant: (u) => firstLabel(u.hostname),
		jobId: (u) => /\/jobs\/(\d+)/.exec(u.pathname)?.[1] || "",
		titleSelectors: [".iCIMS_Header", "h1"],
		employerSelectors: ['meta[property="og:site_name"]'],
		locationSelectors: [".iCIMS_JobHeaderData", ".header-location"],
		descriptionSelectors: [".iCIMS_MainWrapper", ".iCIMS_InfoMsg_Job", "main"],
		applySelectors: ["a.iCIMS_PrimaryButton[href]"],
		listLinkSelector: 'a.iCIMS_Anchor[href*="/jobs/"]',
	},
	{
		id: "oracle-recruiting",
		site: "oracle-recruiting",
		match: (u) =>
			/(?:^|\.)oraclecloud\.com$/i.test(u.hostname) &&
			/\/sites\//i.test(u.pathname),
		tenant: (u) =>
			/\/sites\/([\w-]+)/.exec(u.pathname)?.[1]?.toLowerCase() ||
			firstLabel(u.hostname),
		jobId: (u) => /\/job\/([\w-]+)/.exec(u.pathname)?.[1] || "",
		titleSelectors: [".job-details__title", "h1"],
		employerSelectors: ['meta[property="og:site_name"]'],
		locationSelectors: [
			".job-details__subtitle",
			'[data-bind*="PrimaryLocation"]',
		],
		descriptionSelectors: [
			".job-details__description-content",
			".job-details",
			"main",
		],
		applySelectors: ["a.apply-now-button[href]"],
		listLinkSelector: 'a[href*="/job/"]',
	},
	{
		id: "taleo",
		site: "taleo",
		match: (u) => /(?:^|\.)taleo\.net$/i.test(u.hostname),
		tenant: (u) => firstLabel(u.hostname),
		jobId: (u) =>
			u.searchParams.get("job") || u.searchParams.get("requisitionNo") || "",
		titleSelectors: [
			".titlepage",
			"h1",
			"#requisitionDescriptionInterface\\.reqTitleLinkAction\\.row1",
		],
		employerSelectors: ['meta[property="og:site_name"]'],
		locationSelectors: [
			"#requisitionDescriptionInterface\\.ID1672\\.row1",
			".contentlinepanel",
		],
		descriptionSelectors: [
			".editablesection",
			"#requisitionDescriptionInterface",
			"main",
		],
		applySelectors: ['a[href*="apply"]'],
	},
	{
		id: "successfactors",
		site: "successfactors",
		match: (u, d) =>
			/(?:^|\.)successfactors\.(?:com|eu)$/i.test(u.hostname) ||
			Boolean(d.querySelector('[data-testid="jobDisplay"], .jobDisplayShell')),
		tenant: (u) => u.hostname.replace(/^www\./, "").toLowerCase(),
		jobId: (u) =>
			/\/(\d{5,12})\/?$/.exec(u.pathname)?.[1] ||
			u.searchParams.get("jobId") ||
			"",
		titleSelectors: ['[itemprop="title"]', ".jobTitle h1", "h1"],
		employerSelectors: [
			'[itemprop="hiringOrganization"]',
			'meta[property="og:site_name"]',
		],
		locationSelectors: ['[itemprop="jobLocation"]', ".jobGeoLocation"],
		descriptionSelectors: [
			'[itemprop="description"]',
			".joqReqDescription",
			".jobdescription",
		],
		applySelectors: ["a.apply[href]"],
		listLinkSelector: "a.jobTitle-link[href]",
	},
	{
		id: "workable",
		site: "workable",
		match: (u) => /(?:^|\.)workable\.com$/i.test(u.hostname),
		tenant: (u) => pathPart(u.pathname, 0).toLowerCase(),
		jobId: (u) => /\/j\/([A-Za-z0-9]+)/.exec(u.pathname)?.[1] || "",
		titleSelectors: ['[data-ui="job-title"]', "h1"],
		employerSelectors: [
			'[data-ui="company-name"]',
			'meta[property="og:site_name"]',
		],
		locationSelectors: ['[data-ui="job-location"]'],
		descriptionSelectors: ['[data-ui="job-description"]', "main"],
		applySelectors: ['a[data-ui="apply-button"][href]'],
		listLinkSelector: 'a[href*="/j/"]',
	},
	{
		id: "jobvite",
		site: "jobvite",
		match: (u) => /(?:^|\.)jobvite\.com$/i.test(u.hostname),
		tenant: (u) => pathPart(u.pathname, 0).toLowerCase(),
		jobId: (u) => /\/job\/([A-Za-z0-9]+)/.exec(u.pathname)?.[1] || "",
		titleSelectors: [".jv-header", "h1", "h2"],
		employerSelectors: ['meta[property="og:site_name"]'],
		locationSelectors: [".jv-job-detail-meta"],
		descriptionSelectors: [".jv-job-detail-description", "main"],
		applySelectors: ["a.jv-button-apply[href]"],
		listLinkSelector: 'a[href*="/job/"]',
	},
	{
		id: "opportunistic-ats",
		site: "ats-board",
		match: (u) =>
			/(?:bamboohr\.com|workforcenow\.adp\.com|ultipro\.com|dayforcehcm\.com|recruitee\.com|applytojob\.com|teamtailor\.com|governmentjobs\.com|peopleadmin\.com|builtin\.com|dice\.com|wellfound\.com|remotive\.com|remoteok\.com|weworkremotely\.com)$/i.test(
				u.hostname,
			),
		tenant: (u) => u.hostname.replace(/^www\./, "").toLowerCase(),
		jobId: (u) =>
			u.searchParams.get("opportunityId") ||
			u.searchParams.get("jobId") ||
			/\/(?:jobs|careers|openings|posting|job)\/([A-Za-z0-9_-]{1,80})/i.exec(
				u.pathname,
			)?.[1] ||
			"",
		titleSelectors: ["h1", '[data-testid*="job-title"]', ".job-title"],
		employerSelectors: [
			'[data-testid*="company"]',
			".company-name",
			'meta[property="og:site_name"]',
		],
		locationSelectors: [
			'[data-testid*="location"]',
			".job-location",
			".location",
		],
		descriptionSelectors: [
			'[data-testid*="description"]',
			".job-description",
			"#job-description",
			"article",
			"main",
		],
		applySelectors: ['a[href*="/apply"]'],
		listLinkSelector: 'a[href*="/jobs/"], a[href*="/careers/"], a[href*="/job/"]',
	},
];

function createAtsAdapter(spec: AtsSpec): SiteAdapter {
	return {
		id: spec.id,
		version: "1",
		site: spec.site,
		matches: spec.match,
		inspect({ doc, url }) {
			const detailRoot =
				doc.querySelector("main, article, #content, body") ?? doc.body;
			const title = queryText(doc, spec.titleSelectors);
			const employer =
				queryText(
					doc,
					spec.employerSelectors.filter((s) => !s.startsWith("meta")),
				) ||
				doc
					.querySelector<HTMLMetaElement>('meta[property="og:site_name"]')
					?.content?.trim() ||
				"";
			const loc = queryText(doc, spec.locationSelectors);
			const descriptionEl = findElementIncludingShadow(
				doc,
				spec.descriptionSelectors,
			);
			const jobId = spec.jobId(url, doc);
			const reqId = spec.reqId ? spec.reqId(url, doc) : "";
			const canonical = extractCanonicalLink(doc, url.href);
			const applyEl = queryFirst(
				doc,
				spec.applySelectors,
			) as HTMLAnchorElement | null;
			const listLinks = spec.listLinkSelector
				? doc.querySelectorAll(spec.listLinkSelector)
				: [];
			const embedded = detectEmbeddedJobIframe(doc, url.origin);

			return {
				adapter: spec.id,
				adapterVersion: "1",
				site:
					spec.site === "ats-board"
						? url.hostname.replace(/^www\./, "").toLowerCase()
						: spec.site,
				tenant: spec.tenant(url),
				recognition: `ats-${spec.id}`,
				selectedJobId: jobId,
				detailJobId: jobId,
				requisitionId: reqId,
				canonicalUrl: canonical,
				applyUrl: applyEl?.href ? cleanSafeUrl(applyEl.href, url.href) : "",
				title,
				employer,
				locations: loc ? [loc] : [],
				workMode: extractWorkMode(
					`${loc} ${descriptionEl?.textContent?.slice(0, 600) ?? ""}`,
				),
				employmentType: "",
				salaryText: extractSalarySnippet(
					descriptionEl?.textContent?.slice(0, 1200) ?? "",
				),
				datePostedRaw: parseRelativeOrTextDate(
					detailRoot?.textContent?.slice(0, 1200) ?? "",
				).raw,
				datePostedIso: "",
				repostText: "",
				descriptionEl,
				detailRoot,
				expandButton: findSafeExpandButton(descriptionEl),
				hasLoadingIndicator: hasSpinner(detailRoot),
				hasMultipleUnselectedCards: listLinks.length > 2 && !jobId && !descriptionEl,
				isGenericFallback: false,
				hasJobEvidence: Boolean(title || descriptionEl),
				embeddedFrameUrl: embedded.url,
				embeddedFrameSandboxed: embedded.sandboxed,
				confidenceIssues: [],
			};
		},
		enumerateResults: spec.listLinkSelector
			? ({ doc, url }) => {
					const seen = new Set<string>();
					const jobs: JobCardRef[] = [];
					let duplicateCount = 0;
					const links = doc.querySelectorAll<HTMLAnchorElement>(
						spec.listLinkSelector ?? "",
					);
					for (const link of links) {
						const safe = cleanSafeUrl(link.href, url.href);
						if (!safe) continue;
						if (seen.has(safe)) {
							duplicateCount += 1;
							continue;
						}
						seen.add(safe);
						jobs.push({
							id: safe,
							site: spec.site,
							title:
								link.textContent?.replace(/\s+/g, " ").trim() || "Job posting",
							employer:
								doc
									.querySelector<HTMLMetaElement>(
										'meta[property="og:site_name"]',
									)
									?.content?.trim() ?? "",
							url: safe,
							panelSelectable: false,
						});
					}
					return {
						scopeNote: `Detected ${jobs.length} distinct job links on current ${spec.id} page.`,
						uncertainCount: jobs.length === 0,
						duplicateCount,
						jobs,
					};
				}
			: undefined,
	};
}

/** 5. General unknown-site fallback adapter (main posting isolation without nav/ads/account chrome). */
const genericFallbackAdapter: SiteAdapter = {
	id: "generic-fallback",
	version: "2",
	site: "web",
	matches: () => true,
	inspect({ doc, url }) {
		const embedded = detectEmbeddedJobIframe(doc, url.origin);
		const candidateContainers = [
			findElementIncludingShadow(doc, [
				'[itemtype*="JobPosting"]',
				'[data-testid*="job-description"]',
				'[id*="job-description"]',
				'[class*="job-description"]',
				'[class*="jobDescription"]',
				'[class*="posting-content"]',
				"main article",
				"main",
				"article",
				'[role="main"]',
			]),
		].filter((el): el is Element => el !== null);

		const detailRoot = candidateContainers[0] ?? doc.body;
		const title =
			queryText(detailRoot, ["h1", '[itemprop="title"]', ".job-title", "h2"]) ||
			queryText(doc, ["h1"]);
		const employer =
			queryText(detailRoot, [
				'[itemprop="hiringOrganization"]',
				".company-name",
				".employer-name",
			]) ||
			doc
				.querySelector<HTMLMetaElement>('meta[property="og:site_name"]')
				?.content?.trim() ||
			"";
		const location = queryText(detailRoot, [
			'[itemprop="jobLocation"]',
			'[class*="location"]',
			'[data-testid*="location"]',
		]);
		const applyEl = detailRoot.querySelector<HTMLAnchorElement>(
			'a[href*="apply"], a[href*="greenhouse.io"], a[href*="lever.co"], a[href*="myworkdayjobs.com"], a[href*="ashbyhq.com"]',
		);

		const textSample = (detailRoot.textContent ?? "").replace(/\s+/g, " ");
		const jobSignals = [
			/\b(?:responsibilities|what you(?:'ll| will) do|duties|the role)\b/i,
			/\b(?:qualifications|requirements|what you bring|skills|experience)\b/i,
			/\b(?:apply now|apply for this|submit application|how to apply|benefits|compensation|salary|equal opportunity)\b/i,
		];
		const signalHits = jobSignals.filter((re) => re.test(textSample)).length;
		const hasJsonLd = Boolean(
			doc.querySelector('script[type="application/ld+json"]'),
		);
		const hasJobEvidence =
			hasJsonLd ||
			signalHits >= 2 ||
			(Boolean(applyEl) && signalHits >= 1) ||
			(/\/(?:job|jobs|career|careers|opening|openings|position|requisition)\b/i.test(
				url.pathname,
			) &&
				signalHits >= 1);

		const canonical = extractCanonicalLink(doc, url.href);
		const rawPathId =
			/\/(?:jobs?\/view|jobs?|openings?|positions?|requisitions?)\/([A-Za-z0-9_-]{3,64})/i.exec(
				url.pathname,
			)?.[1] ?? "";
		const NON_JOB_ID_SEGMENTS =
			/^(?:search|list|results|all|view|apply|index|openings|jobs|careers|positions|filter|browse|category|location|department|saved|recommended|collections)$/i;
		const pathId = NON_JOB_ID_SEGMENTS.test(rawPathId) ? "" : rawPathId;

		return {
			adapter: hasJsonLd ? "generic-jobposting" : "generic-fallback",
			adapterVersion: "2",
			site: url.hostname.replace(/^www\./, "").toLowerCase(),
			tenant: url.hostname.replace(/^www\./, "").toLowerCase(),
			recognition: hasJsonLd ? "generic-structured-data" : "generic-heuristics",
			selectedJobId: pathId,
			detailJobId: pathId,
			requisitionId: "",
			canonicalUrl: canonical,
			applyUrl: applyEl?.href ? cleanSafeUrl(applyEl.href, url.href) : "",
			title,
			employer,
			locations: location ? [location] : [],
			workMode: extractWorkMode(`${location} ${textSample.slice(0, 1200)}`),
			employmentType:
				/\b(full-time|part-time|contract|temporary|internship)\b/i.exec(
					textSample,
				)?.[1] ?? "",
			salaryText: extractSalarySnippet(textSample),
			datePostedRaw: parseRelativeOrTextDate(textSample.slice(0, 1600)).raw,
			datePostedIso: "",
			repostText: "",
			descriptionEl: detailRoot,
			detailRoot,
			expandButton: findSafeExpandButton(detailRoot),
			hasLoadingIndicator: hasSpinner(detailRoot),
			hasMultipleUnselectedCards: false,
			isGenericFallback: !hasJsonLd,
			hasJobEvidence,
			embeddedFrameUrl: embedded.url,
			embeddedFrameSandboxed: embedded.sandboxed,
			confidenceIssues: embedded.url
				? ["Posting may be rendered inside a cross-origin embedded frame."]
				: [],
		};
	},
	enumerateResults({ doc, url }) {
		const seen = new Set<string>();
		const jobs: JobCardRef[] = [];
		let duplicateCount = 0;
		const root = doc.querySelector("main, [role='main']") ?? doc.body;
		const links = root.querySelectorAll<HTMLAnchorElement>(
			'a[href*="/job/"], a[href*="/jobs/"], a[href*="/opening"], a[href*="/position"], a[href*="gh_jid="], a[href*="viewjob"]',
		);
		for (const link of links) {
			if (link.closest("nav, header, footer, aside")) continue;
			const safe = cleanSafeUrl(link.href, url.href);
			if (!safe || safe === cleanSafeUrl(url.href)) continue;
			if (seen.has(safe)) {
				duplicateCount += 1;
				continue;
			}
			seen.add(safe);
			const text = link.textContent?.replace(/\s+/g, " ").trim() ?? "";
			if (
				text.length < 4 ||
				/\/apply(?:\/|$|\?)/i.test(safe) ||
				/^(?:apply(?:\s+now|\s+for\s+this.*)?|easy\s+apply|submit\s+application|save|share|sign\s+in|log\s+in|jobs|careers|view\s+all|search\s+jobs|next|previous)$/i.test(
					text,
				)
			) {
				continue;
			}
			jobs.push({
				id: safe,
				site: url.hostname.replace(/^www\./, "").toLowerCase(),
				title: text,
				employer:
					doc
						.querySelector<HTMLMetaElement>('meta[property="og:site_name"]')
						?.content?.trim() ?? "",
				url: safe,
				panelSelectable: false,
			});
		}
		return {
			scopeNote: `General page scan found ${jobs.length} distinct candidate job links.`,
			uncertainCount: true,
			duplicateCount,
			jobs,
		};
	},
};

export const ADAPTERS: SiteAdapter[] = [
	linkedinAdapter,
	indeedAdapter,
	glassdoorAdapter,
	...ATS_SPECS.map(createAtsAdapter),
	genericFallbackAdapter,
];

export function selectAdapter(url: URL, doc: Document): SiteAdapter {
	for (const adapter of ADAPTERS) {
		if (adapter.matches(url, doc)) {
			return adapter;
		}
	}
	return genericFallbackAdapter;
}
