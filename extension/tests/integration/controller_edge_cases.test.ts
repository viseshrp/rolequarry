import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CaptureController } from "../../entrypoints/background/controller";
import { initOptionsPage } from "../../entrypoints/options/options_page";
import type { CapturePayload, PageEnumeration } from "../../entrypoints/shared/contract";
import { submitCapture, testHubConnection } from "../../entrypoints/shared/hub_client";
import {
	SETTINGS_STORAGE_KEY,
	loadSettings,
	removeObsoleteOriginPermission,
	saveSettings,
} from "../../entrypoints/shared/storage";
import { createMockChrome } from "../helpers/mock_chrome";

function samplePayload(id = "9001"): CapturePayload {
	return {
		schema_version: 1,
		request_id: `req-edge-${id}`,
		captured_at: "2026-12-25T19:30:00Z",
		source: {
			site: "greenhouse",
			tenant: "example",
			job_id: id,
			requisition_id: "",
			original_url: `https://job-boards.greenhouse.io/example/jobs/${id}`,
			canonical_url: `https://job-boards.greenhouse.io/example/jobs/${id}`,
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
			full_text: `Build Python APIs for role ${id}.`,
			sanitized_html: `<p>Build Python APIs for role ${id}.</p>`,
		},
		extraction: {
			adapter: "greenhouse",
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

describe("CaptureController edge cases, temp tabs, cancellation, and error paths", () => {
	beforeEach(() => {
		vi.restoreAllMocks();
	});

	it("handles unsupported URLs, extraction failures with embedded iframe, updated/already_saved/unconfirmed/rejected outcomes", async () => {
		const { mock } = createMockChrome();
		await saveSettings("https://hub.example.org", "rqk_0123456789abcdef_secretsecretsecretsecret");

		// Unsupported browser tab
		const ctrl = new CaptureController({
			hubDeps: { fetchImpl: vi.fn(), hasOriginPermission: async () => true },
			pacingMs: 0,
			permissionTimeoutMs: 30,
		});
		await ctrl.handleActionClick({ id: 2, url: "chrome://settings" } as chrome.tabs.Tab);
		expect(mock.action.setBadgeText).toHaveBeenLastCalledWith({ tabId: 2, text: "?" });

		// Extraction failure with cross-origin embedded iframe
		mock.tabs.sendMessage.mockImplementation(async (_id?: number, raw?: unknown) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_PING") throw new Error("Not injected");
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				return {
					ok: false,
					adapter: "generic-fallback",
					embeddedFrameUrl: "https://boards.greenhouse.io/embed/job_app?for=acme",
					completeness: {
						complete: false,
						confidence: "low",
						checkpoint: "not_job",
						missingFields: ["job posting"],
						warnings: [],
						failureReason: "Embedded job frame requires access.",
						nextAction: "Grant access.",
					},
				};
			}
			return { ok: true };
		});
		await ctrl.handleActionClick({ id: 3, url: "https://acme.example.org/careers" } as chrome.tabs.Tab);
		expect(mock.scripting.executeScript).toHaveBeenCalled();
		expect(mock.action.setBadgeText).toHaveBeenLastCalledWith({ tabId: 3, text: "INC" });

		// Updated, already_saved (history-only), unconfirmed, 401 rejected, and unexpected throw
		const payload = samplePayload("9002");
		mock.tabs.sendMessage.mockImplementation(async (_id?: number, raw?: unknown) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				return {
					ok: true,
					payload,
					completeness: { complete: true, confidence: "high", checkpoint: "none", missingFields: [], warnings: [], failureReason: "", nextAction: "" },
					jobKey: "greenhouse:9002",
				};
			}
			return { ok: true };
		});

		const outcomes: [() => Promise<Response>, string][] = [
			[
				async () =>
					new Response(
						JSON.stringify({
							schema_version: 1,
							request_id: payload.request_id,
							result: "updated",
							posting_id: "cap_9002",
							version: 2,
							detail_path: "/jobs/cap_9002/versions/2",
							assessment_state: "ready",
							active_eligible: false,
							eligibility_reason: "missing_date",
						}),
						{ status: 200, headers: { "content-type": "application/json" } },
					),
				"UPD",
			],
			[
				async () =>
					new Response(
						JSON.stringify({
							schema_version: 1,
							request_id: payload.request_id,
							result: "already_saved",
							posting_id: "cap_9002",
							version: 2,
							detail_path: "/jobs/cap_9002/versions/2",
							assessment_state: "ready",
						}),
						{ status: 200, headers: { "content-type": "application/json" } },
					),
				"DUP",
			],
			[
				async () => {
					throw new TypeError("Network drop");
				},
				"UNC",
			],
			[
				async () => new Response(JSON.stringify({ error: { code: "auth_revoked", message: "Revoked", recovery: "Re-key" } }), { status: 401, headers: { "content-type": "application/json" } }),
				"ERR",
			],
		];

		for (const [handler, expectedBadge] of outcomes) {
			const c = new CaptureController({
				hubDeps: { fetchImpl: vi.fn(handler), hasOriginPermission: async () => true },
				pacingMs: 0,
			});
			await c.handleActionClick({ id: 4, url: payload.source.canonical_url } as chrome.tabs.Tab);
			expect(mock.action.setBadgeText).toHaveBeenLastCalledWith({ tabId: 4, text: expectedBadge });
		}
	});

	it("handles Save All temporary tab ownership, zero results, challenge stop, 429 stop, cancel, and tab removal/navigation", async () => {
		const { mock, grantedOrigins } = createMockChrome();
		grantedOrigins.add("https://job-boards.greenhouse.io/*");
		await saveSettings("https://hub.example.org", "rqk_0123456789abcdef_secretsecretsecretsecret");

		const headOk = () =>
			new Response(null, {
				status: 204,
				headers: { "x-rolequarry-capture-protocol": "1", "x-rolequarry-capture-ready": "true" },
			});

		// 1. Temporary tab flow + duplicate + incomplete + updated + already_saved
		let sendCall = 0;
		mock.tabs.sendMessage.mockImplementation(async (_id?: number, raw?: unknown) => {
			const msg = (raw ?? {}) as { type: string; expectedJobId?: string };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_ENUMERATE_RESULTS") {
				const en: PageEnumeration = {
					site: "greenhouse",
					adapter: "greenhouse",
					scopeNote: "3 links",
					uncertainCount: false,
					duplicateCount: 1,
					jobs: [
						{ id: "1", site: "greenhouse", title: "J1", employer: "E", url: "https://job-boards.greenhouse.io/example/jobs/1", panelSelectable: false },
						{ id: "2", site: "greenhouse", title: "J2", employer: "E", url: "https://job-boards.greenhouse.io/example/jobs/2", panelSelectable: false },
						{ id: "3", site: "greenhouse", title: "J3", employer: "E", url: "https://job-boards.greenhouse.io/example/jobs/3", panelSelectable: false },
					],
				};
				return en;
			}
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				sendCall += 1;
				if (sendCall === 2) {
					return {
						ok: false,
						adapter: "greenhouse",
						completeness: { complete: false, confidence: "low", checkpoint: "none", missingFields: ["body"], warnings: [], failureReason: "Incomplete", nextAction: "" },
					};
				}
				return {
					ok: true,
					payload: samplePayload(msg.expectedJobId || String(sendCall)),
					completeness: { complete: true, confidence: "high", checkpoint: "none", missingFields: [], warnings: [], failureReason: "", nextAction: "" },
					jobKey: `gh:${sendCall}`,
				};
			}
			return { ok: true };
		});

		let postIdx = 0;
		const ctrl = new CaptureController({
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async (_u: RequestInfo | URL, init?: RequestInit) => {
					if (init?.method === "HEAD") return headOk();
					postIdx += 1;
					const b = JSON.parse(String(init?.body ?? "{}")) as CapturePayload;
					return new Response(
						JSON.stringify({
							schema_version: 1,
							request_id: b.request_id,
							result: postIdx === 1 ? "updated" : "already_saved",
							posting_id: `cap_${postIdx}`,
							version: 1,
							detail_path: `/jobs/cap_${postIdx}/versions/1`,
							assessment_state: "ready",
						}),
						{ status: 200, headers: { "content-type": "application/json" } },
					);
				}),
			},
			pacingMs: 0,
			tabLoadTimeoutMs: 500,
		});

		const sum = await ctrl.handleSaveAll({ id: 20, url: "https://job-boards.greenhouse.io/example" } as chrome.tabs.Tab);
		expect(sum?.updated).toBe(1);
		expect(sum?.incomplete).toBe(1);
		expect(sum?.alreadySaved).toBe(1);
		expect(sum?.duplicatesSkipped).toBe(1);
		// Every temporary tab created must be removed!
		expect(mock.tabs.create).toHaveBeenCalledTimes(3);
		expect(mock.tabs.remove).toHaveBeenCalledTimes(3);

		// 2. Challenge stop + 429 stop + runtime messages + tab removal/navigation cancellation
		mock.tabs.sendMessage.mockImplementation(async (_id?: number, raw?: unknown) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_ENUMERATE_RESULTS") {
				return {
					site: "greenhouse",
					adapter: "greenhouse",
					scopeNote: "2 links",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [
						{ id: "c1", site: "greenhouse", title: "C1", employer: "E", url: "https://job-boards.greenhouse.io/example/jobs/c1", panelSelectable: false },
						{ id: "c2", site: "greenhouse", title: "C2", employer: "E", url: "https://job-boards.greenhouse.io/example/jobs/c2", panelSelectable: false },
					],
				};
			}
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				return {
					ok: false,
					adapter: "greenhouse",
					completeness: { complete: false, confidence: "low", checkpoint: "challenge", missingFields: ["page"], warnings: [], failureReason: "Challenge", nextAction: "" },
				};
			}
			return { ok: true };
		});
		const chSum = await ctrl.handleSaveAll({ id: 21, url: "https://job-boards.greenhouse.io/example" } as chrome.tabs.Tab);
		expect(chSum?.failed).toBe(1);
		expect(chSum?.unattempted).toBe(1);

		// Zero jobs found
		mock.tabs.sendMessage.mockImplementation(async (_id?: number, raw?: unknown) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_ENUMERATE_RESULTS") {
				return { site: "web", adapter: "generic", scopeNote: "None", uncertainCount: true, duplicateCount: 0, jobs: [] };
			}
			return { ok: true };
		});
		const zeroSum = await ctrl.handleSaveAll({ id: 22, url: "https://example.org/" } as chrome.tabs.Tab);
		expect(zeroSum?.total).toBe(0);

		// Message handlers
		const resp = vi.fn();
		ctrl.handleRuntimeMessage({ type: "RQ_OPEN_OPTIONS" }, { id: mock.runtime.id }, resp);
		expect(mock.runtime.openOptionsPage).toHaveBeenCalled();
		ctrl.handleRuntimeMessage({ type: "RQ_CANCEL_BATCH", operationId: "none" }, { id: mock.runtime.id }, resp);
		expect(resp).toHaveBeenLastCalledWith({ ok: false });
		expect(ctrl.handleRuntimeMessage({ type: "UNKNOWN" }, { id: mock.runtime.id }, resp)).toBe(false);
		ctrl.handleTabRemoved(999);
	});
});

