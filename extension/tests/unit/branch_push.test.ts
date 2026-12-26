import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CaptureController, isSupportedPageUrl } from "../../entrypoints/background/controller";
import { initOptionsPage } from "../../entrypoints/options/options_page";
import { buildHubDetailUrl, parseHubConfigUrl } from "../../entrypoints/shared/contract";
import {
	findElementIncludingShadow,
	selectAdapter,
} from "../../entrypoints/shared/extract/adapters";
import {
	extractJobPostingSchemas,
	matchJobPostingSchema,
} from "../../entrypoints/shared/extract/jsonld";
import { runExtractionPipeline } from "../../entrypoints/shared/extract/pipeline";
import { cleanSafeUrl, sanitizePostingHtml } from "../../entrypoints/shared/sanitize";
import {
	SETTINGS_STORAGE_KEY,
	forgetSettings,
	loadSettings,
	originsDiffer,
	removeObsoleteOriginPermission,
	saveSettings,
} from "../../entrypoints/shared/storage";
import { renderPageToast } from "../../entrypoints/shared/toast";
import { createMockChrome } from "../helpers/mock_chrome";

function makeDoc(html: string): Document {
	return new DOMParser().parseFromString(html, "text/html");
}

describe("JSON-LD exhaustive schema shapes and matching", () => {
	it("parses @graph, string org, object addressCountry, salaries, TELECOMMUTE, dates, and HTML stripping", () => {
		const doc = makeDoc(`<!doctype html><html><head>
			<script type="application/ld+json">{ invalid json</script>
			<script type="application/ld+json">{"@type": "Organization", "name": "Ignored"}</script>
			<script type="application/ld+json">${JSON.stringify({
				"@graph": [
					{
						"@type": ["https://schema.org/JobPosting"],
						title: "Staff Python Engineer",
						hiringOrganization: "String Employer Inc",
						jobLocation: [
							"Raleigh, NC",
							{ address: "Durham, NC" },
							{ address: { addressLocality: "Cary", addressRegion: { name: "NC" }, addressCountry: { name: "US" } } },
							{ name: "Named Place Only" },
							{ address: {} },
							null,
						],
						jobLocationType: "TELECOMMUTE",
						applicantLocationRequirements: [{ name: "United States" }, "North Carolina"],
						identifier: "STR-101",
						requisitionId: "REQ-101",
						employmentType: ["FULL_TIME", "CONTRACT"],
						baseSalary: {
							currency: "EUR",
							value: { minValue: "90000", maxValue: "120000", unitText: "ANNUAL" },
						},
						datePosted: "Dec 20, 2026",
						validThrough: "not-a-date",
						url: "https://jobs.example.org/p/101",
						applicationContact: "https://jobs.example.org/p/101/apply",
						occupationalCategory: "Software Engineering",
						description: "<script>alert(1)</script><p>Build APIs.<br>Ship code.</p><ul><li>Python</li></ul>",
					},
					{
						"@type": "JobPosting",
						title: "Single Salary Role",
						hiringOrganization: { name: "Obj Corp" },
						jobLocationType: "TELECOMMUTE",
						jobId: "J-202",
						baseSalary: { value: { value: 75, unitText: "hourly" } },
						datePosted: "2026-12-21T12:00:00Z",
						validThrough: "2027-01-31",
						description: "Plain text without block tags.",
					},
					{
						"@type": "JobPosting",
						title: "Custom Unit Role",
						baseSalary: { currency: "USD", value: { minValue: 500, maxValue: 500, unitText: "shift" } },
						datePosted: 12345,
						description: "",
					},
				],
			})
				.replace(/<\/script>/gi, "<\\/script>")}</script>
		</head><body></body></html>`);

		const schemas = extractJobPostingSchemas(doc, "https://jobs.example.org/list");
		expect(schemas).toHaveLength(3);
		expect(schemas[0]?.employer).toBe("String Employer Inc");
		expect(schemas[0]?.locations).toContain("Raleigh, NC");
		expect(schemas[0]?.locations).toContain("Durham, NC");
		expect(schemas[0]?.locations).toContain("Cary, NC, US");
		expect(schemas[0]?.locations).toContain("Named Place Only");
		expect(schemas[0]?.salaryText).toContain("EUR 90,000 to EUR 120,000 per year");
		expect(schemas[0]?.datePosted).toBe("2026-12-20");
		expect(schemas[0]?.validThrough).toBeNull();
		expect(schemas[0]?.employmentType).toBe("FULL_TIME, CONTRACT");
		expect(schemas[0]?.descriptionText).toContain("Build APIs.");
		expect(schemas[0]?.descriptionText).not.toContain("alert");

		expect(schemas[1]?.locations).toEqual(["Remote"]);
		expect(schemas[1]?.jobId).toBe("J-202");
		expect(schemas[1]?.salaryText).toBe("75 per hour");
		expect(schemas[1]?.validThrough).toBe("2027-01-31");

		expect(schemas[2]?.salaryText).toBe("$500 per shift");
		expect(schemas[2]?.datePosted).toBe("");

		// Matching branches: empty, single mismatch, single match, multi by id/req/url/title/ambiguous
		expect(matchJobPostingSchema([], {})).toEqual({ matched: null, warnings: [] });
		const firstSchema = schemas[0];
		expect(firstSchema).toBeDefined();
		if (firstSchema) {
			expect(
				matchJobPostingSchema([firstSchema], { selectedJobId: "OTHER-999" }).matched,
			).toBeNull();
			expect(
				matchJobPostingSchema([firstSchema], { selectedJobId: "STR-101" }).matched?.title,
			).toBe("Staff Python Engineer");
		}
		expect(
			matchJobPostingSchema(schemas, { selectedJobId: "REQ-101" }).matched?.title,
		).toBe("Staff Python Engineer");
		expect(
			matchJobPostingSchema(schemas, { canonicalUrl: "https://jobs.example.org/p/101/" }).matched
				?.title,
		).toBe("Staff Python Engineer");
		expect(
			matchJobPostingSchema(schemas, { visibleTitle: "Single Salary Role" }).matched?.jobId,
		).toBe("J-202");
		const ambig = matchJobPostingSchema(schemas, { visibleTitle: "No Match" });
		expect(ambig.matched).toBeNull();
		expect(ambig.warnings[0]).toContain("without an unambiguous match");
	});
});

