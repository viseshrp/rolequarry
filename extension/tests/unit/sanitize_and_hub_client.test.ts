import { describe, expect, it, vi } from "vitest";
import type { CapturePayload } from "../../entrypoints/shared/contract";
import { parseHubConfigUrl } from "../../entrypoints/shared/contract";
import {
	submitCapture,
	testHubConnection,
	validateReceipt,
} from "../../entrypoints/shared/hub_client";
import {
	cleanSafeUrl,
	htmlFromPlainText,
	normalizePlainText,
	sanitizePostingHtml,
} from "../../entrypoints/shared/sanitize";

const SAMPLE_PAYLOAD: CapturePayload = {
	schema_version: 1,
	request_id: "316211cc-7a97-4c29-a32f-5f8c16f7d430",
	captured_at: "2026-12-25T19:30:00Z",
	source: {
		site: "example-careers",
		tenant: "example-works",
		job_id: "481",
		requisition_id: "ENG-481",
		original_url: "https://jobs.example.org/openings/481",
		canonical_url: "https://jobs.example.org/openings/481",
		apply_url: "https://jobs.example.org/openings/481/apply",
		alternate_urls: [],
	},
	job: {
		title: "Senior Python Backend Engineer",
		employer: "Example Works",
		hiring_organization: "Example Works",
		staffing_agency: "",
		department: "",
		team: "",
		job_family: "",
		seniority: "",
		employment_type: "Full-time",
		schedule: "",
		locations: ["Raleigh, NC"],
		work_mode: "Hybrid",
		attendance_days: "",
		time_zones: "",
		geographic_restrictions: "",
		relocation: "",
		travel: "",
		salary_text: "$150,000 per year",
		salary_min: 150000,
		salary_max: 150000,
		currency: "USD",
		pay_period: "year",
		equity_text: "",
		bonus_text: "",
		benefits_text: "",
		sponsorship_text: "H-1B transfers considered.",
		authorization_text: "",
		clearance_text: "",
		citizenship_text: "",
		date_posted: "2026-12-22",
		date_posted_raw: "2026-12-22",
		date_posted_basis: "structured",
		date_posted_uncertain: false,
		repost_text: "",
		valid_through: null,
		closed: false,
		full_text: "Build Python APIs with FastAPI and PostgreSQL.",
		sanitized_html: "<p>Build Python APIs with FastAPI and PostgreSQL.</p>",
	},
	extraction: {
		adapter: "generic-jobposting",
		adapter_version: "1",
		method: "json-ld+dom",
		complete: true,
		confidence: "high",
		warnings: [],
		evidence: {},
		timing_ms: { selection: 5, expansion: 0, extraction: 4 },
	},
};

describe("sanitizer and safe URL cleaning", () => {
	it("strips tracking and sensitive params while preserving job identity", () => {
		const warnings: string[] = [];
		const url = cleanSafeUrl(
			"https://user:pass@jobs.example.org/openings/481?gh_jid=999111&utm_source=board&token=secret123#access_token=abc",
			undefined,
			warnings,
		);
		expect(url).toBe("https://jobs.example.org/openings/481?gh_jid=999111");
		expect(warnings.some((w) => w.includes("credentials"))).toBe(true);
		expect(warnings.some((w) => w.includes("sensitive query"))).toBe(true);
		expect(warnings.some((w) => w.includes("fragment"))).toBe(true);
		expect(cleanSafeUrl("javascript:alert(1)")).toBe("");
		expect(cleanSafeUrl("data:text/html,<script>1</script>")).toBe("");
	});

	it("sanitizes untrusted HTML, strips active/network tags and preserves semantic content", () => {
		const warnings: string[] = [];
		const dirty = `
			<h2 onclick="alert(1)">Role — €140k / $160k</h2>
			<script>fetch('https://evil.example')</script>
			<img src="https://tracker.example/pixel.gif" onerror="evil()">
			<iframe src="https://evil.example/frame"></iframe>
			<form><input value="secret@example.com"></form>
			<table><thead><tr><th>Band</th><th>Pay</th></tr></thead><tbody><tr><td>L5</td><td>$160,000</td></tr></tbody></table>
			<p><a href="/benefits?utm_medium=email">Benefits</a> · <a href="javascript:void(0)">Unsafe</a> · <a href="mailto:jobs@example.org">Email</a></p>
		`;
		const clean = sanitizePostingHtml(dirty, "https://jobs.example.org/openings/481", warnings);
		expect(clean).toContain("<h2>Role — €140k / $160k</h2>");
		expect(clean).toContain("<table>");
		expect(clean).toContain('href="https://jobs.example.org/benefits"');
		expect(clean).toContain('href="mailto:jobs@example.org"');
		expect(clean).toContain("Unsafe");
		for (const bad of ["<script", "onclick", "onerror", "<img", "<iframe", "<form", "<input", "javascript:", "tracker.example"]) {
			expect(clean.toLowerCase()).not.toContain(bad);
		}
		expect(normalizePlainText("Line 1\r\n\r\n\r\n  Line 2  \u200b")).toBe("Line 1\n\nLine 2");
		expect(htmlFromPlainText("First <para>\nLine 2\n\nSecond")).toBe(
			"<p>First &lt;para&gt;<br>Line 2</p><p>Second</p>",
		);
	});
});

