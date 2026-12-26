/**
 * Modular site adapters for major job boards, ATS platforms, and general career sites.
 *
 * Each adapter reports recognition evidence, selected job identity, safe description
 * expansion controls, field selectors, and finite results-page enumeration without
 * ever clicking Apply, Save, Sign in, or pagination Next links.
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

/** Only match explicit description expanders scoped inside a description container. */
function findSafeExpandButton(container: Element | null): HTMLElement | null {
	if (!container) return null;
	const candidates = container.querySelectorAll<HTMLElement>(
		'button, [role="button"]',
	);
	for (const btn of candidates) {
		if (btn.hasAttribute("disabled") || btn.getAttribute("aria-expanded") === "true") {
			continue;
		}
		const text = (
			btn.textContent ||
			btn.getAttribute("aria-label") ||
			""
		)
			.replace(/\s+/g, " ")
			.trim();
		// Never click Apply, Save, Sign in, Share, Report, or generic nav actions.
		if (/(?:apply|save|sign in|log in|share|report|follow|next|previous|message)/i.test(text)) {
			continue;
		}
		if (/^(?:see more|show more|read more|expand description|more description|show full description)$/i.test(text)) {
			return btn;
		}
	}
	return null;
}

function hasSpinner(root: ParentNode | null): boolean {
	if (!root) return false;
	return Boolean(
		root.querySelector(
			'[aria-busy="true"], .artdeco-loader, .skeleton, [data-testid*="skeleton"], [class*="loading-spinner"]',
		),
	);
}

