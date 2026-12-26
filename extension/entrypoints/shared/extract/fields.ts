/**
 * Structured field extraction for RoleQuarry captures (Fix 5).
 *
 * Extracts employer scope, location/attendance, compensation, and eligibility
 * fields from labeled DOM metadata, matched JobPosting structured data, and
 * job-only description text. Missing facts stay empty — never fabricated.
 */

import type { ParsedJobPostingSchema } from "./jsonld";

export interface ExtractedJobFields {
	hiringOrganization: string;
	staffingAgency: string;
	department: string;
	team: string;
	jobFamily: string;
	seniority: string;
	employmentType: string;
	contractDuration: string;
	schedule: string;
	locations: string[];
	workMode: string;
	attendanceDays: string;
	timeZones: string;
	geographicRestrictions: string;
	relocation: string;
	travel: string;
	salaryText: string;
	salaryMin: number | null;
	salaryMax: number | null;
	currency: string;
	payPeriod: string;
	equityText: string;
	bonusText: string;
	benefitsText: string;
	sponsorshipText: string;
	authorizationText: string;
	clearanceText: string;
	citizenshipText: string;
	warnings: string[];
	evidence: Record<string, string>;
}

export interface FieldExtractionInput {
	detailRoot: Element | null;
	title: string;
	employer: string;
	locations: string[];
	workMode: string;
	employmentType: string;
	salaryText: string;
	fullText: string;
	schema: ParsedJobPostingSchema | null;
}

const EXCLUDED_META_ANCESTOR =
	'form, nav, footer, header[role="banner"], aside, [hidden], [aria-hidden="true"], [data-account-info], [class*="account"], [class*="cookie"], [class*="similar-jobs"], [class*="recommended"], #rolequarry-chrome-status-host';

function cleanVal(raw: string, maxLen = 220): string {
	return raw.replace(/\s+/g, " ").trim().slice(0, maxLen);
}

function isElementHidden(el: Element): boolean {
	if (el.hasAttribute("hidden") || el.getAttribute("aria-hidden") === "true") {
		return true;
	}
	const style = (el.getAttribute("style") ?? "").toLowerCase();
	return (
		/display\s*:\s*none/.test(style) || /visibility\s*:\s*hidden/.test(style)
	);
}

/** Collect labeled key/value pairs from clean DOM structures inside detailRoot. */
export function collectLabeledMetadata(
	detailRoot: Element | null,
): Map<string, string> {
	const out = new Map<string, string>();
	if (!detailRoot) return out;

	const record = (rawKey: string, rawVal: string) => {
		const key = rawKey
			.replace(/[:*]+$/g, "")
			.replace(/\s+/g, " ")
			.trim()
			.toLowerCase();
		const val = cleanVal(rawVal, 280);
		if (!key || key.length > 48 || !val) return;
		if (!out.has(key)) {
			out.set(key, val);
		}
	};

	// 1. Definition lists (<dt>/<dd>)
	for (const dt of detailRoot.querySelectorAll("dt")) {
		if (dt.closest(EXCLUDED_META_ANCESTOR) || isElementHidden(dt)) continue;
		const dd = dt.nextElementSibling;
		if (dd && dd.tagName === "DD" && !isElementHidden(dd)) {
			record(dt.textContent ?? "", dd.textContent ?? "");
		}
	}

	// 2. Two-column metadata tables (<th>/<td>)
	for (const row of detailRoot.querySelectorAll("tr")) {
		if (row.closest(EXCLUDED_META_ANCESTOR) || isElementHidden(row)) continue;
		const cells = Array.from(row.children).filter(
			(c) => (c.tagName === "TH" || c.tagName === "TD") && !isElementHidden(c),
		);
		if (cells.length === 2 && cells[0] && cells[1]) {
			record(cells[0].textContent ?? "", cells[1].textContent ?? "");
		}
	}

	// 3. Explicit data-field / labeled metadata items (<li><strong>Label:</strong> Value</li>)
	for (const el of detailRoot.querySelectorAll("li, p, div[data-field], span[data-field]")) {
		if (el.closest(EXCLUDED_META_ANCESTOR) || isElementHidden(el)) continue;
		const dataField = el.getAttribute("data-field");
		if (dataField) {
			record(dataField, el.textContent ?? "");
			continue;
		}
		const strong = el.querySelector(":scope > strong, :scope > b, :scope > .label, :scope > [data-label]");
		if (strong && el.children.length <= 3) {
			const labelText = (strong.textContent ?? "").trim();
			if (labelText && labelText.length <= 48) {
				const full = (el.textContent ?? "").trim();
				const stripped = full
					.slice(full.indexOf(labelText) + labelText.length)
					.replace(/^\s*[:–—-]\s*/, "")
					.trim();
				if (stripped && stripped.length <= 240) {
					record(labelText, stripped);
				}
			}
		}
	}

	return out;
}

