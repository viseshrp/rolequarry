/** Parse Schema.org JobPosting JSON-LD (arrays, @graph, mainEntity, multiple candidates). */

import { cleanSafeUrl, normalizePlainText } from "../sanitize";

export interface ParsedJobPostingSchema {
	title: string;
	employer: string;
	hiringOrganization: string;
	jobId: string;
	requisitionId: string;
	url: string;
	applyUrl: string;
	locations: string[];
	workMode: string;
	employmentType: string;
	salaryText: string;
	salaryMin: number | null;
	salaryMax: number | null;
	currency: string;
	payPeriod: string;
	datePosted: string;
	validThrough: string | null;
	descriptionHtml: string;
	descriptionText: string;
	department: string;
	jobFamily: string;
	seniority: string;
	schedule: string;
	benefitsText: string;
	bonusText: string;
	geographicRestrictions: string;
}

function asArray<T>(val: T | T[] | null | undefined): T[] {
	if (val == null) return [];
	return Array.isArray(val) ? val : [val];
}

function isJobPostingType(typeField: unknown): boolean {
	return asArray(typeField as string | string[]).some(
		(t) => typeof t === "string" && /(?:^|[:/])JobPosting$/i.test(t.trim()),
	);
}

function collectNodes(node: unknown, out: Record<string, unknown>[]): void {
	if (!node || typeof node !== "object") return;
	if (Array.isArray(node)) {
		for (const item of node) collectNodes(item, out);
		return;
	}
	const rec = node as Record<string, unknown>;
	if (isJobPostingType(rec["@type"])) {
		out.push(rec);
	}
	for (const key of ["@graph", "mainEntity", "itemListElement", "hasPart"]) {
		if (key in rec) {
			collectNodes(rec[key], out);
		}
	}
}

function formatAddress(place: unknown): string {
	if (typeof place === "string") return place.trim();
	if (!place || typeof place !== "object") return "";
	const obj = place as Record<string, unknown>;
	const addr = obj.address ?? obj;
	if (typeof addr === "string") return addr.trim();
	if (!addr || typeof addr !== "object") return "";
	const addrObj = addr as Record<string, unknown>;
	const parts = [
		addrObj.addressLocality,
		addrObj.addressRegion,
		addrObj.addressCountry,
	]
		.map((v) => {
			if (typeof v === "string") return v.trim();
			if (v && typeof v === "object" && "name" in v) {
				return String((v as Record<string, unknown>).name ?? "").trim();
			}
			return "";
		})
		.filter(Boolean);
	if (parts.length > 0) return parts.join(", ");
	const name = obj.name;
	return typeof name === "string" ? name.trim() : "";
}

function parseSalary(baseSalary: unknown): {
	text: string;
	min: number | null;
	max: number | null;
	currency: string;
	period: string;
} {
	if (!baseSalary || typeof baseSalary !== "object") {
		return { text: "", min: null, max: null, currency: "", period: "" };
	}
	const bs = baseSalary as Record<string, unknown>;
	const currency = typeof bs.currency === "string" ? bs.currency.trim().toUpperCase() : "";
	const val = (bs.value ?? bs) as Record<string, unknown>;
	const rawMin = val.minValue ?? val.value;
	const rawMax = val.maxValue ?? (val.minValue !== undefined ? val.maxValue : val.value);
	const min = typeof rawMin === "number" ? rawMin : Number.isFinite(Number(rawMin)) && rawMin !== "" && rawMin != null ? Number(rawMin) : null;
	const max = typeof rawMax === "number" ? rawMax : Number.isFinite(Number(rawMax)) && rawMax !== "" && rawMax != null ? Number(rawMax) : null;
	const unitRaw = typeof val.unitText === "string" ? val.unitText.trim().toLowerCase() : "";
	const periodMap: Record<string, string> = {
		year: "year",
		yearly: "year",
		annual: "year",
		annum: "year",
		month: "month",
		monthly: "month",
		week: "week",
		weekly: "week",
		hour: "hour",
		hourly: "hour",
		day: "day",
	};
	const period = periodMap[unitRaw] ?? unitRaw;
	const currencySymbol =
		currency === "USD" ? "$" : currency ? `${currency} ` : "";
	let text = "";
	if (min !== null && max !== null && min !== max) {
		text = `${currencySymbol}${min.toLocaleString("en-US")} to ${currencySymbol}${max.toLocaleString("en-US")}${period ? ` per ${period}` : ""}`;
	} else if (min !== null) {
		text = `${currencySymbol}${min.toLocaleString("en-US")}${period ? ` per ${period}` : ""}`;
	}
	return { text, min, max, currency, period };
}