function detectCrossOriginJobIframe(doc: Document, pageOrigin: string): string {
	const iframes = doc.querySelectorAll("iframe[src]");
	for (const frame of iframes) {
		const src = frame.getAttribute("src") ?? "";
		if (!src) continue;
		try {
			const parsed = new URL(src, pageOrigin);
			if (parsed.origin === pageOrigin) continue;
			if (
				/(?:greenhouse\.io|icims\.com|lever\.co|ashbyhq\.com|workday|smartrecruiters|jobvite|taleo|oraclecloud|successfactors|bamboohr|ultipro|dayforce|workable|recruitee|jazzhr|teamtailor|careers|jobs)/i.test(
					parsed.href,
				)
			) {
				return cleanSafeUrl(parsed.href);
			}
		} catch {
			// Ignore invalid iframe src.
		}
	}
	return "";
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
	const repostMatch = /\b(reposted\s+(?:\d+\s+(?:minute|hour|day|week|month)s?\s+ago|today|yesterday|just now))/i.exec(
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
	if (/\b(?:on[- ]site|onsite|in[- ]person|in[- ]office)\b/i.test(text)) return "On-site";
	if (/\bremote\b/i.test(text)) return "Remote";
	return "";
}

function extractSalarySnippet(text: string): string {
	const m =
		/(?:\$\s?\d[\d,]*(?:\.\d{2})?(?:\s*[kK])?(?:\s*(?:-|–|to)\s*\$\s?\d[\d,]*(?:\.\d{2})?(?:\s*[kK])?)?(?:\s*(?:\/|\bper\b)\s*(?:yr|year|hr|hour|month|annum))?)/i.exec(
			text,
		);
	return m ? m[0].trim() : "";
}

/** 1. LinkedIn Jobs adapter (single detail + split-pane search + Save All). */
const linkedinAdapter: SiteAdapter = {
	id: "linkedin",
	version: "1",
	site: "linkedin",
	matches: (url) => /(?:^|\.)linkedin\.com$/i.test(url.hostname) && /\/jobs/i.test(url.pathname),
	inspect({ doc, url }) {
		const pathId = /\/jobs\/view\/(?:[^/]*-)?(\d{6,15})/.exec(url.pathname)?.[1] ?? "";
		const queryId = url.searchParams.get("currentJobId")?.trim() ?? "";

		const activeCard = queryFirst(doc, [
			"[data-occludable-job-id].jobs-search-results-list__list-item--active",
			".job-card-container--active",
			".jobs-search-results__list-item[aria-current='page']",
			"[data-job-id][aria-current='true']",
			".scaffold-layout__list-item .job-card-list--is-active",
		]);
		const cardJobId =
			activeCard?.getAttribute("data-occludable-job-id") ||
			activeCard?.getAttribute("data-job-id") ||
			activeCard?.closest("[data-occludable-job-id]")?.getAttribute("data-occludable-job-id") ||
			/\/jobs\/view\/(?:[^/]*-)?(\d{6,15})/.exec(
				activeCard?.querySelector<HTMLAnchorElement>('a[href*="/jobs/view/"]')?.href ?? "",
			)?.[1] ||
			"";

		const detailRoot = queryFirst(doc, [
			".jobs-search__job-details--wrapper",
			".jobs-details__main-content",
			".job-view-layout",
			"[data-job-details-id]",
			"main",
		]);
		const detailAnchorHref =
			detailRoot?.querySelector<HTMLAnchorElement>('a[href*="/jobs/view/"]')?.href ?? "";
		const detailJobId =
			detailRoot?.getAttribute("data-job-details-id") ||
			/\/jobs\/view\/(?:[^/]*-)?(\d{6,15})/.exec(detailAnchorHref)?.[1] ||
			pathId ||
			"";

		const selectedJobId = pathId || cardJobId || queryId || detailJobId;
		const canonicalUrl = selectedJobId
			? `https://www.linkedin.com/jobs/view/${selectedJobId}`
			: cleanSafeUrl(url.href);

		const title = detailRoot
			? queryText(detailRoot, [
					".job-details-jobs-unified-top-card__job-title h1",
					".job-details-jobs-unified-top-card__job-title",
					".t-24.job-details-jobs-unified-top-card__job-title",
					".jobs-unified-top-card__job-title",
					"h1",
				])
			: "";
		const employer = detailRoot
			? queryText(detailRoot, [
					".job-details-jobs-unified-top-card__company-name a",
					".job-details-jobs-unified-top-card__company-name",
					".jobs-unified-top-card__company-name",
					'[data-testid="company-name"]',
				])
			: "";
		const metaText = detailRoot
			? queryText(detailRoot, [
					".job-details-jobs-unified-top-card__primary-description-container",
					".jobs-unified-top-card__primary-description",
					".job-details-jobs-unified-top-card__tertiary-description-container",
					".job-details-preferences-and-skills",
				])
			: "";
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

		const descriptionEl = detailRoot
			? queryFirst(detailRoot, [
					"#job-details",
					".jobs-description-content__text",
					".jobs-description__content",
					".show-more-less-html__markup",
					'[data-testid="job-description"]',
				])
			: null;

		const applyLink = detailRoot?.querySelector<HTMLAnchorElement>(
			'a.jobs-apply-button[href], a[data-tracking-control-name*="apply"][href]',
		);
		const applyUrl = applyLink?.href ? cleanSafeUrl(applyLink.href, url.href) : "";
		const dateInfo = parseRelativeOrTextDate(metaText);
		const allCards = doc.querySelectorAll(
			"[data-occludable-job-id], .job-card-container[data-job-id], .jobs-search-results__list-item",
		);

		return {
			adapter: "linkedin",
			adapterVersion: "1",
			site: "linkedin",
			tenant: "",
			recognition: pathId ? "linkedin-detail-url" : "linkedin-split-pane",
			selectedJobId,
			detailJobId: detailJobId || selectedJobId,
			requisitionId: "",
			canonicalUrl,
			applyUrl,
			title,
			employer,
			locations,
			workMode: extractWorkMode(metaText),
			employmentType: /\b(full-time|part-time|contract|temporary|internship)\b/i.exec(metaText)?.[1] ?? "",
			salaryText: extractSalarySnippet(metaText),
			datePostedRaw: dateInfo.raw,
			datePostedIso: "",
			repostText: dateInfo.repost,
			descriptionEl,
			detailRoot,
			expandButton: findSafeExpandButton(
				descriptionEl?.closest(".jobs-description, .jobs-box--fadein") ?? descriptionEl,
			),
			hasLoadingIndicator: hasSpinner(detailRoot),
			hasMultipleUnselectedCards: allCards.length > 1 && !selectedJobId,
			isGenericFallback: false,
			hasJobEvidence: Boolean(title || descriptionEl),
			embeddedFrameUrl: "",
			confidenceIssues: [],
		};
	},
	enumerateResults({ doc, url }) {
		const seen = new Set<string>();
		const jobs: JobCardRef[] = [];
		let duplicateCount = 0;

		const listRoot =
			doc.querySelector(
				".jobs-search-results-list, .scaffold-layout__list-container, ul.scaffold-layout__list-container",
			) ?? doc;
		const cards = listRoot.querySelectorAll<HTMLElement>(
			"[data-occludable-job-id], .job-card-container[data-job-id], li.jobs-search-results__list-item",
		);

		for (const card of cards) {
			// Skip unrelated recommendation sections outside the primary search list.
			if (card.closest('[data-testid="recommendations"], .jobs-similar-jobs')) {
				continue;
			}
			const link = card.querySelector<HTMLAnchorElement>('a[href*="/jobs/view/"]');
			const id =
				card.getAttribute("data-occludable-job-id") ||
				card.getAttribute("data-job-id") ||
				/\/jobs\/view\/(?:[^/]*-)?(\d{6,15})/.exec(link?.href ?? "")?.[1] ||
				"";
			if (!id) continue;
			if (seen.has(id)) {
				duplicateCount += 1;
				continue;
			}
			seen.add(id);
			const title =
				queryText(card, [
					".job-card-list__title",
					".job-card-container__link",
					"a[href*='/jobs/view/']",
				]) || `LinkedIn Job ${id}`;
			const employer = queryText(card, [
				".job-card-container__primary-description",
				".artdeco-entity-lockup__subtitle",
			]);
			jobs.push({
				id,
				site: "linkedin",
				title,
				employer,
				url: cleanSafeUrl(`https://www.linkedin.com/jobs/view/${id}`, url.href),
				panelSelectable: true,
				cardSelector: card.hasAttribute("data-occludable-job-id")
					? `[data-occludable-job-id="${CSS.escape(id)}"]`
					: `[data-job-id="${CSS.escape(id)}"]`,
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

/** 2. Indeed adapter (single + split-pane + Save All). */
const indeedAdapter: SiteAdapter = {
	id: "indeed",
	version: "1",
	site: "indeed",
	matches: (url) => /(?:^|\.)indeed\.com$/i.test(url.hostname),
	inspect({ doc, url }) {
		const jk = url.searchParams.get("jk") || url.searchParams.get("vjk") || "";
		const activeCard = queryFirst(doc, [
			".job_seen_beacon[aria-current='true']",
			".vjs-highlight[data-jk]",
			"[data-jk].selected",
			"a[data-jk][aria-current='true']",
		]);
		const cardJk = activeCard?.getAttribute("data-jk") || "";
		const detailRoot = queryFirst(doc, [
			".jobsearch-ViewJobLayout",
			".jobsearch-RightPane",
			"#jobsearch-ViewjobPaneWrapper",
			"[data-testid='jobsearch-JobComponent']",
			"main",
		]);
		const detailJk =
			detailRoot?.getAttribute("data-jk") ||
			detailRoot?.querySelector("[data-jk]")?.getAttribute("data-jk") ||
			jk ||
			"";
		const selectedJobId = cardJk || jk || detailJk;
		const canonicalUrl = selectedJobId
			? `https://www.indeed.com/viewjob?jk=${encodeURIComponent(selectedJobId)}`
			: cleanSafeUrl(url.href);

		const title = detailRoot
			? queryText(detailRoot, [
					".jobsearch-JobInfoHeader-title",
					'[data-testid="jobsearch-JobInfoHeader-title"]',
					"h1",
				])
			: "";
		const employer = detailRoot
			? queryText(detailRoot, [
					'[data-testid="inlineHeader-companyName"]',
					'[data-company-name="true"]',
					".jobsearch-InlineCompanyRating-companyHeader",
				])
			: "";
		const location = detailRoot
			? queryText(detailRoot, [
					'[data-testid="inlineHeader-companyLocation"]',
					'[data-testid="job-location"]',
				])
			: "";
		const metaText = detailRoot
			? queryText(detailRoot, [
					"#salaryInfoAndJobType",
					'[data-testid="jobsearch-JobMetadataFooter"]',
					".jobsearch-JobMetadataHeader-item",
				])
			: "";
		const descriptionEl = detailRoot
			? queryFirst(detailRoot, [
					"#jobDescriptionText",
					".jobsearch-jobDescriptionText",
					'[data-testid="jobDescriptionText"]',
				])
			: null;
		const dateInfo = parseRelativeOrTextDate(metaText);
		const allCards = doc.querySelectorAll("[data-jk]");

		return {
			adapter: "indeed",
			adapterVersion: "1",
			site: "indeed",
			tenant: "",
			recognition: url.pathname.includes("/viewjob") ? "indeed-viewjob" : "indeed-split-pane",
			selectedJobId,
			detailJobId: detailJk || selectedJobId,
			requisitionId: "",
			canonicalUrl,
			applyUrl: cleanSafeUrl(
				detailRoot?.querySelector<HTMLAnchorElement>('a[href*="applystart"], #applyButtonLinkContainer a[href]')?.href,
				url.href,
			),
			title: title.replace(/\s*-\s*job post$/i, "").trim(),
			employer,
			locations: location ? [location] : [],
			workMode: extractWorkMode(`${location} ${metaText}`),
			employmentType: /\b(full-time|part-time|contract|temporary|internship)\b/i.exec(metaText)?.[1] ?? "",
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
			confidenceIssues: [],
		};
	},
	enumerateResults({ doc, url }) {
		const seen = new Set<string>();
		const jobs: JobCardRef[] = [];
		let duplicateCount = 0;
		const cards = doc.querySelectorAll<HTMLElement>(
			"#mosaic-provider-jobcards .job_seen_beacon, .job_seen_beacon",
		);
		const seenElements = new Set<Element>();
		for (const card of cards) {
			if (seenElements.has(card)) continue;
			seenElements.add(card);
			const id =
				card.getAttribute("data-jk")?.trim() ||
				card.querySelector("[data-jk]")?.getAttribute("data-jk")?.trim() ||
				"";
			if (!id) continue;
			if (seen.has(id)) {
				duplicateCount += 1;
				continue;
			}
			seen.add(id);
			jobs.push({
				id,
				site: "indeed",
				title: queryText(card, ["h2.jobTitle", "a.jcs-JobTitle", "[data-jk]"]) || `Indeed Job ${id}`,
				employer: queryText(card, ['[data-testid="company-name"]', ".companyName"]),
				url: cleanSafeUrl(`https://www.indeed.com/viewjob?jk=${encodeURIComponent(id)}`, url.href),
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

/** 3. Glassdoor adapter (single + split-pane + Save All). */
const glassdoorAdapter: SiteAdapter = {
	id: "glassdoor",
	version: "1",
	site: "glassdoor",
	matches: (url) => /(?:^|\.)glassdoor\.com$/i.test(url.hostname),
	inspect({ doc, url }) {
		const jl = url.searchParams.get("jl") || url.searchParams.get("jobListingId") || "";
		const activeCard = queryFirst(doc, [
			'[data-jobid][aria-selected="true"]',
			'[data-jobid].selected',
			'li[data-test="jobListing"][data-selected="true"]',
		]);
		const cardId = activeCard?.getAttribute("data-jobid") || "";
		const detailRoot = queryFirst(doc, [
			'[data-test="job-details"]',
			".JobDetails_jobDetailsContainer__y9P3L",
			"#JDCol",
			"main",
		]);
		const detailId = detailRoot?.getAttribute("data-jobid") || jl || "";
		const selectedJobId = cardId || jl || detailId;
		const canonicalUrl = selectedJobId
			? `https://www.glassdoor.com/job-listing/?jl=${encodeURIComponent(selectedJobId)}`
			: cleanSafeUrl(url.href);

		const title = detailRoot
			? queryText(detailRoot, ['[data-test="job-title"]', "h1", "h2"])
			: "";
		const employer = detailRoot
			? queryText(detailRoot, ['[data-test="employer-name"]', ".EmployerProfile_employerName__Xemli"])
			: "";
		const location = detailRoot
			? queryText(detailRoot, ['[data-test="location"]', '[data-test="emp-location"]'])
			: "";
		const salary = detailRoot
			? queryText(detailRoot, ['[data-test="detailSalary"]', '[data-test="salary-estimate"]'])
			: "";
		const descriptionEl = detailRoot
			? queryFirst(detailRoot, [
					'[data-test="jobDescriptionContent"]',
					".JobDetails_jobDescription__uW_fK",
					".jobDescriptionContent",
				])
			: null;
		const allCards = doc.querySelectorAll('[data-jobid], li[data-test="jobListing"]');

		return {
			adapter: "glassdoor",
			adapterVersion: "1",
			site: "glassdoor",
			tenant: "",
			recognition: "glassdoor-jobs",
			selectedJobId,
			detailJobId: detailId || selectedJobId,
			requisitionId: "",
			canonicalUrl,
			applyUrl: cleanSafeUrl(
				detailRoot?.querySelector<HTMLAnchorElement>('a[data-test="apply-button"][href]')?.href,
				url.href,
			),
			title,
			employer,
			locations: location ? [location] : [],
			workMode: extractWorkMode(location),
			employmentType: "",
			salaryText: salary || extractSalarySnippet(detailRoot?.textContent?.slice(0, 600) ?? ""),
			datePostedRaw: parseRelativeOrTextDate(detailRoot?.textContent?.slice(0, 800) ?? "").raw,
			datePostedIso: "",
			repostText: "",
			descriptionEl,
			detailRoot,
			expandButton: findSafeExpandButton(detailRoot),
			hasLoadingIndicator: hasSpinner(detailRoot),
			hasMultipleUnselectedCards: allCards.length > 1 && !selectedJobId,
			isGenericFallback: false,
			hasJobEvidence: Boolean(title || descriptionEl),
			embeddedFrameUrl: "",
			confidenceIssues: [],
		};
	},
	enumerateResults({ doc, url }) {
		const seen = new Set<string>();
		const jobs: JobCardRef[] = [];
		let duplicateCount = 0;
		const cards = doc.querySelectorAll<HTMLElement>(
			'li[data-test="jobListing"], li[data-jobid]',
		);
		for (const card of cards) {
			const link = card.querySelector<HTMLAnchorElement>('a[href*="jl="], a[href*="jobListingId="]');
			const id =
				card.getAttribute("data-jobid") ||
				(link ? new URL(link.href, url.href).searchParams.get("jl") : "") ||
				"";
			if (!id) continue;
			if (seen.has(id)) {
				duplicateCount += 1;
				continue;
			}
			seen.add(id);
			jobs.push({
				id,
				site: "glassdoor",
				title: queryText(card, ['[data-test="job-title"]', "a"]) || `Glassdoor Job ${id}`,
				employer: queryText(card, ['[data-test="employer-name"]']),
				url: cleanSafeUrl(`https://www.glassdoor.com/job-listing/?jl=${encodeURIComponent(id)}`, url.href),
				panelSelectable: true,
				cardSelector: `[data-jobid="${CSS.escape(id)}"]`,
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
		match: (u) => /myworkdayjobs\.com$/i.test(u.hostname) || /myworkdaysite\.com$/i.test(u.hostname),
		tenant: (u) => firstLabel(u.hostname),
		jobId: (u, d) =>
			/_([A-Za-z0-9-]+)\/?$/.exec(u.pathname)?.[1] ||
			queryText(d, ['[data-automation-id="requisitionId"]']) ||
			u.pathname.split("/").filter(Boolean).pop() ||
			"",
		reqId: (_u, d) => queryText(d, ['[data-automation-id="requisitionId"] dd', '[data-automation-id="requisitionId"]']),
		titleSelectors: ['[data-automation-id="jobPostingHeader"]', "h2[data-automation-id]", "h1"],
		employerSelectors: ['meta[property="og:site_name"]', '[data-automation-id="companyName"]'],
		locationSelectors: ['[data-automation-id="locations"] dd', '[data-automation-id="locations"]'],
		descriptionSelectors: ['[data-automation-id="jobPostingDescription"]', '[data-automation-id="job-posting-details"]'],
		applySelectors: ['a[data-automation-id="adventureButton"]'],
		listLinkSelector: 'a[data-automation-id="jobTitle"][href]',
	},
	{
		id: "greenhouse",
		site: "greenhouse",
		match: (u) =>
			/(?:boards|job-boards)\.greenhouse\.io$/i.test(u.hostname) || u.searchParams.has("gh_jid"),
		tenant: (u) =>
			/(?:boards|job-boards)\.greenhouse\.io$/i.test(u.hostname)
				? pathPart(u.pathname, 0).toLowerCase()
				: u.hostname.replace(/^www\./, "").toLowerCase(),
		jobId: (u) => u.searchParams.get("gh_jid") || /\/jobs\/(\d+)/.exec(u.pathname)?.[1] || "",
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
		employerSelectors: ['meta[property="og:site_name"]', ".main-header-logo img[alt]"],
		locationSelectors: [".posting-categories .location", ".sort-by-location"],
		descriptionSelectors: ['[data-qa="job-description"]', ".posting-page .section-wrapper.page-full-width", ".content"],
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
		locationSelectors: [".ashby-job-posting-brief-details", '[class*="location"]'],
		descriptionSelectors: ['[data-testid="job-posting-description"]', ".ashby-job-posting-brief-description", "main"],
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
		employerSelectors: [".header-logo img[alt]", 'meta[property="og:site_name"]'],
		locationSelectors: ["spl-job-location", ".job-location"],
		descriptionSelectors: [".job-sections", '[itemprop="description"]', "main"],
		applySelectors: ['a#st-apply[href]'],
		listLinkSelector: 'a.link--block[href]',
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
		applySelectors: ['a.iCIMS_PrimaryButton[href]'],
		listLinkSelector: 'a.iCIMS_Anchor[href*="/jobs/"]',
	},
	{
		id: "oracle-recruiting",
		site: "oracle-recruiting",
		match: (u) => /(?:^|\.)oraclecloud\.com$/i.test(u.hostname) && /\/sites\//i.test(u.pathname),
		tenant: (u) => /\/sites\/([\w-]+)/.exec(u.pathname)?.[1]?.toLowerCase() || firstLabel(u.hostname),
		jobId: (u) => /\/job\/([\w-]+)/.exec(u.pathname)?.[1] || "",
		titleSelectors: [".job-details__title", "h1"],
		employerSelectors: ['meta[property="og:site_name"]'],
		locationSelectors: [".job-details__subtitle", '[data-bind*="PrimaryLocation"]'],
		descriptionSelectors: [".job-details__description-content", ".job-details", "main"],
		applySelectors: ['a.apply-now-button[href]'],
		listLinkSelector: 'a[href*="/job/"]',
	},
	{
		id: "taleo",
		site: "taleo",
		match: (u) => /(?:^|\.)taleo\.net$/i.test(u.hostname),
		tenant: (u) => firstLabel(u.hostname),
		jobId: (u) => u.searchParams.get("job") || u.searchParams.get("requisitionNo") || "",
		titleSelectors: [".titlepage", "h1", "#requisitionDescriptionInterface\\.reqTitleLinkAction\\.row1"],
		employerSelectors: ['meta[property="og:site_name"]'],
		locationSelectors: ["#requisitionDescriptionInterface\\.ID1672\\.row1", ".contentlinepanel"],
		descriptionSelectors: [".editablesection", "#requisitionDescriptionInterface", "main"],
		applySelectors: ['a[href*="apply"]'],
	},
	{
		id: "successfactors",
		site: "successfactors",
		match: (u, d) =>
			/(?:^|\.)successfactors\.(?:com|eu)$/i.test(u.hostname) ||
			Boolean(d.querySelector('[data-testid="jobDisplay"], .jobDisplayShell')),
		tenant: (u) => u.hostname.replace(/^www\./, "").toLowerCase(),
		jobId: (u) => /\/(\d{5,12})\/?$/.exec(u.pathname)?.[1] || u.searchParams.get("jobId") || "",
		titleSelectors: ['[itemprop="title"]', ".jobTitle h1", "h1"],
		employerSelectors: ['[itemprop="hiringOrganization"]', 'meta[property="og:site_name"]'],
		locationSelectors: ['[itemprop="jobLocation"]', ".jobGeoLocation"],
		descriptionSelectors: ['[itemprop="description"]', ".joqReqDescription", ".jobdescription"],
		applySelectors: ['a.apply[href]'],
		listLinkSelector: 'a.jobTitle-link[href]',
	},
	{
		id: "workable",
		site: "workable",
		match: (u) => /(?:^|\.)workable\.com$/i.test(u.hostname),
		tenant: (u) => pathPart(u.pathname, 0).toLowerCase(),
		jobId: (u) => /\/j\/([A-Za-z0-9]+)/.exec(u.pathname)?.[1] || "",
		titleSelectors: ['[data-ui="job-title"]', "h1"],
		employerSelectors: ['[data-ui="company-name"]', 'meta[property="og:site_name"]'],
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
		applySelectors: ['a.jv-button-apply[href]'],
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
			/\/(?:jobs|careers|openings|posting|job)\/([A-Za-z0-9_-]{1,80})/i.exec(u.pathname)?.[1] ||
			"",
		titleSelectors: ["h1", '[data-testid*="job-title"]', ".job-title"],
		employerSelectors: ['[data-testid*="company"]', ".company-name", 'meta[property="og:site_name"]'],
		locationSelectors: ['[data-testid*="location"]', ".job-location", ".location"],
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
			const detailRoot = doc.querySelector("main, article, #content, body") ?? doc.body;
			const title = queryText(doc, spec.titleSelectors);
			const employer =
				queryText(doc, spec.employerSelectors.filter((s) => !s.startsWith("meta"))) ||
				doc.querySelector<HTMLMetaElement>('meta[property="og:site_name"]')?.content?.trim() ||
				"";
			const loc = queryText(doc, spec.locationSelectors);
			const descriptionEl = findElementIncludingShadow(doc, spec.descriptionSelectors);
			const jobId = spec.jobId(url, doc);
			const reqId = spec.reqId ? spec.reqId(url, doc) : "";
			const canonical = extractCanonicalLink(doc, url.href);
			const applyEl = queryFirst(doc, spec.applySelectors) as HTMLAnchorElement | null;
			const listLinks = spec.listLinkSelector
				? doc.querySelectorAll(spec.listLinkSelector)
				: [];

			return {
				adapter: spec.id,
				adapterVersion: "1",
				site: spec.site === "ats-board" ? url.hostname.replace(/^www\./, "").toLowerCase() : spec.site,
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
				workMode: extractWorkMode(`${loc} ${descriptionEl?.textContent?.slice(0, 600) ?? ""}`),
				employmentType: "",
				salaryText: extractSalarySnippet(descriptionEl?.textContent?.slice(0, 1200) ?? ""),
				datePostedRaw: parseRelativeOrTextDate(detailRoot?.textContent?.slice(0, 1200) ?? "").raw,
				datePostedIso: "",
				repostText: "",
				descriptionEl,
				detailRoot,
				expandButton: findSafeExpandButton(descriptionEl),
				hasLoadingIndicator: hasSpinner(detailRoot),
				hasMultipleUnselectedCards: listLinks.length > 2 && !jobId && !descriptionEl,
				isGenericFallback: false,
				hasJobEvidence: Boolean(title || descriptionEl),
				embeddedFrameUrl: detectCrossOriginJobIframe(doc, url.origin),
				confidenceIssues: [],
			};
		},
		enumerateResults: spec.listLinkSelector
			? ({ doc, url }) => {
					const seen = new Set<string>();
					const jobs: JobCardRef[] = [];
					let duplicateCount = 0;
					const links = doc.querySelectorAll<HTMLAnchorElement>(spec.listLinkSelector ?? "");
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
							title: link.textContent?.replace(/\s+/g, " ").trim() || "Job posting",
							employer:
								doc.querySelector<HTMLMetaElement>('meta[property="og:site_name"]')?.content?.trim() ??
								"",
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
	version: "1",
	site: "web",
	matches: () => true,
	inspect({ doc, url }) {
		const embeddedFrameUrl = detectCrossOriginJobIframe(doc, url.origin);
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
			queryText(detailRoot, ['[itemprop="hiringOrganization"]', ".company-name", ".employer-name"]) ||
			doc.querySelector<HTMLMetaElement>('meta[property="og:site_name"]')?.content?.trim() ||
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
		const hasJsonLd = Boolean(doc.querySelector('script[type="application/ld+json"]'));
		const hasJobEvidence =
			hasJsonLd ||
			signalHits >= 2 ||
			(Boolean(applyEl) && signalHits >= 1) ||
			(/\/(?:job|jobs|career|careers|opening|openings|position|requisition)\b/i.test(url.pathname) &&
				signalHits >= 1);

		const canonical = extractCanonicalLink(doc, url.href);
		const rawPathId = /\/(?:jobs?\/view|jobs?|openings?|positions?|requisitions?)\/([A-Za-z0-9_-]{3,64})/i.exec(
			url.pathname,
		)?.[1] ?? "";
		const NON_JOB_ID_SEGMENTS = /^(?:search|list|results|all|view|apply|index|openings|jobs|careers|positions|filter|browse|category|location|department|saved|recommended|collections)$/i;
		const pathId = NON_JOB_ID_SEGMENTS.test(rawPathId) ? "" : rawPathId;

		return {
			adapter: hasJsonLd ? "generic-jobposting" : "generic-fallback",
			adapterVersion: "1",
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
			employmentType: /\b(full-time|part-time|contract|temporary|internship)\b/i.exec(textSample)?.[1] ?? "",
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
			embeddedFrameUrl,
			confidenceIssues: embeddedFrameUrl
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
					doc.querySelector<HTMLMetaElement>('meta[property="og:site_name"]')?.content?.trim() ??
					"",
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
