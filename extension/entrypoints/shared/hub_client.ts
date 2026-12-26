/** Trusted-context HTTP client for the RoleQuarry capture receiver. */

import {
	CAPTURE_SCHEMA_VERSION,
	type CapturePayload,
	type CaptureReceipt,
	MAX_PAYLOAD_BYTES,
	type ParsedHubUrl,
	buildHubDetailUrl,
	parseHubConfigUrl,
} from "./contract";

export type ConnectionCheckStatus =
	| "ok"
	| "invalid_url"
	| "permission_missing"
	| "auth_required"
	| "auth_invalid"
	| "auth_revoked"
	| "wrong_endpoint"
	| "read_only"
	| "server_unavailable"
	| "network_error";

export interface ConnectionCheckResult {
	ok: boolean;
	status: ConnectionCheckStatus;
	message: string;
	protocolVersion?: number;
	maxPayloadBytes?: number;
}

export type SubmitResult =
	| {
			kind: "confirmed";
			receipt: CaptureReceipt;
			detailUrl: string;
	  }
	| {
			kind: "rejected";
			status: number;
			code: string;
			message: string;
			recovery: string;
			retryable: boolean;
			retryAfterSeconds?: number;
	  }
	| {
			kind: "unconfirmed";
			code: "network_error" | "timeout" | "invalid_receipt" | "redirect_blocked";
			message: string;
			recovery: string;
	  };

export interface HubClientDeps {
	fetchImpl?: typeof fetch;
	hasOriginPermission?: (pattern: string) => Promise<boolean>;
	timeoutMs?: number;
}

function defaultHasPermission(pattern: string): Promise<boolean> {
	if (typeof chrome?.permissions?.contains !== "function") {
		return Promise.resolve(true);
	}
	return chrome.permissions.contains({ origins: [pattern] });
}

async function fetchWithTimeout(
	fetchImpl: typeof fetch,
	url: string,
	init: RequestInit,
	timeoutMs: number,
): Promise<Response> {
	const controller = new AbortController();
	const timer = setTimeout(() => controller.abort(), timeoutMs);
	try {
		return await fetchImpl(url, {
			...init,
			redirect: "error",
			credentials: "omit",
			cache: "no-store",
			signal: controller.signal,
		});
	} finally {
		clearTimeout(timer);
	}
}

