import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
	CaptureController,
	SAVE_ALL_MENU_ID,
	isSupportedPageUrl,
} from "../../entrypoints/background/controller";
import { initOptionsPage } from "../../entrypoints/options/options_page";
import type { CapturePayload, PageEnumeration } from "../../entrypoints/shared/contract";
import { saveSettings } from "../../entrypoints/shared/storage";
import { TOAST_HOST_ID, clearPageToast, renderPageToast } from "../../entrypoints/shared/toast";
import { createMockChrome } from "../helpers/mock_chrome";

function makePayload(id: string): CapturePayload {
	return {
		schema_version: 1,
		request_id: `req-${id}-00000001`,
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
			title: `Backend Engineer ${id}`,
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
			salary_text: "$155,000 per year",
			salary_min: 155000,
			salary_max: 155000,
			currency: "USD",
			pay_period: "year",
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
			full_text: `Build Python FastAPI services for role ${id}.`,
			sanitized_html: `<p>Build Python FastAPI services for role ${id}.</p>`,
		},
		extraction: {
			adapter: "linkedin",
			adapter_version: "1",
			method: "dom",
			complete: true,
			confidence: "high",
			warnings: [],
			evidence: {},
			timing_ms: { selection: 4, expansion: 0, extraction: 4 },
		},
	};
}