function getLabeled(meta: Map<string, string>, keys: string[]): string {
	for (const k of keys) {
		const exact = meta.get(k);
		if (exact) return exact;
	}
	return "";
}

function findLabeledLine(text: string, labelPattern: string): string {
	const re = new RegExp(
		`(?:^|\\n)\\s*(?:${labelPattern})\\s*[:\\-–—]\\s*([^\\n]{2,220})`,
		"i",
	);
	const m = re.exec(text);
	return m?.[1] ? cleanVal(m[1], 220) : "";
}

/** Split text into sentences/lines while preserving abbreviations like "U.S." and "e.g.". */
function splitSentences(text: string): string[] {
	const protectedText = text.replace(
		/\b(U\.S|U\.K|e\.g|i\.e|Inc|Ltd|Sr|Jr|Dr|Mr|Ms)\.\s+/g,
		"$1.__RQ_SP__",
	);
	return protectedText
		.split(/\n+|(?<=[.!?])\s+/)
		.map((s) => s.replaceAll("__RQ_SP__", " ").replace(/\s+/g, " ").trim())
		.filter((s) => s.length >= 6);
}

/** Detect bare application-form screening questions rather than employer policies. */
function isApplicationScreeningQuestion(sentence: string): boolean {
	const s = sentence.trim();
	if (!s.endsWith("?")) return false;
	return /^(?:will you|do you|are you|have you|would you|can you)\b/i.test(s);
}