describe("storage, contract, sanitize and toast edge branches", () => {
	beforeEach(() => {
		createMockChrome();
	});

	it("handles invalid stored data, missing APIs, same-host port changes, and malformed origins", async () => {
		const { store, mock } = createMockChrome();
		store.set(SETTINGS_STORAGE_KEY, { hubUrl: "   ", apiKey: "   " });
		expect(await loadSettings()).toBeNull();

		store.set(SETTINGS_STORAGE_KEY, { hubUrl: "http://remote.example.com", apiKey: "a".repeat(24) });
		expect(await loadSettings()).toBeNull();

		store.set(SETTINGS_STORAGE_KEY, { hubUrl: "https://hub.example.org", apiKey: "a".repeat(24), configuredAt: 42 });
		const loaded = await loadSettings();
		expect(loaded?.configuredAt).toBe("");

		expect(originsDiffer(null, "https://hub.example.org")).toBe(false);
		expect(originsDiffer("https://hub.example.org", "not-a-url")).toBe(true);
		expect(originsDiffer("https://hub.example.org", "https://other.example.org")).toBe(true);

		expect(await removeObsoleteOriginPermission(null, null)).toBe(false);
		expect(await removeObsoleteOriginPermission("https://hub.example.org:8443", "https://hub.example.org:9443")).toBe(false);
		expect(await removeObsoleteOriginPermission("not a url", "https://hub.example.org")).toBe(false);

		const origRemove = mock.permissions.remove;
		// @ts-expect-error testing missing chrome.permissions.remove
		mock.permissions.remove = undefined;
		expect(await removeObsoleteOriginPermission("https://old.example.org", null)).toBe(false);
		mock.permissions.remove = origRemove;

		await expect(saveSettings("http://remote.example.com", "a".repeat(24))).rejects.toThrow();
		await expect(saveSettings("https://hub.example.org", "short")).rejects.toThrow();

		await saveSettings("https://hub.example.org", "rqk_1234567890abcdef");
		expect(await forgetSettings()).toBe("https://hub.example.org");
		expect(await forgetSettings()).toBeNull();
	});

	it("validates contract edge cases and sanitizer edge branches", () => {
		expect(parseHubConfigUrl("https://hub.example.org/api/v1/captures").ok).toBe(false);
		const parsedHub = parseHubConfigUrl("https://hub.example.org/sub/path");
		expect(parsedHub.ok).toBe(true);
		if (parsedHub.ok) {
			expect(buildHubDetailUrl(parsedHub, "https://evil.example/x")).toBeNull();
			expect(buildHubDetailUrl(parsedHub, "//evil.example/x")).toBeNull();
			expect(buildHubDetailUrl(parsedHub, "/jobs/cap_1")).toBe("https://hub.example.org/sub/path/jobs/cap_1");
		}

		const warnings: string[] = [];
		expect(cleanSafeUrl("javascript:alert(1)", undefined, warnings)).toBe("");
		expect(cleanSafeUrl("https://user:secret@jobs.example.org/1?access_token=tok&id=7#token=abc", undefined, warnings)).toBe(
			"https://jobs.example.org/1?id=7",
		);
		expect(warnings.length).toBeGreaterThan(0);

		const html = sanitizePostingHtml(
			'<div><a href="javascript:alert(1)">Apply Link</a><a href="mailto:hr@example.org">Email</a><img src="https://x.test/p.gif"><form><input value="x"></form></div>',
			"https://jobs.example.org/1",
		);
		expect(html).toContain("Apply Link");
		expect(html).not.toContain("javascript:");
		expect(html).not.toContain("<img");
		expect(html).not.toContain("<form");
		expect(html).toContain('href="mailto:hr@example.org"');
	});

	it("renders toast actions including open_options, grant_origin, open_hub, and cancel", () => {
		const doc = makeDoc("<!doctype html><html><body></body></html>");
		const clicked: string[] = [];
		renderPageToast(
			{
				status: "incomplete",
				headline: "Needs frame permission",
				progressText: "1/2",
				detail: "Grant access to embedded ATS.",
				actions: [
					{ id: "open_options", label: "Open Settings" },
					{ id: "open_permission_prompt", label: "Grant ATS", token: "tok-1" },
					{ id: "open_hub", label: "Open Hub", href: "https://hub.example.org/jobs/cap_1" },
					{ id: "open_direct_link", label: "Open Direct", href: "https://boards.greenhouse.io/acme/jobs/1" },
					{ id: "cancel_batch", label: "Cancel" },
				],
				persistent: true,
			},
			(action) => clicked.push(action.id),
			doc,
		);
		const host = doc.getElementById("rolequarry-chrome-status-host");
		expect(host).not.toBeNull();
		const buttons = host?.shadowRoot?.querySelectorAll("button.rq-btn") ?? [];
		for (const btn of buttons) {
			(btn as HTMLButtonElement).click();
		}
		expect(clicked).toEqual(["open_options", "open_permission_prompt", "cancel_batch"]);
		const link = host?.shadowRoot?.querySelector<HTMLAnchorElement>("a.rq-link");
		expect(link?.href).toBe("https://hub.example.org/jobs/cap_1");
		host?.shadowRoot?.querySelector<HTMLButtonElement>(".rq-close")?.click();
		expect(doc.getElementById("rolequarry-chrome-status-host")).toBeNull();
	});
});

