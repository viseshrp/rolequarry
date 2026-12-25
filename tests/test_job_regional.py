"""Offline coverage of regional employer discovery and Mac board records."""

import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
try:
    import board_searches
    import pm_browser
    import regional
finally:
    sys.path.pop(0)


class RegionalTests(unittest.TestCase):
    def test_mac_boards(self):
        for terms in board_searches.ROLES.values():
            for q in terms:
                for remote in (False, True):
                    urls = board_searches.searches(q, remote)
                    self.assertEqual(set(urls), set(pm_browser.BOARDS))
                    for k, url in urls.items():
                        self.assertEqual(urlsplit(url).hostname, "www." + pm_browser.BOARDS[k])
        terms = [term.lower() for group in board_searches.ROLES.values() for term in group]
        self.assertGreater(len(set(terms)), 30)
        self.assertEqual(board_searches.render().count('target="_blank"'), 6 * len(terms))
        item = dict(
            source="Indeed",
            url="https://www.indeed.com/viewjob?jk=0123456789abcdef",
            raw={
                "id": "0123456789abcdef",
                "searchUrl": "https://www.indeed.com/jobs?q=test&l=NC&from=drop",
            },
            company="Example",
            title="Business Analyst",
            location="Raleigh, NC",
            description="Work on gathering requirements, process mapping and UAT. " * 35,
            checked_utc="2026-12-20T18:30:00Z",
            published="12/18/2026",
            expiry="01/01/2027",
        )
        _, row = pm_browser.prepare(item, False)
        self.assertEqual(row["source_request"], "https://www.indeed.com/jobs?q=test&l=NC")
        self.assertEqual(row["published"], "2026-12-18")
        self.assertFalse(row["source_fields"]["estimated"])
        self.assertEqual(row["deadline_or_feed_expiry"], "2027-01-01")
        self.assertEqual(
            pm_browser.prepare(item | dict(expiry="", published="Last week"), False)[0], "archive"
        )
        self.assertEqual(
            pm_browser.prepare(item | dict(url=item["url"] + "&ref=abc"), False)[0], "bad link"
        )
        self.assertEqual(pm_browser.prepare(item | dict(raw={"id": "wrong"}), False)[0], "bad link")
        self.assertEqual(pm_browser.prepare(item, True)[0], "outside product screen")

    def test_portal_navigation(self):
        job = "https://firm.applytojob.com/apply/a656b/Software-Engineer"
        self.assertEqual(regional.detail_url(job + "?source=Our%20Career%20Page%20Widget"), job)
        for url in (
            job + "?source=widget&id=2",
            job + "?position=2",
            "https://careers.example.com/jobs?source=3",
        ):
            self.assertEqual(regional.detail_url(url), url)
        self.assertEqual(
            regional.service("one.careerplug.com"), regional.service("two.careerplug.com")
        )
        self.assertEqual(regional.service("careers.company.com"), "careers.company.com")
        self.assertEqual(regional.service("notcareerplug.com"), "notcareerplug.com")
        self.assertEqual(
            list(
                regional.follow(
                    "https://a.applytojob.com/apply",
                    [
                        ("/apply/123", "Delivery driver"),
                        ("/apply/456", "Senior Python Developer"),
                        ("/jobs?page=2", "2"),
                    ],
                )
            ),
            [
                ("detail", "https://a.applytojob.com/apply/456"),
                ("page", "https://a.applytojob.com/jobs?page=2"),
            ],
        )

    def test_locations(self):
        self.assertIn(("Charlotte", "NC"), list(regional.places("Charlotte, North Carolina, US")))
        self.assertIn(
            ("Raleigh", "NC"), list(regional.places("Example Office, Raleigh, NC, 00000"))
        )
        self.assertNotIn(("Durham", "NC"), list(regional.places("Durham, NH")))
        self.assertEqual(list(regional.places("Remote, US")), [])
        self.assertIn(("Portland", "OR"), list(regional.places("Portland, OR")))
        self.assertEqual(list(regional.places("Washington, DC, USA")), [("Washington", "DC")])
        self.assertEqual(len(regional.STATES), 51)

    def test_index_and_repeat(self):
        with tempfile.TemporaryDirectory() as t:
            idx = regional.Index(Path(t), "2026-12-20")
            sites = [
                ("One", "Seattle", "WA", "https://one.com/"),
                ("One", "Cary", "NC", "https://one.com/"),
                ("B", "Seattle", "WA", "https://two.com/"),
                ("C", "Seattle", "WA", "https://three.com/"),
                ("A", "LA", "CA", "greenhouse:a"),
            ]
            self.assertEqual(idx.refresh("feed", sites * 2), 5)
            plan = idx.plan(limit=1)
            self.assertEqual(len(plan), 3)
            self.assertEqual(plan[0][1]["city"], "Cary")
            self.assertEqual(plan[1][0], "greenhouse:a")
            idx.mark([t for t, s in plan])
            self.assertNotEqual(plan[-1][0], idx.plan(1)[-1][0])
            self.assertEqual(plan[:2], idx.plan(0))

            def bad():
                yield sites[0]
                raise RuntimeError("incomplete")

            with self.assertRaises(RuntimeError):
                idx.refresh("feed", bad())
            self.assertEqual(idx.db.execute("select count(*) from sites").fetchone()[0], 5)
            idx.db.close()

    def test_directories_independent_of_openings(self):
        bank = {
            "meta": {"total": 1},
            "data": [{"data": dict(CITY="Cary", STALP="NC", NAME="One", WEBADDR="www.bank.com")}],
        }
        self.assertEqual(
            list(regional.directory("fdic", bank)), [("One", "Cary", "NC", "https://www.bank.com/")]
        )
        bank["meta"]["total"] = 2
        with self.assertRaises(ValueError):
            list(regional.directory("fdic", bank))
        yc = [
            dict(
                name="Test",
                all_locations="Durham, NC, USA",
                website="http://startup.com/about",
                isHiring=False,
            )
        ]
        self.assertEqual(
            list(regional.directory("yc", yc)), [("Test", "Durham", "NC", "https://startup.com/")]
        )

    def test_boundaries(self):
        for value in (
            "localhost",
            "10.0.0.1",
            "ftp://bank.com",
            "https://a@example.org",
            "https://x.local",
            "www.indeed.com",
            "https://www.linkedin.com/",
            "https://a.com:80a/",
            "https://[",
            "https://jobs.lever.co/example",
        ):
            self.assertIsNone(regional.homepage(value), value)
        base = "https://bank.com/"
        for value in (
            "//evil.org/jobs",
            "/careers?token=fake",
            "/login/jobs",
            "http://bank.com",
            "https://[",
            "javascript:alert(1)",
        ):
            self.assertIsNone(regional.safe_link(base, value), value)
        self.assertEqual(
            regional.outlet("https://example.bamboohr.com/careers/123"),
            "https://example.bamboohr.com/careers",
        )
        self.assertEqual(regional.outlet("https://jobs.lever.co/fresh/123"), "lever:fresh")
        self.assertEqual(
            regional.outlet("https://jobs.smartrecruiters.com/Shop/3273"),
            "https://careers.smartrecruiters.com/Shop",
        )
        self.assertEqual(
            list(
                regional.follow(
                    base,
                    [
                        ("/about", "About"),
                        ("/careers", "Careers"),
                        ("https://jobs.ashbyhq.com/shop", "Join us"),
                        ("https://boards.greenhouse.io/embed/job_board?for=us", ""),
                        ("/career/jobs/2345", "Business Analyst"),
                        ("/career/jobs/2345", "Business Analyst"),
                        ("https://other.com/careers", "Jobs"),
                    ],
                )
            ),
            [
                ("page", "https://bank.com/careers"),
                ("board", ("ashby", "shop")),
                ("board", ("greenhouse", "us")),
                ("detail", "https://bank.com/career/jobs/2345"),
            ],
        )
