"""Public job detail fixture checks, no network access."""

import importlib.util
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

MODULE = Path(__file__).resolve().parents[1] / "app/details.py"
spec = importlib.util.spec_from_file_location("details", MODULE)
details = importlib.util.module_from_spec(spec)
spec.loader.exec_module(details)


def parse(url, source, payload, status=200):
    r = SimpleNamespace(
        status=status,
        url=details.request_url(url, source),
        text=payload if isinstance(payload, str) else json.dumps(payload),
    )
    return details.parse(r, url, source, "Example")


class RecoveryTests(unittest.TestCase):
    def test_cornerstone_keeps_mixed_case_object(self):
        item = {
            "@type": "JobPosting",
            "Title": "Developer",
            "Description": "Build services",
            "DatePosted": "2026-12-18",
            "HiringOrganization": {"Name": "Example"},
            "jobLocation": [{"Address": {"addressLocality": "Raleigh", "addressRegion": "NC"}}],
        }
        obj = parse(
            "https://example.csod.com/requisition/12345",
            "cornerstone",
            '<script type="application/ld+json">' + json.dumps(item) + "</script>",
        )
        self.assertEqual(obj["raw"], item)
        self.assertEqual(
            (obj["title"], obj["location"], obj["published"]),
            ("Developer", "Raleigh, NC", "2026-12-18"),
        )

    def test_zoho_rejects_unrelated_and_unpublished_records(self):
        url = "https://example.zohorecruit.com/jobs/Careers/12345"
        data = dict(
            id="12345",
            Publish=True,
            Posting_Title="Analyst",
            Job_Description="<p>requirements</p>",
            Date_Opened="2026-12-07",
            Country="USA",
        )
        for extra in ({}, {"Publish": False}, {"id": "98765"}):
            literal = json.dumps([data | extra]).replace('"', r"\x22")
            obj = parse(url, "zoho_recruit", "var jobs = JSON.parse('" + literal + "');")
            self.assertEqual(bool(obj), not extra)

    def test_apple_router_identity_and_duties(self):
        x = dict(
            jobNumber="12345",
            postingTitle="Developer",
            jobSummary="Design",
            description="Build APIs",
            minimumQualifications="Python",
            locations=[dict(city="Cary")],
        )
        script = (
            "window.__staticRouterHydrationData = JSON.parse("
            + json.dumps(json.dumps(dict(loaderData=dict(jobDetails=dict(jobsData=x)))))
            + ")"
        )
        self.assertIn(
            "Python",
            parse("https://jobs.apple.com/en-us/details/12345/role", "apple", script)[
                "description"
            ],
        )
        self.assertIsNone(parse("https://jobs.apple.com/en-us/details/42222/role", "apple", script))


def script(obj):
    return '<script type="application/ld+json">' + json.dumps(obj) + "</script>"