function parseSalaryComponents(
	salaryText: string,
	schema: ParsedJobPostingSchema | null,
	fullText: string,
): {
	text: string;
	min: number | null;
	max: number | null;
	currency: string;
	payPeriod: string;
} {
	const rawText = cleanVal(salaryText, 240);
	let min = schema?.salaryMin ?? null;
	let max = schema?.salaryMax ?? null;
	let currency = schema?.currency ?? "";
	let payPeriod = schema?.payPeriod ?? "";

	// Board labels can put a rate on both ends of a range (e.g. $90K/yr - $110K/yr).
	// Keep the display text intact but remove the first rate while parsing.
	const target = rawText.replace(/\/(?:yr|year|mo|month|hr|hour)\s*(?=[–—-]|\bto\b)/i, "");
	if (target) {
		// Detect explicit currency code or symbol first — never assume every $ is USD!
		if (!currency) {
			const codeMatch = /\b(USD|CAD|AUD|NZD|SGD|HKD|EUR|GBP|CHF|INR|JPY)\b/.exec(
				target,
			);
			if (codeMatch?.[1]) {
				currency = codeMatch[1];
			} else if (/\bC\$|CA\$/.test(target)) {
				currency = "CAD";
			} else if (/\bA\$|AU\$/.test(target)) {
				currency = "AUD";
			} else if (/£/.test(target)) {
				currency = "GBP";
			} else if (/€/.test(target)) {
				currency = "EUR";
			} else if (/US\$/.test(target)) {
				currency = "USD";
			} else if (/\$/.test(target)) {
				// Only infer USD for plain "$" when context does not indicate another dollar currency.
				const nonUsd = /\b(?:CAD|Canadian\s+dollars?|AUD|Australian\s+dollars?|SGD|NZD|HKD)\b/i.test(
					`${target} ${fullText.slice(0, 1500)}`,
				);
				if (!nonUsd) {
					currency = "USD";
				}
			}
		}

		// Parse min/max numeric amounts if not provided by structured schema.
		if (min === null && max === null) {
			const rangeRe =
				/(?:(?:US|C|CA|A|AU)?[$€£]|(?:USD|CAD|AUD|EUR|GBP)\s*)\s?(\d[\d,]*(?:\.\d{1,2})?)\s*([kK])?(?:\s*(?:-|–|—|to)\s*(?:(?:US|C|CA|A|AU)?[$€£]|(?:USD|CAD|AUD|EUR|GBP)\s*)?\s?(\d[\d,]*(?:\.\d{1,2})?)\s*([kK])?)?/;
			const m = rangeRe.exec(target);
			if (m?.[1]) {
				const n1 = Number(m[1].replace(/,/g, "")) * (m[2] ? 1000 : 1);
				if (Number.isFinite(n1) && n1 > 0) {
					min = n1;
					if (m[3]) {
						const n2 = Number(m[3].replace(/,/g, "")) * (m[4] ? 1000 : 1);
						if (Number.isFinite(n2) && n2 > 0) max = n2;
					} else {
						max = n1;
					}
				}
			}
		}

		if (!payPeriod) {
			if (/(?:\/|\bper\s+|\b)(?:hr|hour|hourly)\b/i.test(target)) {
				payPeriod = "hour";
			} else if (/(?:\/|\bper\s+|\b)(?:yr|year|yearly|annual|annually|annum)\b/i.test(target)) {
				payPeriod = "year";
			} else if (/(?:\/|\bper\s+|\b)(?:mo|month|monthly)\b/i.test(target)) {
				payPeriod = "month";
			} else if (/(?:\/|\bper\s+|\b)(?:wk|week|weekly)\b/i.test(target)) {
				payPeriod = "week";
			} else if (/(?:\/|\bper\s+|\b)(?:day|daily)\b/i.test(target)) {
				payPeriod = "day";
			}
		}
	}

	return { text: rawText, min, max, currency, payPeriod };
}

function extractSalaryFromText(text: string): string {
	const m =
		/(?:(?:base\s+(?:salary|pay|range)|salary\s+range|compensation(?:\s+range)?|pay\s+range)\s*[:\-–—]?\s*)?(?:(?:US|C|CA|A|AU)?[$€£]|(?:USD|CAD|AUD|EUR|GBP)\s*)\s?\d[\d,]*(?:\.\d{2})?(?:\s*[kK])?(?:\s*(?:-|–|—|to)\s*(?:(?:US|C|CA|A|AU)?[$€£]|(?:USD|CAD|AUD|EUR|GBP)\s*)?\s?\d[\d,]*(?:\.\d{2})?(?:\s*[kK])?)?(?:\s*(?:USD|CAD|AUD|EUR|GBP))?(?:\s*(?:\/|\bper\s+)(?:yr|year|hr|hour|month|week|day|annum)|\s+(?:annually|hourly|per\s+year|per\s+hour))?(?:\s*(?:base(?:\s+salary)?|total\s+compensation))?/i.exec(
			text,
		);
	if (!m) return "";
	const raw = m[0].replace(/\s+/g, " ").trim();
	// Reject bare tiny figures like "$5" or "$2026" without a range or period.
	if (!/(?:-|–|—|to|\/|per|annually|hourly|k\b|,\d{3})/i.test(raw)) {
		return "";
	}
	return raw;
}