function normalizeIsoDate(raw: unknown): string {
	if (typeof raw !== "string") return "";
	const s = raw.trim();
	const iso = /^(\d{4}-\d{2}-\d{2})/.exec(s);
	if (iso?.[1]) return iso[1];
	const parsed = Date.parse(s);
	if (!Number.isNaN(parsed)) {
		return new Date(parsed).toISOString().slice(0, 10);
	}
	return "";
}

function stripTagsToText(html: string, doc: Document): string {
	if (!html) return "";
	const div = doc.createElement("div");
	// Use inert DOMParser so no scripts or external media execute.
	const parsed = new DOMParser().parseFromString(html, "text/html");
	const blocks = parsed.body.querySelectorAll("p, li, h1, h2, h3, h4, h5, h6, tr, div, br");
	if (blocks.length === 0) {
		return normalizePlainText(parsed.body.textContent ?? "");
	}
	const clone = parsed.body.cloneNode(true) as HTMLElement;
	for (const el of clone.querySelectorAll("script, style, noscript")) {
		el.remove();
	}
	for (const br of clone.querySelectorAll("br")) {
		br.replaceWith("\n");
	}
	for (const block of clone.querySelectorAll("p, li, h1, h2, h3, h4, h5, h6, tr, blockquote")) {
		block.append("\n");
	}
	div.textContent = clone.textContent ?? "";
	return normalizePlainText(div.textContent);
}

function toParsedSchema(
	node: Record<string, unknown>,
	doc: Document,
	pageUrl: string,
): ParsedJobPostingSchema {
	const org = node.hiringOrganization as Record<string, unknown> | string | undefined;
	const orgName =
		typeof org === "string"
			? org.trim()
			: org && typeof org === "object" && typeof org.name === "string"
				? org.name.trim()
				: "";

	const locations: string[] = [];
	for (const loc of asArray(node.jobLocation)) {
		const formatted = formatAddress(loc);
		if (formatted && !locations.includes(formatted)) {
			locations.push(formatted);
		}
	}
	const locType = String(node.jobLocationType ?? "").trim();
	let workMode = "";
	if (/telecommute|remote/i.test(locType)) {
		workMode = "Remote";
	}
	const applicantReq = asArray(node.applicantLocationRequirements)
		.map((item) => formatAddress(item))
		.filter(Boolean)
		.join("; ");
	if (workMode === "Remote" && locations.length === 0) {
		locations.push(applicantReq ? `Remote (${applicantReq})` : "Remote");
	}

	const ident = node.identifier as Record<string, unknown> | string | undefined;
	const jobId =
		typeof ident === "string"
			? ident.trim()
			: ident && typeof ident === "object" && ident.value != null
				? String(ident.value).trim()
				: typeof node.jobId === "string"
					? node.jobId.trim()
					: "";

	const salary = parseSalary(node.baseSalary);
	const empTypes = asArray(node.employmentType)
		.map((v) => String(v ?? "").trim())
		.filter(Boolean)
		.join(", ");

	const rawDesc = typeof node.description === "string" ? node.description : "";
	const descriptionHtml = rawDesc.trim();
	const descriptionText = stripTagsToText(descriptionHtml, doc);

	const rawBenefits = asArray(node.jobBenefits as string | string[] | undefined)
		.map((v) => String(v ?? "").trim())
		.filter(Boolean)
		.join("; ");
	const rawIncentive =
		typeof node.incentiveCompensation === "string"
			? node.incentiveCompensation.trim()
			: "";
	const rawSchedule =
		typeof node.workHours === "string" ? node.workHours.trim() : "";
	const rawSeniority =
		typeof node.experienceRequirements === "string"
			? node.experienceRequirements.trim()
			: "";
	const rawDept =
		typeof node.department === "string"
			? node.department.trim()
			: typeof node.industry === "string"
				? node.industry.trim()
				: "";
	const rawJobFamily =
		typeof node.occupationalCategory === "string"
			? node.occupationalCategory.trim()
			: "";

	return {
		title: typeof node.title === "string" ? node.title.trim() : "",
		employer: orgName,
		hiringOrganization: orgName,
		jobId,
		requisitionId: typeof node.requisitionId === "string" ? node.requisitionId.trim() : "",
		url: cleanSafeUrl(typeof node.url === "string" ? node.url : "", pageUrl),
		applyUrl: cleanSafeUrl(
			typeof node.applicationContact === "string" ? node.applicationContact : "",
			pageUrl,
		),
		locations,
		workMode,
		employmentType: empTypes,
		salaryText: salary.text,
		salaryMin: salary.min,
		salaryMax: salary.max,
		currency: salary.currency,
		payPeriod: salary.period,
		datePosted: normalizeIsoDate(node.datePosted),
		validThrough: normalizeIsoDate(node.validThrough) || null,
		descriptionHtml,
		descriptionText,
		department: rawDept || rawJobFamily,
		jobFamily: rawJobFamily,
		seniority: rawSeniority,
		schedule: rawSchedule,
		benefitsText: rawBenefits,
		bonusText: rawIncentive,
		geographicRestrictions: applicantReq,
	};
}

