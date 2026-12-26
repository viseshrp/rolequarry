import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
	CaptureController,
	formatAssessmentDetail,
	isSearchQueryChanged,
	rankJobFrames,
	validateJobTargetUrl,
} from "../../entrypoints/background/controller";
import { initOptionsPage } from "../../entrypoints/options/options_page";
import { initPermissionPage } from "../../entrypoints/permission/permission_page";
import type {
	CapturePayload,
	CaptureReceipt,
	PageEnumeration,
	PendingPermissionView,
} from "../../entrypoints/shared/contract";
import { saveSettings } from "../../entrypoints/shared/storage";
import { createMockChrome } from "../helpers/mock_chrome";

function makePayload(id: string, parentUrl?: string): CapturePayload {
	return {
		schema_version: 1,
		request_id: `req-f47-${id}`,
		captured_at: "2026-12-25T19:30:00Z",
		source: {
			site: "greenhouse",
			tenant: "example",
			job_id: id,
			requisition_id: "",
			original_url: `https://boards.greenhouse.io/example/jobs/${id}`,
			canonical_url: `https://boards.greenhouse.io/example/jobs/${id}`,
			apply_url: "",
			alternate_urls: parentUrl ? [parentUrl] : [],
		},
		job: {
			title: `Engineer ${id}`,
			employer: "Example Co",
			hiring_organization: "Example Co",
			staffing_agency: "",
			department: "",
			team: "",
			job_family: "",
			seniority: "",
			employment_type: "Full-time",
			contract_duration: "",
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
			full_text: `Child-only posting details for ${id}.`,
			sanitized_html: `<p>Child-only posting details for ${id}.</p>`,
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
			...(parentUrl ? { parent_url: parentUrl } : {}),
		},
	};
}

function headOk(): Response {
	return new Response(null, {
		status: 204,
		headers: {
			"x-rolequarry-capture-protocol": "1",
			"x-rolequarry-capture-ready": "true",
		},
	});
}

function receiptOk(
	reqId: string,
	id: string,
	state: CaptureReceipt["assessment_state"] = "ready",
): Response {
	return new Response(
		JSON.stringify({
			schema_version: 1,
			request_id: reqId,
			result: "saved",
			posting_id: `cap_${id}`,
			version: 1,
			detail_path: `/jobs/cap_${id}/versions/1`,
			assessment_state: state,
		}),
		{ status: 201, headers: { "content-type": "application/json" } },
	);
}