describe("CaptureController single save, Save All, interruption, and toast", () => {
	beforeEach(() => {
		vi.restoreAllMocks();
	});

	it("opens options on unconfigured first click and validates supported URLs", async () => {
		const { mock } = createMockChrome();
		const ctrl = new CaptureController();
		await ctrl.registerContextMenus();
		expect(mock.contextMenus.create).toHaveBeenCalledWith(
			expect.objectContaining({ id: SAVE_ALL_MENU_ID, contexts: ["action"] }),
			expect.any(Function),
		);

		await ctrl.handleActionClick({ id: 1, url: "https://jobs.example.org/1" } as chrome.tabs.Tab);
		expect(mock.runtime.openOptionsPage).toHaveBeenCalledTimes(1);

		expect(isSupportedPageUrl("chrome://extensions")).toBe(false);
		expect(isSupportedPageUrl("https://chromewebstore.google.com/detail/foo")).toBe(false);
		expect(isSupportedPageUrl("https://jobs.example.org/1")).toBe(true);
	});

	it("executes one-click save, handles unconfirmed and rejected responses, and clears badge on navigation", async () => {
		const { mock } = createMockChrome();
		await saveSettings("https://hub.example.org", "rqk_0123456789abcdef_secretsecretsecretsecret");

		const payload = makePayload("4001");
		mock.tabs.sendMessage.mockImplementation(async (_tabId?: number, raw?: unknown) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				return { ok: true, payload, completeness: { complete: true, confidence: "high", checkpoint: "none", missingFields: [], warnings: [], failureReason: "", nextAction: "" }, jobKey: "linkedin:4001" };
			}
			return { ok: true };
		});

		const fetchMock = vi.fn(async () =>
			new Response(
				JSON.stringify({
					schema_version: 1,
					request_id: payload.request_id,
					result: "saved",
					posting_id: "cap_4001",
					version: 1,
					detail_path: "/jobs/cap_4001/versions/1",
					assessment_state: "pending",
				}),
				{ status: 201, headers: { "content-type": "application/json" } },
			),
		);

		const ctrl = new CaptureController({
			hubDeps: { fetchImpl: fetchMock, hasOriginPermission: async () => true },
			pacingMs: 0,
		});
		await ctrl.handleActionClick({ id: 7, url: "https://www.linkedin.com/jobs/view/4001" } as chrome.tabs.Tab);
		expect(mock.action.setBadgeText).toHaveBeenLastCalledWith({ tabId: 7, text: "OK" });

		// Navigation clears stale badge
		ctrl.handleTabUpdated(7, { url: "https://www.linkedin.com/jobs/view/4002" });
		await new Promise((r) => setTimeout(r, 10));
		expect(mock.action.setBadgeText).toHaveBeenLastCalledWith({ tabId: 7, text: "" });

		// Runtime message security checks: foreign sender ignored, arbitrary origin message rejected, unknown token rejected
		const sendResp = vi.fn();
		expect(ctrl.handleRuntimeMessage({ type: "RQ_OPEN_OPTIONS" }, { id: "evil-ext" }, sendResp)).toBe(false);
		expect(
			ctrl.handleRuntimeMessage(
				{ type: "RQ_GRANT_ORIGIN_RETRY", origin: "https://boards.greenhouse.io/*" },
				{ id: mock.runtime.id },
				sendResp,
			),
		).toBe(false);
		expect(mock.permissions.request).not.toHaveBeenCalled();
		ctrl.handleRuntimeMessage(
			{ type: "RQ_GET_PERMISSION_REQUEST", token: "unknown-token" },
			{ id: mock.runtime.id, url: mock.runtime.getURL("permission.html") },
			sendResp,
		);
		expect(sendResp).toHaveBeenLastCalledWith({ ok: false, expired: true });
	});

	it("aborts Save All with zero tabs opened when hub is offline, and handles 19-of-25 interruption cleanly", async () => {
		const { mock } = createMockChrome();
		await saveSettings("https://hub.example.org", "rqk_0123456789abcdef_secretsecretsecretsecret");

		// 1. Offline before start -> zero tabs opened!
		const offlineCtrl = new CaptureController({
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async () => {
					throw new TypeError("Offline");
				}),
			},
			pacingMs: 0,
		});
		const offlineSummary = await offlineCtrl.handleSaveAll({
			id: 10,
			url: "https://www.linkedin.com/jobs/search/",
		} as chrome.tabs.Tab);
		expect(offlineSummary).toBeNull();
		expect(mock.tabs.create).not.toHaveBeenCalled();

		// 2. Interruption at job #19 of 25 -> 18 confirmed, 1 unconfirmed, 6 unattempted!
		const jobs = Array.from({ length: 25 }, (_, i) => ({
			id: String(5001 + i),
			site: "linkedin",
			title: `Job ${i + 1}`,
			employer: "Example Co",
			url: `https://www.linkedin.com/jobs/view/${5001 + i}`,
			panelSelectable: true,
			cardSelector: `[data-occludable-job-id="${5001 + i}"]`,
		}));
		mock.tabs.sendMessage.mockImplementation(
			async (_tabId?: number, raw?: unknown) => {
				const msg = (raw ?? {}) as { type: string; expectedJobId?: string };
				if (msg.type === "RQ_PING") return { ok: true };
				if (msg.type === "RQ_ENUMERATE_RESULTS") {
					const enumRes: PageEnumeration = {
						site: "linkedin",
						adapter: "linkedin",
						scopeNote: "25 distinct jobs",
						uncertainCount: false,
						duplicateCount: 0,
						jobs,
					};
					return enumRes;
				}
				if (msg.type === "RQ_SELECT_AND_EXTRACT" && msg.expectedJobId) {
					return {
						ok: true,
						payload: makePayload(msg.expectedJobId),
						completeness: {
							complete: true,
							confidence: "high",
							checkpoint: "none",
							missingFields: [],
							warnings: [],
							failureReason: "",
							nextAction: "",
						},
						jobKey: `linkedin:${msg.expectedJobId}`,
					};
				}
				return { ok: true };
			},
		);

		let postCount = 0;
		const interruptFetch = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === "HEAD") {
				return new Response(null, {
					status: 204,
					headers: {
						"x-rolequarry-capture-protocol": "1",
						"x-rolequarry-capture-ready": "true",
					},
				});
			}
			postCount += 1;
			if (postCount === 19) {
				throw new TypeError("Network disconnected during #19");
			}
			const body = JSON.parse(String(init?.body ?? "{}")) as CapturePayload;
			return new Response(
				JSON.stringify({
					schema_version: 1,
					request_id: body.request_id,
					result: "saved",
					posting_id: `cap_${body.source.job_id}`,
					version: 1,
					detail_path: `/jobs/cap_${body.source.job_id}/versions/1`,
					assessment_state: "pending",
				}),
				{ status: 201, headers: { "content-type": "application/json" } },
			);
		});

		const ctrl = new CaptureController({
			hubDeps: { fetchImpl: interruptFetch, hasOriginPermission: async () => true },
			pacingMs: 0,
		});
		const summary = await ctrl.handleSaveAll({
			id: 10,
			url: "https://www.linkedin.com/jobs/search/",
		} as chrome.tabs.Tab);

		expect(summary).not.toBeNull();
		expect(summary?.saved).toBe(18);
		expect(summary?.unconfirmed).toBe(1);
		expect(summary?.unattempted).toBe(6);
		expect(postCount).toBe(19);
	});

	it("renders and dismisses Shadow DOM status toast with actions", () => {
		const clicked: string[] = [];
		const host = renderPageToast(
			{
				status: "saved",
				headline: "Saved role",
				detail: "Both profiles evaluated.",
				actions: [
					{ id: "open_hub", label: "Open in RoleQuarry ↗", href: "https://hub.example.org/jobs/cap_1" },
					{ id: "cancel_batch", label: "Cancel" },
				],
				persistent: true,
			},
			(action) => clicked.push(action.id),
			document,
		);
		expect(document.getElementById(TOAST_HOST_ID)).toBe(host);
		const cancelBtn = host.shadowRoot?.querySelector<HTMLButtonElement>("button.rq-btn");
		cancelBtn?.click();
		expect(clicked).toEqual(["cancel_batch"]);
		clearPageToast(document);
		expect(document.getElementById(TOAST_HOST_ID)).toBeNull();
	});
});