export async function testHubConnection(
	hubUrl: string,
	apiKey: string,
	deps: HubClientDeps = {},
): Promise<ConnectionCheckResult> {
	const parsed = parseHubConfigUrl(hubUrl);
	if (!parsed.ok) {
		return { ok: false, status: "invalid_url", message: parsed.reason };
	}
	const trimmedKey = apiKey.trim();
	if (!trimmedKey) {
		return {
			ok: false,
			status: "auth_required",
			message: "Enter your RoleQuarry save-only API key before testing.",
		};
	}

	const checkPerm = deps.hasOriginPermission ?? defaultHasPermission;
	const permitted = await checkPerm(parsed.permissionPattern);
	if (!permitted) {
		return {
			ok: false,
			status: "permission_missing",
			message: `Browser host access to ${parsed.origin} has not been granted yet.`,
		};
	}

	const fetchImpl = deps.fetchImpl ?? globalThis.fetch;
	const timeoutMs = deps.timeoutMs ?? 12_000;
	let response: Response;
	try {
		response = await fetchWithTimeout(
			fetchImpl,
			parsed.capturesUrl,
			{
				method: "HEAD",
				headers: {
					Authorization: `Bearer ${trimmedKey}`,
				},
			},
			timeoutMs,
		);
	} catch (error) {
		const isAbort = error instanceof Error && error.name === "AbortError";
		return {
			ok: false,
			status: "network_error",
			message: isAbort
				? `Connection to ${parsed.origin} timed out. Confirm your hub is reachable on the private network.`
				: `Could not reach ${parsed.origin}. Check that the hub is online, reachable from this network, and using a trusted HTTPS certificate.`,
		};
	}

	const errorCode = response.headers.get("x-rolequarry-error-code") ?? "";
	const protocolHeader = response.headers.get("x-rolequarry-capture-protocol");
	const readyHeader = response.headers.get("x-rolequarry-capture-ready");

	if (response.status === 401) {
		if (errorCode === "auth_revoked") {
			return {
				ok: false,
				status: "auth_revoked",
				message:
					"This save-only key has been revoked on the hub. Issue a replacement key and update settings.",
			};
		}
		return {
			ok: false,
			status: "auth_invalid",
			message:
				"The hub rejected this save-only key. Check that you pasted the complete installation key.",
		};
	}
	if (response.status === 403) {
		return {
			ok: false,
			status: "wrong_endpoint",
			message: `Access to ${parsed.origin} was forbidden by the server network boundary.`,
		};
	}
	if (response.status === 405) {
		return {
			ok: false,
			status: "read_only",
			message:
				"This endpoint is running in read-only mode and does not accept browser captures.",
		};
	}
	if (response.status === 503) {
		return {
			ok: false,
			status: "server_unavailable",
			message: "The RoleQuarry hub is reachable, but its archive database is currently unavailable.",
		};
	}
	if (
		(response.status === 204 || response.status === 200) &&
		protocolHeader === String(CAPTURE_SCHEMA_VERSION) &&
		readyHeader === "true"
	) {
		const maxBytesRaw = response.headers.get("x-rolequarry-max-payload-bytes");
		return {
			ok: true,
			status: "ok",
			message: `Connected to ${parsed.origin} (capture protocol v${CAPTURE_SCHEMA_VERSION} ready).`,
			protocolVersion: CAPTURE_SCHEMA_VERSION,
			maxPayloadBytes: maxBytesRaw ? Number(maxBytesRaw) : MAX_PAYLOAD_BYTES,
		};
	}

	return {
		ok: false,
		status: "wrong_endpoint",
		message: `Endpoint ${parsed.capturesUrl} did not advertise RoleQuarry capture protocol v${CAPTURE_SCHEMA_VERSION} (HTTP ${response.status}). Check the hub URL or reverse proxy.`,
	};
}

export function validateReceipt(
	raw: unknown,
	expectedRequestId: string,
	hub: ParsedHubUrl,
): { receipt: CaptureReceipt; detailUrl: string } | null {
	if (!raw || typeof raw !== "object") return null;
	const obj = raw as Record<string, unknown>;
	if (obj.schema_version !== CAPTURE_SCHEMA_VERSION) return null;
	if (obj.request_id !== expectedRequestId) return null;
	if (
		obj.result !== "saved" &&
		obj.result !== "updated" &&
		obj.result !== "already_saved"
	) {
		return null;
	}
	if (typeof obj.posting_id !== "string" || !/^[A-Za-z0-9_-]{4,80}$/.test(obj.posting_id)) {
		return null;
	}
	if (typeof obj.version !== "number" || !Number.isInteger(obj.version) || obj.version < 1) {
		return null;
	}
	if (typeof obj.detail_path !== "string") return null;
	const detailUrl = buildHubDetailUrl(hub, obj.detail_path);
	if (!detailUrl) return null;
	const validStates = new Set([
		"pending",
		"ready",
		"partial",
		"failed",
		"unavailable",
	]);
	if (typeof obj.assessment_state !== "string" || !validStates.has(obj.assessment_state)) {
		return null;
	}
	return {
		receipt: obj as unknown as CaptureReceipt,
		detailUrl,
	};
}

