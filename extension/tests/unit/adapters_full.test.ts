import { describe, expect, it } from "vitest";
import { findElementIncludingShadow, selectAdapter } from "../../entrypoints/shared/extract/adapters";
import {
	extractJobPostingSchemas,
	matchJobPostingSchema,
} from "../../entrypoints/shared/extract/jsonld";
import {
	enumerateResultsPage,
	runExtractionPipeline,
	selectCardAndExtract,
} from "../../entrypoints/shared/extract/pipeline";

function doc(html: string): Document {
	return new DOMParser().parseFromString(html, "text/html");
}

describe("full adapter inspection, enumeration, JSON-LD, and pipeline branches", () => {
	it("inspects and enumerates Indeed and Glassdoor split panes and handles duplicates", () => {
		const indeedDoc = doc(`<!doctype html><html><body>
			<div id="mosaic-provider-jobcards">
				<div class="job_seen_beacon" aria-current="true" data-jk="abc1234567890123">
					<h2 class="jobTitle"><a class="jcs-JobTitle" data-jk="abc1234567890123" href="/viewjob?jk=abc1234567890123">Backend Dev</a></h2>
					<span data-testid="company-name">Pine Works</span>
				</div>
				<div class="job_seen_beacon" data-jk="abc1234567890123"><a data-jk="abc1234567890123">Dup</a></div>
				<div class="job_seen_beacon" data-jk="def9876543210987">
					<h2 class="jobTitle"><a class="jcs-JobTitle" data-jk="def9876543210987" href="/viewjob?jk=def9876543210987">Product Owner</a></h2>
					<span class="companyName">Oak Co</span>
				</div>
			</div>
			<div class="jobsearch-RightPane" data-jk="abc1234567890123">
				<h1 class="jobsearch-JobInfoHeader-title">Backend Dev - job post</h1>
				<div data-testid="inlineHeader-companyName">Pine Works</div>
				<div data-testid="inlineHeader-companyLocation">Durham, NC · Hybrid</div>
				<div id="salaryInfoAndJobType">$140,000 - $165,000 a year · Full-time · Posted yesterday</div>
				<div id="applyButtonLinkContainer"><a href="https://careers.pine.example.org/apply/1">Apply</a></div>
				<div id="jobDescriptionText"><p>Build Python backend APIs with PostgreSQL and automated pytest suites for our regional platform.</p></div>
			</div>
		</body></html>`);
		const indeedUrl = "https://www.indeed.com/jobs?q=python&vjk=abc1234567890123";
		const inEnum = enumerateResultsPage(indeedDoc, indeedUrl);
		expect(inEnum.jobs).toHaveLength(2);
		expect(inEnum.duplicateCount).toBe(1);
		const inSel = selectAdapter(new URL(indeedUrl), indeedDoc).inspect({ doc: indeedDoc, url: new URL(indeedUrl) });
		expect(inSel.title).toBe("Backend Dev");
		expect(inSel.workMode).toBe("Hybrid");
		expect(inSel.canonicalUrl).toBe("https://www.indeed.com/viewjob?jk=abc1234567890123");

		const gdDoc = doc(`<!doctype html><html><body>
			<ul>
				<li data-test="jobListing" data-jobid="1001" aria-selected="true">
					<a data-test="job-title" href="https://www.glassdoor.com/job-listing/?jl=1001">Product Analyst</a>
					<span data-test="employer-name">Birch Systems</span>
				</li>
				<li data-test="jobListing" data-jobid="1001"><a href="https://www.glassdoor.com/job-listing/?jl=1001">Dup</a></li>
				<li data-test="jobListing" data-jobid="1002">
					<a data-test="job-title" href="https://www.glassdoor.com/job-listing/?jl=1002">Python Engineer</a>
					<span data-test="employer-name">Birch Systems</span>
				</li>
			</ul>
			<div data-test="job-details" data-jobid="1001">
				<h1 data-test="job-title">Product Analyst</h1>
				<div data-test="employer-name">Birch Systems</div>
				<div data-test="location">Remote</div>
				<div data-test="detailSalary">$115,000 - $130,000</div>
				<a data-test="apply-button" href="https://birch.example.org/jobs/1001/apply">Apply</a>
				<p>Posted 3 weeks ago</p>
				<div data-test="jobDescriptionContent"><p>Lead product analytics, SQL dashboards, funnel analysis, and acceptance criteria workshops with engineering teams.</p></div>
			</div>
		</body></html>`);
		const gdUrl = "https://www.glassdoor.com/Job/index.htm?jl=1001";
		const gdEnum = enumerateResultsPage(gdDoc, gdUrl);
		expect(gdEnum.jobs).toHaveLength(2);
		expect(gdEnum.duplicateCount).toBe(1);
		const gdSel = selectAdapter(new URL(gdUrl), gdDoc).inspect({ doc: gdDoc, url: new URL(gdUrl) });
		expect(gdSel.title).toBe("Product Analyst");
		expect(gdSel.workMode).toBe("Remote");
	});

	it("exercises every ATS adapter inspect and enumerateResults path", () => {
		const atsCases: [string, string][] = [
			[
				"https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/Raleigh/Dev_R-101",
				`<meta property="og:site_name" content="Acme"><h1 data-automation-id="jobPostingHeader">Backend Engineer</h1><div data-automation-id="requisitionId"><dd>R-101</dd></div><div data-automation-id="locations"><dd>Raleigh, NC</dd></div><div data-automation-id="jobPostingDescription"><p>Build Python APIs and PostgreSQL services for enterprise clients.</p></div><a data-automation-id="jobTitle" href="/job/1">Role 1</a><a data-automation-id="jobTitle" href="/job/1">Role 1 dup</a>`,
			],
			[
				"https://job-boards.greenhouse.io/copperfinch/jobs/7702",
				`<h1 class="app-title">Product Owner</h1><div class="company-name">Copper Finch</div><div class="location">Cary, NC</div><div id="content"><p>Define backlog and user stories.</p></div><div class="opening"><a href="/copperfinch/jobs/7702">PO</a></div>`,
			],
			[
				"https://careers.acme.example.org/?gh_jid=99887766",
				`<h1 class="app-title">Embedded GH Role</h1><div id="content"><p>Build Python services on embedded Greenhouse board.</p></div>`,
			],
			[
				"https://jobs.lever.co/acme/11223344",
				`<div class="posting-headline"><h2>Software Engineer</h2></div><div class="posting-categories"><span class="location">Remote</span></div><div data-qa="job-description"><p>Write backend Python services.</p></div><a class="posting-title" href="https://jobs.lever.co/acme/11223344">SE</a>`,
			],
			[
				"https://jobs.ashbyhq.com/acme/abcdef12",
				`<h1 class="ashby-job-posting-heading">Data Engineer</h1><div data-testid="job-posting-description"><p>Maintain Python SQL pipelines.</p></div><a href="https://jobs.ashbyhq.com/acme/abcdef12">DE</a>`,
			],
			[
				"https://jobs.smartrecruiters.com/Acme/743999-dev",
				`<h1 class="job-title">API Engineer</h1><div class="job-sections"><p>Develop RESTful APIs in Python.</p></div><a class="link--block" href="https://jobs.smartrecruiters.com/Acme/743999-dev">API</a>`,
			],
			[
				"https://careers-acme.icims.com/jobs/12345/backend/job",
				`<h1 class="iCIMS_Header">iCIMS Engineer</h1><div class="iCIMS_MainWrapper"><p>Build reliable backend applications.</p></div><a class="iCIMS_Anchor" href="https://careers-acme.icims.com/jobs/12345/backend/job">Link</a>`,
			],
			[
				"https://fa-acme.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/9012",
				`<h1 class="job-details__title">Oracle Dev</h1><div class="job-details__description-content"><p>Build Python services.</p></div><a href="/sites/CX_1/job/9012">Job</a>`,
			],
			[
				"https://acme.taleo.net/careersection/ex/jobdetail.ftl?job=240012",
				`<h1 class="titlepage">Taleo Role</h1><div class="editablesection"><p>Develop software services.</p></div>`,
			],
			[
				"https://career4.successfactors.com/career?jobId=554433",
				`<h1 itemprop="title">SAP SF Role</h1><div itemprop="description"><p>Build APIs.</p></div><a class="jobTitle-link" href="/career?jobId=554433">Role</a>`,
			],
			[
				"https://apply.workable.com/acme/j/ABC123/",
				`<h1 data-ui="job-title">Workable Role</h1><div data-ui="job-description"><p>Develop Python systems.</p></div><a href="/acme/j/ABC123/">Role</a>`,
			],
			[
				"https://jobs.jobvite.com/acme/job/oX123",
				`<h1 class="jv-header">Jobvite Role</h1><div class="jv-job-detail-description"><p>Develop Python services.</p></div><a href="/acme/job/oX123">Role</a>`,
			],
			[
				"https://acme.bamboohr.com/careers/42",
				`<h1>Bamboo Role</h1><div class="job-description"><p>Develop Python services.</p></div><a href="/careers/42">Role</a>`,
			],
		];

		for (const [href, bodyHtml] of atsCases) {
			const d = doc(`<!doctype html><html><body>${bodyHtml}</body></html>`);
			const url = new URL(href);
			const adapter = selectAdapter(url, d);
			const sel = adapter.inspect({ doc: d, url });
			expect(sel.title.length).toBeGreaterThan(0);
			expect(sel.selectedJobId.length).toBeGreaterThan(0);
			const enumerated = enumerateResultsPage(d, href);
			expect(enumerated.adapter).toBe(adapter.id);
		}
	});

	it("handles generic fallback enumeration, open shadow DOM, relative dates, and JSON-LD edge cases", async () => {
		// Open Shadow DOM + generic fallback with no JSON-LD + relative dates + table + Unicode
		const d = doc(`<!doctype html><html><head><meta property="og:site_name" content="Triangle Clinic"></head><body>
			<main>
				<h1>Software Developer — Healthcare APIs</h1>
				<p>On-site · Posted on Dec 20, 2026 · Relocation assistance available · Travel up to 10% · Active secret clearance optional.</p>
				<div id="host"></div>
				<p>Responsibilities: Build Python backend APIs and PostgreSQL data services. Qualifications: 4+ years Python experience. Benefits: full health and 401k.</p>
				<a href="/jobs/tri-100/apply">Apply now</a>
				<a href="/jobs/tri-101">Another Healthcare Engineer Role</a>
				<a href="/jobs/tri-101">Another Healthcare Engineer Role</a>
				<a href="/jobs/tri-102">View all</a>
			</main>
		</body></html>`);
		const host = d.getElementById("host");
		const shadow = host?.attachShadow({ mode: "open" });
		if (shadow) {
			shadow.innerHTML = `<section class="shadow-desc"><p>Shadow DOM responsibilities: maintain FastAPI microservices and automated tests.</p></section>`;
		}
		expect(findElementIncludingShadow(d, [".shadow-desc"])).not.toBeNull();

		const res = await runExtractionPipeline(d, "https://careers.triangle-clinic.example.org/jobs/tri-100", {
			now: new Date("2026-12-25T19:30:00Z"),
			maxExpandWaitMs: 10,
		});
		expect(res.ok).toBe(true);
		if (res.ok) {
			expect(res.payload.job.date_posted).toBe("2026-12-20");
			expect(res.payload.job.date_posted_basis).toBe("explicit_text");
			expect(res.payload.job.full_text).toContain("FastAPI microservices");
			expect(res.payload.job.relocation).toContain("Relocation");
			expect(res.payload.job.travel).toContain("10%");
			expect(res.payload.job.clearance_text).toContain("clearance");
		}
		const genEnum = enumerateResultsPage(d, "https://careers.triangle-clinic.example.org/jobs/tri-100");
		expect(genEnum.jobs.some((j) => j.url.includes("tri-101"))).toBe(true);
		expect(genEnum.duplicateCount).toBe(1);

		// Relative date edge cases (today, 30+ days ago unreliable, 3 months ago unreliable, ISO explicit, unparseable)
		for (const [label, expectedBasis] of [
			["Posted today", "relative_observed"],
			["Posted 30+ days ago", "unreliable"],
			["Posted 3 months ago", "unreliable"],
			["Posted 2026-12-21", "explicit_text"],
		] as const) {
			const rd = doc(`<html><body><main>
				<h1>Python Backend Developer</h1>
				<p>${label}</p>
				<p>Responsibilities: Build Python FastAPI backend services and PostgreSQL databases. Qualifications: 3+ years experience.</p>
			</main></body></html>`);
			const r = await runExtractionPipeline(rd, "https://acme.example.org/jobs/date-test", {
				now: new Date("2026-12-25T19:30:00Z"),
				maxExpandWaitMs: 10,
			});
			expect(r.ok).toBe(true);
			if (r.ok) expect(r.payload.job.date_posted_basis).toBe(expectedBasis);
		}

		// JSON-LD edge cases: malformed script, string org/address, telecommute, single mismatch, multi by URL, multi by title, ambiguous multi
		const ldDoc = doc(`<html><head>
			<script type="application/ld+json">{ invalid json JobPosting</script>
			<script type="application/ld+json">${JSON.stringify([
				{
					"@type": ["JobPosting"],
					title: "Alpha Role",
					hiringOrganization: "String Org",
					jobLocation: "Raleigh, NC",
					jobLocationType: "TELECOMMUTE",
					applicantLocationRequirements: { name: "United States" },
					identifier: "id-alpha",
					url: "https://example.org/jobs/alpha",
					datePosted: "Dec 20, 2026",
					baseSalary: { currency: "USD", value: { value: 95, unitText: "HOUR" } },
					description: "<p>Build APIs.<br>Write tests.</p>",
				},
				{
					"@type": "JobPosting",
					title: "Beta Role",
					hiringOrganization: { name: "Beta Org" },
					jobLocation: { address: { addressLocality: "Charlotte", addressRegion: "NC", addressCountry: { name: "US" } } },
					identifier: { value: "id-beta" },
					url: "https://example.org/jobs/beta",
					description: "Plain text beta description",
				},
			])}</script>
		</head><body></body></html>`);
		const schemas = extractJobPostingSchemas(ldDoc, "https://example.org/jobs/alpha");
		expect(schemas).toHaveLength(2);
		expect(schemas[0]?.salaryText).toContain("$95 per hour");
		expect(matchJobPostingSchema(schemas, { canonicalUrl: "https://example.org/jobs/beta" }).matched?.title).toBe("Beta Role");
		expect(matchJobPostingSchema(schemas, { visibleTitle: "Alpha Role" }).matched?.title).toBe("Alpha Role");
		expect(matchJobPostingSchema(schemas, { visibleTitle: "Unknown" }).matched).toBeNull();
		const firstSchema = schemas[0];
		expect(firstSchema).toBeDefined();
		if (firstSchema) {
			expect(matchJobPostingSchema([firstSchema], { selectedJobId: "other-id" }).matched).toBeNull();
		}
	});

	it("selects a card in split-pane results and extracts the swapped detail", async () => {
		const d = doc(`<!doctype html><html><body>
			<li data-occludable-job-id="4000000010"><a id="card-10" href="https://www.linkedin.com/jobs/view/4000000010">Role 10</a></li>
			<div class="jobs-search__job-details--wrapper" data-job-details-id="4000000001">
				<div class="job-details-jobs-unified-top-card__job-title"><h1>Old Role</h1></div>
				<div id="job-details"><p>Old text</p></div>
			</div>
		</body></html>`);
		d.getElementById("card-10")?.addEventListener("click", () => {
			const wrap = d.querySelector(".jobs-search__job-details--wrapper");
			wrap?.setAttribute("data-job-details-id", "4000000010");
			const h1 = wrap?.querySelector("h1");
			if (h1) h1.textContent = "Swapped Python Engineer";
			const jd = d.getElementById("job-details");
			if (jd) {
				jd.innerHTML =
					"<p>Build Python backend APIs and PostgreSQL services for our Raleigh engineering team. Full responsibilities and requirements included.</p>";
			}
		});
		const res = await selectCardAndExtract(
			d,
			"https://www.linkedin.com/jobs/search/?currentJobId=4000000001",
			'[data-occludable-job-id="4000000010"]',
			"4000000010",
			500,
		);
		expect(res.ok).toBe(true);
		if (res.ok) {
			expect(res.payload.job.title).toBe("Swapped Python Engineer");
			expect(res.payload.source.job_id).toBe("4000000010");
		}
	});
});