describe("hub client connection check and capture submission", () => {
	const permOk = async () => true;

	it("distinguishes every HEAD /api/v1/captures outcome", async () => {
		const okRes = await testHubConnection("https://hub.example.org:8139", "rqk_1234567890abcdef_secret", {
			hasOriginPermission: permOk,
			fetchImpl: vi.fn(async () =>
				new Response(null, {
					status: 204,
					headers: {
						"x-rolequarry-capture-protocol": "1",
						"x-rolequarry-capture-ready": "true",
						"x-rolequarry-max-payload-bytes": "1048576",
					},
				}),
			),
		});
		expect(okRes.ok).toBe(true);
		expect(okRes.status).toBe("ok");

		const revoked = await testHubConnection("https://hub.example.org:8139", "rqk_revoked_key_12345678", {
			hasOriginPermission: permOk,
			fetchImpl: vi.fn(async () =>
				new Response(null, { status: 401, headers: { "x-rolequarry-error-code": "auth_revoked" } }),
			),
		});
		expect(revoked.status).toBe("auth_revoked");

		const invalid = await testHubConnection("https://hub.example.org:8139", "rqk_bad_key_12345678", {
			hasOriginPermission: permOk,
			fetchImpl: vi.fn(async () => new Response(null, { status: 401 })),
		});
		expect(invalid.status).toBe("auth_invalid");

		const readOnly = await testHubConnection("https://hub.example.org:8139", "rqk_key_12345678901234", {
			hasOriginPermission: permOk,
			fetchImpl: vi.fn(async () => new Response(null, { status: 405 })),
		});
		expect(readOnly.status).toBe("read_only");

		const wrongEndpoint = await testHubConnection("https://hub.example.org:8139", "rqk_key_12345678901234", {
			hasOriginPermission: permOk,
			fetchImpl: vi.fn(async () => new Response("<html>Login</html>", { status: 200 })),
		});
		expect(wrongEndpoint.status).toBe("wrong_endpoint");

		const unavailable = await testHubConnection("https://hub.example.org:8139", "rqk_key_12345678901234", {
			hasOriginPermission: permOk,
			fetchImpl: vi.fn(async () => new Response(null, { status: 503 })),
		});
		expect(unavailable.status).toBe("server_unavailable");

		const noPerm = await testHubConnection("https://hub.example.org:8139", "rqk_key_12345678901234", {
			hasOriginPermission: async () => false,
		});
		expect(noPerm.status).toBe("permission_missing");

		const netErr = await testHubConnection("https://hub.example.org:8139", "rqk_key_12345678901234", {
			hasOriginPermission: permOk,
			fetchImpl: vi.fn(async () => {
				throw new TypeError("Failed to fetch");
			}),
		});
		expect(netErr.status).toBe("network_error");
	});

	it("validates receipts strictly and treats proxy HTML 200 or network loss as unconfirmed", async () => {
		const parsed = parseHubConfigUrl("https://hub.example.org:8139");
		expect(parsed.ok).toBe(true);
		if (!parsed.ok) return;

		const validReceipt = {
			schema_version: 1,
			request_id: SAMPLE_PAYLOAD.request_id,
			result: "saved",
			posting_id: "cap_12345678",
			version: 1,
			detail_path: "/jobs/cap_12345678/versions/1",
			assessment_state: "pending",
		};
		expect(validateReceipt(validReceipt, SAMPLE_PAYLOAD.request_id, parsed)?.detailUrl).toBe(
			"https://hub.example.org:8139/jobs/cap_12345678/versions/1",
		);
		expect(validateReceipt({ ...validReceipt, request_id: "wrong-id" }, SAMPLE_PAYLOAD.request_id, parsed)).toBeNull();
		expect(validateReceipt({ ...validReceipt, detail_path: "https://evil.example/x" }, SAMPLE_PAYLOAD.request_id, parsed)).toBeNull();

		const confirmed = await submitCapture("https://hub.example.org:8139", "rqk_key_12345678901234", SAMPLE_PAYLOAD, {
			hasOriginPermission: permOk,
			fetchImpl: vi.fn(async () =>
				new Response(JSON.stringify(validReceipt), {
					status: 201,
					headers: { "content-type": "application/json" },
				}),
			),
		});
		expect(confirmed.kind).toBe("confirmed");

		// Proxy HTML returning 200 MUST be treated as unconfirmed
		const html200 = await submitCapture("https://hub.example.org:8139", "rqk_key_12345678901234", SAMPLE_PAYLOAD, {
			hasOriginPermission: permOk,
			fetchImpl: vi.fn(async () =>
				new Response("<html>Sign in</html>", {
					status: 200,
					headers: { "content-type": "text/html" },
				}),
			),
		});
		expect(html200.kind).toBe("unconfirmed");

		// Network abort / redirect -> unconfirmed
		const dropped = await submitCapture("https://hub.example.org:8139", "rqk_key_12345678901234", SAMPLE_PAYLOAD, {
			hasOriginPermission: permOk,
			fetchImpl: vi.fn(async () => {
				throw new TypeError("NetworkError");
			}),
		});
		expect(dropped.kind).toBe("unconfirmed");

		// Structured 429 rate limit
		const limited = await submitCapture("https://hub.example.org:8139", "rqk_key_12345678901234", SAMPLE_PAYLOAD, {
			hasOriginPermission: permOk,
			fetchImpl: vi.fn(async () =>
				new Response(
					JSON.stringify({
						schema_version: 1,
						error: { code: "rate_limited", message: "Slow down", recovery: "Wait", retryable: true },
					}),
					{ status: 429, headers: { "content-type": "application/json", "retry-after": "15" } },
				),
			),
		});
		expect(limited.kind).toBe("rejected");
		if (limited.kind === "rejected") {
			expect(limited.retryAfterSeconds).toBe(15);
		}
	});
});
