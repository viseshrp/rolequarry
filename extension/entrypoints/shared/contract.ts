/** Shared wire contract, URL validation, and status types for RoleQuarry for Chrome. */

export const CAPTURE_SCHEMA_VERSION = 1;
export const CAPTURE_ENDPOINT_PATH = "/api/v1/captures";
export const MAX_PAYLOAD_BYTES = 1_048_576;

export interface CaptureSource {
	site: string;
	tenant: string;
	job_id: string;
	requisition_id: string;
	original_url: string;
	canonical_url: string;
	apply_url: string;
	alternate_urls: string[];
}

export interface CaptureJob {
	title: string;
	employer: string;
	hiring_organization: string;
	staffing_agency: string;
	department: string;
	team: string;
	job_family: string;
	seniority: string;
	employment_type: string;
	contract_duration?: string;
	schedule: string;
	locations: string[];
	work_mode: string;
	attendance_days: string;
	time_zones: string;
	geographic_restrictions: string;
	relocation: string;
	travel: string;
	salary_text: string;
	salary_min: number | null;
	salary_max: number | null;
	currency: string;
	pay_period: string;
	equity_text: string;
	bonus_text: string;
	benefits_text: string;
	sponsorship_text: string;
	authorization_text: string;
	clearance_text: string;
	citizenship_text: string;
	date_posted: string;
	date_posted_raw: string;
	date_posted_basis:
		| "structured"
		| "explicit_text"
		| "relative_observed"
		| "unreliable"
		| "missing";
	date_posted_uncertain: boolean;
	repost_text: string;
	valid_through: string | null;
	closed: boolean;
	full_text: string;
	sanitized_html: string;
}

export interface CaptureExtraction {
	adapter: string;
	adapter_version: string;
	method: string;
	complete: boolean;
	confidence: "high" | "medium" | "low";
	missing_fields?: string[];
	warnings: string[];
	evidence: Record<string, string>;
	timing_ms: Record<string, number>;
	parent_url?: string;
	frame_url?: string;
}

export interface CapturePayload {
	schema_version: 1;
	request_id: string;
	captured_at: string;
	source: CaptureSource;
	job: CaptureJob;
	extraction: CaptureExtraction;
}

export type CaptureOutcome = "saved" | "updated" | "already_saved";

export interface CaptureReceipt {
	schema_version: 1;
	request_id: string;
	correlation_id?: string;
	result: CaptureOutcome;
	posting_id: string;
	version: number;
	detail_path: string;
	assessment_state: "pending" | "ready" | "partial" | "failed" | "unavailable";
	active_eligible?: boolean;
	eligibility_reason?: string;
	received_at?: string;
	replayed?: boolean;
	warnings?: string[];
}

export type BadgeState =
	| "idle"
	| "saving"
	| "saved"
	| "updated"
	| "already_saved"
	| "incomplete"
	| "no_job"
	| "connection_failed"
	| "unconfirmed";

export interface JobCardRef {
	id: string;
	site: string;
	title: string;
	employer: string;
	url: string;
	panelSelectable: boolean;
	cardSelector?: string;
}

export interface PageEnumeration {
	site: string;
	adapter: string;
	scopeNote: string;
	uncertainCount: boolean;
	duplicateCount: number;
	jobs: JobCardRef[];
}

export interface SaveAllSummary {
	total: number;
	duplicatesSkipped: number;
	saved: number;
	updated: number;
	alreadySaved: number;
	incomplete: number;
	skipped: number;
	failed: number;
	unconfirmed: number;
	unattempted: number;
	cancelled: boolean;
	stopReason?: string;
	scopeNote: string;
}

export type PermissionRequestKind = "batch_detail_origin" | "iframe_capture";

export interface PendingPermissionView {
	token: string;
	kind: PermissionRequestKind;
	targetHost: string;
	targetOrigin: string;
	targetUrl: string;
	jobTitle: string;
	reason: string;
	sourceHost: string;
	expiresAt: number;
}

