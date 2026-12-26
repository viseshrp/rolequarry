import { describe, expect, it } from "vitest";
import { runExtractionPipeline } from "../../entrypoints/shared/extract/pipeline";

function makeDoc(html: string): Document {
	return new DOMParser().parseFromString(html, "text/html");
}

describe("Fix 5 — Structured field population, same-DOM sanitization, and honest absence", () => {
	it("populates all previously blank fields, detects Remote/in-office contradiction, strips hidden account data, and preserves final sentinel", async () => {
		const url =
			"https://careers.tarheel-tech.example.org/openings/ENG-905?utm_source=board&token=secret999";
		const doc = makeDoc(`<!doctype html><html lang="en"><head>
			<meta property="og:site_name" content="TarHeel Tech">
			<script type="application/ld+json">${JSON.stringify({
				"@context": "https://schema.org",
				"@type": "JobPosting",
				title: "Senior Python Backend Engineer — Core Platform",
				hiringOrganization: { name: "TarHeel Tech" },
				jobLocation: [
					{ address: { addressLocality: "Raleigh", addressRegion: "NC", addressCountry: "US" } },
					{ address: { addressLocality: "Durham", addressRegion: "NC", addressCountry: "US" } },
				],
				jobLocationType: "TELECOMMUTE",
				applicantLocationRequirements: { name: "United States (NC, VA, SC)" },
				datePosted: "2026-12-21",
				validThrough: "2027-02-15",
				employmentType: "FULL_TIME",
				occupationalCategory: "Backend Engineering",
				identifier: { value: "ENG-905" },
				requisitionId: "REQ-905",
				url: "https://careers.tarheel-tech.example.org/openings/ENG-905",
				baseSalary: {
					currency: "USD",
					value: { minValue: 155000, maxValue: 185000, unitText: "YEAR" },
				},
			})}</script>
		</head><body>
			<main>
				<article>
					<h1>Senior Python Backend Engineer — Core Platform</h1>
					<div class="company-name">TarHeel Tech</div>
					<div class="location">Raleigh, NC; Durham, NC</div>

					<dl class="job-meta">
						<dt>Staffing Agency</dt><dd>Triangle Talent Partners</dd>
						<dt>Department</dt><dd>Platform Engineering</dd>
						<dt>Team</dt><dd>Core APIs &amp; Data Ingestion</dd>
						<dt>Job Family</dt><dd>Software Engineering</dd>
						<dt>Seniority</dt><dd>Senior (L5)</dd>
						<dt>Contract Duration</dt><dd>12-month contract-to-hire</dd>
						<dt>Schedule</dt><dd>Monday–Friday, 40 hours/week</dd>
						<dt>Work Model</dt><dd>Remote</dd>
						<dt>Time Zones</dt><dd>EST – CST</dd>
					</dl>

					<div hidden data-account-info="true">private.applicant@example.com — Resume Uploaded 2026</div>
					<div style="display: none">Hidden session account banner secret-id-888</div>
					<form action="/apply"><input type="email" value="hidden-form-user@example.com"></form>

					<section>
						<h2>Role &amp; Attendance</h2>
						<p>Build resilient Python FastAPI services and PostgreSQL pipelines. Although tagged remote, team members work 3 days per week in office in Raleigh, NC.</p>
						<p>Relocation assistance up to $8,000 is available. Travel up to 15% annually for client workshops.</p>

						<h2>Compensation &amp; Benefits</h2>
						<table>
							<thead><tr><th>Component</th><th>Details</th></tr></thead>
							<tbody>
								<tr><th>Base Salary</th><td>$155,000 to $185,000 per year</td></tr>
								<tr><th>Bonus</th><td>15% annual performance bonus</td></tr>
								<tr><th>Equity</th><td>0.15% RSU equity grant over 4 years</td></tr>
							</tbody>
						</table>

						<h2>Benefits</h2>
						<ul>
							<li>100% medical, dental, and vision insurance</li>
							<li>401(k) with 5% employer match</li>
							<li>20 days paid time off and 16 weeks parental leave</li>
						</ul>

						<h2>Work Eligibility</h2>
						<p>Must be legally authorized to work in the United States. H-1B transfers are supported for qualified candidates; new cap-subject petitions are not sponsored at this time. U.S. citizenship is not required, though eligibility for Public Trust clearance is preferred.</p>
						<p>Unicode verification: café — résumé — 100% — $155,000.</p>
						<p>Final paragraph sentinel: rq-fix5-complete-tail-905.</p>
					</section>
					<a href="/openings/ENG-905/apply">Apply now</a>
				</article>
			</main>
		</body></html>`);

		const res = await runExtractionPipeline(doc, url, {
			now: new Date("2026-12-25T19:30:00Z"),
			maxExpandWaitMs: 0,
		});
		expect(res.ok).toBe(true);
		if (!res.ok) return;

		const { job, source, extraction } = res.payload;
		expect(source.original_url).toBe(
			"https://careers.tarheel-tech.example.org/openings/ENG-905",
		);
		expect(source.requisition_id).toBe("REQ-905");

		// All previously blank structured fields MUST be populated!
		expect(job.staffing_agency).toBe("Triangle Talent Partners");
		expect(job.department).toBe("Platform Engineering");
		expect(job.team).toBe("Core APIs & Data Ingestion");
		expect(job.job_family).toBe("Software Engineering");
		expect(job.seniority).toBe("Senior (L5)");
		expect(job.contract_duration).toBe("12-month contract-to-hire");
		expect(job.schedule).toContain("Monday–Friday");
		expect(job.locations).toEqual(
			expect.arrayContaining(["Raleigh, NC", "Durham, NC"]),
		);
		expect(job.work_mode).toBe("Remote");
		expect(job.attendance_days).toContain("3 days per week in office");
		expect(job.time_zones).toContain("EST");
		expect(job.geographic_restrictions).toContain("NC");
		expect(job.relocation).toContain("Relocation assistance");
		expect(job.travel).toContain("15%");
		expect(job.salary_min).toBe(155000);
		expect(job.salary_max).toBe(185000);
		expect(job.currency).toBe("USD");
		expect(job.pay_period).toBe("year");
		expect(job.bonus_text).toContain("15% annual performance bonus");
		expect(job.equity_text).toContain("RSU equity grant");
		expect(job.benefits_text).toContain("401(k)");
		expect(job.sponsorship_text).toContain("H-1B transfers");
		expect(job.authorization_text).toContain("authorized to work");
		expect(job.citizenship_text).toContain("citizenship");
		expect(job.clearance_text).toContain("Public Trust clearance");

		// Contradiction between Remote tag and mandatory office days preserved as explicit warning!
		expect(
			extraction.warnings.some((w) =>
				w.toLowerCase().includes("work mode contradiction"),
			),
		).toBe(true);

		// Hidden unrelated account data MUST NOT appear in either full_text or sanitized_html!
		for (const forbidden of [
			"private.applicant@example.com",
			"secret-id-888",
			"hidden-form-user@example.com",
		]) {
			expect(job.full_text).not.toContain(forbidden);
			expect(job.sanitized_html).not.toContain(forbidden);
		}
		// Final sentinel & Unicode preserved in BOTH full_text and sanitized_html!
		expect(job.full_text).toContain("rq-fix5-complete-tail-905");
		expect(job.sanitized_html).toContain("rq-fix5-complete-tail-905");
		expect(job.full_text).toContain("café — résumé");
		expect(job.sanitized_html).toContain("<table");
	});

	it("keeps genuinely absent fields empty, ignores bare screening questions, and never assumes Canadian dollars are USD", async () => {
		const doc = makeDoc(`<!doctype html><html><body><main>
			<h1>Backend Developer</h1>
			<div class="company-name">Maple Leaf Software</div>
			<div class="location">Toronto, ON</div>
			<p>Compensation: C$120,000 - C$145,000 per year.</p>
			<p>Responsibilities: Build Python REST APIs and maintain PostgreSQL databases for our logistics platform.</p>
			<p>Qualifications: 3+ years Python experience and automated testing habits.</p>
			<p>Will you now or in the future require sponsorship for employment visa status?</p>
			<a href="/jobs/maple-7/apply">Apply now</a>
		</main></body></html>`);

		const res = await runExtractionPipeline(
			doc,
			"https://maple.example.ca/jobs/maple-7",
			{ maxExpandWaitMs: 0 },
		);
		expect(res.ok).toBe(true);
		if (!res.ok) return;

		const { job } = res.payload;
		expect(job.currency).toBe("CAD");
		expect(job.salary_min).toBe(120000);
		expect(job.salary_max).toBe(145000);
		expect(job.pay_period).toBe("year");

		// Truly absent fields MUST remain empty — never fabricated!
		expect(job.staffing_agency).toBe("");
		expect(job.department).toBe("");
		expect(job.team).toBe("");
		expect(job.job_family).toBe("");
		expect(job.seniority).toBe("");
		expect(job.contract_duration).toBe("");
		expect(job.schedule).toBe("");
		expect(job.time_zones).toBe("");
		expect(job.bonus_text).toBe("");
		expect(job.equity_text).toBe("");
		expect(job.benefits_text).toBe("");
		expect(job.sponsorship_text).toBe("");
		expect(job.authorization_text).toBe("");
		expect(job.citizenship_text).toBe("");
		expect(job.clearance_text).toBe("");
	});
});
