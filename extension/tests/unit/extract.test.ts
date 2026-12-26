import { describe, expect, it } from "vitest";
import { selectAdapter } from "../../entrypoints/shared/extract/adapters";
import {
	enumerateResultsPage,
	runExtractionPipeline,
	selectCardAndExtract,
} from "../../entrypoints/shared/extract/pipeline";

function docFromHtml(html: string): Document {
	const parser = new DOMParser();
	return parser.parseFromString(html, "text/html");
}

describe("site adapters and 6-stage extraction pipeline", () => {
	it("extracts one selected LinkedIn posting among 25 cards, expands safe Show more, and enumerates cleanly", async () => {
		const cards = Array.from({ length: 25 }, (_, i) => {
			const id = String(4000000001 + i);
			const active = i === 4 ? "jobs-search-results-list__list-item--active" : "";
			return `<li class="jobs-search-results__list-item ${active}" data-occludable-job-id="${id}">
				<a class="job-card-container__link" href="https://www.linkedin.com/jobs/view/${id}">Python Backend Role ${i + 1}</a>
				<div class="job-card-container__primary-description">Example Corp ${i + 1}</div>
			</li>`;
		}).join("");
		// Add a duplicate promoted card AND an unrelated recommendation section
		const html = `<!doctype html><html><head><title>Python Jobs | LinkedIn</title></head><body>
			<div class="jobs-search-results-list">
				<div class="jobs-search-results-list__subtitle">25 results</div>
				<ul>
					${cards}
					<li class="jobs-search-results__list-item" data-occludable-job-id="4000000005">
						<a href="https://www.linkedin.com/jobs/view/4000000005">Duplicate Ad</a>
					</li>
				</ul>
			</div>
			<section class="jobs-similar-jobs"><li data-occludable-job-id="9999999999">Unrelated Rec</li></section>
			<div class="jobs-search__job-details--wrapper" data-job-details-id="4000000005">
				<div class="job-details-jobs-unified-top-card__job-title">
					<h1><a href="https://www.linkedin.com/jobs/view/4000000005">Senior Python Backend Engineer</a></h1>
				</div>
				<div class="job-details-jobs-unified-top-card__company-name"><a href="/company/example-5">Example Corp 5</a></div>
				<div class="job-details-jobs-unified-top-card__primary-description-container">Raleigh, NC · Hybrid · Posted 2 days ago · $150,000 - $180,000 per year</div>
				<button type="button">Apply</button>
				<button type="button">Save</button>
				<div class="jobs-description">
					<div id="job-details">
						<p>Build Python FastAPI services and PostgreSQL backends for distributed systems. H-1B transfers considered.</p>
						<p id="extra-part" hidden>Final paragraph sentinel: linkedin-tail-4000000005.</p>
					</div>
					<button type="button" id="expand-desc">Show more</button>
				</div>
			</div>
		</body></html>`;

		const doc = docFromHtml(html);
		let applyClicked = false;
		let expanded = false;
		doc.querySelector("button")?.addEventListener("click", () => {
			applyClicked = true;
		});
		doc.getElementById("expand-desc")?.addEventListener("click", () => {
			expanded = true;
			const extra = doc.getElementById("extra-part");
			if (extra) extra.hidden = false;
			doc.getElementById("expand-desc")?.setAttribute("aria-expanded", "true");
		});

		const result = await runExtractionPipeline(
			doc,
			"https://www.linkedin.com/jobs/search/?keywords=python&location=North%20Carolina&currentJobId=4000000005",
			{ now: new Date("2026-12-25T19:30:00Z"), maxExpandWaitMs: 50 },
		);

		expect(applyClicked).toBe(false);
		expect(expanded).toBe(true);
		expect(result.ok).toBe(true);
		if (result.ok) {
			expect(result.payload.source.site).toBe("linkedin");
			expect(result.payload.source.job_id).toBe("4000000005");
			expect(result.payload.source.canonical_url).toBe("https://www.linkedin.com/jobs/view/4000000005");
			expect(result.payload.job.title).toBe("Senior Python Backend Engineer");
			expect(result.payload.job.employer).toBe("Example Corp 5");
			expect(result.payload.job.date_posted).toBe("2026-12-23");
			expect(result.payload.job.date_posted_basis).toBe("relative_observed");
			expect(result.payload.job.full_text).toContain("linkedin-tail-4000000005");
		}

		const enumerated = enumerateResultsPage(
			doc,
			"https://www.linkedin.com/jobs/search/?keywords=python",
		);
		expect(enumerated.jobs).toHaveLength(25);
		expect(enumerated.duplicateCount).toBe(1);
		expect(enumerated.jobs.some((j) => j.id === "9999999999")).toBe(false);
	});

	it("reports an identity mismatch when selection swaps A -> B during load", async () => {
		const doc = docFromHtml(`<!doctype html><html><body>
			<div class="jobs-search__job-details--wrapper" data-job-details-id="4000000002">
				<div class="job-details-jobs-unified-top-card__job-title"><h1>Job B Title</h1></div>
				<div id="job-details"><p>Full description belonging to job B with Python backend duties and requirements.</p></div>
			</div>
		</body></html>`);
		const result = await runExtractionPipeline(
			doc,
			"https://www.linkedin.com/jobs/search/?currentJobId=4000000001",
			{ expectedJobId: "4000000001", maxExpandWaitMs: 10 },
		);
		expect(result.ok).toBe(false);
		if (!result.ok) {
			expect(result.completeness.checkpoint).toBe("id_mismatch");
		}
	});

	it("handles Indeed, Glassdoor, Workday, Greenhouse embeds, Lever, Ashby, SmartRecruiters, iCIMS, Oracle, Taleo, SuccessFactors, Workable, Jobvite, and unfamiliar pages", async () => {
		const urls = [
			["https://www.indeed.com/viewjob?jk=abcdef1234567890", "indeed"],
			["https://www.glassdoor.com/job-listing/?jl=1009988776", "glassdoor"],
			["https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/Raleigh/Dev_R-101", "workday"],
			["https://job-boards.greenhouse.io/copperfinch/jobs/7702", "greenhouse"],
			["https://careers.acme.example.org/?gh_jid=99887766", "greenhouse"],
			["https://jobs.lever.co/acme/11223344-aaaa-bbbb-cccc-112233445566", "lever"],
			["https://jobs.ashbyhq.com/acme/abcdef12-3456-7890-abcd-ef1234567890", "ashby"],
			["https://jobs.smartrecruiters.com/Acme/74399912345-python-dev", "smartrecruiters"],
			["https://careers-acme.icims.com/jobs/12345/backend/job", "icims"],
			["https://fa-acme.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/9012", "oracle-recruiting"],
			["https://acme.taleo.net/careersection/ex/jobdetail.ftl?job=240012", "taleo"],
			["https://career4.successfactors.com/career?jobId=554433", "successfactors"],
			["https://apply.workable.com/acme/j/ABC123DEF/", "workable"],
			["https://jobs.jobvite.com/acme/job/oX123456", "jobvite"],
			["https://acme.bamboohr.com/careers/42", "opportunistic-ats"],
		] as const;

		for (const [href, expectedId] of urls) {
			const adapter = selectAdapter(new URL(href), docFromHtml("<html><body></body></html>"));
			expect(adapter.id).toBe(expectedId);
		}

		// Multiple JobPosting JSON-LD entries + abbreviated metadata -> uses full rendered DOM!
		const multiJsonLd = docFromHtml(`<!doctype html><html><head>
			<script type="application/ld+json">${JSON.stringify({
				"@graph": [
					{
						"@type": "JobPosting",
						title: "Wrong Job",
						identifier: { value: "other-99" },
						description: "<p>Wrong job description.</p>",
					},
					{
						"@type": "JobPosting",
						title: "Municipal Python Systems Developer",
						identifier: { value: "nc-city-42" },
						hiringOrganization: { name: "City of Raleigh Example" },
						jobLocation: [{ address: { addressLocality: "Raleigh", addressRegion: "NC" } }],
						datePosted: "2026-12-20",
						baseSalary: { currency: "USD", value: { minValue: 110000, maxValue: 135000, unitText: "YEAR" } },
						description: "<p>Abbreviated teaser...</p>",
					},
				],
			})}</script>
		</head><body>
			<nav>Home | Careers | Account</nav>
			<main>
				<h1>Municipal Python Systems Developer</h1>
				<p>Responsibilities: Build Python web services, maintain PostgreSQL databases, design REST APIs, and collaborate with city analysts.</p>
				<p>Qualifications: 3+ years of Python development experience, automated testing, and SQL performance tuning.</p>
				<a href="/jobs/nc-city-42/apply">Apply now</a>
			</main>
		</body></html>`);

		const genericRes = await runExtractionPipeline(
			multiJsonLd,
			"https://careers.raleigh.example.gov/jobs/nc-city-42",
			{ now: new Date("2026-12-25T19:30:00Z"), maxExpandWaitMs: 10 },
		);
		expect(genericRes.ok).toBe(true);
		if (genericRes.ok) {
			expect(genericRes.payload.job.title).toBe("Municipal Python Systems Developer");
			expect(genericRes.payload.job.employer).toBe("City of Raleigh Example");
			expect(genericRes.payload.job.salary_min).toBe(110000);
			expect(genericRes.payload.job.full_text).toContain("PostgreSQL databases");
			expect(genericRes.payload.job.full_text).not.toContain("Home | Careers");
		}
	});

	it("rejects login walls, challenges, truncated cards, non-job pages, and detects embedded iframes", async () => {
		const loginDoc = docFromHtml("<html><title>Sign in</title><body><p>Please sign in to view this job.</p></body></html>");
		const loginRes = await runExtractionPipeline(loginDoc, "https://www.glassdoor.com/job-listing/?jl=123456");
		expect(loginRes.ok).toBe(false);
		if (!loginRes.ok) expect(loginRes.completeness.checkpoint).toBe("login_wall");

		const challengeDoc = docFromHtml("<html><title>Attention Required</title><body><p>Verify you are human to continue.</p></body></html>");
		const challengeRes = await runExtractionPipeline(challengeDoc, "https://www.indeed.com/viewjob?jk=abcdef1234567890");
		expect(challengeRes.ok).toBe(false);
		if (!challengeRes.ok) expect(challengeRes.completeness.checkpoint).toBe("challenge");

		const articleDoc = docFromHtml("<html><body><main><h1>How to bake sourdough bread</h1><p>Mix flour, water, salt and starter.</p></main></body></html>");
		const articleRes = await runExtractionPipeline(articleDoc, "https://blog.example.org/sourdough");
		expect(articleRes.ok).toBe(false);
		if (!articleRes.ok) expect(articleRes.completeness.checkpoint).toBe("not_job");

		const iframeDoc = docFromHtml(`<html><body><main><h1>Careers</h1><iframe src="https://boards.greenhouse.io/embed/job_app?for=acme&token=123"></iframe></main></body></html>`);
		const iframeRes = await runExtractionPipeline(iframeDoc, "https://acme.example.org/careers/backend");
		expect(iframeRes.ok).toBe(false);
		if (!iframeRes.ok) {
			expect(iframeRes.embeddedFrameUrl).toContain("boards.greenhouse.io");
		}

		// selectCardAndExtract handles missing card cleanly
		const missingCard = await selectCardAndExtract(
			docFromHtml("<html><body></body></html>"),
			"https://www.linkedin.com/jobs/search/",
			'[data-occludable-job-id="missing"]',
			"missing",
			20,
		);
		expect(missingCard.ok).toBe(false);
	});
});