export type PermissionDecision = "granted" | "denied" | "skipped" | "cancelled";

export interface ParsedHubUrl {
	ok: true;
	origin: string;
	basePath: string;
	normalizedUrl: string;
	capturesUrl: string;
	permissionPattern: string;
	isLoopbackHttp: boolean;
}

export interface HubUrlError {
	ok: false;
	reason: string;
}

export function isLoopbackHost(hostname: string): boolean {
	const lower = hostname.toLowerCase();
	return lower === "127.0.0.1" || lower === "localhost" || lower === "[::1]";
}

/**
 * Validate exact scheme, host, port and optional base path for a configured RoleQuarry hub.
 * Permits HTTPS for any reachable host and HTTP strictly for isolated loopback testing.
 */
export function parseHubConfigUrl(raw: string): ParsedHubUrl | HubUrlError {
	const trimmed = raw.trim();
	if (!trimmed) {
		return { ok: false, reason: "Enter your RoleQuarry hub URL." };
	}
	let parsed: URL;
	try {
		parsed = new URL(trimmed);
	} catch {
		return {
			ok: false,
			reason: "Enter a full URL starting with https:// (for example https://hub.example:8139).",
		};
	}
	if (parsed.username || parsed.password) {
		return {
			ok: false,
			reason: "Do not include a username or password in the hub URL.",
		};
	}
	if (parsed.search || parsed.hash) {
		return {
			ok: false,
			reason: "Remove query parameters and fragments from the hub URL.",
		};
	}
	const loopback = isLoopbackHost(parsed.hostname);
	if (parsed.protocol !== "https:" && !(parsed.protocol === "http:" && loopback)) {
		return {
			ok: false,
			reason: "Use https:// for your RoleQuarry hub. Plain HTTP is allowed only for 127.0.0.1 or localhost.",
		};
	}
	const basePath = parsed.pathname.replace(/\/+$/, "");
	if (basePath.includes("..") || basePath.endsWith("/api/v1/captures")) {
		return {
			ok: false,
			reason: "Enter the hub root URL rather than the /api/v1/captures endpoint path.",
		};
	}
	const normalizedUrl = `${parsed.origin}${basePath}`;
	const capturesUrl = `${normalizedUrl}${CAPTURE_ENDPOINT_PATH}`;
	// Chrome MV3 match patterns forbid port numbers; exact port is validated in code via `origin`.
	const permissionPattern = `${parsed.protocol}//${parsed.hostname}/*`;
	return {
		ok: true,
		origin: parsed.origin,
		basePath,
		normalizedUrl,
		capturesUrl,
		permissionPattern,
		isLoopbackHttp: parsed.protocol === "http:" && loopback,
	};
}

export function buildHubDetailUrl(
	hub: ParsedHubUrl,
	detailPath: string,
): string | null {
	if (!detailPath?.startsWith("/")) {
		return null;
	}
	try {
		const resolved = new URL(detailPath, `${hub.normalizedUrl}/`);
		if (resolved.origin !== hub.origin) {
			return null;
		}
		if (hub.basePath && !resolved.pathname.startsWith(hub.basePath)) {
			const withBase = new URL(
				`${hub.basePath}${detailPath}`,
				`${hub.origin}/`,
			);
			return withBase.origin === hub.origin ? withBase.href : null;
		}
		return resolved.href;
	} catch {
		return null;
	}
}

export function generateRequestId(): string {
	if (
		typeof globalThis.crypto !== "undefined" &&
		typeof globalThis.crypto.randomUUID === "function"
	) {
		return globalThis.crypto.randomUUID();
	}
	const bytes = new Uint8Array(16);
	globalThis.crypto.getRandomValues(bytes);
	bytes[6] = ((bytes[6] ?? 0) & 0x0f) | 0x40;
	bytes[8] = ((bytes[8] ?? 0) & 0x3f) | 0x80;
	const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
	return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