function extractBenefitsSection(text: string): string {
	const lines = text.split(/\n+/);
	for (let i = 0; i < lines.length; i += 1) {
		const line = (lines[i] ?? "").trim();
		if (/^(?:benefits|benefits\s*(?:&|and)\s*perks|what we offer|perks\s*(?:&|and)\s*benefits)\s*:?$/i.test(line)) {
			const collected: string[] = [];
			for (let j = i + 1; j < Math.min(lines.length, i + 8); j += 1) {
				const next = (lines[j] ?? "").trim();
				if (!next) {
					if (collected.length > 0) break;
					continue;
				}
				if (/^(?:qualifications|requirements|responsibilities|about us|equal opportunity|how to apply|final paragraph)/i.test(next)) {
					break;
				}
				collected.push(next.replace(/^[•\-*]\s*/, ""));
				if (collected.join("; ").length >= 300) break;
			}
			if (collected.length > 0) {
				return cleanVal(collected.join("; "), 380);
			}
		}
	}
	for (const sentence of splitSentences(text)) {
		if (
			/\b(?:401\(k\)|medical,\s*dental|health\s+insurance|paid\s+time\s+off|parental\s+leave|tuition\s+reimbursement)\b/i.test(
				sentence,
			)
		) {
			return cleanVal(sentence, 360);
		}
	}
	return "";
}

function normalizeLocations(
	adapterLocations: string[],
	schemaLocations: string[],
	metaLocation: string,
): string[] {
	const out: string[] = [];
	const pushLoc = (raw: string) => {
		for (const part of raw.split(/\s*[;|]\s*|\s*•\s*/)) {
			const cleaned = part.replace(/\s+/g, " ").trim();
			if (
				cleaned &&
				cleaned.length >= 2 &&
				!/^(?:hybrid|remote|on-site|onsite|full-time|part-time|contract)$/i.test(cleaned) &&
				!out.some((existing) => existing.toLowerCase() === cleaned.toLowerCase())
			) {
				out.push(cleaned);
			}
		}
	};
	for (const loc of adapterLocations) pushLoc(loc);
	if (metaLocation) pushLoc(metaLocation);
	for (const loc of schemaLocations) pushLoc(loc);
	return out;
}

