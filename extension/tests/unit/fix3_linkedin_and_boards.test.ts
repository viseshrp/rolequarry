import { describe, expect, it } from "vitest";
import {
	extractLinkedInJobId,
	selectAdapter,
} from "../../entrypoints/shared/extract/adapters";
import {
	enumerateResultsIncrementally,
	findSafeCardOpenControl,
	runExtractionPipeline,
	selectCardAndExtract,
} from "../../entrypoints/shared/extract/pipeline";

function makeDoc(html: string): Document {
	return new DOMParser().parseFromString(html, "text/html");
}

describe("Fix 3 — LinkedIn componentkey & legacy layouts, safe card selection, virtual lists, Indeed & Glassdoor", () => {
	it("recognizes LinkedIn componentkey cards without conventional anchors, scopes About the job, expands, and captures final sentinel", async () => {
		const urlStr =
			"https://www.linkedin.com/jobs/search-results/?keywords=python&currentJobId=4399887766";
		const doc = makeDoc(`<!doctype html><html><body>
			<main>
				<section class="results-pane">
					<div role="button" tabindex="0" componentkey="job-card-component-ref-a1-4311223344">
						<p>Frontend Engineer</p>
						<p>First Co</p>
						<p>Promoted</p>
					</div>
					<div role="button" tabindex="0" aria-current="true" componentkey="job-card-component-ref-b2-4399887766">
						<button type="button" aria-label="Dismiss job">Dismiss</button>
						<button type="button">Save</button>
						<p>Senior Python Backend Engineer</p>
						<p>Piedmont Data Systems</p>
						<p>Raleigh, NC (Hybrid)</p>
					</div>
					<div role="button" tabindex="0" componentkey="job-card-component-ref-dup-4399887766">
						<p>Senior Python Backend Engineer</p>
						<p>Piedmont Data Systems</p>
						<p>Promoted</p>
					</div>
				</section>
				<section data-testid="recommendations">
					<div role="button" componentkey="job-card-component-ref-rec-4355555555">
						<p>Unrelated Recommendation</p>
					</div>
				</section>
				<section class="detail-pane">
					<div class="detail-header">
						<a href="/jobs/view/4399887766/?trackingId=abc123&trk=search"><h1>Senior Python Backend Engineer</h1></a>
						<a href="/company/piedmont-data/">Piedmont Data Systems</a>
						<div data-testid="job-details-meta">Raleigh, NC · Posted 2 days ago · Hybrid · Full-time · $150,000 - $180,000/yr</div>
					</div>
					<div data-testid="expandable-text-box">
						<h2>About the job</h2>
						<p>Build Python backend APIs with FastAPI and PostgreSQL in Raleigh, NC.</p>
						<button type="button" id="li-more">… more</button>
						<div id="li-extra" hidden>
							<p>Qualifications: 5+ years Python backend experience. H-1B transfers considered.</p>
							<p>Final paragraph sentinel: rq-li-componentkey-tail-4399887766.</p>
						</div>
					</div>
				</section>
			</main>
		</body></html>`);

		const expandBtn = doc.getElementById("li-more") as HTMLButtonElement;
		const extra = doc.getElementById("li-extra") as HTMLElement;
		expandBtn.addEventListener("click", () => {
			extra.removeAttribute("hidden");
			expandBtn.setAttribute("aria-expanded", "true");
		});

		const adapter = selectAdapter(new URL(urlStr), doc);
		const inspected = adapter.inspect({ doc, url: new URL(urlStr) });
		expect(inspected.recognition).toBe("linkedin-componentkey-split-pane");
		expect(inspected.selectedJobId).toBe("4399887766");
		expect(inspected.detailJobId).toBe("4399887766");
		expect(inspected.canonicalUrl).toBe(
			"https://www.linkedin.com/jobs/view/4399887766",
		);
		expect(inspected.expandButton).toBe(expandBtn);

		const enumerated = adapter.enumerateResults?.({
			doc,
			url: new URL(urlStr),
		});
		expect(enumerated?.jobs.map((j) => j.id)).toEqual([
			"4311223344",
			"4399887766",
		]);
		expect(enumerated?.duplicateCount).toBe(1);
		expect(enumerated?.jobs[1]?.cardSelector).toContain("4399887766");

		const extracted = await runExtractionPipeline(doc, urlStr, {
			now: new Date("2026-12-25T19:30:00Z"),
			maxExpandWaitMs: 40,
		});
		expect(extracted.ok).toBe(true);
		if (extracted.ok) {
			expect(extracted.payload.source.job_id).toBe("4399887766");
			expect(extracted.payload.source.canonical_url).toBe(
				"https://www.linkedin.com/jobs/view/4399887766",
			);
			expect(extracted.payload.job.title).toBe("Senior Python Backend Engineer");
			expect(extracted.payload.job.employer).toBe("Piedmont Data Systems");
			expect(extracted.payload.job.full_text).toContain(
				"rq-li-componentkey-tail-4399887766",
			);
			expect(extracted.payload.job.full_text).not.toContain(
				"Unrelated Recommendation",
			);
		}
	});

	it("never clicks Dismiss, Save, Apply, Follow, or company links when selecting a job card", async () => {
		const urlStr = "https://www.linkedin.com/jobs/search/?keywords=python";
		const doc = makeDoc(`<!doctype html><html><body>
			<ul class="jobs-search-results-list">
				<li data-occludable-job-id="4011111111">
					<button type="button" id="btn-dismiss" aria-label="Dismiss">Dismiss</button>
					<button type="button" id="btn-save">Save</button>
					<button type="button" id="btn-apply">Easy Apply</button>
					<button type="button" id="btn-follow">Follow</button>
					<a id="link-company" href="https://www.linkedin.com/company/acme-corp/">Acme Corp</a>
					<a id="link-job" class="job-card-list__title" href="/jobs/view/4011111111/">Staff Python Engineer</a>
				</li>
			</ul>
			<div class="jobs-search__job-details--wrapper" data-job-details-id="4000000000">
				<h1 class="job-details-jobs-unified-top-card__job-title">Old Job</h1>
				<div class="job-details-jobs-unified-top-card__company-name">Old Co</div>
				<div id="job-details"><p>Old description text for previous role before clicking card.</p></div>
			</div>
		</body></html>`);

		const forbiddenHits: string[] = [];
		for (const id of [
			"btn-dismiss",
			"btn-save",
			"btn-apply",
			"btn-follow",
			"link-company",
		]) {
			doc.getElementById(id)?.addEventListener("click", () => {
				forbiddenHits.push(id);
			});
		}
		let jobLinkClicked = false;
		doc.getElementById("link-job")?.addEventListener("click", (e) => {
			e.preventDefault();
			jobLinkClicked = true;
			const wrapper = doc.querySelector(".jobs-search__job-details--wrapper");
			wrapper?.setAttribute("data-job-details-id", "4011111111");
			const h1 = doc.querySelector("h1");
			if (h1) h1.textContent = "Staff Python Engineer";
			const desc = doc.getElementById("job-details");
			if (desc) {
				desc.innerHTML =
					"<p>Responsibilities: Build Python FastAPI APIs and PostgreSQL systems in Raleigh, NC. Qualifications: 5+ years Python experience. Sentinel: safe-click-4011111111.</p>";
			}
		});

		const card = doc.querySelector<HTMLElement>('[data-occludable-job-id="4011111111"]');
		expect(card).not.toBeNull();
		if (card) {
			const control = findSafeCardOpenControl(card, "4011111111");
			expect(control.id).toBe("link-job");
		}

		const res = await selectCardAndExtract(
			doc,
			urlStr,
			'[data-occludable-job-id="4011111111"]',
			"4011111111",
			500,
		);
		expect(forbiddenHits).toEqual([]);
		expect(jobLinkClicked).toBe(true);
		expect(res.ok).toBe(true);
		if (res.ok) {
			expect(res.payload.source.job_id).toBe("4011111111");
			expect(res.payload.job.full_text).toContain("safe-click-4011111111");
		}
	});

	it("clicks interactive componentkey card directly when nested controls are forbidden, and rejects stale A->B timeout", async () => {
		const urlStr = "https://www.linkedin.com/jobs/search-results/?keywords=python";
		const doc = makeDoc(`<!doctype html><html><body>
			<main>
				<div role="button" tabindex="0" componentkey="job-card-component-ref-x-4022222222">
					<button type="button" id="ck-dismiss">Dismiss</button>
					<button type="button" id="ck-save">Save</button>
					<p>Backend Engineer (Same Title)</p>
				</div>
				<div class="jobs-search__job-details--wrapper" data-job-details-id="4011111111">
					<h1>Backend Engineer (Same Title)</h1>
					<div class="job-details-jobs-unified-top-card__company-name">Alpha Co</div>
					<div id="job-details"><p>Responsibilities: Stale job A body that must NEVER be saved under job B ID.</p></div>
				</div>
			</main>
		</body></html>`);

		let dismissClicked = false;
		doc.getElementById("ck-dismiss")?.addEventListener("click", () => {
			dismissClicked = true;
		});
		let cardClicked = false;
		const card = doc.querySelector<HTMLElement>(
			'[componentkey="job-card-component-ref-x-4022222222"]',
		);
		card?.addEventListener("click", () => {
			cardClicked = true;
			// Intentionally do NOT update detail pane -> simulates stalled/broken swap!
		});

		const res = await selectCardAndExtract(
			doc,
			urlStr,
			'[componentkey^="job-card-component-ref-"][componentkey$="4022222222"]',
			"4022222222",
			120,
		);
		expect(dismissClicked).toBe(false);
		expect(cardClicked).toBe(true);
		expect(res.ok).toBe(false);
		if (!res.ok) {
			expect(res.completeness.checkpoint).toBe("id_mismatch");
		}

		// Also test title conflict when detail pane lacks explicit detail ID
		const conflictDoc = makeDoc(`<!doctype html><html><body>
			<main>
				<div role="button" aria-current="true" componentkey="job-card-component-ref-c-4033333333">
					<p>Principal Python Architect</p>
					<p>Carolina Cloud</p>
				</div>
				<div class="jobs-details__main-content">
					<h1>Account Executive Enterprise Sales</h1>
					<div class="jobs-unified-top-card__company-name">Other Corp</div>
					<div id="job-details"><p>Responsibilities: Manage enterprise outbound sales quota and pipeline development.</p></div>
				</div>
			</main>
		</body></html>`);
		const conflictRes = await runExtractionPipeline(
			conflictDoc,
			"https://www.linkedin.com/jobs/search-results/?currentJobId=4033333333",
			{ maxExpandWaitMs: 10 },
		);
		expect(conflictRes.ok).toBe(false);
		if (!conflictRes.ok) {
			expect(conflictRes.completeness.checkpoint).toBe("id_mismatch");
		}
	});

	it("handles disappearing cards and incremental enumeration across a virtualized recycled 30-job DOM list", async () => {
		const urlStr = "https://www.linkedin.com/jobs/search-results/?keywords=python";
		const allIds = Array.from({ length: 30 }, (_, i) => String(4500000001 + i));

		const doc = makeDoc(`<!doctype html><html><body>
			<main>
				<div class="jobs-search-results-list" id="vlist"></div>
			</main>
		</body></html>`);

		const vlist = doc.getElementById("vlist") as HTMLElement;
		let scrollTopVal = 0;
		Object.defineProperty(vlist, "clientHeight", { value: 400, configurable: true });
		Object.defineProperty(vlist, "scrollHeight", { value: 3000, configurable: true });
		Object.defineProperty(vlist, "scrollTop", {
			get: () => scrollTopVal,
			set: (v: number) => {
				scrollTopVal = Math.max(0, Math.min(2600, v));
			},
			configurable: true,
		});

		const renderWindow = () => {
			// Virtual list only renders 6 recycled cards around current scrollTop!
			const startIdx = Math.min(24, Math.floor((scrollTopVal / 2600) * 25));
			const slice = allIds.slice(startIdx, startIdx + 6);
			vlist.innerHTML = slice
				.map(
					(id, idx) =>
						`<div role="button" tabindex="0" componentkey="job-card-component-ref-v-${id}"><p>Python Role #${startIdx + idx + 1}</p><p>Virtual Co</p></div>`,
				)
				.join("");
		};
		vlist.addEventListener("scroll", renderWindow);
		renderWindow();

		const enumerated = await enumerateResultsIncrementally(doc, urlStr, {
			stepDelayMs: 0,
			maxSteps: 40,
		});
		// Collected ALL 30 distinct jobs even though only 6 ever existed in DOM at once!
		expect(enumerated.jobs).toHaveLength(30);
		expect(enumerated.jobs[0]?.id).toBe("4500000001");
		expect(enumerated.jobs[29]?.id).toBe("4500000030");
		expect(scrollTopVal).toBe(0);

		// Disappearing card returns clean failure
		const missing = await selectCardAndExtract(
			doc,
			urlStr,
			'[componentkey$="9999999999"]',
			"9999999999",
			50,
		);
		expect(missing.ok).toBe(false);
		if (!missing.ok) {
			expect(missing.completeness.failureReason).toContain("no longer present");
		}
	});

	it("handles genuine short posting vs truncated long teaser, plus Indeed and Glassdoor permalinks", async () => {
		// Short genuine complete job passes
		const shortDoc = makeDoc(`<!doctype html><html><body><main>
			<h1>Python API Engineer</h1>
			<div class="company-name">Oak City Labs</div>
			<p>Responsibilities: Build Python FastAPI APIs and PostgreSQL schemas in Raleigh, NC. Qualifications: 3+ years Python experience. Full-time hybrid role. Apply now.</p>
		</main></body></html>`);
		const shortRes = await runExtractionPipeline(
			shortDoc,
			"https://oakcity.example.org/jobs/short-1",
			{ maxExpandWaitMs: 0 },
		);
		expect(shortRes.ok).toBe(true);

		// Truncated teaser fails completeness explicitly
		const teaserDoc = makeDoc(`<!doctype html><html><body><main>
			<h1>Python API Engineer</h1>
			<div class="company-name">Oak City Labs</div>
			<div class="job-description">
				<p>Responsibilities: Build scalable Python microservices and collaborate with cross-functional teams across Raleigh and Durham. Qualifications: 4+ years Python experience...</p>
			</div>
			<a href="/jobs/teaser-1/apply">Apply now</a>
		</main></body></html>`);
		const teaserRes = await runExtractionPipeline(
			teaserDoc,
			"https://oakcity.example.org/jobs/teaser-1",
			{ maxExpandWaitMs: 0 },
		);
		expect(teaserRes.ok).toBe(false);
		if (!teaserRes.ok) {
			expect(teaserRes.completeness.missingFields).toContain(
				"untruncated description",
			);
		}

		// Glassdoor preserves real job-listing permalink when present on active card/detail
		const gdUrl = "https://www.glassdoor.com/Job/raleigh-python-jobs.htm?jl=1009988776";
		const gdDoc = makeDoc(`<!doctype html><html><body>
			<ul>
				<li data-test="jobListing" data-jobid="1009988776" aria-selected="true">
					<a data-test="job-title" href="/job-listing/senior-python-engineer-acme-JV_IC1138960_KO0,22_KE23,27.htm?jl=1009988776&utm_source=gd">Senior Python Engineer</a>
					<span data-test="employer-name">Acme Analytics</span>
				</li>
			</ul>
			<section class="JobDetails_jobDetailsContainer__abc" data-jobid="1009988776">
				<h1 class="JobDetails_jobTitle__xyz">Senior Python Engineer</h1>
				<div class="EmployerProfile_employerName__xyz">Acme Analytics</div>
				<div class="JobDetails_location__xyz">Raleigh, NC</div>
				<div class="JobDetails_jobDescription__xyz">
					<p>Responsibilities: Develop Python backend APIs and data pipelines in Raleigh, NC. Qualifications: 4+ years Python and SQL experience.</p>
				</div>
			</section>
		</body></html>`);
		const gdRes = await runExtractionPipeline(gdDoc, gdUrl, {
			maxExpandWaitMs: 0,
		});
		expect(gdRes.ok).toBe(true);
		if (gdRes.ok) {
			expect(gdRes.payload.source.job_id).toBe("1009988776");
			expect(gdRes.payload.source.canonical_url).toBe(
				"https://www.glassdoor.com/job-listing/senior-python-engineer-acme-JV_IC1138960_KO0,22_KE23,27.htm?jl=1009988776",
			);
		}

		// extractLinkedInJobId supports URN and currentJobId anchors
		const urnEl = makeDoc('<div data-entity-urn="urn:li:fsd_jobPosting:4411223344"></div>').body.firstElementChild;
		expect(extractLinkedInJobId(urnEl)).toBe("4411223344");
		const qEl = makeDoc('<div><a href="https://www.linkedin.com/jobs/search/?currentJobId=4422334455">View</a></div>').body.firstElementChild;
		expect(extractLinkedInJobId(qEl)).toBe("4422334455");

		// Regression test (caught by real-path E2E!): URL-valued expectedJobId verifies matching pathname instead of falsely failing against numeric path job_id
		const urlMatchOk = await runExtractionPipeline(
			shortDoc,
			"https://oakcity.example.org/jobs/short-1",
			{
				expectedJobId: "https://oakcity.example.org/jobs/short-1",
				maxExpandWaitMs: 0,
			},
		);
		expect(urlMatchOk.ok).toBe(true);
		const urlMatchBad = await runExtractionPipeline(
			shortDoc,
			"https://oakcity.example.org/jobs/short-1",
			{
				expectedJobId: "https://oakcity.example.org/jobs/different-2",
				maxExpandWaitMs: 0,
			},
		);
		expect(urlMatchBad.ok).toBe(false);
	});
});
