import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CaptureController } from "../../entrypoints/background/controller";
import { initOptionsPage } from "../../entrypoints/options/options_page";
import {
	type CapturePayload,
	buildHubDetailUrl,
	generateRequestId,
	parseHubConfigUrl,
} from "../../entrypoints/shared/contract";
import { selectAdapter } from "../../entrypoints/shared/extract/adapters";
import {
	extractJobPostingSchemas,
	matchJobPostingSchema,
} from "../../entrypoints/shared/extract/jsonld";
import { runExtractionPipeline } from "../../entrypoints/shared/extract/pipeline";
import {
	submitCapture,
	testHubConnection,
	validateReceipt,
} from "../../entrypoints/shared/hub_client";
import {
	cleanSafeUrl,
	htmlFromPlainText,
	sanitizePostingHtml,
} from "../../entrypoints/shared/sanitize";
import {
	loadSettings,
	originsDiffer,
	removeObsoleteOriginPermission,
	saveSettings,
} from "../../entrypoints/shared/storage";
import { createMockChrome } from "../helpers/mock_chrome";

function makeCap(id: string): CapturePayload {
	return {
		schema_version: 1,
		request_id: `req-br-${id}-0001`,
		captured_at: "2026-12-25T19:30:00Z",
		source: {
			site: "linkedin",
			tenant: "",
			job_id: id,
			requisition_id: "",
			original_url: `https://www.linkedin.com/jobs/view/${id}`,
			canonical_url: `https://www.linkedin.com/jobs/view/${id}`,
			apply_url: "",
			alternate_urls: [],
		},
		job: {
			title: `Role ${id}`,
			employer: "Example Works",
			hiring_organization: "Example Works",
			staffing_agency: "",
			department: "",
			team: "",
			job_family: "",
			seniority: "",
			employment_type: "",
			schedule: "",
			locations: ["Raleigh, NC"],
			work_mode: "Hybrid",
			attendance_days: "",
			time_zones: "",
			geographic_restrictions: "",
			relocation: "",
			travel: "",
			salary_text: "",
			salary_min: null,
			salary_max: null,
			currency: "",
			pay_period: "",
			equity_text: "",
			bonus_text: "",
			benefits_text: "",
			sponsorship_text: "",
			authorization_text: "",
			clearance_text: "",
			citizenship_text: "",
			date_posted: "2026-12-24",
			date_posted_raw: "2026-12-24",
			date_posted_basis: "structured",
			date_posted_uncertain: false,
			repost_text: "",
			valid_through: null,
			closed: false,
			full_text: "Build Python APIs for distributed systems.",
			sanitized_html: "<p>Build Python APIs for distributed systems.</p>",
		},
		extraction: {
			adapter: "linkedin",
			adapter_version: "1",
			method: "dom",
			complete: true,
			confidence: "high",
			warnings: [],
			evidence: {},
			timing_ms: {},
		},
	};
}