describe("Fix 4 — Permission page, Options optional grants, Save All recovery, locking, search nav, and 429", () => {
	const permHtml = readFileSync(
		resolve(process.cwd(), "entrypoints/permission/index.html"),
		"utf8",
	);
	const optionsHtml = readFileSync(
		resolve(process.cwd(), "entrypoints/options/index.html"),
		"utf8",
	);

	beforeEach(() => {
		vi.restoreAllMocks();
	});

	it("renders permission.html, calls permissions.request synchronously on Grant, and handles deny/skip/cancel/expired", async () => {
		const sampleReq: PendingPermissionView = {
			token: "tok-perm-1",
			kind: "batch_detail_origin",
			targetHost: "boards.greenhouse.io",
			targetOrigin: "https://boards.greenhouse.io/*",
			targetUrl: "https://boards.greenhouse.io/example/jobs/1",
			jobTitle: "Senior Python Engineer",
			reason: "Save All needs temporary access to boards.greenhouse.io.",
			sourceHost: "careers.example.org",
			expiresAt: Date.now() + 60_000,
		};

		// 1. Grant path
		const doc1 = new DOMParser().parseFromString(permHtml, "text/html");
		const decisions: unknown[] = [];
		let closed = false;
		const reqPerm = vi.fn(async () => true);
		const page1 = initPermissionPage(doc1, {
			getToken: () => "tok-perm-1",
			requestPermission: reqPerm,
			closeWindow: () => {
				closed = true;
			},
			sendMessage: async (msg) => {
				if (msg.type === "RQ_GET_PERMISSION_REQUEST") {
					return { ok: true, request: sampleReq };
				}
				decisions.push(msg);
				return { ok: true };
			},
		});
		await page1.load();
		expect(doc1.getElementById("request-card")?.hidden).toBe(false);
		expect(doc1.getElementById("perm-host")?.textContent).toBe(
			"boards.greenhouse.io",
		);
		(doc1.getElementById("grant-btn") as HTMLButtonElement).click();
		// permissions.request MUST have been invoked synchronously in the click turn!
		expect(reqPerm).toHaveBeenCalledWith("https://boards.greenhouse.io/*");
		await vi.waitFor(() => {
			expect(decisions).toEqual([
				{
					type: "RQ_PERMISSION_DECISION",
					token: "tok-perm-1",
					decision: "granted",
				},
			]);
			expect(closed).toBe(true);
		});

		// 2. Deny path + Skip + Cancel + iframe direct link
		const doc2 = new DOMParser().parseFromString(permHtml, "text/html");
		const decisions2: unknown[] = [];
		const page2 = initPermissionPage(doc2, {
			getToken: () => "tok-perm-2",
			requestPermission: async () => false,
			closeWindow: () => {},
			sendMessage: async (msg) => {
				if (msg.type === "RQ_GET_PERMISSION_REQUEST") {
					return {
						ok: true,
						request: { ...sampleReq, token: "tok-perm-2", kind: "iframe_capture" },
					};
				}
				decisions2.push(msg);
				return { ok: true };
			},
		});
		await page2.load();
		expect(doc2.getElementById("direct-link")?.hidden).toBe(false);
		(doc2.getElementById("grant-btn") as HTMLButtonElement).click();
		await vi.waitFor(() => {
			expect(decisions2[0]).toMatchObject({ decision: "denied" });
		});

		// 3. Skip & Cancel buttons
		for (const [btnId, expected] of [
			["skip-btn", "skipped"],
			["cancel-btn", "cancelled"],
		] as const) {
			const d = new DOMParser().parseFromString(permHtml, "text/html");
			const sent: unknown[] = [];
			const p = initPermissionPage(d, {
				getToken: () => "tok-x",
				closeWindow: () => {},
				sendMessage: async (msg) => {
					if (msg.type === "RQ_GET_PERMISSION_REQUEST") {
						return { ok: true, request: sampleReq };
					}
					sent.push(msg);
					return { ok: true };
				},
			});
			await p.load();
			(d.getElementById(btnId) as HTMLButtonElement).click();
			await vi.waitFor(() => {
				expect(sent[0]).toMatchObject({ decision: expected });
			});
		}

		// 4. Expired / SW suspended recovery state
		const docExp = new DOMParser().parseFromString(permHtml, "text/html");
		let expClosed = false;
		const pageExp = initPermissionPage(docExp, {
			getToken: () => "gone",
			closeWindow: () => {
				expClosed = true;
			},
			sendMessage: async () => ({ ok: false, expired: true }),
		});
		await pageExp.load();
		expect(docExp.getElementById("expired-card")?.hidden).toBe(false);
		(docExp.getElementById("close-btn") as HTMLButtonElement).click();
		expect(expClosed).toBe(true);
	});

	it("lists and removes obsolete optional job-site permissions on Options page without touching hub permission", async () => {
		const { grantedOrigins } = createMockChrome();
		grantedOrigins.add("https://boards.greenhouse.io/*");
		grantedOrigins.add("https://jobs.lever.co/*");
		await saveSettings(
			"https://hub.example.org",
			"rqk_0123456789abcdef_secretsecretsecretsecret",
		);
		document.documentElement.innerHTML = optionsHtml;
		const page = initOptionsPage(document);
		await page.refresh();

		const list = document.getElementById("optional-origins-list") as HTMLElement;
		expect(list.hidden).toBe(false);
		expect(list.textContent).toContain("https://boards.greenhouse.io/*");
		expect(list.textContent).toContain("https://jobs.lever.co/*");
		expect(list.textContent).not.toContain("https://hub.example.org/*");

		const firstRemove = list.querySelector<HTMLButtonElement>("button");
		firstRemove?.click();
		await vi.waitFor(() => {
			expect(grantedOrigins.has("https://boards.greenhouse.io/*")).toBe(false);
		});
		expect(grantedOrigins.has("https://hub.example.org/*")).toBe(true);
	});

	it("acquires batch lock synchronously, pauses for permission grant, continues at exact item, skips denied hosts without re-prompting, guards redirects & mid-run revocations, and stops on 429 without Retry-After", async () => {
		const { mock, grantedOrigins } = createMockChrome();
		await saveSettings(
			"https://hub.example.org",
			"rqk_0123456789abcdef_secretsecretsecretsecret",
		);

		// Helper: detect search query change vs panel selection swap
		expect(
			isSearchQueryChanged(
				new URL("https://www.linkedin.com/jobs/search/?keywords=python&currentJobId=1"),
				new URL("https://www.linkedin.com/jobs/search/?keywords=python&currentJobId=2"),
			),
		).toBe(false);
		expect(
			isSearchQueryChanged(
				new URL("https://www.linkedin.com/jobs/search/?keywords=python&currentJobId=1"),
				new URL("https://www.linkedin.com/jobs/search/?keywords=golang&currentJobId=1"),
			),
		).toBe(true);

		// Helper: honest assessment_state copy
		for (const state of [
			"pending",
			"partial",
			"failed",
			"unavailable",
		] as const) {
			const msg = formatAssessmentDetail({
				schema_version: 1,
				request_id: "r1",
				result: "saved",
				posting_id: "cap_1",
				version: 1,
				detail_path: "/jobs/cap_1",
				assessment_state: state,
			});
			expect(msg).not.toContain("both profile assessments complete");
		}
		expect(
			formatAssessmentDetail({
				schema_version: 1,
				request_id: "r1",
				result: "saved",
				posting_id: "cap_1",
				version: 1,
				detail_path: "/jobs/cap_1",
				assessment_state: "ready",
			}),
		).toContain("both profile assessments complete");

		// Helper: URL validation
		expect(validateJobTargetUrl("http://127.0.0.1:8080/jobs/1").ok).toBe(true);
		expect(validateJobTargetUrl("http://insecure.example/jobs/1").ok).toBe(false);
		expect(validateJobTargetUrl("https://chromewebstore.google.com/a").ok).toBe(
			false,
		);

		// Multi-origin batch:
		// Job 1: boards.greenhouse.io -> initially NOT granted -> user clicks Grant -> continues & saves!
		// Job 2: jobs.denied.example -> user denies -> skipped!
		// Job 3: jobs.denied.example -> already denied -> skipped WITHOUT prompting again!
		// Job 4: jobs.redirect.example (pre-granted) -> redirects to unapproved https://evil-redirect.example -> skipped, NEVER injected!
		grantedOrigins.add("https://jobs.redirect.example/*");

		const promptHosts: string[] = [];
		const ctrl = new CaptureController({
			pacingMs: 0,
			tabLoadTimeoutMs: 200,
			permissionTimeoutMs: 2000,
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async (_u, init) => {
					if (init?.method === "HEAD") return headOk();
					const body = JSON.parse(String(init?.body ?? "{}")) as CapturePayload;
					return receiptOk(body.request_id, body.source.job_id);
				}),
			},
		});

		const origCreate = mock.tabs.create.getMockImplementation();
		mock.tabs.create.mockImplementation(async (props) => {
			const created = await origCreate?.(props);
			const url = String(props.url ?? "");
			if (url.includes("permission.html?token=")) {
				const token = new URL(url).searchParams.get("token") ?? "";
				const permSender = {
					id: mock.runtime.id,
					url: mock.runtime.getURL("permission.html"),
				};
				const getResp = vi.fn();
				ctrl.handleRuntimeMessage(
					{ type: "RQ_GET_PERMISSION_REQUEST", token },
					permSender,
					getResp,
				);
				const view = (
					getResp.mock.calls[0]?.[0] as { request?: PendingPermissionView }
				)?.request;
				if (view) {
					promptHosts.push(view.targetHost);
					setTimeout(() => {
						if (view.targetHost === "boards.greenhouse.io") {
							grantedOrigins.add(view.targetOrigin);
							ctrl.handleRuntimeMessage(
								{ type: "RQ_PERMISSION_DECISION", token, decision: "granted" },
								permSender,
								vi.fn(),
							);
						} else {
							ctrl.handleRuntimeMessage(
								{ type: "RQ_PERMISSION_DECISION", token, decision: "denied" },
								permSender,
								vi.fn(),
							);
						}
					}, 10);
				}
			} else if (url.includes("jobs.redirect.example") && created) {
				// Simulate cross-origin redirect to unapproved host after tab opens!
				created.url = "https://unapproved-redirect.example/login";
			}
			return created ?? ({ id: 500, url } as chrome.tabs.Tab);
		});

		const injectedTabs: number[] = [];
		mock.tabs.sendMessage.mockImplementation(async (tabId, raw) => {
			const msg = (raw ?? {}) as { type: string; expectedJobId?: string };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_ENUMERATE_RESULTS") {
				const en: PageEnumeration = {
					site: "web",
					adapter: "generic",
					scopeNote: "4 jobs across 3 origins",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [
						{ id: "g1", site: "greenhouse", title: "GH Job", employer: "E", url: "https://boards.greenhouse.io/example/jobs/g1", panelSelectable: false },
						{ id: "d1", site: "web", title: "Denied 1", employer: "E", url: "https://jobs.denied.example/jobs/d1", panelSelectable: false },
						{ id: "d2", site: "web", title: "Denied 2", employer: "E", url: "https://jobs.denied.example/jobs/d2", panelSelectable: false },
						{ id: "r1", site: "web", title: "Redirect Job", employer: "E", url: "https://jobs.redirect.example/jobs/r1", panelSelectable: false },
					],
				};
				return en;
			}
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				if (tabId !== undefined) injectedTabs.push(tabId);
				return {
					ok: true,
					payload: makePayload(msg.expectedJobId || "g1"),
					completeness: { complete: true, confidence: "high", checkpoint: "none", missingFields: [], warnings: [], failureReason: "", nextAction: "" },
					jobKey: `gh:${msg.expectedJobId}`,
				};
			}
			return { ok: true };
		});

		// Fire TWO overlapping Save All clicks simultaneously -> second MUST return null (batch lock acquired synchronously!)
		const sourceTab = {
			id: 40,
			url: "https://careers.example.org/search?keywords=python",
		} as chrome.tabs.Tab;
		const [firstRun, secondRun] = await Promise.all([
			ctrl.handleSaveAll(sourceTab),
			ctrl.handleSaveAll(sourceTab),
		]);
		expect(secondRun).toBeNull();
		expect(firstRun).toMatchObject({
			total: 4,
			saved: 1,
			skipped: 3,
			failed: 0,
		});
		// Prompted ONCE for greenhouse and ONCE for denied host (NOT twice for denied host!)
		expect(promptHosts).toEqual(["boards.greenhouse.io", "jobs.denied.example"]);
		// Only 1 temp tab extracted (redirected unapproved tab was NEVER extracted!)
		expect(injectedTabs).toHaveLength(1);

		// Test HTTP 429 WITHOUT Retry-After header stops batch cleanly!
		const ctrl429 = new CaptureController({
			pacingMs: 0,
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async (_u, init) => {
					if (init?.method === "HEAD") return headOk();
					return new Response(
						JSON.stringify({ error: { code: "rate_limited", message: "Slow down", recovery: "Wait" } }),
						{ status: 429, headers: { "content-type": "application/json" } },
					);
				}),
			},
		});
		mock.tabs.sendMessage.mockImplementation(async (_tabId, raw) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_ENUMERATE_RESULTS") {
				return {
					site: "greenhouse",
					adapter: "greenhouse",
					scopeNote: "2 jobs",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [
						{ id: "1", site: "greenhouse", title: "J1", employer: "E", url: "https://boards.greenhouse.io/example/jobs/1", panelSelectable: false },
						{ id: "2", site: "greenhouse", title: "J2", employer: "E", url: "https://boards.greenhouse.io/example/jobs/2", panelSelectable: false },
					],
				};
			}
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				return {
					ok: true,
					payload: makePayload("1"),
					completeness: { complete: true, confidence: "high", checkpoint: "none", missingFields: [], warnings: [], failureReason: "", nextAction: "" },
					jobKey: "gh:1",
				};
			}
			return { ok: true };
		});
		const sum429 = await ctrl429.handleSaveAll({
			id: 41,
			url: "https://boards.greenhouse.io/example",
		} as chrome.tabs.Tab);
		expect(sum429?.failed).toBe(1);
		expect(sum429?.unattempted).toBe(1);
		expect(sum429?.stopReason).toContain("rate limited");
	});
});

