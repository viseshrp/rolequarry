import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
	CaptureController,
	isSearchQueryChanged,
	probeFrameInPage,
	validateJobTargetUrl,
} from "../../entrypoints/background/controller";
import { initPermissionPage } from "../../entrypoints/permission/permission_page";
import type {
	CapturePayload,
	PageEnumeration,
	PendingPermissionView,
} from "../../entrypoints/shared/contract";
import {
	detectEmbeddedJobIframe,
	selectAdapter,
} from "../../entrypoints/shared/extract/adapters";
import {
	collectLabeledMetadata,
	extractStructuredJobFields,
} from "../../entrypoints/shared/extract/fields";
import {
	enumerateResultsIncrementally,
	findSafeCardOpenControl,
	runExtractionPipeline,
	selectCardAndExtract,
} from "../../entrypoints/shared/extract/pipeline";
import { saveSettings } from "../../entrypoints/shared/storage";
import { createMockChrome } from "../helpers/mock_chrome";

function makeDoc(html: string): Document {
	return new DOMParser().parseFromString(html, "text/html");
}

function sampleCap(id: string): CapturePayload {
	return {
		schema_version: 1,
		request_id: `req-cov-${id}`,
		captured_at: "2026-12-25T19:30:00Z",
		source: {
			site: "greenhouse",
			tenant: "ex",
			job_id: id,
			requisition_id: "",
			original_url: `https://boards.greenhouse.io/ex/jobs/${id}`,
			canonical_url: `https://boards.greenhouse.io/ex/jobs/${id}`,
			apply_url: "",
			alternate_urls: [],
		},
		job: {
			title: `Role ${id}`,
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
			full_text: `Build Python FastAPI services for role ${id}.`,
			sanitized_html: `<p>Build Python FastAPI services for role ${id}.</p>`,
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

function headOk(): Response {
	return new Response(null, {
		status: 204,
		headers: {
			"x-rolequarry-capture-protocol": "1",
			"x-rolequarry-capture-ready": "true",
		},
	});
}

describe("v0.1.1 exhaustive edge branches across permission_page, fields, adapters, pipeline, and controller", () => {
	const permHtml = readFileSync(
		resolve(process.cwd(), "entrypoints/permission/index.html"),
		"utf8",
	);

	beforeEach(() => {
		vi.restoreAllMocks();
	});

	it("exercises permission_page default deps, missing/expired tokens, requestPermission throw, and submitDecision errors", async () => {
		const { mock } = createMockChrome();
		// Default deps with missing token
		const d0 = makeDoc(permHtml);
		const p0 = initPermissionPage(d0);
		await p0.load();
		expect(d0.getElementById("expired-card")?.hidden).toBe(false);

		// Default chrome.runtime.sendMessage + chrome.permissions.request path + expired on click
		const req: PendingPermissionView = {
			token: "tok-def",
			kind: "batch_detail_origin",
			targetHost: "boards.greenhouse.io",
			targetOrigin: "https://boards.greenhouse.io/*",
			targetUrl: "https://boards.greenhouse.io/ex/jobs/1",
			jobTitle: "",
			reason: "Needed for detail tab.",
			sourceHost: "",
			expiresAt: Date.now() + 60_000,
		};
		mock.runtime.sendMessage.mockImplementation(async (raw?: unknown) => {
			const m = (raw ?? {}) as { type?: string };
			if (m.type === "RQ_GET_PERMISSION_REQUEST") {
				return { ok: true, request: req };
			}
			return { ok: false, expired: true };
		});
		mock.permissions.request.mockRejectedValueOnce(new Error("gesture lost"));

		const d1 = makeDoc(permHtml);
		const p1 = initPermissionPage(d1, { getToken: () => "tok-def" });
		await p1.load();
		expect(d1.getElementById("perm-job-row")?.hidden).toBe(true);
		(d1.getElementById("grant-btn") as HTMLButtonElement).click();
		await vi.waitFor(() => {
			expect(d1.getElementById("expired-card")?.hidden).toBe(false);
		});

		// Expired at click time + load throw + sendMessage throw on submit
		const d2 = makeDoc(permHtml);
		const expiringReq = { ...req, expiresAt: Date.now() + 5000 };
		const p2 = initPermissionPage(d2, {
			getToken: () => "tok-exp",
			sendMessage: async (m) => {
				if (m.type === "RQ_GET_PERMISSION_REQUEST") {
					return { ok: true, request: expiringReq };
				}
				throw new Error("SW gone");
			},
		});
		await p2.load();
		expiringReq.expiresAt = Date.now() - 10;
		(d2.getElementById("grant-btn") as HTMLButtonElement).click();
		expect(d2.getElementById("expired-card")?.hidden).toBe(false);

		// Submit decision throws
		const d3 = makeDoc(permHtml);
		const p3 = initPermissionPage(d3, {
			getToken: () => "tok-throw",
			sendMessage: async (m) => {
				if (m.type === "RQ_GET_PERMISSION_REQUEST") {
					return { ok: true, request: req };
				}
				throw new Error("disconnected");
			},
		});
		await p3.load();
		(d3.getElementById("cancel-btn") as HTMLButtonElement).click();
		await vi.waitFor(() => {
			expect(d3.getElementById("expired-detail")?.textContent).toContain(
				"restarted",
			);
		});

		// Already-expired request returned by load & load error
		const d4 = makeDoc(permHtml);
		const p4 = initPermissionPage(d4, {
			getToken: () => "tok-old",
			sendMessage: async () => ({
				ok: true,
				request: { ...req, expiresAt: Date.now() - 5000 },
			}),
		});
		await p4.load();
		expect(d4.getElementById("expired-card")?.hidden).toBe(false);

		const d5 = makeDoc(permHtml);
		const p5 = initPermissionPage(d5, {
			getToken: () => "tok-err",
			sendMessage: async () => {
				throw new Error("offline");
			},
		});
		await p5.load();
		expect(d5.getElementById("expired-card")?.hidden).toBe(false);
	});

	it("exercises fields.ts currencies, pay periods, labeled li/data-field metadata, and sentence fallbacks", () => {
		const doc = makeDoc(`<!doctype html><html><body><article id="root">
			<ul>
				<li data-field="team">Data Infra</li>
				<li><strong>Department:</strong> Core Platform</li>
				<li hidden><strong>Secret:</strong> Hidden</li>
			</ul>
		</article></body></html>`);
		const meta = collectLabeledMetadata(doc.getElementById("root"));
		expect(meta.get("team")).toBe("Data Infra");
		expect(meta.get("department")).toBe("Core Platform");
		expect(meta.has("secret")).toBe(false);

		const cases: [string, string, string, number | null][] = [
			["A$110,000 - A$130,000 per year", "AUD", "year", 110000],
			["£65,000 - £80,000 annually", "GBP", "year", 65000],
			["€70k - €90k per year", "EUR", "year", 70000],
			["US$65/hr", "USD", "hour", 65],
			["$5,500 per month", "USD", "month", 5500],
			["$1,200 per week", "USD", "week", 1200],
			["$450 per day", "USD", "day", 450],
		];
		for (const [sal, cur, period, minVal] of cases) {
			const f = extractStructuredJobFields({
				detailRoot: null,
				title: "Engineer",
				employer: "Acme",
				locations: [],
				workMode: "",
				employmentType: "",
				salaryText: sal,
				fullText:
					"Acme Talent Group is recruiting on behalf of our client. Benefits include 401(k) match and health insurance. Must reside in NC.",
				schema: null,
			});
			expect(f.currency).toBe(cur);
			expect(f.payPeriod).toBe(period);
			expect(f.salaryMin).toBe(minVal);
			expect(f.staffingAgency).toBe("Acme Talent Group");
			expect(f.benefitsText).toContain("401(k)");
			expect(f.geographicRestrictions).toContain("NC");
		}
	});

	it("exercises adapter iframe filtering, LinkedIn/Indeed/Glassdoor edge variants, and pipeline scroll/card branches", async () => {
		// Decoy/hidden/zero-size/same-origin/sandboxed iframes
		const frameDoc = makeDoc(`<!doctype html><html><body>
			<iframe hidden src="https://boards.greenhouse.io/hidden"></iframe>
			<iframe width="0" height="0" src="https://boards.greenhouse.io/zero"></iframe>
			<iframe style="display:none" src="https://boards.greenhouse.io/styled"></iframe>
			<iframe src="about:blank"></iframe>
			<iframe src="https://parent.example/same-origin-jobs"></iframe>
			<iframe src="https://www.googletagmanager.com/ns.html?jobs=1"></iframe>
			<iframe sandbox="allow-scripts" src="https://boards.greenhouse.io/embed/job_app?for=acme"></iframe>
		</body></html>`);
		const det = detectEmbeddedJobIframe(frameDoc, "https://parent.example");
		expect(det.url).toBe("https://boards.greenhouse.io/embed/job_app?for=acme");
		expect(det.sandboxed).toBe(true);

		// LinkedIn About the job without explicit detail container + currentJobId matching card
		const liAboutDoc = makeDoc(`<!doctype html><html><body><main>
			<div class="left">
				<div role="button" componentkey="job-card-component-ref-1-4400112233"><p>Role One</p><p>Co One</p></div>
				<div role="button" componentkey="job-card-component-ref-2-4400112244"><p>Role Two</p><p>Co Two</p></div>
			</div>
			<section class="right">
				<h1>Role Two</h1>
				<a href="/company/co-two">Co Two</a>
				<div><h2>About the job</h2><p>Responsibilities: Build Python APIs and data systems in Raleigh, NC. Qualifications: 4+ years Python backend experience.</p></div>
			</section>
		</main></body></html>`);
		const liAboutRes = await runExtractionPipeline(
			liAboutDoc,
			"https://www.linkedin.com/jobs/search-results/?currentJobId=4400112244",
			{ maxExpandWaitMs: 0 },
		);
		expect(liAboutRes.ok).toBe(true);
		if (liAboutRes.ok) {
			expect(liAboutRes.payload.source.job_id).toBe("4400112244");
		}

		// Indeed id="job_..." + title conflict + Glassdoor title conflict
		const inConflict = makeDoc(`<!doctype html><html><body>
			<div class="job_seen_beacon" id="job_abcdef123456" aria-current="true"><h2 class="jobTitle">Senior Python Engineer</h2></div>
			<div class="job_seen_beacon" id="job_zzzzzz999999"><h2 class="jobTitle">Other Role</h2></div>
			<div class="jobsearch-RightPane">
				<h1 class="jobsearch-JobInfoHeader-title">Dental Hygienist</h1>
				<div id="jobDescriptionText"><p>Responsibilities: Provide preventive dental hygiene care in clinic.</p></div>
			</div>
		</body></html>`);
		const inAd = selectAdapter(
			new URL("https://www.indeed.com/jobs?q=python&vjk=abcdef123456"),
			inConflict,
		);
		expect(
			inAd.inspect({
				doc: inConflict,
				url: new URL("https://www.indeed.com/jobs?q=python&vjk=abcdef123456"),
			}).detailJobId,
		).toBe("mismatch:title-conflict");

		const gdConflict = makeDoc(`<!doctype html><html><body>
			<li data-test="jobListing" data-id="99887766" aria-selected="true"><a data-test="job-title" href="/job-listing/a?jl=99887766">Backend Engineer</a></li>
			<li data-test="jobListing" data-id="11223344"><a data-test="job-title" href="/job-listing/b?jl=11223344">Other</a></li>
			<section data-test="job-details">
				<h1 data-test="job-title">Restaurant General Manager</h1>
				<div data-test="jobDescriptionContent"><p>Responsibilities: Oversee daily restaurant operations and kitchen scheduling.</p></div>
			</section>
		</body></html>`);
		const gdAd = selectAdapter(
			new URL("https://www.glassdoor.com/Job/jobs.htm?jl=99887766"),
			gdConflict,
		);
		expect(
			gdAd.inspect({
				doc: gdConflict,
				url: new URL("https://www.glassdoor.com/Job/jobs.htm?jl=99887766"),
			}).detailJobId,
		).toBe("mismatch:title-conflict");

		// findSafeCardOpenControl fallbacks (title element & plain card container)
		const titleCard = makeDoc('<div><button>Dismiss</button><h3 class="job-card-list__title">Engineer</h3></div>').body
			.firstElementChild as HTMLElement;
		expect(findSafeCardOpenControl(titleCard).tagName).toBe("H3");
		const plainCard = makeDoc('<div><button>Save</button><a href="/company/x">Co</a></div>').body
			.firstElementChild as HTMLElement;
		expect(findSafeCardOpenControl(plainCard)).toBe(plainCard);

		// Infinite scroll bounding in enumerateResultsIncrementally
		const infDoc = makeDoc(`<!doctype html><html><body><div class="jobs-search-results-list" id="inf"></div></body></html>`);
		const inf = infDoc.getElementById("inf") as HTMLElement;
		let h = 1200;
		let top = 0;
		let batch = 0;
		Object.defineProperty(inf, "clientHeight", { value: 300, configurable: true });
		Object.defineProperty(inf, "scrollHeight", { get: () => h, configurable: true });
		Object.defineProperty(inf, "scrollTop", {
			get: () => top,
			set: (v: number) => {
				top = v;
			},
			configurable: true,
		});
		const renderInf = () => {
			batch += 1;
			h += 400;
			const base = batch * 15;
			inf.innerHTML = Array.from(
				{ length: 15 },
				(_, i) =>
					`<div role="button" componentkey="job-card-component-ref-i-${4900000000 + base + i}"><p>Job ${base + i}</p></div>`,
			).join("");
		};
		inf.addEventListener("scroll", renderInf);
		renderInf();
		const infEnum = await enumerateResultsIncrementally(
			infDoc,
			"https://www.linkedin.com/jobs/search/?keywords=python",
			{ stepDelayMs: 0, maxSteps: 20 },
		);
		expect(infEnum.uncertainCount).toBe(true);
		expect(infEnum.scopeNote).toContain("Infinite scroll detected");

		// selectCardAndExtract scrolling virtual list to locate card + succeeding
		const virtDoc = makeDoc(`<!doctype html><html><body>
			<div class="jobs-search-results-list" id="v2"></div>
			<div class="jobs-search__job-details--wrapper" data-job-details-id="4800000001">
				<h1>Job 1</h1><div class="job-details-jobs-unified-top-card__company-name">Co</div>
				<div id="job-details"><p>Responsibilities: Build Python services for job 1 in Raleigh, NC.</p></div>
			</div>
		</body></html>`);
		const v2 = virtDoc.getElementById("v2") as HTMLElement;
		let v2Top = 0;
		Object.defineProperty(v2, "clientHeight", { value: 200, configurable: true });
		Object.defineProperty(v2, "scrollHeight", { value: 800, configurable: true });
		Object.defineProperty(v2, "scrollTop", {
			get: () => v2Top,
			set: (v: number) => {
				v2Top = v;
			},
			configurable: true,
		});
		v2.addEventListener("scroll", () => {
			if (v2Top >= 200) {
				v2.innerHTML = `<div role="button" componentkey="job-card-component-ref-z-4800000099"><a href="/jobs/view/4800000099">Job 99</a></div>`;
				v2.querySelector("a")?.addEventListener("click", (e) => {
					e.preventDefault();
					const w = virtDoc.querySelector(".jobs-search__job-details--wrapper");
					w?.setAttribute("data-job-details-id", "4800000099");
					const h1 = virtDoc.querySelector("h1");
					if (h1) h1.textContent = "Job 99";
					const jd = virtDoc.getElementById("job-details");
					if (jd) {
						jd.innerHTML =
							"<p>Responsibilities: Build Python FastAPI APIs and PostgreSQL data pipelines for Job 99. Qualifications: 4+ years Python.</p>";
					}
				});
			}
		});
		const foundVirt = await selectCardAndExtract(
			virtDoc,
			"https://www.linkedin.com/jobs/search/?keywords=python",
			'[componentkey$="4800000099"]',
			"4800000099",
			400,
		);
		expect(foundVirt.ok).toBe(true);
	});

	it("exercises controller same-origin iframe, prompt tab close, search-query cancel, login_wall, 3x mismatch stop, and runtime sender guards", async () => {
		// probeFrameInPage works on live document
		document.body.innerHTML =
			"<h1>Python Engineer</h1><p>Responsibilities: Build Python APIs and qualifications include SQL experience.</p>";
		const probe = probeFrameInPage();
		expect(probe.h1).toBe("Python Engineer");
		expect(probe.hasJobKeywords).toBe(true);

		expect(validateJobTargetUrl("javascript:alert(1)").ok).toBe(false);
		expect(
			isSearchQueryChanged(
				new URL("https://www.indeed.com/jobs?q=python&vjk=1"),
				new URL("https://www.indeed.com/jobs?q=python&l=Raleigh&vjk=1"),
			),
		).toBe(true);

		const { mock, grantedOrigins, onRemoved } = createMockChrome();
		await saveSettings(
			"https://hub.example.org",
			"rqk_0123456789abcdef_secretsecretsecretsecret",
		);

		// 1. Same-origin accessible job iframe succeeds in ONE click without opening permission.html!
		const parentUrl = "https://careers.acme.example/openings";
		let posts = 0;
		const ctrl = new CaptureController({
			pacingMs: 0,
			permissionTimeoutMs: 500,
			frameRetryMs: 30,
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async (_u, init) => {
					if (init?.method === "HEAD") return headOk();
					posts += 1;
					const b = JSON.parse(String(init?.body ?? "{}")) as CapturePayload;
					return new Response(
						JSON.stringify({
							schema_version: 1,
							request_id: b.request_id,
							result: "saved",
							posting_id: "cap_so1",
							version: 1,
							detail_path: "/jobs/cap_so1",
							assessment_state: "ready",
						}),
						{ status: 201, headers: { "content-type": "application/json" } },
					);
				}),
			},
		});
		mock.scripting.executeScript.mockImplementation(async (inj) => {
			if (inj && typeof inj === "object" && "func" in inj) {
				return [
					{
						frameId: 12,
						documentId: "doc-same-12",
						result: {
							url: "https://careers.acme.example/embed/job/77",
							origin: "https://careers.acme.example",
							isTop: false,
							title: "Job 77",
							h1: "Job 77",
							textLength: 500,
							hasJsonLd: true,
							hasJobKeywords: true,
						},
					},
				];
			}
			return [];
		});
		mock.tabs.sendMessage.mockImplementation(async (_id, raw, opts) => {
			const msg = (raw ?? {}) as { type: string };
			const fId = (opts as { frameId?: number } | undefined)?.frameId ?? 0;
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				if (fId === 0) {
					return {
						ok: false,
						adapter: "generic-fallback",
						completeness: { complete: false, confidence: "low", checkpoint: "not_job", missingFields: ["body"], warnings: [], failureReason: "Wrapper", nextAction: "" },
					};
				}
				return {
					ok: true,
					payload: sampleCap("77"),
					completeness: { complete: true, confidence: "high", checkpoint: "none", missingFields: [], warnings: [], failureReason: "", nextAction: "" },
					jobKey: "greenhouse:77",
				};
			}
			return { ok: true };
		});
		await ctrl.handleActionClick({ id: 70, url: parentUrl } as chrome.tabs.Tab);
		expect(posts).toBe(1);
		expect(mock.tabs.create).not.toHaveBeenCalled();

		// 2. Runtime message security: non-permission page cannot spoof RQ_GET_PERMISSION_REQUEST or RQ_PERMISSION_DECISION
		const resp = vi.fn();
		ctrl.handleRuntimeMessage(
			{ type: "RQ_GET_PERMISSION_REQUEST", token: "x" },
			{ id: mock.runtime.id, tab: { id: 1 } as chrome.tabs.Tab, url: "https://evil.example" },
			resp,
		);
		expect(resp).toHaveBeenLastCalledWith({ ok: false });
		ctrl.handleRuntimeMessage(
			{ type: "RQ_PERMISSION_DECISION", token: "x", decision: "granted" },
			{ id: mock.runtime.id, tab: { id: 1 } as chrome.tabs.Tab, url: "https://evil.example" },
			resp,
		);
		expect(resp).toHaveBeenLastCalledWith({ ok: false });
		ctrl.handleRuntimeMessage(
			{ type: "RQ_OPEN_PERMISSION_PROMPT", token: "missing" },
			{ id: mock.runtime.id, tab: { id: 1 } as chrome.tabs.Tab },
			resp,
		);
		expect(resp).toHaveBeenLastCalledWith({ ok: false, expired: true });

		// 3. Batch: hub-origin link skipped, login_wall stops, 3x id_mismatch stops, prompt tab closed cancels, same-path search query change cancels
		grantedOrigins.add("https://boards.greenhouse.io/*");
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_ENUMERATE_RESULTS") {
				const en: PageEnumeration = {
					site: "linkedin",
					adapter: "linkedin",
					scopeNote: "5 jobs",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [
						{ id: "h1", site: "web", title: "Hub Self Link", employer: "E", url: "https://hub.example.org/jobs/1", panelSelectable: false },
						{ id: "m1", site: "linkedin", title: "M1", employer: "E", url: "https://boards.greenhouse.io/ex/jobs/m1", panelSelectable: false },
						{ id: "m2", site: "linkedin", title: "M2", employer: "E", url: "https://boards.greenhouse.io/ex/jobs/m2", panelSelectable: false },
						{ id: "m3", site: "linkedin", title: "M3", employer: "E", url: "https://boards.greenhouse.io/ex/jobs/m3", panelSelectable: false },
						{ id: "m4", site: "linkedin", title: "M4", employer: "E", url: "https://boards.greenhouse.io/ex/jobs/m4", panelSelectable: false },
					],
				};
				return en;
			}
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				return {
					ok: false,
					adapter: "linkedin",
					completeness: { complete: false, confidence: "low", checkpoint: "id_mismatch", missingFields: ["panel"], warnings: [], failureReason: "Mismatch", nextAction: "" },
				};
			}
			return { ok: true };
		});
		const misSum = await ctrl.handleSaveAll({
			id: 71,
			url: "https://www.linkedin.com/jobs/search/?keywords=python",
		} as chrome.tabs.Tab);
		expect(misSum?.skipped).toBe(1);
		expect(misSum?.incomplete).toBe(3);
		expect(misSum?.unattempted).toBe(1);
		expect(misSum?.stopReason).toContain("identity mismatches");

		// Prompt tab closed manually by user unblocks & cancels cleanly
		const origCreate = mock.tabs.create.getMockImplementation();
		mock.tabs.create.mockImplementationOnce(async (props) => {
			const t = await origCreate?.(props);
			if (t?.id !== undefined) {
				setTimeout(() => {
					ctrl.handleTabRemoved(t.id as number);
					onRemoved.emit(t.id as number);
				}, 10);
			}
			return t ?? ({ id: 888, url: props.url } as chrome.tabs.Tab);
		});
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_ENUMERATE_RESULTS") {
				return {
					site: "web",
					adapter: "generic",
					scopeNote: "1 job",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [
						{ id: "u1", site: "web", title: "U1", employer: "E", url: "https://ungranted-close.example/jobs/1", panelSelectable: false },
					],
				};
			}
			return { ok: true };
		});
		const closePromptSum = await ctrl.handleSaveAll({
			id: 72,
			url: "https://careers.example.org/search?keywords=python",
		} as chrome.tabs.Tab);
		expect(closePromptSum?.cancelled).toBe(true);

		// Same-path search query change cancels active batch
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_ENUMERATE_RESULTS") {
				return {
					site: "linkedin",
					adapter: "linkedin",
					scopeNote: "2 jobs",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [
						{ id: "s1", site: "linkedin", title: "S1", employer: "E", url: "https://www.linkedin.com/jobs/view/s1", panelSelectable: true, cardSelector: ".c1" },
						{ id: "s2", site: "linkedin", title: "S2", employer: "E", url: "https://www.linkedin.com/jobs/view/s2", panelSelectable: true, cardSelector: ".c2" },
					],
				};
			}
			if (msg.type === "RQ_SELECT_AND_EXTRACT") {
				// Legitimate panel swap does NOT cancel; search query change DOES cancel!
				ctrl.handleTabUpdated(73, {
					url: "https://www.linkedin.com/jobs/search/?keywords=python&currentJobId=s1",
				});
				ctrl.handleTabUpdated(73, {
					url: "https://www.linkedin.com/jobs/search/?keywords=rust&currentJobId=s1",
				});
				return {
					ok: true,
					payload: sampleCap("s1"),
					completeness: { complete: true, confidence: "high", checkpoint: "none", missingFields: [], warnings: [], failureReason: "", nextAction: "" },
					jobKey: "linkedin:s1",
				};
			}
			return { ok: true };
		});
		const queryCancelSum = await ctrl.handleSaveAll({
			id: 73,
			url: "https://www.linkedin.com/jobs/search/?keywords=python",
		} as chrome.tabs.Tab);
		expect(queryCancelSum?.cancelled).toBe(true);
		expect(queryCancelSum?.stopReason).toContain("search or filter changed");
	});

	it("exercises iframe failure fallbacks, prompt focus/reopen, mid-run revocation, login_wall, cancel-before-submit, and scroll ceilings", async () => {
		const { mock, grantedOrigins } = createMockChrome();
		await saveSettings(
			"https://hub.example.org",
			"rqk_0123456789abcdef_secretsecretsecretsecret",
		);
		const ctrl = new CaptureController({
			pacingMs: 0,
			permissionTimeoutMs: 400,
			frameRetryMs: 30,
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async (_u, init) => {
					if (init?.method === "HEAD") return headOk();
					return new Response(
						JSON.stringify({
							schema_version: 1,
							request_id: "r1",
							result: "saved",
							posting_id: "cap_1",
							version: 1,
							detail_path: "/jobs/cap_1",
							assessment_state: "ready",
						}),
						{ status: 201, headers: { "content-type": "application/json" } },
					);
				}),
			},
		});

		// 1. Cross-origin iframe: unsupported hub destination, navigated-away after grant, empty frames after grant, incomplete frame extraction
		const parentUrl = "https://careers.acme.example/openings";
		for (const scenario of [
			"hub_dest",
			"navigated_away",
			"empty_frames",
			"incomplete_frame",
			"denied_grant",
		] as const) {
			grantedOrigins.clear();
			grantedOrigins.add("https://hub.example.org/*");
			if (scenario !== "denied_grant") {
				grantedOrigins.add("https://boards.greenhouse.io/*");
			}
			mock.tabs.get.mockResolvedValue({
				id: 80,
				status: "complete",
				url:
					scenario === "navigated_away"
						? "https://other-site.example/away"
						: parentUrl,
			} as chrome.tabs.Tab);

			if (scenario === "denied_grant") {
				const origCreate = mock.tabs.create.getMockImplementation();
				mock.tabs.create.mockImplementationOnce(async (props) => {
					const t = await origCreate?.(props);
					const u = String(props.url ?? "");
					if (u.includes("permission.html?token=")) {
						const tok = new URL(u).searchParams.get("token") ?? "";
						// Reopen prompt from originating tab (focuses existing promptTabId!) and reject wrong tab
						const r1 = vi.fn();
						ctrl.handleRuntimeMessage(
							{ type: "RQ_OPEN_PERMISSION_PROMPT", token: tok },
							{ id: mock.runtime.id, tab: { id: 999 } as chrome.tabs.Tab },
							r1,
						);
						expect(r1).toHaveBeenCalledWith({ ok: false });
						ctrl.handleRuntimeMessage(
							{ type: "RQ_OPEN_PERMISSION_PROMPT", token: tok },
							{ id: mock.runtime.id, tab: { id: 80 } as chrome.tabs.Tab },
							r1,
						);
						expect(r1).toHaveBeenCalledWith({ ok: true });
						setTimeout(() => {
							// Grant reported, but chrome.permissions.contains still false -> treated as denied!
							ctrl.handleRuntimeMessage(
								{ type: "RQ_PERMISSION_DECISION", token: tok, decision: "granted" },
								{ id: mock.runtime.id, url: mock.runtime.getURL("permission.html") },
								vi.fn(),
							);
						}, 10);
					}
					return t ?? ({ id: 901, url: u } as chrome.tabs.Tab);
				});
			}

			mock.scripting.executeScript.mockImplementation(async (inj) => {
				if (inj && typeof inj === "object" && "func" in inj) {
					if (scenario === "incomplete_frame") {
						return [
							{
								frameId: 5,
								result: {
									url: "https://boards.greenhouse.io/embed/1",
									origin: "https://boards.greenhouse.io",
									isTop: false,
									title: "Job",
									h1: "Job",
									textLength: 400,
									hasJsonLd: false,
									hasJobKeywords: true,
								},
							},
						];
					}
					return [];
				}
				return [];
			});

			mock.tabs.sendMessage.mockImplementation(async (_id, raw, opts) => {
				const msg = (raw ?? {}) as { type: string };
				const fId = (opts as { frameId?: number } | undefined)?.frameId ?? 0;
				if (msg.type === "RQ_PING") return { ok: true };
				if (msg.type === "RQ_EXTRACT_CURRENT") {
					if (fId === 0) {
						return {
							ok: false,
							adapter: "generic-fallback",
							embeddedFrameUrl:
								scenario === "hub_dest"
									? "https://hub.example.org/embed"
									: "https://boards.greenhouse.io/embed/1",
							completeness: { complete: false, confidence: "low", checkpoint: "not_job", missingFields: ["body"], warnings: [], failureReason: "Wrapper", nextAction: "" },
						};
					}
					return {
						ok: false,
						adapter: "greenhouse",
						completeness: { complete: false, confidence: "low", checkpoint: "none", missingFields: ["body"], warnings: [], failureReason: "Short", nextAction: "" },
					};
				}
				return { ok: true };
			});

			await ctrl.handleActionClick({ id: 80, url: parentUrl } as chrome.tabs.Tab);
			expect(mock.action.setBadgeText).toHaveBeenLastCalledWith({
				tabId: 80,
				text: "INC",
			});
		}

		// 2. Save All: login_wall stop + invalid URL skip + mid-run permission revocation before temp injection + cancel right before submit
		grantedOrigins.add("https://boards.greenhouse.io/*");
		mock.tabs.get.mockResolvedValue({
			id: 82,
			status: "complete",
			url: "https://boards.greenhouse.io/ex/jobs/1",
		} as chrome.tabs.Tab);
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_ENUMERATE_RESULTS") {
				return {
					site: "greenhouse",
					adapter: "greenhouse",
					scopeNote: "3 jobs",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [
						{ id: "bad", site: "web", title: "Bad", employer: "E", url: "javascript:void(0)", panelSelectable: false },
						{ id: "lw", site: "greenhouse", title: "Login Wall", employer: "E", url: "https://boards.greenhouse.io/ex/jobs/1", panelSelectable: false },
						{ id: "after", site: "greenhouse", title: "After", employer: "E", url: "https://boards.greenhouse.io/ex/jobs/2", panelSelectable: false },
					],
				};
			}
			if (msg.type === "RQ_EXTRACT_CURRENT") {
				return {
					ok: false,
					adapter: "greenhouse",
					completeness: { complete: false, confidence: "low", checkpoint: "login_wall", missingFields: ["login"], warnings: [], failureReason: "Login required", nextAction: "" },
				};
			}
			return { ok: true };
		});
		const lwSum = await ctrl.handleSaveAll({
			id: 81,
			url: "https://boards.greenhouse.io/ex",
		} as chrome.tabs.Tab);
		expect(lwSum?.skipped).toBe(1);
		expect(lwSum?.failed).toBe(1);
		expect(lwSum?.unattempted).toBe(1);
		expect(lwSum?.stopReason).toContain("sign-in session expired");

		// Mid-run permission revocation right before temp-tab injection
		let containsChecks = 0;
		mock.permissions.contains.mockImplementation(async () => {
			containsChecks += 1;
			// 1st call (pre-open): true, 2nd call (post-load before inject): false (revoked mid-run!)
			return containsChecks % 2 === 1;
		});
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const msg = (raw ?? {}) as { type: string };
			if (msg.type === "RQ_PING") return { ok: true };
			if (msg.type === "RQ_ENUMERATE_RESULTS") {
				return {
					site: "greenhouse",
					adapter: "greenhouse",
					scopeNote: "1 job",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [
						{ id: "rev1", site: "greenhouse", title: "Revoked", employer: "E", url: "https://boards.greenhouse.io/ex/jobs/1", panelSelectable: false },
					],
				};
			}
			return { ok: true };
		});
		const revSum = await ctrl.handleSaveAll({
			id: 83,
			url: "https://boards.greenhouse.io/ex",
		} as chrome.tabs.Tab);
		expect(revSum?.skipped).toBe(1);
		mock.permissions.contains.mockImplementation(async (req) =>
			(req.origins ?? []).every((o) => grantedOrigins.has(o)),
		);

		// 3. Pipeline scroll step limit & elapsed ceiling + shadow DOM hidden element stripping
		const capDoc = makeDoc(`<!doctype html><html><body>
			<div class="jobs-search-results-list" id="slist">
				<div role="button" componentkey="job-card-component-ref-1-4700000001"><p>Job 1</p></div>
			</div>
		</body></html>`);
		const slist = capDoc.getElementById("slist") as HTMLElement;
		Object.defineProperty(slist, "clientHeight", { value: 100, configurable: true });
		Object.defineProperty(slist, "scrollHeight", { value: 5000, configurable: true });
		const stepLimited = await enumerateResultsIncrementally(
			capDoc,
			"https://www.linkedin.com/jobs/search/",
			{ stepDelayMs: 0, maxSteps: 1 },
		);
		expect(stepLimited.uncertainCount).toBe(true);
		expect(stepLimited.scopeNote).toContain("Scroll limit reached");

		const timeLimited = await enumerateResultsIncrementally(
			capDoc,
			"https://www.linkedin.com/jobs/search/",
			{ stepDelayMs: 0, maxSteps: 5, maxElapsedMs: 0 },
		);
		expect(timeLimited.uncertainCount).toBe(true);
		expect(timeLimited.scopeNote).toContain("time limit");

		// Shadow DOM hidden style stripping + bare salary rejection + labeled Benefits stop heading
		const shDoc = makeDoc(`<!doctype html><html><body><main>
			<h1>Python Software Engineer</h1>
			<div class="company-name">Blue Ridge Labs</div>
			<div id="sh-host"></div>
			<p>Responsibilities: Build Python FastAPI APIs and PostgreSQL pipelines. Save $5 on snacks. Qualifications: 3+ years Python.</p>
			<p>Benefits:\nFull health insurance\n401(k) match\nQualifications:\nStop here</p>
			<a href="/jobs/br-1/apply">Apply now</a>
		</main></body></html>`);
		const shHost = shDoc.getElementById("sh-host");
		const shRoot = shHost?.attachShadow({ mode: "open" });
		if (shRoot) {
			shRoot.innerHTML =
				'<div style="display:none">shadow-secret-account</div><p>Shadow visible detail text.</p>';
		}
		const shRes = await runExtractionPipeline(
			shDoc,
			"https://blueridge.example.org/jobs/br-1",
			{ maxExpandWaitMs: 0 },
		);
		expect(shRes.ok).toBe(true);
		if (shRes.ok) {
			expect(shRes.payload.job.full_text).not.toContain("shadow-secret-account");
			expect(shRes.payload.job.full_text).toContain("Shadow visible detail text");
			expect(shRes.payload.job.salary_text).toBe("");
			expect(shRes.payload.job.benefits_text).toContain("Full health insurance");
			expect(shRes.payload.job.benefits_text).not.toContain("Stop here");
		}
	});

	it("exercises multi-frame ranking, LinkedIn/Indeed/Glassdoor detail-link & matching-title paths, and controller fallback guards", async () => {
		// 1. Multi-frame ranking comparator + non-http/short frame filtering
		const ranked = (await import("../../entrypoints/background/controller")).rankJobFrames([
			{ frameId: 1, url: "about:blank", origin: "null", isTop: false, title: "", h1: "", textLength: 500, hasJsonLd: true, hasJobKeywords: true },
			{ frameId: 2, url: "https://a.example/short", origin: "https://a.example", isTop: false, title: "", h1: "", textLength: 20, hasJsonLd: false, hasJobKeywords: false },
			{ frameId: 3, url: "https://a.example/embed/job", origin: "https://a.example", isTop: false, title: "Job A", h1: "", textLength: 300, hasJsonLd: false, hasJobKeywords: false },
			{ frameId: 4, url: "https://boards.greenhouse.io/acme/jobs/9", origin: "https://boards.greenhouse.io", isTop: false, title: "Job B", h1: "Job B", textLength: 1000, hasJsonLd: true, hasJobKeywords: true },
		]);
		expect(ranked.map((f) => f.frameId)).toEqual([4, 3]);

		// 2. LinkedIn: nested cards deduplicated, componentkey detail root, About-the-job nextElementSibling, matching title without explicit ID, currentJobId link inside detail
		const liNested = makeDoc(`<!doctype html><html><body><main>
			<div data-occludable-job-id="4001001" aria-label="Nested Aria Role">
				<div class="job-card-container" data-job-id="4001001">
					<button type="button"><span>Dismiss</span></button>
					<p>Promoted</p>
				</div>
			</div>
			<div componentkey="job-details-4001001">
				<h1>Nested Aria Role</h1>
				<div class="job-details-jobs-unified-top-card__bullet">Raleigh, NC · Remote</div>
				<a href="https://www.linkedin.com/jobs/search/?currentJobId=4001001">Permalink</a>
				<h2>About the job</h2>
				<div class="sibling-desc"><p>Responsibilities: Build Python FastAPI APIs and PostgreSQL data services in Raleigh, NC. Qualifications: 4+ years Python experience.</p></div>
			</div>
		</main></body></html>`);
		const liNestedAd = selectAdapter(
			new URL("https://www.linkedin.com/jobs/search/?currentJobId=4001001"),
			liNested,
		);
		const liNestedEnum = liNestedAd.enumerateResults?.({
			doc: liNested,
			url: new URL("https://www.linkedin.com/jobs/search/?currentJobId=4001001"),
		});
		expect(liNestedEnum?.jobs).toHaveLength(1);
		expect(liNestedEnum?.jobs[0]?.title).toBe("Nested Aria Role");
		const liNestedSel = liNestedAd.inspect({
			doc: liNested,
			url: new URL("https://www.linkedin.com/jobs/search/?currentJobId=4001001"),
		});
		expect(liNestedSel.detailJobId).toBe("4001001");
		expect(liNestedSel.descriptionEl?.className).toBe("sibling-desc");

		// 3. Indeed & Glassdoor: link-extracted IDs, recommendation exclusion, matching-title detail agreement, standalone pages
		const inMatch = makeDoc(`<!doctype html><html><body>
			<div data-testid="recommendations"><div class="job_seen_beacon"><a href="/viewjob?jk=rec999">Rec</a></div></div>
			<div class="job_seen_beacon"><a href="/viewjob?vjk=inmatch01">Senior Backend Engineer</a></div>
			<div class="job_seen_beacon"><p>No ID Card</p></div>
			<div class="jobsearch-RightPane">
				<h1 class="jobsearch-JobInfoHeader-title">Senior Backend Engineer - job post</h1>
				<a href="/viewjob?jk=inmatch01">Full link</a>
				<div id="jobDescriptionText"><p>Responsibilities: Build Python backend APIs in Raleigh, NC. Qualifications: 4+ years Python.</p></div>
			</div>
		</body></html>`);
		const inAd = selectAdapter(new URL("https://www.indeed.com/jobs?q=python&vjk=inmatch01"), inMatch);
		expect(inAd.inspect({ doc: inMatch, url: new URL("https://www.indeed.com/jobs?q=python&vjk=inmatch01") }).detailJobId).toBe("inmatch01");
		expect(inAd.enumerateResults?.({ doc: inMatch, url: new URL("https://www.indeed.com/jobs?q=python") }).jobs.map((j) => j.id)).toEqual(["inmatch01"]);

		const gdMatch = makeDoc(`<!doctype html><html><body>
			<div data-test="recommended-jobs"><li data-test="jobListing" data-jobid="99999999">Rec</li></div>
			<li data-test="jobListing"><a href="/job-listing/role?jobListingId=88776655">Staff Engineer</a></li>
			<li data-test="jobListing"><span>No id</span></li>
			<section data-test="job-details">
				<h1 data-test="job-title">Staff Engineer</h1>
				<a href="/job-listing/role?jobListingId=88776655">Detail link</a>
				<div data-test="jobDescriptionContent"><p>Responsibilities: Build Python backend systems in Raleigh, NC. Qualifications: 5+ years Python.</p></div>
			</section>
		</body></html>`);
		const gdAd = selectAdapter(new URL("https://www.glassdoor.com/Job/jobs.htm?jobListingId=88776655"), gdMatch);
		expect(gdAd.inspect({ doc: gdMatch, url: new URL("https://www.glassdoor.com/Job/jobs.htm?jobListingId=88776655") }).detailJobId).toBe("88776655");
		expect(gdAd.enumerateResults?.({ doc: gdMatch, url: new URL("https://www.glassdoor.com/Job/jobs.htm") }).jobs.map((j) => j.id)).toEqual(["88776655"]);

		// 4. Controller: double-click action guard, permissions.contains throw, executeScript throw, tabs.create throw, panelSelectable fallback -> temp tab, cancel right before submit
		const { mock, grantedOrigins } = createMockChrome();
		grantedOrigins.add("https://boards.greenhouse.io/*");
		await saveSettings("https://hub.example.org", "rqk_0123456789abcdef_secretsecretsecretsecret");

		// Overlapping single-click lock
		let releaseExtract!: () => void;
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const t = (raw as { type?: string })?.type;
			if (t === "RQ_PING") return { ok: true };
			if (t === "RQ_EXTRACT_CURRENT") {
				await new Promise<void>((r) => {
					releaseExtract = r;
				});
				return { ok: true, payload: sampleCap("dbl"), completeness: { complete: true, confidence: "high", checkpoint: "none", missingFields: [], warnings: [], failureReason: "", nextAction: "" }, jobKey: "gh:dbl" };
			}
			return { ok: true };
		});
		const lockCtrl = new CaptureController({
			pacingMs: 0,
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async (_u, init) => {
					if (init?.method === "HEAD") return headOk();
					return new Response(
						JSON.stringify({ schema_version: 1, request_id: "req-cov-dbl", result: "saved", posting_id: "cap_dbl", version: 1, detail_path: "/jobs/cap_dbl", assessment_state: "ready" }),
						{ status: 201, headers: { "content-type": "application/json" } },
					);
				}),
			},
		});
		const pFirst = lockCtrl.handleActionClick({ id: 90, url: "https://boards.greenhouse.io/ex/jobs/dbl" } as chrome.tabs.Tab);
		const pSecond = lockCtrl.handleActionClick({ id: 90, url: "https://boards.greenhouse.io/ex/jobs/dbl" } as chrome.tabs.Tab);
		await pSecond;
		await vi.waitFor(() => expect(typeof releaseExtract).toBe("function"));
		releaseExtract();
		await pFirst;

		// permissions.contains throws -> returns false cleanly; executeScript throws -> returns [] cleanly
		mock.permissions.contains.mockRejectedValueOnce(new Error("perm error"));
		mock.scripting.executeScript.mockRejectedValueOnce(new Error("script error"));
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const t = (raw as { type?: string })?.type;
			if (t === "RQ_PING") return { ok: true };
			if (t === "RQ_EXTRACT_CURRENT") {
				return { ok: false, adapter: "generic", embeddedFrameUrl: "https://boards.greenhouse.io/embed/fail", completeness: { complete: false, confidence: "low", checkpoint: "not_job", missingFields: ["body"], warnings: [], failureReason: "No body", nextAction: "" } };
			}
			return { ok: true };
		});
		mock.tabs.create.mockRejectedValueOnce(new Error("tab create blocked"));
		const errCtrl = new CaptureController({ pacingMs: 0, permissionTimeoutMs: 25 });
		await errCtrl.handleActionClick({ id: 91, url: "https://careers.example.org/p" } as chrome.tabs.Tab);

		// Cancel right before submit & panelSelectable fallback to temp tab
		mock.permissions.contains.mockResolvedValue(true);
		const cancelBeforeSubCtrl = new CaptureController({
			pacingMs: 0,
			hubDeps: { hasOriginPermission: async () => true, fetchImpl: vi.fn(async () => headOk()) },
		});
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const t = (raw as { type?: string })?.type;
			if (t === "RQ_PING") return { ok: true };
			if (t === "RQ_ENUMERATE_RESULTS") {
				return {
					site: "linkedin",
					adapter: "linkedin",
					scopeNote: "1 job",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [
						{ id: "fb1", site: "linkedin", title: "Fallback", employer: "E", url: "https://boards.greenhouse.io/ex/jobs/fb1", panelSelectable: true, cardSelector: ".missing-card" },
					],
				};
			}
			if (t === "RQ_SELECT_AND_EXTRACT") {
				// Panel extraction fails -> falls back to temp tab!
				return { ok: false, adapter: "panel-select", completeness: { complete: false, confidence: "low", checkpoint: "none", missingFields: ["card"], warnings: [], failureReason: "Missing", nextAction: "" } };
			}
			if (t === "RQ_EXTRACT_CURRENT") {
				// Cancel right as temp-tab extraction returns -> never submits!
				cancelBeforeSubCtrl.handleTabRemoved(92);
				return { ok: true, payload: sampleCap("fb1"), completeness: { complete: true, confidence: "high", checkpoint: "none", missingFields: [], warnings: [], failureReason: "", nextAction: "" }, jobKey: "gh:fb1" };
			}
			return { ok: true };
		});
		const cbsSum = await cancelBeforeSubCtrl.handleSaveAll({ id: 92, url: "https://www.linkedin.com/jobs/search/" } as chrome.tabs.Tab);
		expect(cbsSum?.cancelled).toBe(true);
		expect(cbsSum?.saved).toBe(0);
		mock.permissions.contains.mockImplementation(async (req) =>
			(req.origins ?? []).every((o) => grantedOrigins.has(o)),
		);

		// Search query sort comparator with duplicate keys
		expect(
			isSearchQueryChanged(
				new URL("https://example.org/jobs?a=1&a=2&b=3"),
				new URL("https://example.org/jobs?b=3&a=2&a=1"),
			),
		).toBe(false);

		// Pipeline parentUrl provenance, visibility:hidden + visible inline style, JSON-LD-only description, live window location, and link-based card lookup
		const jsonLdOnly = makeDoc(`<!doctype html><html><head>
			<script type="application/ld+json">${JSON.stringify({
				"@type": "JobPosting",
				title: "Embedded ATS Engineer",
				hiringOrganization: { name: "ATS Co" },
				url: "https://boards.greenhouse.io/ats/jobs/555",
				description: "<p>Responsibilities: Build Python FastAPI APIs and PostgreSQL data pipelines in Raleigh, NC. Qualifications: 4+ years Python experience.</p>",
			})}</script>
		</head><body><main><div style="color:red">Header</div><div style="visibility:hidden">Hidden text</div></main></body></html>`);
		const pRes = await runExtractionPipeline(
			jsonLdOnly,
			"https://boards.greenhouse.io/ats/jobs/555",
			{
				parentUrl: "https://careers.employer.example/openings/555",
				maxExpandWaitMs: 0,
			},
		);
		expect(pRes.ok).toBe(true);
		if (pRes.ok) {
			expect(pRes.payload.extraction.parent_url).toBe(
				"https://careers.employer.example/openings/555",
			);
			expect(pRes.payload.source.alternate_urls).toContain(
				"https://careers.employer.example/openings/555",
			);
		}

		// Link-based virtual scroll card recovery when cardSelector changed after rerender
		const linkDoc = makeDoc(`<!doctype html><html><body>
			<div class="jobs-search-results-list" id="lsc"></div>
			<div class="jobs-search__job-details--wrapper" data-job-details-id="4888000011">
				<h1>Role 11</h1><div class="job-details-jobs-unified-top-card__company-name">Co</div>
				<div id="job-details"><p>Responsibilities: Build Python FastAPI APIs and PostgreSQL services for Role 11 in Raleigh, NC. Qualifications: 4+ years Python.</p></div>
			</div>
		</body></html>`);
		const lsc = linkDoc.getElementById("lsc") as HTMLElement;
		Object.defineProperty(lsc, "clientHeight", { value: 150, configurable: true });
		Object.defineProperty(lsc, "scrollHeight", { value: 450, configurable: true });
		lsc.addEventListener("scroll", () => {
			lsc.innerHTML = `<li data-other="1"><a href="/jobs/view/4888000011">Role 11</a></li>`;
		});
		const byLinkRes = await selectCardAndExtract(
			linkDoc,
			"https://www.linkedin.com/jobs/search/",
			".stale-selector-that-missed",
			"4888000011",
			200,
		);
		expect(byLinkRes.ok).toBe(true);

		// Options page: remove returns false warning + missing chrome.permissions fallback + empty blur
		const { initOptionsPage } = await import(
			"../../entrypoints/options/options_page"
		);
		const optHtml = readFileSync(
			resolve(process.cwd(), "entrypoints/options/index.html"),
			"utf8",
		);
		const optDoc = makeDoc(optHtml);
		const optPage = initOptionsPage(optDoc, {
			getGrantedOrigins: async () => ["https://locked.example/*"],
			removeOriginPermission: async () => false,
		});
		await optPage.refresh();
		optDoc
			.querySelector<HTMLButtonElement>("#optional-origins-list button")
			?.click();
		await vi.waitFor(() => {
			expect(
				optDoc.getElementById("site-perms-status")?.textContent,
			).toContain("could not be removed");
		});
		const uIn = optDoc.getElementById("hub-url") as HTMLInputElement;
		const kIn = optDoc.getElementById("api-key") as HTMLInputElement;
		uIn.value = "";
		uIn.dispatchEvent(new Event("blur"));
		kIn.value = "";
		kIn.dispatchEvent(new Event("blur"));

		// Controller: probeFrameInPage empty body, injectCaptureScript without frameId, invalid embeddedFrameUrl, tabs.get null
		document.body.innerHTML = "";
		expect(probeFrameInPage().h1).toBe("");
		mock.tabs.sendMessage.mockResolvedValueOnce({ ok: false });
		await lockCtrl.injectCaptureScript(95);
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const t = (raw as { type?: string })?.type;
			if (t === "RQ_PING") return { ok: true };
			if (t === "RQ_EXTRACT_CURRENT") {
				return {
					ok: false,
					adapter: "generic",
					embeddedFrameUrl: "http://insecure-frame.example/job",
					completeness: { complete: false, confidence: "low", checkpoint: "not_job", missingFields: ["body"], warnings: [], failureReason: "No body", nextAction: "" },
				};
			}
			return { ok: true };
		});
		await lockCtrl.handleActionClick({ id: 96, url: "https://careers.example.org/x" } as chrome.tabs.Tab);
		expect(mock.action.setBadgeText).toHaveBeenLastCalledWith({ tabId: 96, text: "INC" });

		// 5. Additional real edge cases: ambiguous_selection, cancel via RQ_CANCEL_BATCH during HEAD, source tab closed during permission wait, source tab navigated during batch permission grant, temp tab redirected to http://insecure, and missing chrome.permissions on Options
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const t = (raw as { type?: string })?.type;
			if (t === "RQ_PING") return { ok: true };
			if (t === "RQ_EXTRACT_CURRENT") {
				return {
					ok: false,
					adapter: "generic",
					completeness: { complete: false, confidence: "low", checkpoint: "ambiguous_selection", missingFields: ["selected"], warnings: [], failureReason: "", nextAction: "" },
				};
			}
			return { ok: true };
		});
		await lockCtrl.handleActionClick({ id: 97, url: "https://careers.example.org/list" } as chrome.tabs.Tab);
		expect(mock.action.setBadgeText).toHaveBeenLastCalledWith({ tabId: 97, text: "?" });

		// Cancel during HEAD check -> stops cleanly before enumeration
		let cancelDuringHeadCtrl!: CaptureController;
		cancelDuringHeadCtrl = new CaptureController({
			pacingMs: 0,
			hubDeps: {
				hasOriginPermission: async () => true,
				fetchImpl: vi.fn(async () => {
					cancelDuringHeadCtrl.handleTabRemoved(98);
					return headOk();
				}),
			},
		});
		const preEnumCancel = await cancelDuringHeadCtrl.handleSaveAll({ id: 98, url: "https://careers.example.org/search" } as chrome.tabs.Tab);
		expect(preEnumCancel?.cancelled).toBe(true);

		// Active RQ_CANCEL_BATCH during enumeration & source tab closed during permission prompt & temp tab insecure redirect
		let capturedOpId = "";
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const m = (raw ?? {}) as { type?: string; operationId?: string };
			if (m.type === "RQ_PING") return { ok: true };
			if (m.type === "RQ_SHOW_TOAST" && m.operationId) {
				capturedOpId = m.operationId;
				const cancelResp = vi.fn();
				lockCtrl.handleRuntimeMessage(
					{ type: "RQ_CANCEL_BATCH", operationId: capturedOpId },
					{ id: mock.runtime.id },
					cancelResp,
				);
			}
			if (m.type === "RQ_ENUMERATE_RESULTS") {
				return {
					site: "greenhouse",
					adapter: "greenhouse",
					scopeNote: "1 job",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [
						{ id: "c1", site: "greenhouse", title: "C1", employer: "E", url: "https://boards.greenhouse.io/ex/jobs/c1", panelSelectable: false },
					],
				};
			}
			return { ok: true };
		});
		const cancelledByMsg = await lockCtrl.handleSaveAll({ id: 99, url: "https://boards.greenhouse.io/ex" } as chrome.tabs.Tab);
		expect(cancelledByMsg?.cancelled).toBe(true);

		// Source tab closed while awaiting permission prompt
		const permCloseCtrl = new CaptureController({
			pacingMs: 0,
			permissionTimeoutMs: 500,
			hubDeps: { hasOriginPermission: async () => true, fetchImpl: vi.fn(async () => headOk()) },
		});
		grantedOrigins.delete("https://needs-perm-close.example/*");
		const origCreate2 = mock.tabs.create.getMockImplementation();
		mock.tabs.create.mockImplementationOnce(async (props) => {
			const t = await origCreate2?.(props);
			setTimeout(() => permCloseCtrl.handleTabRemoved(101), 10);
			return t ?? ({ id: 911, url: props.url } as chrome.tabs.Tab);
		});
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const m = (raw ?? {}) as { type?: string };
			if (m.type === "RQ_PING") return { ok: true };
			if (m.type === "RQ_ENUMERATE_RESULTS") {
				return {
					site: "web",
					adapter: "generic",
					scopeNote: "1 job",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [{ id: "p1", site: "web", title: "P1", employer: "E", url: "https://needs-perm-close.example/j/1", panelSelectable: false }],
				};
			}
			return { ok: true };
		});
		const closedOnPerm = await permCloseCtrl.handleSaveAll({ id: 101, url: "https://careers.example.org/s" } as chrome.tabs.Tab);
		expect(closedOnPerm?.cancelled).toBe(true);

		// Temp detail tab redirects to insecure http://non-loopback -> skipped, never injected!
		grantedOrigins.add("https://insecure-redir.example/*");
		mock.tabs.get.mockResolvedValue({ id: 505, status: "complete", url: "http://plain-http.example/login" } as chrome.tabs.Tab);
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const m = (raw ?? {}) as { type?: string };
			if (m.type === "RQ_PING") return { ok: true };
			if (m.type === "RQ_ENUMERATE_RESULTS") {
				return {
					site: "web",
					adapter: "generic",
					scopeNote: "1 job",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [{ id: "ir1", site: "web", title: "IR1", employer: "E", url: "https://insecure-redir.example/j/1", panelSelectable: false }],
				};
			}
			return { ok: true };
		});
		const redirHttpSum = await permCloseCtrl.handleSaveAll({ id: 102, url: "https://careers.example.org/s" } as chrome.tabs.Tab);
		expect(redirHttpSum?.skipped).toBe(1);

		// Source tab navigated away while waiting for batch host permission grant
		grantedOrigins.delete("https://nav-after-grant.example/*");
		mock.tabs.get.mockResolvedValue({ id: 103, status: "complete", url: "https://other-origin.example/away" } as chrome.tabs.Tab);
		mock.tabs.create.mockImplementationOnce(async (props) => {
			const t = await origCreate2?.(props);
			const u = String(props.url ?? "");
			if (u.includes("permission.html?token=")) {
				const tok = new URL(u).searchParams.get("token") ?? "";
				setTimeout(() => {
					grantedOrigins.add("https://nav-after-grant.example/*");
					permCloseCtrl.handleRuntimeMessage(
						{ type: "RQ_PERMISSION_DECISION", token: tok, decision: "granted" },
						{ id: mock.runtime.id, url: mock.runtime.getURL("permission.html") },
						vi.fn(),
					);
				}, 10);
			}
			return t ?? ({ id: 912, url: u } as chrome.tabs.Tab);
		});
		mock.tabs.sendMessage.mockImplementation(async (_id, raw) => {
			const m = (raw ?? {}) as { type?: string };
			if (m.type === "RQ_PING") return { ok: true };
			if (m.type === "RQ_ENUMERATE_RESULTS") {
				return {
					site: "web",
					adapter: "generic",
					scopeNote: "1 job",
					uncertainCount: false,
					duplicateCount: 0,
					jobs: [{ id: "nag1", site: "web", title: "NAG1", employer: "E", url: "https://nav-after-grant.example/j/1", panelSelectable: false }],
				};
			}
			return { ok: true };
		});
		const navAfterGrant = await permCloseCtrl.handleSaveAll({ id: 103, url: "https://careers.example.org/s" } as chrome.tabs.Tab);
		expect(navAfterGrant?.cancelled).toBe(true);

		// Options page when chrome.permissions API is unavailable
		const savedPerms = mock.permissions;
		(mock as Record<string, unknown>).permissions = undefined;
		const optDoc2 = makeDoc(optHtml);
		const optPage2 = initOptionsPage(optDoc2, {
			hubDeps: { fetchImpl: vi.fn(async () => headOk()) },
		});
		await optPage2.refresh();
		(optDoc2.getElementById("hub-url") as HTMLInputElement).value = "https://hub.example.org";
		(optDoc2.getElementById("api-key") as HTMLInputElement).value = "rqk_1234567890abcdef_secret";
		optDoc2.getElementById("api-key")?.dispatchEvent(new Event("input"));
		optDoc2.getElementById("test-btn")?.click();
		await vi.waitFor(() => {
			expect(optDoc2.getElementById("status-box")?.textContent).toContain("no job was saved");
		});
		(mock as Record<string, unknown>).permissions = savedPerms;

		// Standalone LinkedIn / Indeed / Glassdoor detail URLs + non-scrollable incremental enumeration + plain-$ non-USD context + aria-label expand button
		const standaloneCases: [string, string][] = [
			[
				"https://www.linkedin.com/jobs/view/senior-python-4123456789/",
				`<html><body><main><h1>Senior Python</h1><div class="jobs-unified-top-card__company-name">Acme</div><div id="job-details"><button aria-label="Show more"></button><p>Responsibilities: Build Python FastAPI APIs and PostgreSQL data services in Raleigh, NC. Qualifications: 4+ years Python. Pay: $130,000 CAD Canadian dollars per year.</p></div></main></body></html>`,
			],
			[
				"https://www.indeed.com/viewjob?jk=standalonejk123",
				`<html><body><main><h1>Python API Dev</h1><div data-testid="inlineHeader-companyName">Acme</div><div id="jobDescriptionText"><p>Responsibilities: Build Python FastAPI APIs and PostgreSQL services in Raleigh, NC. Qualifications: 4+ years Python experience.</p></div></main></body></html>`,
			],
			[
				"https://www.glassdoor.com/job-listing/python-dev-JV_IC1.htm?jl=9123456789",
				`<html><body><main><h1 data-test="job-title">Python Dev</h1><div data-test="employer-name">Acme</div><div data-test="jobDescriptionContent"><p>Responsibilities: Build Python FastAPI APIs and PostgreSQL pipelines in Raleigh, NC. Qualifications: 4+ years Python experience.</p></div></main></body></html>`,
			],
		];
		for (const [u, html] of standaloneCases) {
			const d = makeDoc(html);
			const btn = d.querySelector("button");
			btn?.addEventListener("click", () => btn.setAttribute("aria-expanded", "true"));
			const res = await runExtractionPipeline(d, u, { maxExpandWaitMs: 0 });
			expect(res.ok).toBe(true);
			await enumerateResultsIncrementally(d, u, { stepDelayMs: 0 });
		}

		// Exercise new Fix 5 JSON-LD fields (jobBenefits, incentiveCompensation, workHours, experienceRequirements, department/industry) + non-2-col table + blank line inside Benefits section
		const richLdDoc = makeDoc(`<!doctype html><html><head>
			<script type="application/ld+json">${JSON.stringify({
				"@type": "JobPosting",
				title: "Data Engineer",
				hiringOrganization: { name: "Piedmont Labs" },
				industry: "FinTech",
				workHours: "40 hours per week, flexible",
				experienceRequirements: "Mid-Senior",
				incentiveCompensation: "10% annual bonus",
				jobBenefits: ["Medical insurance", "401k match"],
				description: "<p>Responsibilities: Build Python data pipelines and SQL services in Raleigh, NC. Qualifications: 4+ years Python experience.</p>",
			})}</script>
		</head><body><main>
			<h1>Data Engineer</h1>
			<table><tr><th>A</th><th>B</th><th>C</th></tr><tr><td>1</td><td>2</td><td>3</td></tr></table>
			<dl><dt>Department</dt><dd hidden>Hidden Dept</dd><dt>Empty</dt><dd>   </dd></dl>
			<div style="visibility:hidden">Hidden span</div>
		</main></body></html>`);
		const richRes = await runExtractionPipeline(
			richLdDoc,
			"https://piedmont.example.org/jobs/data-1",
			{ maxExpandWaitMs: 0 },
		);
		expect(richRes.ok).toBe(true);
		if (richRes.ok) {
			expect(richRes.payload.job.department).toBe("FinTech");
			expect(richRes.payload.job.schedule).toContain("40 hours");
			expect(richRes.payload.job.seniority).toBe("Mid-Senior");
			expect(richRes.payload.job.bonus_text).toContain("10% annual bonus");
			expect(richRes.payload.job.benefits_text).toContain("Medical insurance");
		}
	});
});