class JobDetails(unittest.TestCase):
    def test_workday_and_multi_location(self):
        url = "https://example.wd1.myworkdayjobs.com/Careers/job/Raleigh-NC/Example_X1"
        job = {
            "@type": "JobPosting",
            "title": "Developer",
            "description": "<p>SQL &amp; BI</p><p>Testing</p>",
            "hiringOrganization": {"name": "Local"},
            "jobLocationType": "TELECOMMUTE",
            "jobLocation": [
                {"address": {"addressLocality": "Raleigh", "addressRegion": "NC"}},
                {"address": {"addressLocality": "Durham"}},
            ],
            "applicantLocationRequirements": {"name": "United States"},
            "validThrough": "2027-01-18",
        }
        page = script({"@graph": [{"@type": "Organization"}, job]})
        result = parse(url, "Workday", page)
        self.assertEqual(result["description"], "SQL & BI\nTesting")
        self.assertEqual(result["raw"], job)
        self.assertTrue(result["remote"])
        self.assertEqual(result["location"], "Raleigh, NC | Durham | United States")
        self.assertEqual(result["expiry"], "2027-01-18")
        self.assertEqual(result["url"], result["request"])
        self.assertIsNone(parse(url, "Workday", "This job is closed" + page))
        self.assertIsNone(parse(url, "Workday", page, 429))
        self.assertIsNone(parse(url, "Workday", script([job, job | {"title": "Someone else"}])))
        self.assertIsNone(
            parse(url, "Workday", script({"@type": "ItemList", "itemListElement": [job]}))
        )

    def test_public_smartrecruiters_url(self):
        url = "https://jobs.smartrecruiters.com/test/123-abc"
        self.assertEqual(details.request_url(url, "smartrecruiters"), url)
        self.assertIsNone(parse(url, "smartrecruiters", "<p>Engineer</p>"))

    def test_nested_bamboohr_opening(self):
        url = "https://test.bamboohr.com/careers/13"
        job = dict(
            jobOpeningStatus="Open",
            jobOpeningName="Engineer",
            location={"city": "Raleigh"},
            jobOpeningShareUrl=url,
            description="Python",
        )
        row = parse(url, "bamboohr", {"result": {"jobOpening": job}})
        self.assertEqual(row["request"], url + "/detail")
        self.assertEqual(row["raw"], job)
        self.assertIsNone(parse(url, "bamboohr", job | dict(jobOpeningStatus="Closed")))

    def test_oracle(self):
        url = "https://example.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/12"
        job = dict(
            Id=12,
            Title="Engineer",
            ExternalDescriptionStr="<p>Description</p>",
            ExternalQualificationsStr="Python",
            PrimaryLocation="Cary, North Carolina",
            InternalDescriptionStr="Internal",
            ExternalPostedEndDate="2027-01-16",
        )
        row = parse(url, "oracle", {"items": [job]})
        self.assertIn("Id=12,siteNumber=CX_1", row["request"])
        self.assertEqual(row["description"], "Description\nPython")
        self.assertEqual(row["raw"], job)
        self.assertEqual(row["company"], "Example")
        self.assertIsNone(parse(url, "oracle", {"items": [job | dict(Id=55)]}))

    def test_published_workable(self):
        url = "https://apply.workable.com/test/j/1399/"
        job = dict(
            shortcode="1399",
            state="published",
            title="Engineer",
            description="Networking",
            requirements="Testing",
            benefits="Insurance",
            location={"city": "Raleigh", "region": "NC"},
        )
        row = parse(url, "workable", job)
        self.assertEqual(row["location"], "Raleigh, NC")
        self.assertEqual(row["description"], "Networking\nTesting\nInsurance")
        self.assertIsNone(parse(url, "workable", job | dict(isInternal=True)))
        self.assertIsNone(parse(url, "workable", job | dict(state="closed")))

    def test_embedded_dayforce_and_ukg(self):
        url = "https://jobs.dayforcehcm.com/en-US/test/jobs/2"
        job = dict(
            jobPostingId=2,
            postingStatus=1,
            jobTitle="Developer",
            jobPostingContent={"body": "Python"},
            postingLocations=[{"formattedAddress": "Raleigh, NC"}],
        )
        for hidden in [False, True]:
            page = script({"props": {"pageProps": {"jobData": job | dict(isInternal=hidden)}}})
            self.assertEqual(parse(url, "dayforce", page) is None, hidden)
        url = (
            "https://recruiting.ultipro.com/test/JobBoard/board/OpportunityDetail?opportunityId=id"
        )
        job = dict(
            Id="id",
            Title="New job",
            Description="Testing",
            PublishingStatus=1,
            Locations=[{"Address": {"City": "Cary", "State": {"Name": "North Carolina"}}}],
            JobBoardMemberships=[dict(PublishedExternal=True, JobBoardId="board")],
        )
        for closed in [False, True]:
            page = (
                "new US.Opportunity.CandidateOpportunityDetail("
                + json.dumps(job | dict(OpportunityIsClosed=closed))
                + ");"
            )
            self.assertEqual(parse(url, "ukg", page) is None, closed)

    def test_nonpublic_urls(self):
        for url in ["http://example.org/a", "https://name@example.org/a", "file:///example.org/a"]:
            with self.assertRaises(ValueError):
                details.request_url(url, "unknown")
