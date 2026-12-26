/** Client-side HTML sanitization (DOMPurify allowlist), safe URL cleaning and text normalization. */

import createDOMPurify from "dompurify";

export const ALLOWED_HTML_TAGS = [
	"p",
	"br",
	"hr",
	"h1",
	"h2",
	"h3",
	"h4",
	"h5",
	"h6",
	"ul",
	"ol",
	"li",
	"dl",
	"dt",
	"dd",
	"blockquote",
	"pre",
	"code",
	"strong",
	"b",
	"em",
	"i",
	"u",
	"s",
	"sub",
	"sup",
	"mark",
	"small",
	"span",
	"div",
	"section",
	"article",
	"header",
	"footer",
	"table",
	"thead",
	"tbody",
	"tfoot",
	"tr",
	"th",
	"td",
	"caption",
	"a",
];

export const ALLOWED_HTML_ATTR = ["href", "title", "colspan", "rowspan", "scope", "start"];

const FORBID_TAGS = [
	"script",
	"style",
	"iframe",
	"frame",
	"frameset",
	"object",
	"embed",
	"form",
	"input",
	"button",
	"select",
	"textarea",
	"noscript",
	"template",
	"svg",
	"math",
	"audio",
	"video",
	"img",
	"picture",
	"canvas",
	"meta",
	"link",
	"base",
];

const TRACKING_PREFIXES = ["utm_", "mc_", "hsa_", "icid", "ref_", "trk"];
const TRACKING_PARAMS = new Set([
	"fbclid",
	"gclid",
	"dclid",
	"msclkid",
	"yclid",
	"twclid",
	"li_fat_id",
	"trk",
	"trkinfo",
	"refid",
	"trackingid",
	"ebp",
	"recommendedflavor",
	"gh_src",
	"lever-source",
	"lever-origin",
	"rx_campaign",
	"rx_group",
	"rx_job",
	"rx_medium",
	"rx_r",
	"rx_source",
	"rx_ts",
	"from",
	"tk",
	"vjs",
	"advn",
	"adid",
	"ccuid",
	"sc.keyword",
	"src",
	"source",
	"iis",
	"iisn",
	"ref",
	"referrer",
]);

const SENSITIVE_PARAMS = new Set([
	"token",
	"access_token",
	"id_token",
	"refresh_token",
	"auth",
	"authorization",
	"signature",
	"sig",
	"x-amz-signature",
	"x-amz-credential",
	"x-amz-security-token",
	"session",
	"sessionid",
	"jsessionid",
	"sid",
	"password",
	"passwd",
	"api_key",
	"apikey",
	"key",
	"credential",
	"secret",
	"jwt",
	"nonce",
	"code",
	"state",
	"email",
	"user",
	"username",
	"cookie",
]);

const SENSITIVE_RE =
	/(?:^|[^a-z0-9])(?:token|auth|sig(?:nature)?|secret|password|passwd|api[_-]?key|credential|session|jwt|cookie)(?:$|[^a-z0-9])/i;

export function cleanSafeUrl(
	raw: string | null | undefined,
	baseUrl?: string,
	warnings?: string[],
): string {
	if (!raw || typeof raw !== "string") return "";
	const trimmed = raw.trim();
	if (
		!trimmed ||
		Array.from(trimmed).some((ch) => ch.charCodeAt(0) < 32 || ch === "\\")
	) {
		return "";
	}
	let parsed: URL;
	try {
		parsed = baseUrl ? new URL(trimmed, baseUrl) : new URL(trimmed);
	} catch {
		return "";
	}
	if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
		return "";
	}
	if (!parsed.hostname) return "";
	if (parsed.username || parsed.password) {
		parsed.username = "";
		parsed.password = "";
		warnings?.push("Removed embedded credentials from URL");
	}
	const kept: [string, string][] = [];
	let removedSensitive = false;
	for (const [k, v] of parsed.searchParams.entries()) {
		const kl = k.toLowerCase();
		if (SENSITIVE_PARAMS.has(kl) || SENSITIVE_RE.test(kl)) {
			removedSensitive = true;
			continue;
		}
		if (
			TRACKING_PARAMS.has(kl) ||
			TRACKING_PREFIXES.some((prefix) => kl.startsWith(prefix))
		) {
			continue;
		}
		kept.push([k, v]);
	}
	if (removedSensitive) {
		warnings?.push("Removed sensitive query parameter from URL");
	}
	parsed.search = "";
	for (const [k, v] of kept) {
		parsed.searchParams.append(k, v);
	}
	if (parsed.hash && SENSITIVE_RE.test(parsed.hash)) {
		parsed.hash = "";
		warnings?.push("Removed sensitive URL fragment");
	}
	return parsed.href;
}

export function normalizePlainText(raw: string): string {
	const cleaned = raw
		.replace(/\r\n?/g, "\n")
		.replace(/\u200b|\ufeff/g, "");
	const lines = cleaned.split("\n").map((line) => line.replace(/[ \t]+/g, " ").trim());
	const out: string[] = [];
	let prevBlank = false;
	for (const line of lines) {
		if (!line) {
			if (out.length > 0 && !prevBlank) {
				out.push("");
				prevBlank = true;
			}
		} else {
			out.push(line);
			prevBlank = false;
		}
	}
	while (out.length > 0 && out[out.length - 1] === "") {
		out.pop();
	}
	return out.join("\n");
}

function getPurifier() {
	if (typeof window !== "undefined") {
		return createDOMPurify(window);
	}
	return createDOMPurify();
}

export function sanitizePostingHtml(
	rawHtml: string,
	baseUrl?: string,
	warnings?: string[],
): string {
	if (!rawHtml?.trim()) return "";
	const purify = getPurifier();
	const clean = purify.sanitize(rawHtml, {
		ALLOWED_TAGS: ALLOWED_HTML_TAGS,
		ALLOWED_ATTR: ALLOWED_HTML_ATTR,
		FORBID_TAGS,
		ALLOW_ARIA_ATTR: false,
		ALLOW_DATA_ATTR: false,
		KEEP_CONTENT: true,
		RETURN_DOM: true,
	}) as unknown as HTMLElement;

	const anchors = clean.querySelectorAll("a");
	for (const anchor of anchors) {
		const rawHref = anchor.getAttribute("href") ?? "";
		if (rawHref.trim().toLowerCase().startsWith("mailto:")) {
			const addr = (rawHref.trim().slice(7).split("?")[0] ?? "").trim();
			if (/^[^@\s<>"']+@[^@\s<>"']+\.[^@\s<>"']+$/.test(addr)) {
				anchor.setAttribute("href", `mailto:${addr}`);
			} else {
				anchor.replaceWith(anchor.ownerDocument.createTextNode(anchor.textContent ?? ""));
			}
			continue;
		}
		const safe = cleanSafeUrl(rawHref, baseUrl, warnings);
		if (!safe) {
			anchor.replaceWith(anchor.ownerDocument.createTextNode(anchor.textContent ?? ""));
		} else {
			anchor.setAttribute("href", safe);
			anchor.setAttribute("rel", "noopener noreferrer");
		}
	}
	return clean.innerHTML.trim();
}

export function htmlFromPlainText(text: string): string {
	const normalized = normalizePlainText(text);
	if (!normalized) return "";
	return normalized
		.split(/\n{2,}/)
		.map((para) => {
			const escaped = para
				.replace(/&/g, "&amp;")
				.replace(/</g, "&lt;")
				.replace(/>/g, "&gt;")
				.replace(/"/g, "&quot;")
				.replace(/\n/g, "<br>");
			return `<p>${escaped}</p>`;
		})
		.join("");
}