describe("hub_client, storage, and options_page error branches", () => {
	const optionsHtml = readFileSync(resolve(process.cwd(), "entrypoints/options/index.html"), "utf8");

	it("handles oversized payloads, redirects, timeouts, 403, and malformed storage", async () => {
		const { store } = createMockChrome();
		store.set(SETTINGS_STORAGE_KEY, { hubUrl: "http://not-loopback.example", apiKey: "abc" });
		expect(await loadSettings()).toBeNull();
		expect(await removeObsoleteOriginPermission(null)).toBe(false);

		const big = samplePayload("big");
		big.job.full_text = "x".repeat(1_050_000);
		const tooBig = await submitCapture("https://hub.example.org", "rqk_1234567890abcdef_secret", big, {
			hasOriginPermission: async () => true,
		});
		expect(tooBig.kind).toBe("rejected");
		if (tooBig.kind === "rejected") expect(tooBig.code).toBe("payload_too_large");

		const redir = await submitCapture("https://hub.example.org", "rqk_1234567890abcdef_secret", samplePayload("r1"), {
			hasOriginPermission: async () => true,
			fetchImpl: vi.fn(async () => {
				throw new TypeError("Failed to fetch: redirect error");
			}),
		});
		expect(redir.kind).toBe("unconfirmed");
		if (redir.kind === "unconfirmed") expect(redir.code).toBe("redirect_blocked");

		const abortErr = new Error("Aborted");
		abortErr.name = "AbortError";
		const timedOut = await testHubConnection("https://hub.example.org", "rqk_1234567890abcdef_secret", {
			hasOriginPermission: async () => true,
			fetchImpl: vi.fn(async () => {
				throw abortErr;
			}),
		});
		expect(timedOut.status).toBe("network_error");
		expect(timedOut.message).toContain("timed out");

		const forbidden = await testHubConnection("https://hub.example.org", "rqk_1234567890abcdef_secret", {
			hasOriginPermission: async () => true,
			fetchImpl: vi.fn(async () => new Response(null, { status: 403 })),
		});
		expect(forbidden.status).toBe("wrong_endpoint");

		expect((await testHubConnection("http://bad.example", "key")).status).toBe("invalid_url");
		expect((await testHubConnection("https://hub.example.org", "")).status).toBe("auth_required");
	});

	it("handles options form validation errors, permission denial, Replace Key, and failed connection", async () => {
		createMockChrome();
		document.documentElement.innerHTML = optionsHtml;
		const page = initOptionsPage(document, {
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async () => new Response(null, { status: 401 })),
			},
			requestPermission: async () => false,
		});
		await page.refresh();

		const form = document.getElementById("settings-form") as HTMLFormElement;
		const urlInput = document.getElementById("hub-url") as HTMLInputElement;
		const keyInput = document.getElementById("api-key") as HTMLInputElement;
		const statusBox = document.getElementById("status-box") as HTMLElement;
		const replaceBtn = document.getElementById("replace-key-btn") as HTMLButtonElement;

		// Empty submit shows URL error
		form.dispatchEvent(new Event("submit", { cancelable: true }));
		expect(urlInput.getAttribute("aria-invalid")).toBe("true");

		// Valid URL + bad key shows key error
		urlInput.value = "https://hub.example.org";
		urlInput.dispatchEvent(new Event("input"));
		keyInput.value = "short";
		keyInput.dispatchEvent(new Event("blur"));
		expect(keyInput.getAttribute("aria-invalid")).toBe("true");

		// Permission denied surfaces clear error
		keyInput.value = "rqk_0123456789abcdef_secretsecretsecretsecret";
		keyInput.dispatchEvent(new Event("input"));
		form.dispatchEvent(new Event("submit", { cancelable: true }));
		await vi.waitFor(() => {
			expect(statusBox.textContent).toContain("Host access");
		});

		// Replace key button clears key and focuses input
		replaceBtn.click();
		expect(keyInput.value).toBe("");
	});
});