describe("Options page setup, Test Connection, Replace Key, origin change, and Forget Connection", () => {
	const optionsHtml = readFileSync(
		resolve(process.cwd(), "entrypoints/options/index.html"),
		"utf8",
	);

	it("imports only bounded, save-only credentials without submitting the file or crossing origins", async () => {
		createMockChrome();
		document.documentElement.innerHTML = optionsHtml;
		const grant = vi.fn(async () => false);
		await initOptionsPage(document, { requestPermission: grant }).refresh();
		const key = document.getElementById("api-key") as HTMLInputElement;
		const file = document.getElementById("key-file") as HTMLInputElement;
		const input = document.getElementById("hub-url") as HTMLInputElement;
		const base = "https://hub.example.org:8139";
		const value = `rqk_${"0".repeat(16)}_${"q".repeat(40)}`;
		const issued = { scope: "capture:write", key: value, origin: base };
		const sendFile = async (item: unknown, size = 200) => {
			const files = item ? [{ size, text: async () => JSON.stringify(item) }] : [];
			Object.defineProperty(file, "files", { value: files, configurable: true });
			file.dispatchEvent(new Event("change"));
			await Promise.resolve();
		};
		await sendFile(null);
		await sendFile(issued);
		input.value = base;
		await sendFile(issued, 4097);
		await sendFile({ ...issued, scope: "reader" });
		await sendFile({ ...issued, origin: "https://other.example" });
		await sendFile({ ...issued, key: "invalid" });
		expect(key.value).toBe("");
		document.getElementById("toggle-key-btn")?.click();
		await sendFile(issued);
		expect(key.type).toBe("password");
		expect(key.value).toBe(value);
		expect(document.body.textContent).not.toContain(value);
		input.value = "https://other.example";
		document.getElementById("test-btn")?.click();
		expect(grant).not.toHaveBeenCalled();
		input.value = base;
		document.getElementById("test-btn")?.click();
		expect(grant).toHaveBeenCalledTimes(1);
	});

	it("verifies connection without saving, saves settings, forces fresh key on origin change, and forgets cleanly", async () => {
		const { mock } = createMockChrome();
		document.documentElement.innerHTML = optionsHtml;

		const fetchMock = vi.fn(async () =>
			new Response(null, {
				status: 204,
				headers: {
					"x-rolequarry-capture-protocol": "1",
					"x-rolequarry-capture-ready": "true",
				},
			}),
		);

		const page = initOptionsPage(document, {
			hubDeps: { fetchImpl: fetchMock, hasOriginPermission: async () => true },
			requestPermission: async () => true,
		});
		await page.refresh();

		const urlInput = document.getElementById("hub-url") as HTMLInputElement;
		const keyInput = document.getElementById("api-key") as HTMLInputElement;
		const toggleBtn = document.getElementById("toggle-key-btn") as HTMLButtonElement;
		const testBtn = document.getElementById("test-btn") as HTMLButtonElement;
		const form = document.getElementById("settings-form") as HTMLFormElement;
		const statusBox = document.getElementById("status-box") as HTMLElement;

		// Toggle password mask
		toggleBtn.click();
		expect(keyInput.type).toBe("text");
		expect(toggleBtn.getAttribute("aria-pressed")).toBe("true");
		toggleBtn.click();
		expect(keyInput.type).toBe("password");

		urlInput.value = "https://hub.example.org:8139";
		keyInput.value = "rqk_0123456789abcdef_secretsecretsecretsecret";
		keyInput.dispatchEvent(new Event("input"));

		// Test connection (HEAD only, nothing saved)
		testBtn.click();
		await vi.waitFor(() => {
			expect(statusBox.textContent).toContain("no job was saved");
		});
		expect(mock.storage.local.set).not.toHaveBeenCalled();

		// Save settings
		form.dispatchEvent(new Event("submit", { cancelable: true }));
		await vi.waitFor(() => {
			expect(statusBox.textContent).toContain("Settings saved");
		});
		expect(mock.storage.local.set).toHaveBeenCalledTimes(1);

		// Changing origin clears reused key on blur
		urlInput.value = "https://other-hub.example.org:8139";
		urlInput.dispatchEvent(new Event("blur"));
		expect(keyInput.value).toBe("");

		// Forget connection
		(document.getElementById("forget-btn") as HTMLButtonElement).click();
		await vi.waitFor(() => {
			expect(statusBox.textContent).toContain("Connection forgotten");
		});
		expect(mock.storage.local.remove).toHaveBeenCalled();
	});
});