describe("Adapter, shadow DOM, relative dates, and pipeline branches", () => {
	it("traverses open shadow DOM and detects cross-origin job iframes and expand buttons", async () => {
		const doc = makeDoc(`<!doctype html><html><body>
			<div id="host"></div>
			<iframe src="https://boards.greenhouse.io/embed/job_app?token=12345"></iframe>
			<iframe src="https://same.example.org/other"></iframe>
		</body></html>`);
		const host = doc.getElementById("host");
		expect(host).not.toBeNull();
		if (host) {
			const shadow = host.attachShadow({ mode: "open" });
			shadow.innerHTML = `<section class="job-desc"><p>Shadow content</p></section>`;
		}
		expect(findElementIncludingShadow(doc, [".job-desc"])?.textContent).toContain("Shadow content");

		const res = await runExtractionPipeline(doc, "https://same.example.org/careers/openings/123", {
			maxExpandWaitMs: 0,
		});
		expect(res.ok).toBe(false);
		if (!res.ok) {
			expect(res.embeddedFrameUrl).toContain("boards.greenhouse.io");
		}
	});

	it("handles relative date formats (yesterday, weeks ago, 2 months ago, 30+ days, explicit named date)", async () => {
		const now = new Date("2026-12-25T12:00:00Z");
		const makePage = (dateLabel: string) =>
			makeDoc(`<!doctype html><html><body><main>
				<h1>Senior Backend Engineer</h1>
				<div class="company-name">Acme Works</div>
				<div class="location">Raleigh, NC · Remote</div>
				<p>Posted ${dateLabel}</p>
				<p>Responsibilities: Build Python APIs with FastAPI and PostgreSQL in Raleigh, NC for distributed cloud systems. Qualifications: 4+ years Python experience. Benefits include health insurance and 401k. Work 2 days a week in-office.</p>
				<a href="/apply">Apply now</a>
			</main></body></html>`);

		for (const [label, expectedBasis] of [
			["today", "relative_observed"],
			["yesterday", "relative_observed"],
			["2 weeks ago", "relative_observed"],
			["1 month ago", "relative_observed"],
			["3 months ago", "unreliable"],
			["30+ days ago", "unreliable"],
			["on Dec 15, 2026", "explicit_text"],
			["2026-12-18", "explicit_text"],
		] as const) {
			const res = await runExtractionPipeline(
				makePage(label),
				"https://careers.acme.example/jobs/12345",
				{ now, maxExpandWaitMs: 0 },
			);
			expect(res.ok).toBe(true);
			if (res.ok) {
				expect(res.payload.job.date_posted_basis).toBe(expectedBasis);
			}
		}
	});

	it("handles LinkedIn, Indeed, Glassdoor, Workday, and Generic edge cases", () => {
		// LinkedIn without detail pane, with multiple cards and recommendations
		const liDoc = makeDoc(`<!doctype html><html><body>
			<ul class="jobs-search-results-list">
				<li data-occludable-job-id="111"><a class="job-card-list__title" href="/jobs/view/111">Role A</a></li>
				<li data-occludable-job-id="111"><a href="/jobs/view/111">Dup Role A</a></li>
				<li class="job-card-container" data-job-id="222"><a href="/jobs/view/222">Role B</a></li>
			</ul>
			<div data-testid="recommendations"><li data-occludable-job-id="999"><a href="/jobs/view/999">Rec</a></li></div>
		</body></html>`);
		const liAdapter = selectAdapter(new URL("https://www.linkedin.com/jobs/search/?keywords=python"), liDoc);
		const liEnum = liAdapter.enumerateResults?.({ doc: liDoc, url: new URL("https://www.linkedin.com/jobs/search/?keywords=python") });
		expect(liEnum?.jobs.map((j) => j.id)).toEqual(["111", "222"]);
		expect(liEnum?.duplicateCount).toBe(1);
		const liInspect = liAdapter.inspect({ doc: liDoc, url: new URL("https://www.linkedin.com/jobs/search/?keywords=python") });
		expect(liInspect.hasMultipleUnselectedCards).toBe(true);

		// Indeed with vjk param & duplicate cards
		const inDoc = makeDoc(`<!doctype html><html><body><main>
			<div class="job_seen_beacon"><a data-jk="abc123" href="/viewjob?jk=abc123">Role 1</a></div>
			<div class="job_seen_beacon"><a data-jk="abc123" href="/viewjob?jk=abc123">Role 1 dup</a></div>
			<div id="jobDescriptionText"><button>Apply now</button><button>Show more</button><p>Desc</p></div>
		</main></body></html>`);
		const inUrl = new URL("https://www.indeed.com/jobs?q=python&vjk=abc123");
		const inAdapter = selectAdapter(inUrl, inDoc);
		expect(inAdapter.inspect({ doc: inDoc, url: inUrl }).selectedJobId).toBe("abc123");
		expect(inAdapter.inspect({ doc: inDoc, url: inUrl }).expandButton?.textContent).toBe("Show more");
		expect(inAdapter.enumerateResults?.({ doc: inDoc, url: inUrl }).duplicateCount).toBe(1);

		// Glassdoor with jl param
		const gdUrl = new URL("https://www.glassdoor.com/Job/jobs.htm?jl=55555");
		const gdDoc = makeDoc(`<!doctype html><html><body>
			<li data-test="jobListing" data-jobid="55555"><a href="/job-listing/x?jl=55555">PM</a></li>
			<li data-test="jobListing" data-jobid="55555"><a href="/job-listing/x?jl=55555">PM dup</a></li>
		</body></html>`);
		const gdAdapter = selectAdapter(gdUrl, gdDoc);
		expect(gdAdapter.inspect({ doc: gdDoc, url: gdUrl }).selectedJobId).toBe("55555");
		expect(gdAdapter.enumerateResults?.({ doc: gdDoc, url: gdUrl }).duplicateCount).toBe(1);
	});
});