export function extractJobPostingSchemas(
	doc: Document,
	pageUrl: string,
): ParsedJobPostingSchema[] {
	const scripts = doc.querySelectorAll('script[type="application/ld+json"]');
	const nodes: Record<string, unknown>[] = [];
	for (const script of scripts) {
		const raw = (script.textContent ?? "").trim();
		if (!raw?.includes("JobPosting")) continue;
		try {
			const parsed = JSON.parse(raw.replace(/;\s*$/, ""));
			collectNodes(parsed, nodes);
		} catch {
			// Ignore malformed JSON-LD script blocks cleanly.
		}
	}
	return nodes
		.map((n) => toParsedSchema(n, doc, pageUrl))
		.filter((item) => Boolean(item.title || item.descriptionText));
}

export function matchJobPostingSchema(
	candidates: ParsedJobPostingSchema[],
	hints: { selectedJobId?: string; canonicalUrl?: string; visibleTitle?: string },
): { matched: ParsedJobPostingSchema | null; warnings: string[] } {
	if (candidates.length === 0) {
		return { matched: null, warnings: [] };
	}
	if (candidates.length === 1) {
		const only = candidates[0];
		if (!only) return { matched: null, warnings: [] };
		if (
			hints.selectedJobId &&
			only.jobId &&
			only.jobId !== hints.selectedJobId &&
			!only.url.includes(hints.selectedJobId)
		) {
			return {
				matched: null,
				warnings: [
					"Ignored JobPosting structured data because its job ID did not match the selected posting.",
				],
			};
		}
		return { matched: only, warnings: [] };
	}

	const warnings: string[] = [];
	if (hints.selectedJobId) {
		const byId = candidates.find(
			(c) =>
				c.jobId === hints.selectedJobId ||
				c.requisitionId === hints.selectedJobId ||
				c.url.includes(hints.selectedJobId ?? ""),
		);
		if (byId) return { matched: byId, warnings };
	}
	if (hints.canonicalUrl) {
		const norm = hints.canonicalUrl.replace(/\/$/, "");
		const byUrl = candidates.find((c) => c.url && c.url.replace(/\/$/, "") === norm);
		if (byUrl) return { matched: byUrl, warnings };
	}
	if (hints.visibleTitle) {
		const target = hints.visibleTitle.toLowerCase().replace(/\s+/g, " ").trim();
		const byTitle = candidates.find(
			(c) => c.title.toLowerCase().replace(/\s+/g, " ").trim() === target,
		);
		if (byTitle) return { matched: byTitle, warnings };
	}

	warnings.push(
		`Found ${candidates.length} JobPosting structured data entries without an unambiguous match to the selected job.`,
	);
	return { matched: null, warnings };
}
