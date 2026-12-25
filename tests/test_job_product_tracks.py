"""Offline coverage from search terms and employer links to product evidence."""

from importlib.util import find_spec
from pathlib import Path
import sys
import unittest

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
try:
    import board_searches
    import daily_research
    import lake_index
    import pm_browser
    import product
    import regional
    import research_screen
    import role_scope

    if find_spec("ats_scrapers"):
        import crawl
        import discovery
finally:
    sys.path.pop(0)

CASES = [
    ("Product Delivery Coordinator", "Coordinate release readiness."),
    ("Competitive Intelligence Associate", "Own competitor analysis."),
    ("Growth Analyst", "Run A/B tests on signup."),
    ("Fintech Analyst", "Improve checkout flows."),
    ("Product Marketing Associate", "Write product messaging."),
    ("Product Adoption Specialist", "Create user guides."),
    ("Digital Customer Journey Manager", "Measure funnel activation."),
    ("API Integration Specialist", "Plan data mapping."),
    ("Pricing Analyst", "Compare subscription tiers."),
    ("UAT Analyst", "Test against acceptance criteria."),
]


def description(duty):
    return duty + " Work with the SaaS platform team and report findings to stakeholders." * 24


class ProductTracks(unittest.TestCase):
    def test_queries_and_board_links(self):
        terms = [q.lower() for q in research_screen.queries({"himalayas": ["PRODUCT OPS"]})]
        board = [q.lower() for group in board_searches.ROLES.values() for q in group]
        for q in product.QUERIES:
            with self.subTest(q=q):
                self.assertEqual(terms.count(q.lower()), 1)
                self.assertEqual(board.count(q.lower()), 1)
                self.assertTrue(research_screen.candidate(q))
                self.assertTrue(product.candidate(q))
                self.assertTrue(research_screen.candidate("/jobs/" + q.replace(" ", "-")))

    @unittest.skipUnless(find_spec("duckdb"), "DuckDB feed parser")
    def test_re2_titles(self):
        import duckdb

        titles = [t for t, _ in CASES] + list(product.QUERIES)
        with duckdb.connect() as conn:
            missing = conn.execute(
                "select t from unnest(?) as terms(t) where not regexp_matches(t, ?)",
                [titles, research_screen.TITLE],
            ).fetchall()
            self.assertEqual(missing, [])

    def test_all_tracks_have_scoped_evidence(self):
        dev, business = lake_index.PEOPLE
        for (family, _, _, _), (title, duty) in zip(product.TRACKS, CASES, strict=True):
            text = description(duty)
            with self.subTest(title=title):
                self.assertTrue(
                    regional.role_link(
                        "https://example.org/careers", "https://example.org/jobs/2", title
                    )
                )
                self.assertFalse(product.assess(title, description("General office tasks.")))
                self.assertFalse(product.assess(title, text, "Other US locations"))
                self.assertFalse(product.assess(title, text + " This job has expired."))
                self.assertFalse(product.assess(title, text + " Green card required."))
                self.assertFalse(product.assess(title, text + "..."))
                args = (
                    title,
                    text,
                    product.CATEGORY,
                    "https://example.org/a",
                    "US remote",
                    "Employer",
                )
                analysis = daily_research.analyze((business, *args))
                self.assertEqual(analysis["family"], family)
                self.assertIn(analysis["product_signals"]["track_evidence"][family], duty)
                self.assertEqual(analysis["product_signals"]["tier"], "Related")
                self.assertIsNone(daily_research.analyze((dev, *args))["product_signals"])

    @unittest.skipUnless(find_spec("ats_scrapers"), "Worker dependencies")
    def test_employer_and_board_normalization(self):
        for title, duty in CASES:
            for loc, scope in (("Durham, NC", "North Carolina"), ("Remote, USA", "US remote")):
                with self.subTest(title=title, loc=loc):
                    job = dict(
                        title=title,
                        company="Example",
                        description=description(duty),
                        url="https://example.org/jobs/123",
                        location=loc,
                        raw={"id": 123},
                        source="fixture",
                        published=role_scope.today().isoformat(),
                        request="https://example.org/careers",
                    )
                    [(owner, row)] = discovery.normalize(job, verified=True)
                    self.assertEqual(owner, lake_index.PEOPLE[1])
                    self.assertEqual(row["scope"], scope)
                    self.assertEqual(row["raw_record"], job["raw"])
                    self.assertEqual(row["full_description"], job["description"])
                    if title == "UAT Analyst":
                        self.assertEqual(row["category"], "Business analyst")
                    item = dict(
                        job,
                        source="Indeed",
                        raw={"id": "0123456789abcdef"},
                        url="https://www.indeed.com/viewjob?jk=0123456789abcdef",
                        checked_utc=row["checked_utc"],
                    )
                    _, capture = pm_browser.prepare(item, True)
                    self.assertEqual(
                        capture["product_review"], product.assess(title, job["description"], scope)
                    )
                    self.assertIsNone(
                        pm_browser.prepare(dict(item, location="Albany, NY"), True)[1]
                    )
        self.assertFalse(
            list(
                crawl.eligible(
                    "Pricing Analyst", description("Model pricing tiers."), "Other US locations"
                )
            )
        )
        self.assertEqual(
            list(crawl.eligible("Implementation Consultant", description("Run UAT."), "US remote")),
            [(lake_index.PEOPLE[1], "Client roles")],
        )

    def test_specialties_and_noise(self):
        for title, text in (
            ("Scrum Master", "Manage the backlog."),
            ("Product Strategist", "Lead market research."),
            ("Product Business Analyst", "Define user stories."),
            ("Product Enablement Manager", "Organize product demos."),
            ("Product Operations Lead", "Own product priorities."),
            ("Payments Analyst", "Coordinate payment integrations."),
            ("Monetization Analyst", "Evaluate subscription models."),
        ):
            self.assertTrue(product.assess(title, description(text)), title)
        self.assertEqual(
            product.assess("Senior Pricing Analyst", description("Set pricing tiers."))["tier"],
            "Check seniority",
        )
        for title, text in (
            ("Product Marketing Manager", "Plan the backlog and roadmap for SaaS APIs."),
            ("Manager, Product Marketing", "Plan the backlog and roadmap for SaaS APIs."),
            ("Payments Sales Consultant", "Support merchant onboarding via API."),
            ("Pricing Analyst", "Evaluate freight pricing models for trucking."),
            ("Business Analyst", "Requirements gathering for accounting software."),
            ("Integration Engineer", "Develop API integrations for SaaS."),
            ("Digital Experience Designer", "Create artwork for a campaign."),
        ):
            self.assertFalse(product.assess(title, text), title)