export function extractStructuredJobFields(
	input: FieldExtractionInput,
): ExtractedJobFields {
	const meta = collectLabeledMetadata(input.detailRoot);
	const text = input.fullText;
	const sentences = splitSentences(text);
	const warnings: string[] = [];
	const evidence: Record<string, string> = {};

	// 1. Employer, hiring organization, staffing agency
	const staffingAgency =
		getLabeled(meta, [
			"staffing agency",
			"recruiting firm",
			"recruiting agency",
			"agency",
			"staffing partner",
		]) ||
		findLabeledLine(text, "staffing\\s+agency|recruiting\\s+(?:firm|agency)|staffing\\s+partner") ||
		(/\b([A-Z][A-Za-z0-9&.,' -]{2,50})\s+(?:is\s+recruiting|is\s+hiring|has\s+been\s+retained)\s+(?:on\s+behalf\s+of|for\s+(?:our|a)\s+client)/i.exec(
			text,
		)?.[1]?.trim() ?? "");

	const hiringOrganization =
		getLabeled(meta, ["hiring organization", "client", "hiring company", "end client"]) ||
		input.schema?.hiringOrganization ||
		input.employer;

	// 2. Scope: department, team, job family, seniority, employment type, contract duration, schedule
	const department =
		getLabeled(meta, ["department", "division", "organization", "business unit"]) ||
		findLabeledLine(text, "department|division|business\\s+unit") ||
		input.schema?.department ||
		"";

	const team =
		getLabeled(meta, ["team", "sub-team", "group", "squad"]) ||
		findLabeledLine(text, "team|sub-team|squad") ||
		"";

	const jobFamily =
		getLabeled(meta, [
			"job family",
			"job function",
			"function",
			"category",
			"discipline",
			"track",
		]) ||
		findLabeledLine(text, "job\\s+family|job\\s+function|discipline") ||
		input.schema?.jobFamily ||
		"";

	const seniority =
		getLabeled(meta, [
			"seniority",
			"seniority level",
			"experience level",
			"career level",
			"job level",
			"level",
		]) ||
		findLabeledLine(
			text,
			"seniority(?:\\s+level)?|experience\\s+level|career\\s+level|job\\s+level",
		) ||
		input.schema?.seniority ||
		(/\b(Principal|Distinguished|Staff|Lead|Senior|Mid-Senior|Mid-Level|Associate|Junior|Entry[- ]Level|Director|VP|Manager)\b/i.exec(
			input.title,
		)?.[1] ?? "");

	const employmentType =
		getLabeled(meta, ["employment type", "job type", "work type", "position type"]) ||
		input.employmentType ||
		input.schema?.employmentType ||
		findLabeledLine(text, "employment\\s+type|job\\s+type") ||
		(/\b(full[- ]time|part[- ]time|contract[- ]to[- ]hire|contract|temporary|internship)\b/i.exec(
			text.slice(0, 1500),
		)?.[1] ?? "");

	const contractDuration =
		getLabeled(meta, ["contract duration", "duration", "contract length", "term"]) ||
		findLabeledLine(text, "contract\\s+(?:duration|length)|assignment\\s+length") ||
		(/\b(\d{1,2}\+?\s*(?:-|–|to)?\s*(?:\d{1,2}\s*)?(?:month|year|week)s?\s+(?:contract(?:-to-hire)?|assignment|term|engagement))\b/i.exec(
			text,
		)?.[1] ?? "");

	const schedule =
		getLabeled(meta, ["schedule", "work schedule", "shift", "hours", "work hours"]) ||
		findLabeledLine(text, "work\\s+schedule|schedule|shift|work\\s+hours") ||
		input.schema?.schedule ||
		(/\b((?:Monday|Mon)\s*(?:-|–|through|to)\s*(?:Friday|Fri)[^.!?\n]{0,60}|40\s+hours\s*(?:\/|per)\s*week[^.!?\n]{0,40}|(?:day|night|evening|first|second)\s+shift[^.!?\n]{0,40})\b/i.exec(
			text,
		)?.[1]?.trim() ?? "");

	// 3. Location, work mode, attendance, time zones, geo restrictions, relocation, travel
	const metaLocation = getLabeled(meta, [
		"location",
		"locations",
		"work location",
		"office location",
	]);
	const locations = normalizeLocations(
		input.locations,
		input.schema?.locations ?? [],
		metaLocation,
	);

	const labeledWorkMode = getLabeled(meta, [
		"work model",
		"work mode",
		"workplace type",
		"work arrangement",
	]);
	const workMode = labeledWorkMode || input.workMode || input.schema?.workMode || "";

	const attendanceDays =
		getLabeled(meta, [
			"office attendance",
			"attendance",
			"in-office requirement",
			"in-office days",
			"onsite days",
		]) ||
		findLabeledLine(
			text,
			"office\\s+attendance|in[- ]office\\s+(?:requirement|days|schedule)|attendance\\s+days",
		) ||
		(/\b((?:\d|two|three|four|five|twice)\s+(?:days?\s+(?:a|per)\s+week|times?\s+(?:a|per)\s+week)[^.!?\n]{0,70}(?:in[- ]office|on[- ]site|onsite|in\s+the\s+office|in\s+[A-Z][a-z]+)|(?:in[- ]office|on[- ]site|onsite)\s+(?:\d|two|three|four|five)\s+days?\s*(?:\/|a|per)\s*week[^.!?\n]{0,50})\b/i.exec(
			text,
		)?.[1]?.trim() ?? "");

	// Preserve contradiction between a board's Remote tag and mandatory in-office days.
	if (workMode && /^remote$/i.test(workMode) && attendanceDays) {
		warnings.push(
			`Work mode contradiction: posting is tagged Remote but text specifies "${attendanceDays}".`,
		);
		evidence.work_mode_contradiction = attendanceDays;
	}

	const timeZones =
		getLabeled(meta, ["time zone", "time zones", "timezone", "timezones"]) ||
		findLabeledLine(text, "time\\s*zones?") ||
		(/\b((?:US\s+)?(?:Eastern|Central|Mountain|Pacific)\s+Time(?:\s*\([A-Z]{2,4}\))?(?:\s*(?:-|–|to|\/)\s*(?:Eastern|Central|Mountain|Pacific)\s+Time(?:\s*\([A-Z]{2,4}\))?)?|(?:EST|EDT|CST|CDT|MST|MDT|PST|PDT|ET|CT|MT|PT)(?:\s*(?:-|–|to|\/)\s*(?:EST|EDT|CST|CDT|MST|MDT|PST|PDT|ET|CT|MT|PT))(?:\s+time\s*zones?)?|UTC[+-]\d{1,2}\s*(?:-|–|to)\s*UTC[+-]\d{1,2})\b/i.exec(
			text,
		)?.[1]?.trim() ?? "");

	const geoSentence =
		sentences.find((s) =>
			/\b(?:must\s+(?:reside|be\s+located|live)\s+in|eligible\s+(?:states|locations)|not\s+hiring\s+in|excluding\s+(?:CA|NY|CO|NC|WA)|remote\s+within\s+(?:the\s+)?(?:US|United\s+States)|local\s+candidates\s+only|within\s+\d+\s+miles)\b/i.test(
				s,
			),
		) ?? "";
	const geographicRestrictions =
		getLabeled(meta, [
			"geographic restrictions",
			"eligible states",
			"location requirements",
			"permitted states",
			"residency requirement",
		]) ||
		findLabeledLine(
			text,
			"geographic\\s+restrictions|eligible\\s+(?:states|locations)|location\\s+requirements|permitted\\s+states",
		) ||
		input.schema?.geographicRestrictions ||
		cleanVal(geoSentence, 260);

	const relocation =
		getLabeled(meta, ["relocation", "relocation assistance"]) ||
		findLabeledLine(text, "relocation(?:\\s+assistance)?") ||
		cleanVal(
			sentences.find((s) => /\brelocation\b/i.test(s)) ?? "",
			220,
		);

	const travel =
		getLabeled(meta, ["travel", "travel requirement", "travel requirements"]) ||
		findLabeledLine(text, "travel(?:\\s+requirements?)?") ||
		cleanVal(
			sentences.find((s) =>
				/\b(?:travel\s+(?:up\s+to\s+|required|expectation|is\s+required)?[^.!?\n]{0,60}(?:\d+%|minimal|occasional|quarterly|domestic|international)|up\s+to\s+\d+%\s+travel|no\s+travel\s+required)/i.test(
					s,
				),
			) ?? "",
			220,
		);

	// 4. Compensation: salary, bonus, equity, benefits
	const labeledSalary = getLabeled(meta, [
		"salary",
		"salary range",
		"base salary",
		"compensation",
		"pay range",
		"hourly rate",
	]);
	const rawSalaryText =
		labeledSalary ||
		input.salaryText ||
		input.schema?.salaryText ||
		extractSalaryFromText(text);
	const salary = parseSalaryComponents(rawSalaryText, input.schema, text);

	const bonusText =
		getLabeled(meta, [
			"bonus",
			"annual bonus",
			"performance bonus",
			"commission",
			"incentive",
		]) ||
		findLabeledLine(text, "(?:annual\\s+|performance\\s+|sign-?on\\s+)?bonus|commission") ||
		input.schema?.bonusText ||
		cleanVal(
			sentences.find((s) =>
				/\b(?:(?:annual|performance|target|sign-?on|discretionary)\s+bonus|\d+%\s+(?:target\s+)?bonus|commission\s+(?:plan|structure|eligible)|OTE\b)\b/i.test(
					s,
				),
			) ?? "",
			240,
		);

	const equityText =
		getLabeled(meta, ["equity", "stock", "stock options", "rsus", "equity grant"]) ||
		findLabeledLine(text, "equity(?:\\s+grant)?|stock\\s+options|rsus?") ||
		cleanVal(
			sentences.find((s) =>
				/\b(?:equity\s+(?:grant|package|awards?|compensation|options?)|stock\s+options?|RSUs?|restricted\s+stock\s+units?|ESPP|employee\s+stock\s+purchase)\b/i.test(
					s,
				),
			) ?? "",
			240,
		);

	const benefitsText =
		getLabeled(meta, ["benefits", "benefits summary", "perks"]) ||
		input.schema?.benefitsText ||
		extractBenefitsSection(text);

	// 5. Eligibility: sponsorship, work authorization, citizenship, clearance
	// Never treat an application form question as employer sponsorship policy!
	const sponsorshipSentences = sentences.filter(
		(s) =>
			!isApplicationScreeningQuestion(s) &&
			/\b(?:h-?1b|visa\s+sponsor\w*|sponsorship|e-?3|tn\s+visa|o-?1|opt|cpt|stem\s+opt|immigration\s+sponsor\w*)\b/i.test(
				s,
			),
	);
	const labeledSponsor = getLabeled(meta, [
		"visa sponsorship",
		"sponsorship",
		"immigration sponsorship",
	]);
	const sponsorshipText = cleanVal(
		labeledSponsor || sponsorshipSentences.slice(0, 2).join(" "),
		380,
	);
	if (sponsorshipText) {
		evidence.sponsorship = sponsorshipText;
	}

	const authSentence =
		sentences.find(
			(s) =>
				!isApplicationScreeningQuestion(s) &&
				/\b(?:authorized\s+to\s+work|work\s+authorization|employment\s+eligibility|i-?9\s+verification|e-?verify|legally\s+eligible\s+to\s+work)\b/i.test(
					s,
				),
		) ?? "";
	const authorizationText =
		getLabeled(meta, ["work authorization", "authorization", "employment eligibility"]) ||
		findLabeledLine(text, "work\\s+authorization|employment\\s+eligibility") ||
		cleanVal(authSentence, 260);
	if (authorizationText) {
		evidence.authorization = authorizationText;
	}

	const citizenshipSentence =
		sentences.find(
			(s) =>
				!isApplicationScreeningQuestion(s) &&
				/\b(?:u\.?s\.?\s+citizen(?:ship)?|united\s+states\s+citizen(?:ship)?|permanent\s+resident|green\s+card\s+holder|u\.?s\.?\s+person\s+under\s+(?:itar|ear)|itar|export\s+control)\b/i.test(
					s,
				),
		) ?? "";
	const citizenshipText =
		getLabeled(meta, ["citizenship", "citizenship requirement", "residency"]) ||
		findLabeledLine(text, "citizenship(?:\\s+requirements?)?") ||
		cleanVal(citizenshipSentence, 260);
	if (citizenshipText) {
		evidence.citizenship = citizenshipText;
	}

	const clearanceSentence =
		sentences.find(
			(s) =>
				!isApplicationScreeningQuestion(s) &&
				/\b(?:(?:active\s+)?(?:security|secret|top\s+secret|ts\/sci|public\s+trust|dod|fedramp)\s+clearance|ability\s+to\s+obtain\s+(?:a\s+)?(?:security|secret|public\s+trust)\s+clearance)\b/i.test(
					s,
				),
		) ?? "";
	const clearanceText =
		getLabeled(meta, ["security clearance", "clearance", "clearance level"]) ||
		findLabeledLine(text, "(?:security\\s+)?clearance(?:\\s+level)?") ||
		cleanVal(clearanceSentence, 220);
	if (clearanceText) {
		evidence.clearance = clearanceText;
	}

	return {
		hiringOrganization,
		staffingAgency,
		department,
		team,
		jobFamily,
		seniority,
		employmentType,
		contractDuration,
		schedule,
		locations,
		workMode,
		attendanceDays,
		timeZones,
		geographicRestrictions,
		relocation,
		travel,
		salaryText: salary.text,
		salaryMin: salary.min,
		salaryMax: salary.max,
		currency: salary.currency,
		payPeriod: salary.payPeriod,
		equityText,
		bonusText,
		benefitsText,
		sponsorshipText,
		authorizationText,
		clearanceText,
		citizenshipText,
		warnings,
		evidence,
	};
}