describe("targeted branch coverage across controller, hub client, options, storage, sanitize, jsonld, and adapters", () => {
	beforeEach(() => {
		vi.restoreAllMocks();
	});

	it("exercises contract UUID fallback, storage edge cases, and sanitize edge cases", async () => {
		const origCrypto = globalThis.crypto;
		vi.stubGlobal("crypto", {
			getRandomValues: (arr: Uint8Array) => {
				for (let i = 0; i < arr.length; i += 1) arr[i] = i + 1;
				return arr;
			},
		});
		expect(generateRequestId()).toMatch(/^[0-9a-f-]{36}$/);
		vi.stubGlobal("crypto", origCrypto);

		const parsed = parseHubConfigUrl("https://hub.example.org/base");
		expect(parsed.ok).toBe(true);
		if (parsed.ok) {
			expect(buildHubDetailUrl(parsed, "/base/jobs/cap_1")).toBe("https://hub.example.org/base/jobs/cap_1");
			expect(buildHubDetailUrl(parsed, "")).toBeNull();
		}

		const { mock } = createMockChrome();
		expect(originsDiffer("https://hub.example.org", "not-a-url")).toBe(true);
		await saveSettings("https://hub.example.org:8139", "rqk_0123456789abcdef_secretsecretsecretsecret");
		expect(await removeObsoleteOriginPermission("https://hub.example.org:8139", "https://hub.example.org:9000")).toBe(false);
		mock.permissions.remove.mockRejectedValueOnce(new Error("fail"));
		expect(await removeObsoleteOriginPermission("https://hub.example.org:8139", "https://other.example.org")).toBe(false);
		expect(await removeObsoleteOriginPermission("not-a-url", "https://other.example.org")).toBe(false);

		expect(cleanSafeUrl("")).toBe("");
		expect(cleanSafeUrl("https://\u0001bad.example")).toBe("");
		expect(cleanSafeUrl("not-a-url")).toBe("");
		expect(sanitizePostingHtml("")).toBe("");
		expect(sanitizePostingHtml('<a href="mailto:bad-email">Mail</a>')).toBe("Mail");
		expect(htmlFromPlainText("   ")).toBe("");
		expect(await loadSettings()).not.toBeNull();
	});

	it("exercises hub_client default permission check, validateReceipt rejections, and submitCapture error branches", async () => {
		createMockChrome();
		const parsed = parseHubConfigUrl("https://hub.example.org");
		expect(parsed.ok).toBe(true);
		if (!parsed.ok) return;

		const base = {
			schema_version: 1,
			request_id: "req-1",
			result: "saved",
			posting_id: "cap_1234",
			version: 1,
			detail_path: "/jobs/cap_1234/versions/1",
			assessment_state: "ready",
		};
		expect(validateReceipt(null, "req-1", parsed)).toBeNull();
		expect(validateReceipt({ ...base, schema_version: 2 }, "req-1", parsed)).toBeNull();
		expect(validateReceipt({ ...base, result: "other" }, "req-1", parsed)).toBeNull();
		expect(validateReceipt({ ...base, posting_id: "bad!" }, "req-1", parsed)).toBeNull();
		expect(validateReceipt({ ...base, version: 0 }, "req-1", parsed)).toBeNull();
		expect(validateReceipt({ ...base, detail_path: 42 }, "req-1", parsed)).toBeNull();
		expect(validateReceipt({ ...base, assessment_state: "bogus" }, "req-1", parsed)).toBeNull();

		// Default chrome.permissions.contains path
		const headRes = await testHubConnection("https://hub.example.org", "rqk_1234567890abcdef_secret", {
			fetchImpl: vi.fn(async () =>
				new Response(null, {
					status: 204,
					headers: { "x-rolequarry-capture-protocol": "1", "x-rolequarry-capture-ready": "true" },
				}),
			),
		});
		expect(headRes.ok).toBe(true);

		const badUrlSub = await submitCapture("http://insecure.example", "key", makeCap("1"));
		expect(badUrlSub.kind).toBe("rejected");
		const noPermSub = await submitCapture("https://hub.example.org", "rqk_1234567890abcdef_secret", makeCap("1"), {
			hasOriginPermission: async () => false,
		});
		expect(noPermSub.kind).toBe("rejected");

		const abortErr = new Error("aborted");
		abortErr.name = "AbortError";
		const timeoutSub = await submitCapture("https://hub.example.org", "rqk_1234567890abcdef_secret", makeCap("1"), {
			hasOriginPermission: async () => true,
			fetchImpl: vi.fn(async () => {
				throw abortErr;
			}),
		});
		expect(timeoutSub.kind).toBe("unconfirmed");
		if (timeoutSub.kind === "unconfirmed") expect(timeoutSub.code).toBe("timeout");

		const plainErrSub = await submitCapture("https://hub.example.org", "rqk_1234567890abcdef_secret", makeCap("1"), {
			hasOriginPermission: async () => true,
			fetchImpl: vi.fn(async () => new Response("server down", { status: 500 })),
		});
		expect(plainErrSub.kind).toBe("rejected");
		if (plainErrSub.kind === "rejected") expect(plainErrSub.retryable).toBe(true);

		const badJsonSub = await submitCapture("https://hub.example.org", "rqk_1234567890abcdef_secret", makeCap("1"), {
			hasOriginPermission: async () => true,
			fetchImpl: vi.fn(async () => new Response("{bad", { status: 400, headers: { "content-type": "application/json" } })),
		});
		expect(badJsonSub.kind).toBe("rejected");
	});

	it("exercises CaptureController cancellation, navigation abort, 429/401/incomplete/error stops, and tab close during Save All", async () => {
		const { mock, store, onRemoved } = createMockChrome();

		// Unconfigured Save All opens options
		store.clear();
		const uncfgCtrl = new CaptureController();
		expect(await uncfgCtrl.handleSaveAll({ id: 1, url: "https://jobs.example.org" } as chrome.tabs.Tab)).toBeNull();
		expect(await uncfgCtrl.handleSaveAll({ id: undefined, url: "https://jobs.example.org" } as chrome.tabs.Tab)).toBeNull();
		await uncfgCtrl.handleActionClick({ id: undefined } as chrome.tabs.Tab);

		await saveSettings("https://hub.example.org", "rqk_0123456789abcdef_secretsecretsecretsecret");
		expect(await uncfgCtrl.handleSaveAll({ id: 1, url: "chrome://extensions" } as chrome.tabs.Tab)).toBeNull();

		// Exception during single click
		mock.tabs.sendMessage.mockRejectedValue(new Error("ping fail"));
		mock.scripting.executeScript.mockRejectedValue(new Error("Cannot access tab"));
		await uncfgCtrl.handleActionClick({ id: 9, url: "https://jobs.example.org/9" } as chrome.tabs.Tab);
		expect(mock.action.setBadgeText).toHaveBeenLastCalledWith({ tabId: 9, text: "ERR" });
		mock.scripting.executeScript.mockResolvedValue([]);

		// Save All: 429 Retry-After stop, 401 stop, 422 incomplete, permission missing on temp tab, cancel mid-batch, source tab nav & close
		const headOk = () =>
			new Response(null, {
				status: 204,
				headers: { "x-rolequarry-capture-protocol": "1", "x-rolequarry-capture-ready": "true" },
			});
		const twoJobs = {
			site: "greenhouse",
			adapter: "greenhouse",
			scopeNote: "2 jobs",
			uncertainCount: false,
			duplicateCount: 0,
			jobs: [
				{ id: "1", site: "greenhouse", title: "J1", employer: "E", url: "https://boards.greenhouse.io/acme/jobs/1", panelSelectable: false },
				{ id: "2", site: "greenhouse", title: "J2", employer: "E", url: "https://boards.greenhouse.io/acme/jobs/2", panelSelectable: false },
			],
		};

		// Missing permission on temp tab origin stops batch cleanly
		mock.tabs.sendMessage.mockImplementation(async (_id?: number, raw?: unknown) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_ENUMERATE_RESULTS") return twoJobs;
			return { ok: true };
		});
		const permCtrl = new CaptureController({
			hubDeps: { hasOriginPermission: async () => true, fetchImpl: vi.fn(async () => headOk()) },
			pacingMs: 0,
			permissionTimeoutMs: 30,
		});
		const permSum = await permCtrl.handleSaveAll({ id: 30, url: "https://boards.greenhouse.io/acme" } as chrome.tabs.Tab);
		expect(permSum?.stopReason).toContain("Cancelled at host permission prompt");
		expect(permSum?.unattempted).toBe(2);

		// 429 Retry-After stops batch
		mock.permissions.contains.mockResolvedValue(true);
		mock.tabs.sendMessage.mockImplementation(async (_id?: number, raw?: unknown) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_ENUMERATE_RESULTS") return twoJobs;
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				return {
					ok: true,
					payload: makeCap("1"),
					completeness: { complete: true, confidence: "high", checkpoint: "none", missingFields: [], warnings: [], failureReason: "", nextAction: "" },
					jobKey: "gh:1",
				};
			}
			return { ok: true };
		});
		const rateCtrl = new CaptureController({
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async (_u: RequestInfo | URL, init?: RequestInit) => {
					if (init?.method === "HEAD") return headOk();
					return new Response(
						JSON.stringify({ error: { code: "rate_limited", message: "Too fast", recovery: "Wait", retryable: true } }),
						{ status: 429, headers: { "content-type": "application/json", "retry-after": "10" } },
					);
				}),
			},
			pacingMs: 0,
		});
		const rateSum = await rateCtrl.handleSaveAll({ id: 31, url: "https://boards.greenhouse.io/acme" } as chrome.tabs.Tab);
		expect(rateSum?.stopReason).toContain("Retry-After");

		// 401 mid-batch stops batch; 422 incomplete increments incomplete and continues; nav/cancel stops batch
		let step = 0;
		const navCtrl = new CaptureController({
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async (_u: RequestInfo | URL, init?: RequestInit) => {
					if (init?.method === "HEAD") return headOk();
					step += 1;
					if (step === 1) {
						// Trigger source tab navigation away mid-batch!
						navCtrl.handleTabUpdated(32, { url: "https://other.example.org/elsewhere" });
						return new Response(
							JSON.stringify({ error: { code: "incomplete_capture", message: "Incomplete", recovery: "Retry", retryable: false } }),
							{ status: 422, headers: { "content-type": "application/json" } },
						);
					}
					return new Response(null, { status: 401 });
				}),
			},
			pacingMs: 0,
		});
		const navSum = await navCtrl.handleSaveAll({ id: 32, url: "https://boards.greenhouse.io/acme" } as chrome.tabs.Tab);
		expect(navSum?.cancelled).toBe(true);
		expect(navSum?.incomplete).toBe(1);
		expect(navSum?.unattempted).toBe(1);

		// Source tab closed mid-batch & temp tab closed mid-load
		const closeCtrl = new CaptureController({
			hubDeps: { hasOriginPermission: async () => true, fetchImpl: vi.fn(async () => headOk()) },
			pacingMs: 0,
		});
		mock.tabs.create.mockImplementationOnce(async () => {
			const id = 777;
			setTimeout(() => {
				closeCtrl.handleTabRemoved(33);
				onRemoved.emit(id);
			}, 2);
			return { id, url: "https://boards.greenhouse.io/acme/jobs/1" } as chrome.tabs.Tab;
		});
		const closeSum = await closeCtrl.handleSaveAll({ id: 33, url: "https://boards.greenhouse.io/acme" } as chrome.tabs.Tab);
		expect(closeSum?.cancelled).toBe(true);
	});

	it("exercises Options page default permission request, origin-change key guard, and failed test connection", async () => {
		createMockChrome();
		await saveSettings("https://hub.example.org", "rqk_0123456789abcdef_secretsecretsecretsecret");
		document.documentElement.innerHTML = readFileSync(
			resolve(process.cwd(), "entrypoints/options/index.html"),
			"utf8",
		);
		const page = initOptionsPage(document, {
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async () => new Response(null, { status: 401 })),
			},
		});
		await page.refresh();

		const urlInput = document.getElementById("hub-url") as HTMLInputElement;
		const keyInput = document.getElementById("api-key") as HTMLInputElement;
		const form = document.getElementById("settings-form") as HTMLFormElement;
		const statusBox = document.getElementById("status-box") as HTMLElement;

		// Submit with origin changed WITHOUT dirtying key -> requires fresh key!
		urlInput.value = "https://new-hub.example.org";
		form.dispatchEvent(new Event("submit", { cancelable: true }));
		expect(keyInput.getAttribute("aria-invalid")).toBe("true");

		// Enter fresh key -> default chrome.permissions.request runs -> HEAD returns 401 -> shows error
		keyInput.value = "rqk_fedcba9876543210_newsecretnewsecretnewsecret";
		keyInput.dispatchEvent(new Event("input"));
		form.dispatchEvent(new Event("submit", { cancelable: true }));
		await vi.waitFor(() => {
			expect(statusBox.textContent).toContain("rejected this save-only key");
		});
	});

	it("exercises remaining JSON-LD, pipeline, and adapter branches", async () => {
		const parser = new DOMParser();
		const d = parser.parseFromString(
			`<!doctype html><html><head>
				<script type="application/ld+json">${JSON.stringify({
					"@type": "JobPosting",
					title: "Remote Staff Engineer",
					hiringOrganization: { name: "Cloud Co" },
					jobLocationType: "TELECOMMUTE",
					baseSalary: { currency: "EUR", value: { minValue: 90000, maxValue: 120000, unitText: "ANNUAL" } },
					datePosted: "invalid-date",
					validThrough: "2027-02-01",
					employmentType: ["FULL_TIME", "CONTRACT"],
					occupationalCategory: "Engineering",
					description: "<p>Build Python APIs, FastAPI services, and PostgreSQL pipelines. 2 days per week in office in Raleigh, NC.</p>",
				})}</script>
			</head><body>
				<main>
					<h1>Remote Staff Engineer</h1>
					<p>On-site · 2 days per week in office · Reposted 1 week ago</p>
					<p>Short text</p>
				</main>
			</body></html>`,
			"text/html",
		);
		const schemas = extractJobPostingSchemas(d, "https://cloud.example.org/jobs/1");
		expect(schemas).toHaveLength(1);
		expect(matchJobPostingSchema([], {}).matched).toBeNull();

		const res = await runExtractionPipeline(d, "https://cloud.example.org/jobs/1", {
			now: new Date("2026-12-25T19:30:00Z"),
			maxExpandWaitMs: 10,
		});
		expect(res.ok).toBe(true);
		if (res.ok) {
			// Contradiction between page ("On-site") and schema ("Remote") recorded as warning!
			expect(res.payload.extraction.warnings.some((w) => w.includes("Work mode differs"))).toBe(true);
			expect(res.payload.job.attendance_days).toContain("2 days per week");
		}

		// Loading spinner wait path
		const spinDoc = parser.parseFromString(
			`<html><body><main><div aria-busy="true">Loading</div><h1>Job</h1></main></body></html>`,
			"text/html",
		);
		const spinRes = await runExtractionPipeline(spinDoc, "https://jobs.example.org/jobs/spin", {
			maxExpandWaitMs: 25,
		});
		expect(spinRes.ok).toBe(false);

		// Empty adapter enumeration branches
		const emptyDoc = parser.parseFromString("<html><body></body></html>", "text/html");
		for (const u of [
			"https://www.linkedin.com/jobs/search/",
			"https://www.indeed.com/jobs?q=python",
			"https://www.glassdoor.com/Job/index.htm",
			"https://acme.taleo.net/careersection/ex/jobdetail.ftl",
		]) {
			const ad = selectAdapter(new URL(u), emptyDoc);
			ad.inspect({ doc: emptyDoc, url: new URL(u) });
			ad.enumerateResults?.({ doc: emptyDoc, url: new URL(u) });
		}
	});
});