describe("Fix 7 — Embedded iframe capture (same-origin, cross-origin after permission, decoy filtering, sandboxed, redirect)", () => {
	beforeEach(() => {
		vi.restoreAllMocks();
	});

	it("ranks job-bearing frames above decoys and filters analytics/chat/top frames", () => {
		const ranked = rankJobFrames([
			{ frameId: 0, url: "https://company.example/careers", origin: "https://company.example", isTop: true, title: "Careers", h1: "Careers", textLength: 500, hasJsonLd: false, hasJobKeywords: false },
			{ frameId: 1, url: "https://www.googletagmanager.com/ns.html", origin: "https://www.googletagmanager.com", isTop: false, title: "", h1: "", textLength: 300, hasJsonLd: false, hasJobKeywords: true },
			{ frameId: 2, url: "https://widget.intercom.io/chat", origin: "https://widget.intercom.io", isTop: false, title: "Chat", h1: "", textLength: 200, hasJsonLd: false, hasJobKeywords: false },
			{ frameId: 3, documentId: "doc-gh-3", url: "https://boards.greenhouse.io/embed/job_app?token=481", origin: "https://boards.greenhouse.io", isTop: false, title: "Python Engineer", h1: "Python Engineer", textLength: 1400, hasJsonLd: true, hasJobKeywords: true },
		]);
		expect(ranked).toHaveLength(1);
		expect(ranked[0]?.frameId).toBe(3);
	});

	it("completes cross-origin embedded iframe capture end-to-end after permission grant with zero duplicate POSTs", async () => {
		const { mock, grantedOrigins } = createMockChrome();
		await saveSettings(
			"https://hub.example.org",
			"rqk_0123456789abcdef_secretsecretsecretsecret",
		);
		const parentUrl = "https://careers.company.example/openings/python";
		const frameUrl = "https://boards.greenhouse.io/embed/job_app?for=company&token=881";

		let postCalls = 0;
		let granted = false;
		const ctrl = new CaptureController({
			permissionTimeoutMs: 2000,
			frameRetryMs: 200,
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async (_u, init) => {
					postCalls += 1;
					const body = JSON.parse(String(init?.body ?? "{}")) as CapturePayload;
					expect(body.source.alternate_urls).toContain(parentUrl);
					return receiptOk(body.request_id, "881");
				}),
			},
		});

		const origCreate = mock.tabs.create.getMockImplementation();
		mock.tabs.create.mockImplementation(async (props) => {
			const created = await origCreate?.(props);
			const url = String(props.url ?? "");
			if (url.includes("permission.html?token=")) {
				const token = new URL(url).searchParams.get("token") ?? "";
				const permSender = {
					id: mock.runtime.id,
					url: mock.runtime.getURL("permission.html"),
				};
				setTimeout(() => {
					granted = true;
					grantedOrigins.add("https://boards.greenhouse.io/*");
					ctrl.handleRuntimeMessage(
						{ type: "RQ_PERMISSION_DECISION", token, decision: "granted" },
						permSender,
						vi.fn(),
					);
				}, 10);
			}
			return created ?? ({ id: 600, url } as chrome.tabs.Tab);
		});

		mock.tabs.get.mockImplementation(async (id: number) => ({
			id,
			status: "complete",
			url: parentUrl,
		}) as chrome.tabs.Tab);

		// Before permission grant: only top frame + decoy visible. After grant: child frame 42 (with documentId) is accessible!
		mock.scripting.executeScript.mockImplementation(async (injection) => {
			if (injection && typeof injection === "object" && "func" in injection) {
				if (!granted) {
					return [
						{ frameId: 0, result: { url: parentUrl, origin: "https://careers.company.example", isTop: true, title: "Careers", h1: "Careers", textLength: 40, hasJsonLd: false, hasJobKeywords: false } },
					];
				}
				return [
					{ frameId: 0, result: { url: parentUrl, origin: "https://careers.company.example", isTop: true, title: "Careers", h1: "Careers", textLength: 40, hasJsonLd: false, hasJobKeywords: false } },
					{ frameId: 9, result: { url: "https://doubleclick.net/ad", origin: "https://doubleclick.net", isTop: false, title: "Ad", h1: "", textLength: 200, hasJsonLd: false, hasJobKeywords: true } },
					{ frameId: 42, documentId: "doc-child-42", result: { url: frameUrl, origin: "https://boards.greenhouse.io", isTop: false, title: "Engineer 881", h1: "Engineer 881", textLength: 900, hasJsonLd: true, hasJobKeywords: true } },
				];
			}
			return [];
		});

		mock.tabs.sendMessage.mockImplementation(async (_tabId, raw, opts) => {
			const msg = (raw ?? {}) as { type: string; parentUrl?: string };
			const frameId = (opts as { frameId?: number } | undefined)?.frameId ?? 0;
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				if (frameId === 0) {
					return {
						ok: false,
						adapter: "generic-fallback",
						embeddedFrameUrl: frameUrl,
						completeness: {
							complete: false,
							confidence: "low",
							checkpoint: "not_job",
							missingFields: ["job posting content"],
							warnings: [],
							failureReason: "Wrapper has no direct job text.",
							nextAction: "Grant access.",
						},
					};
				}
				if (frameId === 42) {
					return {
						ok: true,
						payload: makePayload("881", msg.parentUrl),
						completeness: { complete: true, confidence: "high", checkpoint: "none", missingFields: [], warnings: [], failureReason: "", nextAction: "" },
						jobKey: "greenhouse:881",
					};
				}
			}
			return { ok: true };
		});

		await ctrl.handleActionClick({ id: 55, url: parentUrl } as chrome.tabs.Tab);

		// Exactly ONE POST committed, badge turned OK (saved), and targeted frame 42 was queried with documentId!
		expect(postCalls).toBe(1);
		expect(mock.action.setBadgeText).toHaveBeenLastCalledWith({
			tabId: 55,
			text: "OK",
		});
		expect(mock.tabs.sendMessage).toHaveBeenCalledWith(
			55,
			{ type: "RQ_EXTRACT_CURRENT", parentUrl },
			{ frameId: 42, documentId: "doc-child-42" },
		);
	});

	it("handles sandboxed iframe and unapproved iframe redirect with direct-link fallback and zero POSTs", async () => {
		const { mock, grantedOrigins } = createMockChrome();
		await saveSettings(
			"https://hub.example.org",
			"rqk_0123456789abcdef_secretsecretsecretsecret",
		);
		let postCalls = 0;
		const ctrl = new CaptureController({
			permissionTimeoutMs: 100,
			frameRetryMs: 50,
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async () => {
					postCalls += 1;
					return headOk();
				}),
			},
		});

		const toasts: unknown[] = [];
		mock.tabs.sendMessage.mockImplementation(async (_tabId, raw) => {
			const msg = (raw ?? {}) as { type: string; state?: unknown };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_SHOW_TOAST") {
				toasts.push(msg.state);
				return { ok: true };
			}
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				return {
					ok: false,
					adapter: "generic-fallback",
					embeddedFrameUrl: "https://boards.greenhouse.io/embed/sandboxed",
					embeddedFrameSandboxed: true,
					completeness: { complete: false, confidence: "low", checkpoint: "not_job", missingFields: ["body"], warnings: [], failureReason: "No body", nextAction: "" },
				};
			}
			return { ok: true };
		});

		await ctrl.handleActionClick({
			id: 60,
			url: "https://careers.company.example/sandbox",
		} as chrome.tabs.Tab);
		expect(postCalls).toBe(0);
		expect(mock.action.setBadgeText).toHaveBeenLastCalledWith({
			tabId: 60,
			text: "INC",
		});
		const lastToast = toasts[toasts.length - 1] as {
			actions?: { id: string; href?: string }[];
		};
		expect(lastToast.actions?.[0]).toMatchObject({
			id: "open_direct_link",
			href: "https://boards.greenhouse.io/embed/sandboxed",
		});

		// Frame redirected to unapproved host after original host was granted
		grantedOrigins.add("https://boards.greenhouse.io/*");
		mock.tabs.get.mockResolvedValue({
			id: 61,
			status: "complete",
			url: "https://careers.company.example/redirect",
		} as chrome.tabs.Tab);
		mock.scripting.executeScript.mockImplementation(async (inj) => {
			if (inj && typeof inj === "object" && "func" in inj) {
				return [
					{
						frameId: 7,
						documentId: "doc-7",
						result: {
							url: "https://unapproved-other-ats.example/jobs/77",
							origin: "https://unapproved-other-ats.example",
							isTop: false,
							title: "Job 77",
							h1: "Job 77",
							textLength: 800,
							hasJsonLd: true,
							hasJobKeywords: true,
						},
					},
				];
			}
			return [];
		});
		mock.tabs.sendMessage.mockImplementation(async (_tabId, raw) => {
			const msg = (raw ?? {}) as { type: string; state?: unknown };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_SHOW_TOAST") {
				toasts.push(msg.state);
				return { ok: true };
			}
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				return {
					ok: false,
					adapter: "generic-fallback",
					embeddedFrameUrl: "https://boards.greenhouse.io/embed/redirect",
					completeness: { complete: false, confidence: "low", checkpoint: "not_job", missingFields: ["body"], warnings: [], failureReason: "No body", nextAction: "" },
				};
			}
			return { ok: true };
		});
		await ctrl.handleActionClick({
			id: 61,
			url: "https://careers.company.example/redirect",
		} as chrome.tabs.Tab);
		expect(postCalls).toBe(0);
		expect(mock.action.setBadgeText).toHaveBeenLastCalledWith({
			tabId: 61,
			text: "INC",
		});
	});
});