describe("Controller & Options page edge branches", () => {
	beforeEach(() => {
		createMockChrome();
	});

	it("handles unsupported URLs, runtime messages, tab close/navigation, and batch failure stops", async () => {
		const { mock, onRemoved, onUpdated } = createMockChrome();
		expect(isSupportedPageUrl(undefined)).toBe(false);
		expect(isSupportedPageUrl("chrome://extensions")).toBe(false);
		expect(isSupportedPageUrl("https://chromewebstore.google.com/detail/abc")).toBe(false);
		expect(isSupportedPageUrl("not a url")).toBe(false);
		expect(isSupportedPageUrl("https://jobs.example.org/1")).toBe(true);

		await saveSettings("https://hub.example.org", "rqk_1234567890abcdef");
		const controller = new CaptureController({
			pacingMs: 0,
			tabLoadTimeoutMs: 50,
			hubDeps: {
				fetchImpl: vi.fn(async (_url, init) => {
					if (init?.method === "HEAD") {
						return new Response(null, {
							status: 204,
							headers: {
								"X-RoleQuarry-Capture-Protocol": "1",
								"X-RoleQuarry-Capture-Ready": "true",
							},
						});
					}
					return new Response(JSON.stringify({ code: "rate_limited", message: "Slow down", recovery: "Wait" }), {
						status: 429,
						headers: { "Content-Type": "application/json", "Retry-After": "12" },
					});
				}),
			},
		});

		// Runtime message filtering & handlers
		const sendResp = vi.fn();
		expect(controller.handleRuntimeMessage({ type: "RQ_OPEN_OPTIONS" }, { id: "other-ext" }, sendResp)).toBe(false);
		expect(controller.handleRuntimeMessage(null, { id: "rq-test-ext-id" }, sendResp)).toBe(false);
		expect(controller.handleRuntimeMessage({ type: "RQ_OPEN_OPTIONS" }, { id: "rq-test-ext-id" }, sendResp)).toBe(false);
		expect(sendResp).toHaveBeenCalledWith({ ok: true });
		expect(controller.handleRuntimeMessage({ type: "RQ_CANCEL_BATCH", operationId: "missing" }, { id: "rq-test-ext-id" }, sendResp)).toBe(false);
		expect(
			controller.handleRuntimeMessage(
				{ type: "RQ_GRANT_ORIGIN_RETRY", origin: "https://boards.greenhouse.io/*" },
				{ id: "rq-test-ext-id" },
				sendResp,
			),
		).toBe(false);
		expect(controller.handleRuntimeMessage({ type: "UNKNOWN" }, { id: "rq-test-ext-id" }, sendResp)).toBe(false);

		// Non-batch tab navigation clears badge
		controller.handleTabUpdated(77, {});
		controller.handleTabUpdated(77, { url: "https://jobs.example.org/2" });

		// Save All hitting 429 Retry-After stops batch cleanly
		mock.tabs.sendMessage.mockImplementation(async (_tabId, msg) => {
			const t = (msg as { type?: string })?.type;
			if (t === "RQ_PING") return { ok: true };
			if (t === "RQ_ENUMERATE_RESULTS") {
				return {
					scopeNote: "2 jobs",
					uncertainCount: false,
					duplicateCount: 1,
					jobs: [
						{ id: "1", site: "ex", title: "Job 1", employer: "Co", url: "https://hub.example.org/j/1", panelSelectable: true, cardSelector: ".c1" },
						{ id: "2", site: "ex", title: "Job 2", employer: "Co", url: "https://hub.example.org/j/2", panelSelectable: true, cardSelector: ".c2" },
					],
				};
			}
			if (t === "RQ_SELECT_AND_EXTRACT") {
				return {
					ok: true,
					jobKey: "ex:1",
					adapter: "linkedin",
					completeness: { complete: true, checkpoint: "none", missingFields: [], failureReason: "", nextAction: "" },
					payload: {
						schema_version: 1,
						request_id: "316211cc-7a97-4c29-a32f-5f8c16f7d430",
						captured_at: "2026-12-25T19:30:00Z",
						source: { site: "ex", tenant: "", job_id: "1", requisition_id: "", original_url: "https://hub.example.org/j/1", canonical_url: "https://hub.example.org/j/1", apply_url: "", alternate_urls: [] },
						job: { title: "Job 1", employer: "Co", hiring_organization: "Co", staffing_agency: "", department: "", team: "", job_family: "", seniority: "", employment_type: "", schedule: "", locations: [], work_mode: "", attendance_days: "", time_zones: "", geographic_restrictions: "", relocation: "", travel: "", authorization_text: "", sponsorship_text: "", salary_text: "", currency: "", pay_period: "", equity_text: "", bonus_text: "", benefits_text: "", date_posted: "", date_posted_raw: "", date_posted_basis: "missing", date_posted_uncertain: false, repost_text: "", valid_through: null, full_text: "Text", sanitized_html: "<p>Text</p>", is_closed: false },
						extraction: { adapter: "linkedin", adapter_version: "1", complete: true, warnings: [] },
					},
				};
			}
			return { ok: true };
		});

		const summary = await controller.handleSaveAll({ id: 5, url: "https://jobs.example.org/search" } as chrome.tabs.Tab);
		expect(summary?.stopReason).toContain("Retry-After 12s");
		expect(summary?.unattempted).toBe(1);

		// Tab closed & navigated callbacks on non-active tab do not throw
		onRemoved.emit(999);
		onUpdated.emit(999, { status: "complete" });
		controller.handleTabRemoved(999);
	});

	it("exercises options page validation, origin change reset, permission denial, and error recovery", async () => {
		const html = readFileSync(resolve(process.cwd(), "entrypoints/options/index.html"), "utf8");
		const doc = makeDoc(html);
		await saveSettings("https://hub.example.org", "rqk_originalkey123456");

		let grantResult = false;
		const { refresh } = initOptionsPage(doc, {
			requestPermission: async () => grantResult,
			hubDeps: {
				fetchImpl: vi.fn(async () => new Response(null, { status: 401 })),
			},
		});
		await refresh();

		const urlInput = doc.getElementById("hub-url") as HTMLInputElement;
		const keyInput = doc.getElementById("api-key") as HTMLInputElement;
		const toggleBtn = doc.getElementById("toggle-key-btn") as HTMLButtonElement;
		const replaceBtn = doc.getElementById("replace-key-btn") as HTMLButtonElement;
		const testBtn = doc.getElementById("test-btn") as HTMLButtonElement;
		const form = doc.getElementById("settings-form") as HTMLFormElement;
		const statusBox = doc.getElementById("status-box") as HTMLElement;

		// Show/hide key toggle
		toggleBtn.click();
		expect(keyInput.type).toBe("text");
		toggleBtn.click();
		expect(keyInput.type).toBe("password");

		// Invalid URL blur + submit
		urlInput.value = "http://insecure.example.org";
		urlInput.dispatchEvent(new Event("blur"));
		expect(urlInput.getAttribute("aria-invalid")).toBe("true");
		form.dispatchEvent(new Event("submit", { cancelable: true }));

		// Change origin -> clears previous key & forces fresh key
		urlInput.value = "https://hub2.example.org";
		urlInput.dispatchEvent(new Event("input"));
		urlInput.dispatchEvent(new Event("blur"));
		expect(keyInput.value).toBe("");
		form.dispatchEvent(new Event("submit", { cancelable: true }));

		// Replace key button + short key validation
		replaceBtn.click();
		keyInput.value = "short";
		keyInput.dispatchEvent(new Event("input"));
		keyInput.dispatchEvent(new Event("blur"));
		expect(keyInput.getAttribute("aria-invalid")).toBe("true");

		// Permission denied
		keyInput.value = "rqk_newkey1234567890";
		keyInput.dispatchEvent(new Event("input"));
		testBtn.click();
		await new Promise((r) => setTimeout(r, 20));
		expect(statusBox.textContent).toContain("not granted");

		// Permission granted but 401 rejected
		grantResult = true;
		testBtn.click();
		await new Promise((r) => setTimeout(r, 20));
		expect(statusBox.dataset.tone).toBe("err");
	});

	it("covers controller single-save outcomes, batch stops, tab close/nav cancellation, and ATS enumeration", async () => {
		const { mock, onRemoved, onUpdated } = createMockChrome();
		const basePayload = {
			schema_version: 1,
			request_id: "316211cc-7a97-4c29-a32f-5f8c16f7d430",
			captured_at: "2026-12-25T19:30:00Z",
			source: { site: "ex", tenant: "", job_id: "1", requisition_id: "", original_url: "https://jobs.example.org/1", canonical_url: "https://jobs.example.org/1", apply_url: "", alternate_urls: [] },
			job: { title: "Senior Engineer", employer: "Co", hiring_organization: "Co", staffing_agency: "", department: "", team: "", job_family: "", seniority: "", employment_type: "", schedule: "", locations: [], work_mode: "", attendance_days: "", time_zones: "", geographic_restrictions: "", relocation: "", travel: "", authorization_text: "", sponsorship_text: "", salary_text: "", currency: "", pay_period: "", equity_text: "", bonus_text: "", benefits_text: "", date_posted: "", date_posted_raw: "", date_posted_basis: "missing", date_posted_uncertain: false, repost_text: "", valid_through: null, full_text: "Text", sanitized_html: "<p>Text</p>", is_closed: false },
			extraction: { adapter: "generic-fallback", adapter_version: "1", complete: true, warnings: [] },
		};
		const okExtracted = {
			ok: true,
			jobKey: "ex:1",
			adapter: "generic-fallback",
			completeness: { complete: true, checkpoint: "none", missingFields: [], failureReason: "", nextAction: "" },
			payload: basePayload,
		};

		// Unconfigured single save & Save All + missing tab id + unsupported URL
		const c0 = new CaptureController({ pacingMs: 0, permissionTimeoutMs: 30 });
		await c0.handleActionClick({} as chrome.tabs.Tab);
		await c0.handleActionClick({ id: 1, url: "https://jobs.example.org/1" } as chrome.tabs.Tab);
		expect(mock.runtime.openOptionsPage).toHaveBeenCalled();
		expect(await c0.handleSaveAll({} as chrome.tabs.Tab)).toBeNull();
		expect(await c0.handleSaveAll({ id: 1, url: "https://jobs.example.org/1" } as chrome.tabs.Tab)).toBeNull();

		await saveSettings("https://hub.example.org", "rqk_1234567890abcdef");
		await c0.handleActionClick({ id: 1, url: "chrome://settings" } as chrome.tabs.Tab);
		expect(await c0.handleSaveAll({ id: 1, url: "chrome://settings" } as chrome.tabs.Tab)).toBeNull();

		// Incomplete extraction with embedded cross-origin iframe -> grant_origin action
		mock.tabs.sendMessage.mockImplementation(async (_id, msg) => {
			if ((msg as { type?: string })?.type === "RQ_PING") return { ok: true };
			if ((msg as { type?: string })?.type === "RQ_EXTRACT_CURRENT") {
				return {
					ok: false,
					adapter: "generic-fallback",
					embeddedFrameUrl: "https://boards.greenhouse.io/embed/job_app?token=1",
					completeness: { complete: false, checkpoint: "incomplete", missingFields: ["full_text"], failureReason: "Missing body", nextAction: "Grant access" },
				};
			}
			return { ok: true };
		});
		await c0.handleActionClick({ id: 2, url: "https://jobs.example.org/1" } as chrome.tabs.Tab);

		// Single save: updated, already_saved (history-only), unconfirmed, 401 rejected, incomplete_capture, thrown error
		mock.tabs.sendMessage.mockImplementation(async (_id, msg) => {
			if ((msg as { type?: string })?.type === "RQ_PING") return { ok: true };
			if ((msg as { type?: string })?.type === "RQ_EXTRACT_CURRENT") return okExtracted;
			return { ok: true };
		});
		const receipts = [
			() => new Response(JSON.stringify({ schema_version: 1, request_id: basePayload.request_id, result: "updated", posting_id: "cap_1", version: 2, detail_path: "/jobs/cap_1/versions/2", assessment_state: "ready", active_eligible: true }), { status: 200, headers: { "Content-Type": "application/json" } }),
			() => new Response(JSON.stringify({ schema_version: 1, request_id: basePayload.request_id, result: "already_saved", posting_id: "cap_1", version: 2, detail_path: "/jobs/cap_1/versions/2", assessment_state: "pending", active_eligible: false, eligibility_reason: "missing_date" }), { status: 200, headers: { "Content-Type": "application/json" } }),
			() => Promise.reject(new TypeError("network down")),
			() => new Response(JSON.stringify({ code: "auth_invalid", message: "Bad key", recovery: "Update key" }), { status: 401, headers: { "Content-Type": "application/json" } }),
			() => new Response(JSON.stringify({ code: "incomplete_capture", message: "Incomplete", recovery: "Retry" }), { status: 422, headers: { "Content-Type": "application/json" } }),
		];
		for (const responder of receipts) {
			const ctrl = new CaptureController({ hubDeps: { fetchImpl: vi.fn(async () => responder()) } });
			await ctrl.handleActionClick({ id: 3, url: "https://jobs.example.org/1" } as chrome.tabs.Tab);
		}

		// Save All: empty results, challenge stop, unconfirmed stop, 500 stop, incomplete skip, tab nav cancel, tab closed cancel
		const headOk = () => new Response(null, { status: 204, headers: { "X-RoleQuarry-Capture-Protocol": "1", "X-RoleQuarry-Capture-Ready": "true" } });
		const emptyCtrl = new CaptureController({ pacingMs: 0, hubDeps: { fetchImpl: vi.fn(async () => headOk()) } });
		mock.tabs.sendMessage.mockImplementation(async (_id, msg) => {
			if ((msg as { type?: string })?.type === "RQ_PING") return { ok: true };
			if ((msg as { type?: string })?.type === "RQ_ENUMERATE_RESULTS") return { scopeNote: "None", uncertainCount: false, duplicateCount: 0, jobs: [] };
			return { ok: true };
		});
		const emptySum = await emptyCtrl.handleSaveAll({ id: 10, url: "https://jobs.example.org/search" } as chrome.tabs.Tab);
		expect(emptySum?.total).toBe(0);

		// Challenge stop + incomplete skip + 500 stop + unconfirmed stop
		const modes = ["challenge", "unconfirmed", "server_500", "incomplete_422", "nav_cancel", "tab_close"] as const;
		for (const mode of modes) {
			const ctrl = new CaptureController({
				pacingMs: 10,
				tabLoadTimeoutMs: 40,
				hubDeps: {
					fetchImpl: vi.fn(async (_u, init) => {
						if (init?.method === "HEAD") return headOk();
						if (mode === "unconfirmed") throw new TypeError("socket reset");
						if (mode === "server_500") return new Response(JSON.stringify({ code: "db_error", message: "DB down", recovery: "Wait" }), { status: 500, headers: { "Content-Type": "application/json" } });
						if (mode === "incomplete_422") return new Response(JSON.stringify({ code: "incomplete_capture", message: "Short", recovery: "Open" }), { status: 422, headers: { "Content-Type": "application/json" } });
						return new Response(JSON.stringify({ schema_version: 1, request_id: basePayload.request_id, result: "saved", posting_id: "cap_1", version: 1, detail_path: "/jobs/cap_1", assessment_state: "ready" }), { status: 200, headers: { "Content-Type": "application/json" } });
					}),
				},
			});
			let calls = 0;
			mock.tabs.sendMessage.mockImplementation(async (_id, msg) => {
				const t = (msg as { type?: string })?.type;
				if (t === "RQ_PING") return { ok: true };
				if (t === "RQ_ENUMERATE_RESULTS") {
					return {
						scopeNote: "2 jobs",
						uncertainCount: false,
						duplicateCount: 0,
						jobs: [
							{ id: "1", site: "ex", title: "J1", employer: "Co", url: "https://hub.example.org/j/1", panelSelectable: true, cardSelector: ".c1" },
							{ id: "2", site: "ex", title: "J2", employer: "Co", url: "https://hub.example.org/j/2", panelSelectable: true, cardSelector: ".c2" },
						],
					};
				}
				if (t === "RQ_SELECT_AND_EXTRACT") {
					calls += 1;
					if (mode === "challenge") {
						return { ok: false, adapter: "linkedin", completeness: { complete: false, checkpoint: "challenge", missingFields: [], failureReason: "Verify human", nextAction: "Solve" } };
					}
					if (mode === "nav_cancel" && calls === 1) {
						ctrl.handleTabUpdated(11, { url: "https://jobs.example.org/other-page" });
					}
					if (mode === "tab_close" && calls === 1) {
						ctrl.handleTabRemoved(11);
					}
					return okExtracted;
				}
				return { ok: true };
			});
			const res = await ctrl.handleSaveAll({ id: 11, url: "https://jobs.example.org/search" } as chrome.tabs.Tab);
			expect(res).not.toBeNull();
		}

		// ATS enumeration with duplicates & invalid iframe src + disabled expand button
		const atsDoc = makeDoc(`<!doctype html><html><head><meta property="og:site_name" content="Greenhouse Corp"></head><body>
			<iframe src="http://[::1"></iframe>
			<div class="opening"><a href="/acme/jobs/101">Python Dev</a></div>
			<div class="opening"><a href="/acme/jobs/101">Python Dev Dup</a></div>
			<div id="content"><button disabled>Show more</button><button aria-expanded="true">Show more</button><p>Desc</p></div>
		</body></html>`);
		const ghUrl = new URL("https://boards.greenhouse.io/acme/jobs/101");
		const ghAdapter = selectAdapter(ghUrl, atsDoc);
		expect(ghAdapter.inspect({ doc: atsDoc, url: ghUrl }).expandButton).toBeNull();
		expect(ghAdapter.enumerateResults?.({ doc: atsDoc, url: ghUrl }).duplicateCount).toBe(1);

		// Verify tabs.onRemoved / onUpdated listeners during temp tab load
		onUpdated.emit(100, { status: "complete" });
		onRemoved.emit(100);
	});

	it("covers remaining adapter, jsonld, pipeline, and controller branches cleanly", async () => {
		const { mock, grantedOrigins } = createMockChrome();

		// 1. All ATS adapter specs with empty/minimal DOM (missing path segments, fallback selectors, empty enumeration)
		const atsCases = [
			"https://acme.myworkdayjobs.com/en-US/Careers/job/Raleigh/Dev",
			"https://boards.greenhouse.io/acme",
			"https://jobs.lever.co/acme",
			"https://jobs.ashbyhq.com/acme",
			"https://jobs.smartrecruiters.com/acme",
			"https://careers-acme.icims.com/jobs/search",
			"https://acme.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX",
			"https://acme.taleo.net/careersection/ex/jobdetail.ftl?requisitionNo=REQ99",
			"https://career.successfactors.com/career?jobId=55555",
			"https://apply.workable.com/acme/",
			"https://jobs.jobvite.com/acme/",
			"https://acme.bamboohr.com/careers?jobId=77",
			"https://acme.bamboohr.com/careers?opportunityId=88",
		];
		for (const rawUrl of atsCases) {
			const u = new URL(rawUrl);
			const d = makeDoc("<!doctype html><html><body><main><h1>Role</h1></main></body></html>");
			const a = selectAdapter(u, d);
			a.inspect({ doc: d, url: u });
			a.enumerateResults?.({ doc: d, url: u });
		}

		// 2. LinkedIn detail-only fallback (no active card, metaText location fallback, apply link, repost text)
		const liDetail = makeDoc(`<!doctype html><html><body><div class="jobs-details__main-content" data-job-details-id="88888888">
			<h1>Backend Engineer</h1>
			<div class="job-details-jobs-unified-top-card__primary-description-container">Durham, NC · Reposted 2 days ago · Full-time · $150,000/yr</div>
			<a class="jobs-apply-button" href="https://acme.example/apply/88888888">Apply</a>
			<div id="job-details"><p>Build Python services.</p></div>
		</div></body></html>`);
		const liDetailUrl = new URL("https://www.linkedin.com/jobs/view/88888888/");
		const liSel = selectAdapter(liDetailUrl, liDetail).inspect({ doc: liDetail, url: liDetailUrl });
		expect(liSel.applyUrl).toContain("acme.example");
		expect(liSel.locations).toEqual(["Durham, NC"]);
		expect(liSel.repostText).toContain("Reposted");

		// 3. Generic fallback: nav links skipped, apply links skipped, empty links skipped, duplicate links counted
		const genDoc = makeDoc(`<!doctype html><html><head><meta property="og:site_name" content="Local Employer"></head><body>
			<nav><a href="/jobs/nav">Nav Job</a></nav>
			<main>
				<a href="/jobs/100">Senior Engineer</a>
				<a href="/jobs/100">Senior Engineer</a>
				<a href="/jobs/100/apply">Apply now</a>
				<a href="/jobs/all">Jobs</a>
				<a href="javascript:void(0)">Bad Link</a>
			</main>
		</body></html>`);
		const genUrl = new URL("https://local.example.org/careers");
		const genEnum = selectAdapter(genUrl, genDoc).enumerateResults?.({ doc: genDoc, url: genUrl });
		expect(genEnum?.jobs).toHaveLength(1);
		expect(genEnum?.duplicateCount).toBe(1);

		// 4. JSON-LD edge cases: null/primitive node, non-string title/desc, salary string/NaN/null, month unit, week unit, day unit
		const weirdLd = makeDoc(`<!doctype html><html><head><script type="application/ld+json">${JSON.stringify([
			null,
			"primitive",
			{
				"@type": "JobPosting",
				title: "Edge Salary Role",
				jobLocation: [{ address: { addressLocality: { name: "Cary" } } }, { name: 123 }],
				baseSalary: { currency: "USD", value: { minValue: "notanumber", maxValue: null, unitText: "monthly" } },
				datePosted: "2026-12-20",
				description: "Short plain desc",
			},
			{
				"@type": "JobPosting",
				title: "Weekly Role",
				baseSalary: { currency: "", value: { minValue: 1000, maxValue: 1500, unitText: "weekly" } },
				description: "<p>Weekly desc</p>",
			},
		])}</script></head><body></body></html>`);
		const weirdSchemas = extractJobPostingSchemas(weirdLd, "https://jobs.example.org/x");
		expect(weirdSchemas).toHaveLength(2);
		expect(weirdSchemas[1]?.salaryText).toBe("1,000 to 1,500 per week");

		// 5. Pipeline edge cases: work mode contradiction warning, abbreviated JSON-LD description, mutation observer wait, open shadow DOM inside description
		const contraDoc = makeDoc(`<!doctype html><html><head>
			<script type="application/ld+json">${JSON.stringify({
				"@type": "JobPosting",
				title: "Python Engineer",
				hiringOrganization: { name: "Acme" },
				jobLocationType: "TELECOMMUTE",
				url: "https://jobs.example.org/openings/55",
				description: "Short teaser...",
			})}</script>
		</head><body><main>
			<h1>Python Engineer</h1>
			<div class="company-name">Acme</div>
			<div class="location">Raleigh, NC · On-site</div>
			<div class="desc">
				<button type="button">Show more</button>
				<p>Responsibilities: Build Python FastAPI APIs and PostgreSQL data pipelines on-site in Raleigh, NC. Qualifications: 4+ years Python backend engineering. Must work 3 days per week in-office. H-1B transfers considered.</p>
				<table><tr><th>Band</th><td>$140,000 - $170,000</td></tr></table>
			</div>
			<a href="https://jobs.example.org/openings/55/apply">Apply now</a>
		</main></body></html>`);
		const showMore = contraDoc.querySelector("button");
		showMore?.addEventListener("click", () => showMore.setAttribute("aria-expanded", "true"));
		const contraRes = await runExtractionPipeline(contraDoc, "https://jobs.example.org/openings/55", { maxExpandWaitMs: 30 });
		expect(contraRes.ok).toBe(true);
		if (contraRes.ok) {
			expect(contraRes.payload.extraction.warnings.some((w) => w.includes("Work mode differs"))).toBe(true);
		}

		// 6. Controller: temp tab permission denied + temp tab closed during load + non-Error thrown in handleActionClick + options page defaultRequestPermission
		await saveSettings("https://hub.example.org", "rqk_1234567890abcdef");
		grantedOrigins.delete("https://external-board.example/*");
		const headOk = () => new Response(null, { status: 204, headers: { "X-RoleQuarry-Capture-Protocol": "1", "X-RoleQuarry-Capture-Ready": "true" } });
		const permCtrl = new CaptureController({
			pacingMs: 0,
			tabLoadTimeoutMs: 30,
			permissionTimeoutMs: 30,
			hubDeps: { fetchImpl: vi.fn(async () => headOk()) },
		});
		mock.tabs.sendMessage.mockImplementation(async (_id, msg) => {
			if ((msg as { type?: string })?.type === "RQ_PING") return { ok: true };
			if ((msg as { type?: string })?.type === "RQ_ENUMERATE_RESULTS") {
				return {
					scopeNote: "1 job",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [
						{ id: "1", site: "ex", title: "Ext Job", employer: "Co", url: "https://external-board.example/j/1", panelSelectable: false },
					],
				};
			}
			throw "string error";
		});
		const permSum = await permCtrl.handleSaveAll({ id: 21, url: "https://jobs.example.org/search" } as chrome.tabs.Tab);
		expect(permSum?.stopReason).toContain("Cancelled at host permission prompt");

		// Action click catching non-Error thrown value
		await permCtrl.handleActionClick({ id: 22, url: "https://jobs.example.org/1" } as chrome.tabs.Tab);

		// Options page with defaultRequestPermission & saveSettings error path
		const optHtml = readFileSync(resolve(process.cwd(), "entrypoints/options/index.html"), "utf8");
		const optDoc = makeDoc(optHtml);
		const { refresh } = initOptionsPage(optDoc, {
			hubDeps: { fetchImpl: vi.fn(async () => headOk()) },
		});
		await refresh();
		const optForm = optDoc.getElementById("settings-form") as HTMLFormElement;
		const optUrl = optDoc.getElementById("hub-url") as HTMLInputElement;
		const optKey = optDoc.getElementById("api-key") as HTMLInputElement;
		optUrl.value = "https://hub2.example.org";
		optUrl.dispatchEvent(new Event("input"));
		optKey.value = "rqk_brandnewkey123456";
		optKey.dispatchEvent(new Event("input"));
		optForm.dispatchEvent(new Event("submit", { cancelable: true }));
		await new Promise((r) => setTimeout(r, 30));
		expect(optDoc.getElementById("status-box")?.textContent).toContain("Settings saved");

		// 7. Controller temp-tab happy path (saved + updated + already_saved) + temp-tab closed mid-load + missing tab id
		const { mock: m2, grantedOrigins: g2, onRemoved: rem2 } = createMockChrome();
		g2.add("https://jobs.example.org/*");
		await saveSettings("https://hub.example.org", "rqk_1234567890abcdef");
		let postIdx = 0;
		const resultsSeq = ["saved", "updated", "already_saved"] as const;
		const batchCtrl = new CaptureController({
			pacingMs: 0,
			tabLoadTimeoutMs: 60,
			hubDeps: {
				fetchImpl: vi.fn(async (_u, init) => {
					if (init?.method === "HEAD") return headOk();
					const resKind = resultsSeq[postIdx++] ?? "saved";
					return new Response(
						JSON.stringify({
							schema_version: 1,
							request_id: "316211cc-7a97-4c29-a32f-5f8c16f7d430",
							result: resKind,
							posting_id: `cap_${postIdx}`,
							version: resKind === "updated" ? 2 : 1,
							detail_path: `/jobs/cap_${postIdx}`,
							assessment_state: "ready",
						}),
						{ status: 200, headers: { "Content-Type": "application/json" } },
					);
				}),
			},
		});
		const validPayload = {
			schema_version: 1,
			request_id: "316211cc-7a97-4c29-a32f-5f8c16f7d430",
			captured_at: "2026-12-25T19:30:00Z",
			source: { site: "ex", tenant: "", job_id: "1", requisition_id: "", original_url: "https://jobs.example.org/1", canonical_url: "https://jobs.example.org/1", apply_url: "", alternate_urls: [] },
			job: { title: "Engineer", employer: "Co", hiring_organization: "Co", staffing_agency: "", department: "", team: "", job_family: "", seniority: "", employment_type: "", schedule: "", locations: [], work_mode: "", attendance_days: "", time_zones: "", geographic_restrictions: "", relocation: "", travel: "", authorization_text: "", sponsorship_text: "", salary_text: "", currency: "", pay_period: "", equity_text: "", bonus_text: "", benefits_text: "", date_posted: "", date_posted_raw: "", date_posted_basis: "missing", date_posted_uncertain: false, repost_text: "", valid_through: null, full_text: "Text", sanitized_html: "<p>Text</p>", is_closed: false },
			extraction: { adapter: "generic-fallback", adapter_version: "1", complete: true, warnings: [] },
		};
		// Add chrome.tabs.get so waitForTabComplete tests immediate-complete branch
		(m2.tabs as Record<string, unknown>).get = vi.fn(async (id: number) => ({
			id,
			status: "complete",
			url: "https://jobs.example.org/1",
		}));
		m2.tabs.sendMessage.mockImplementation(async (_id, msg) => {
			const t = (msg as { type?: string })?.type;
			if (t === "RQ_PING") return { ok: true };
			if (t === "RQ_ENUMERATE_RESULTS") {
				return {
					scopeNote: "3 jobs",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [
						{ id: "1", site: "ex", title: "J1", employer: "Co", url: "https://jobs.example.org/1", panelSelectable: false },
						{ id: "2", site: "ex", title: "J2", employer: "Co", url: "https://jobs.example.org/2", panelSelectable: false },
						{ id: "3", site: "ex", title: "J3", employer: "Co", url: "https://jobs.example.org/3", panelSelectable: false },
					],
				};
			}
			if (t === "RQ_EXTRACT_CURRENT") {
				return {
					ok: true,
					jobKey: "ex:1",
					adapter: "generic-fallback",
					completeness: { complete: true, checkpoint: "none", missingFields: [], failureReason: "", nextAction: "" },
					payload: validPayload,
				};
			}
			return { ok: true };
		});
		const mixSum = await batchCtrl.handleSaveAll({ id: 30, url: "https://jobs.example.org/search" } as chrome.tabs.Tab);
		expect(mixSum).toMatchObject({ saved: 1, updated: 1, alreadySaved: 1 });

		// Temp tab closed before load completes + missing tab id
		(m2.tabs as Record<string, unknown>).get = vi.fn(async (id: number) => ({ id, status: "loading", url: "about:blank" }));
		let createCount = 0;
		m2.tabs.create.mockImplementation(async () => {
			createCount += 1;
			if (createCount === 1) return {} as chrome.tabs.Tab;
			setTimeout(() => rem2.emit(202), 5);
			return { id: 202, url: "https://jobs.example.org/2", active: false } as chrome.tabs.Tab;
		});
		const closedSum = await batchCtrl.handleSaveAll({ id: 31, url: "https://jobs.example.org/search" } as chrome.tabs.Tab);
		expect(closedSum?.failed).toBeGreaterThanOrEqual(2);

		// Pipeline loading indicator wait + expectedJobId mismatch
		const loadDoc = makeDoc(`<!doctype html><html><body><main aria-busy="true">
			<h1>Python Engineer</h1><div class="company-name">Acme</div>
			<p>Responsibilities: Build Python FastAPI APIs and PostgreSQL services in Raleigh, NC. Qualifications: 4+ years Python experience.</p>
		</main></body></html>`);
		const loadRes = await runExtractionPipeline(loadDoc, "https://jobs.example.org/openings/777", {
			expectedJobId: "999",
			maxExpandWaitMs: 25,
		});
		expect(loadRes.ok).toBe(false);
	});
});