export async function submitCapture(
	hubUrl: string,
	apiKey: string,
	payload: CapturePayload,
	deps: HubClientDeps = {},
): Promise<SubmitResult> {
	const parsed = parseHubConfigUrl(hubUrl);
	if (!parsed.ok) {
		return {
			kind: "rejected",
			status: 0,
			code: "invalid_url",
			message: parsed.reason,
			recovery: "Fix the RoleQuarry hub URL in extension settings.",
			retryable: false,
		};
	}
	const bodyText = JSON.stringify(payload);
	const bodyBytes = new TextEncoder().encode(bodyText).byteLength;
	if (bodyBytes > MAX_PAYLOAD_BYTES) {
		return {
			kind: "rejected",
			status: 413,
			code: "payload_too_large",
			message: `Posting exceeds the ${Math.round(MAX_PAYLOAD_BYTES / 1024)} KiB capture limit.`,
			recovery: "Verify only the job posting was selected; nothing was truncated or uploaded.",
			retryable: false,
		};
	}

	const checkPerm = deps.hasOriginPermission ?? defaultHasPermission;
	const permitted = await checkPerm(parsed.permissionPattern);
	if (!permitted) {
		return {
			kind: "rejected",
			status: 0,
			code: "permission_missing",
			message: `Host permission for ${parsed.origin} is missing.`,
			recovery: "Open RoleQuarry for Chrome settings and reconnect to grant host access.",
			retryable: false,
		};
	}

	const fetchImpl = deps.fetchImpl ?? globalThis.fetch;
	const timeoutMs = deps.timeoutMs ?? 20_000;
	let response: Response;
	try {
		response = await fetchWithTimeout(
			fetchImpl,
			parsed.capturesUrl,
			{
				method: "POST",
				headers: {
					"Content-Type": "application/json",
					Accept: "application/json",
					Authorization: `Bearer ${apiKey.trim()}`,
					"Idempotency-Key": payload.request_id,
				},
				body: bodyText,
			},
			timeoutMs,
		);
	} catch (error) {
		const isAbort = error instanceof Error && error.name === "AbortError";
		const msg = error instanceof Error ? error.message : "";
		if (/redirect/i.test(msg)) {
			return {
				kind: "unconfirmed",
				code: "redirect_blocked",
				message: "Hub request attempted a redirect, which is blocked for security.",
				recovery: "Check the configured hub URL in settings and confirm whether the job was saved.",
			};
		}
		return {
			kind: "unconfirmed",
			code: isAbort ? "timeout" : "network_error",
			message: isAbort
				? "Hub response timed out before a receipt arrived. The save may or may not have committed."
				: "Connection was interrupted before a valid receipt arrived.",
			recovery: "Check RoleQuarry or retry manually when the hub is reachable.",
		};
	}

	const contentType = (response.headers.get("content-type") ?? "").toLowerCase();
	const retryAfterHeader = response.headers.get("retry-after");
	const retryAfterSeconds = retryAfterHeader ? Number(retryAfterHeader) : undefined;

	let jsonBody: unknown = null;
	if (contentType.includes("application/json")) {
		try {
			jsonBody = await response.json();
		} catch {
			jsonBody = null;
		}
	}

	if (response.ok) {
		const validated = validateReceipt(jsonBody, payload.request_id, parsed);
		if (!validated) {
			return {
				kind: "unconfirmed",
				code: "invalid_receipt",
				message:
					"Hub returned HTTP 200 without a valid RoleQuarry capture receipt (possible login page or proxy HTML).",
				recovery: "Verify the hub URL and network access, then retry manually.",
			};
		}
		return {
			kind: "confirmed",
			receipt: validated.receipt,
			detailUrl: validated.detailUrl,
		};
	}

	const errObj =
		jsonBody && typeof jsonBody === "object" && "error" in jsonBody
			? ((jsonBody as Record<string, unknown>).error as Record<string, unknown> | undefined)
			: undefined;

	const code =
		typeof errObj?.code === "string"
			? errObj.code
			: response.status === 401
				? response.headers.get("x-rolequarry-error-code") || "auth_invalid"
				: `http_${response.status}`;
	const message =
		typeof errObj?.message === "string"
			? errObj.message
			: `Hub rejected the capture (HTTP ${response.status}).`;
	const recovery =
		typeof errObj?.recovery === "string"
			? errObj.recovery
			: response.status === 401
				? "Update your save-only key in RoleQuarry for Chrome settings."
				: "Check the RoleQuarry hub status and retry manually.";
	const retryable =
		typeof errObj?.retryable === "boolean"
			? errObj.retryable
			: response.status === 429 || response.status >= 500;

	return {
		kind: "rejected",
		status: response.status,
		code,
		message,
		recovery,
		retryable,
		retryAfterSeconds: Number.isFinite(retryAfterSeconds) ? retryAfterSeconds : undefined,
	};
}
