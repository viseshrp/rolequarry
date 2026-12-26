import { describe, expect, it } from "vitest";
import {
	enumerateResultsPage,
	runExtractionPipeline,
	selectCardAndExtract,
} from "../../entrypoints/shared/extract/pipeline";

const posting =
	"Responsibilities: Build reliable Python services and maintain API integrations. Qualifications: Three years of software development experience. Experience with PostgreSQL is required.";
function doc(html: string) {
	return new DOMParser().parseFromString(`<main>${html}</main>`, "text/html");
}

describe("Signed-in split panels with synthetic job content", () => {
	it("matches the selected card to a separate virtual detail column without including personal data", async () => {
		const url =
			"https://www.linkedin.com/jobs/search-results/?currentJobId=9000000002";
		const page = doc(`
			<div data-testid="lazy-column">
				<div componentkey="job-card-component-ref-9000000001" role="button"><p>Other vacancy</p></div>
				<div componentkey="job-card-component-ref-9000000002" role="button">
					<div componentkey="job-card-component-ref-9000000002">
						<p><span>Selected, API Engineer (Verified job)</span><span aria-hidden="true">API Engineer</span></p>
						<p>Example Labs</p><p>Durham, NC (Remote)</p>
					</div>
				</div>
			</div>
			<div data-testid="lazy-column" componentkey="random-123456789101">
				<div><a href="/company/example/">Example Labs</a>
					<p><a href="https://www.linkedin.com/jobs/view/9000000002/">API Engineer</a></p>
					<p>Durham, NC · 2 days ago · 12 applicants</p>
					<a href="/jobs/search-results/">$122.5K/yr - $157K/yr</a> Remote Full-time
				</div>
				<section>Personal match summary</section>
				<section><div><div><h2>About the job</h2></div><div>${posting}</div>
					<p>Benefits found in job post</p><p>Dental coverage</p></div></section>
				<aside>Personal network</aside>
			</div>`);
		const entries = enumerateResultsPage(page, url);
		expect(entries.jobs).toHaveLength(2);
		expect(entries.jobs[1]).toMatchObject({
			title: "API Engineer",
			employer: "Example Labs",
		});
		const result = await runExtractionPipeline(page, url);
		expect(result.ok).toBe(true);
		if (!result.ok) throw new Error(result.completeness.failureReason);
		expect(result.payload.source.job_id).toBe("9000000002");
		expect(result.payload.job).toMatchObject({
			title: "API Engineer",
			employer: "Example Labs",
			locations: ["Durham, NC"],
			date_posted_raw: "2 days ago",
			salary_min: 122500,
			salary_max: 157000,
		});
		expect(result.payload.job.full_text).toContain(posting);
		expect(result.payload.job.full_text).toContain("Dental coverage");
		expect(result.payload.job.full_text).not.toMatch(/Personal|Other vacancy/);
		expect(result.payload.job.sanitized_html).not.toContain("Personal");
	});
	it("uses the current Indeed header and body and counts compact cards while ignoring hidden copies", async () => {
		const url = "https://www.indeed.com/jobs?vjk=aa332211";
		const page = doc(`
			<div id="mosaic-provider-jobcards">
				<div class="vjs-highlight"><div class="job_seen_beacon"><h3><a class="jcs-JobTitle" data-jk="aa332211">Data Engineer</a></h3></div></div>
				<div hidden><div class="job_seen_beacon"><a data-jk="fake3322">Hidden card</a></div></div>
				<div data-testid="jobcard-compact-main-content"><a class="jcs-JobTitle" data-jk="bb445566">Web Engineer</a></div>
			</div>
			<div class="jobsearch-RightPane"><h2>Job post details</h2>
				<div data-testid="viewjob-main-content">
					<h5 data-testid="vj-job-title">Data Engineer</h5>
					<div data-testid="company-info-metadata"><div><div><a>Example Lab</a></div><div>Raleigh, NC</div></div></div>
					<div data-testid="viewjob-job-content"><h4>Job details</h4><h4>Full job description</h4>
						<div class="react-native-html-content simple-job-description-html">${posting}</div>
					</div>
				</div>
			</div>`);
		expect(enumerateResultsPage(page, url).jobs.map((j) => j.id)).toEqual([
			"aa332211",
			"bb445566",
		]);
		const result = await runExtractionPipeline(page, url);
		if (!result.ok) throw new Error(result.completeness.failureReason);
		expect(result.payload.job).toMatchObject({
			title: "Data Engineer",
			employer: "Example Lab",
			locations: ["Raleigh, NC"],
			full_text: posting,
		});
		expect(result.payload.source.job_id).toBe("aa332211");
		const control = page.querySelector<HTMLElement>('[data-jk="bb445566"]');
		control?.addEventListener("click", () => {
			page.querySelector(".vjs-highlight")?.classList.remove("vjs-highlight");
			control.parentElement?.classList.add("vjs-highlight");
			const title = page.querySelector('[data-testid="vj-job-title"]');
			if (title) title.textContent = "Web Engineer";
		});
		const stale = await selectCardAndExtract(
			page,
			url,
			'[data-jk="bb445566"]',
			"bb445566",
			1,
		);
		expect(stale).toMatchObject({
			ok: false,
			completeness: { checkpoint: "id_mismatch" },
		});
	});
	it("checks Glassdoor's title ID and expands only the job description, not the profile widget", async () => {
		const url = "https://www.glassdoor.com/Job/example.htm";
		const page = doc(`
			<ul><li data-test="jobListing" data-jobid="10000000555">
				<div data-test="job-card-wrapper" class="JobCard_selected__xyz">
					<a data-test="job-title" href="https://www.glassdoor.com/job-listing/engineer.htm?jl=10000000555">Engineer</a>
				</div>
			</li></ul>
			<div class="JobDetails_jobDetailsContainer__xyz">
				<header><div class="EmployerProfile_employerNameContainer__xyz"><span class="EmployerProfile_employerNameHeading__xyz">Example Lab</span>4.2</div>
					<h1 id="jd-job-title-10000000555">Engineer</h1><div data-test="location">Winston-Salem, NC</div></header>
				<button id="profile">Show more</button>
				<div><div class="JobDetails_jobDescription__xyz">${posting}</div><div><button id="expand">Show more</button></div></div>
			</div>`);
		let profileClicks = 0;
		page.getElementById("profile")?.addEventListener("click", () => {
			profileClicks++;
		});
		const expand = page.getElementById("expand");
		expand?.addEventListener("click", () => {
			page
				.querySelector(".JobDetails_jobDescription__xyz")
				?.append(" Final job paragraph.");
			expand.textContent = "Show less";
		});
		expect(enumerateResultsPage(page, url)).toMatchObject({
			duplicateCount: 0,
			jobs: [{ id: "10000000555" }],
		});
		const result = await runExtractionPipeline(page, url, {
			maxExpandWaitMs: 0,
		});
		if (!result.ok) throw new Error(result.completeness.failureReason);
		expect(result.payload.job.employer).toBe("Example Lab");
		expect(result.payload.job.full_text).toContain("Final job paragraph.");
		expect(profileClicks).toBe(0);
		const title = page.querySelector("h1");
		if (title) title.id = "jd-job-title-10000000554";
		expect(await runExtractionPipeline(page, url)).toMatchObject({
			ok: false,
			completeness: { checkpoint: "id_mismatch" },
		});
	});
});
