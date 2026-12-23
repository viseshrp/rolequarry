"""Follow both profiles from a daily queue to receipts, FTS, evidence and verified briefs."""

from contextlib import closing
import gzip
import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
try:
    import batches
    import daily_research as daily
    import lake_index as lake
    import lake_search
    import research
    import research_screen as screen
    import storage
finally:
    sys.path.pop(0)

DAY = "2026-12-23"
BODY = (
    "Build and develop backend APIs with Python and FastAPI. Deliver SaaS software, manage sprint planning for the digital platform, backlog and user stories, run customer training, UAT, requirements workshops and client onboarding. "
) * 8
BOARD = {"fixture": {"ok": 1}}


def capture(i, index=1, text=BODY):
    return dict(
        record="replaced",
        raw_record={"id": 2**61, "original": "café", "untouched": [1, None]},
        full_description=text,
        description_sha256=hashlib.sha256(text.encode()).hexdigest(),
        posting_url=f"https://example.org/jobs/{index}",
        company="Company",
        title=("Backend Developer", "Scrum Master")[i],
        location="Raleigh, NC",
        category=("Engineering", "Product management")[i],
        scope="North Carolina",
        source="test",
        checked_utc=DAY + "T16:00:00Z",
        published=DAY,
        deadline_or_feed_expiry="",
        verification="Employer",
    )


class DailyTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        sys.path.insert(0, str(APP))
        self.addCleanup(sys.path.pop, 0)

    def queue(self, day=DAY):
        q = batches.Results(self.root, day)
        self.addCleanup(q.db.close)
        return q

    def report(self, i, day=DAY):
        return self.root / "research" / day / ("engineering", "business")[i]

    def test_receivers_archive_and_unchanged(self):
        q = self.queue()
        for i, p in enumerate(lake.PEOPLE):
            original = capture(i)
            q.put(p, original)
            q.put(p, dict(original, verification="Job board", company="Duplicate"))
            self.assertEqual(q.finish(p, BOARD), 1)
            part = next(self.root.glob(f"{DAY}-{p}*.gz"))
            blob = part.read_bytes()
            sha = hashlib.sha256(blob).hexdigest()
            row = json.loads(gzip.decompress(blob))["jobs"][0]
            a = row["research_analysis"]
            self.assertEqual(a["family"], ("Software development", "Scrum & Agile")[i])
            self.assertEqual(row["raw_record"], original["raw_record"])
            self.assertEqual(a["description_sha256"], original["description_sha256"])
            for hit in a["priority"]["signals"].values():
                self.assertEqual(BODY[hit["start"] : hit["end"]], hit["text"])
            self.assertNotIn("assessment", row)
            self.assertIn(("Python frameworks", "Delivery")[i], a["priority"]["signals"])
            path = self.root / f"{i}.sqlite"
            with closing(sqlite3.connect(path)) as db:
                db.executescript("""
                CREATE TABLE snapshots(id INTEGER PRIMARY KEY,collection,record,posting,kind,evidence,employer,title,
                location,category,geography,source,url,checked,published,expiry,description,origin,line,raw_json);
                CREATE VIRTUAL TABLE search USING fts5(title, employer, location, category, description);
                """)
            storage.setup(path)
            self.assertEqual(storage.apply(path, p, blob), sha)
            with closing(storage.connect(path)) as db:
                self.assertEqual(
                    json.loads(db.execute("select raw_json from snapshots").fetchone()[0]), row
                )
            part.with_suffix(".sent").write_text(sha)
            with closing(lake.database(self.root / f"history{i}.sqlite")) as db:
                db.executescript(lake.SCHEMA)
                lake.ingest(db, p, DAY + ".000001", sha, blob)
                self.assertEqual(lake_search.detail(db, 1)["record"], row)
                self.assertTrue(
                    db.execute(
                        "SELECT rowid FROM terms WHERE terms MATCH ?", (("frameworks", "agile")[i],)
                    ).fetchone()
                )
            report = self.report(i)
            stats = research.verify(report)
            self.assertEqual(stats["profiles"], {p: 1})
            self.assertEqual(stats["daily"]["changes"], {"new": 1})
            if find_spec("reportlab") and find_spec("pypdf"):
                self.assertEqual(stats["pdfs"], 1)
            self.assertEqual(
                json.loads((report / "results.jsonl").read_text())["evidence"]["record"], row
            )
        next_day = "2026-12-24"
        q = self.queue(next_day)
        for i, p in enumerate(lake.PEOPLE):
            q.put(p, dict(capture(i), checked_utc=next_day))
            q.finish(p, BOARD)
            stats = research.verify(self.report(i, next_day))
            self.assertEqual(stats["daily"]["changes"], {"unchanged": 1})
            self.assertEqual(stats["profiles"], {p: 0})
            b = json.loads(
                gzip.decompress(next(self.root.glob(f"{next_day}-{p}*.gz")).read_bytes())
            )
            self.assertEqual((len(b["unchanged"]), len(b["jobs"])), (1, 0))

    def test_brief_filters_never_delete_observations(self):
        q = self.queue()
        p = lake.PEOPLE[1]
        changes = [
            {},
            dict(published=""),
            dict(published="2026-09-23"),
            dict(deadline_or_feed_expiry=DAY),
            dict(posting_url="https://example.org/job/10?access_token=abc"),
            dict(verification="Job board"),
        ]
        for i, edit in enumerate(changes):
            q.put(p, dict(capture(1, i), **edit))
        q.put(p, capture(1, 20, BODY + " This posting has expired."))
        q.put(p, capture(1, 21, BODY + " Security clearance required."))
        q.finish(p, BOARD)
        stats = research.verify(self.report(1))
        self.assertEqual(stats["profiles"], {p: 1})
        self.assertEqual(stats["daily"]["observations"], 8)
        self.assertEqual(stats["daily"]["status"]["check first"], 1)
        self.assertEqual(
            len(json.loads(gzip.decompress(next(self.root.glob("*.gz")).read_bytes()))["jobs"]), 8
        )
        self.assertNotIn("access_token", (self.report(1) / "index.html").read_text())

    def test_errors_and_salvage(self):
        p = lake.PEOPLE[0]
        q = self.queue()
        q.put(p, capture(0))
        q.db.commit()
        resumed = batches.Results.resume(self.root, DAY)
        self.addCleanup(resumed.db.close)
        with (
            patch.object(daily, "analyze", side_effect=RuntimeError("sensitive text")),
            patch.object(daily.runlog, "event") as log,
        ):
            resumed.finish(p, BOARD)
        self.assertNotIn("sensitive text", str(log.call_args_list))
        self.assertTrue(
            any(c.args[:2] == ("exception", "research rule") for c in log.call_args_list)
        )
        self.assertEqual(research.verify(self.report(0))["daily"]["errors"], {"RuntimeError": 1})
        row = json.loads(gzip.decompress(next(self.root.glob("*.gz")).read_bytes()))["jobs"][0]
        self.assertEqual(row["full_description"], BODY)

    def test_titles_and_discovery(self):
        queries = list(
            screen.queries(
                {"himalayas": ["FastAPI", "fastapi", "DevOps Engineer", "original term"]}
            )
        )
        self.assertEqual(sum(term.lower() == "fastapi" for term in queries), 1)
        self.assertIn("original term", queries)
        self.assertNotIn("DevOps Engineer", queries)
        self.assertIn("scrum master", queries)
        for role in [
            "Scrum Master",
            "FastAPI Developer",
            "Partner Enablement",
            "Application Consultant",
            "Agile Delivery Lead",
            "Feature Owner",
        ]:
            self.assertTrue(screen.candidate(role))
            self.assertTrue(screen.candidate("/jobs/" + role.lower().replace(" ", "-")))
        self.assertFalse(screen.candidate("Delivery driver"))
        self.assertFalse(screen.additional("Scrum Master", "truncated..."))
        self.assertFalse(
            screen.additional("Scrum Master", BODY + " This position has been filled.")
        )
        self.assertFalse(screen.additional("Account Manager", BODY + " Cold calling for sales"))
        self.assertFalse(screen.additional("Account Manager", BODY + " Green card required"))
        self.assertFalse(screen.additional("Warehouse Delivery Driver", BODY))
        self.assertEqual(screen.additional("Scrum Master", BODY), "Product management")
        self.assertEqual(screen.additional("Application Consultant", BODY), "Client roles")

    @unittest.skipUnless(find_spec("ats_scrapers"), "Worker dependencies")
    def test_real_screen_to_queue(self):
        import crawl
        import regional

        for i, title in [
            (1, "Scrum Master"),
            (1, "Agile Delivery Lead"),
            (1, "Feature Owner"),
            (1, "Product Analyst"),
            (1, "Application Consultant"),
            (1, "Business Systems Analyst"),
            (0, "Senior Python Developer"),
        ]:
            self.assertTrue(
                regional.role_link(
                    "https://example.org/careers", "https://a.applytojob.com/apply/1", title
                )
            )
            self.assertEqual(
                [p for p, _ in crawl.eligible(title, BODY, "North Carolina")], [lake.PEOPLE[i]]
            )
        for title in (
            "DevOps Engineer",
            "Delivery Driver",
            "Site Reliability Engineer",
            "Software Engineer Intern",
        ):
            self.assertFalse(list(crawl.eligible(title, BODY, "North Carolina")))
        self.assertFalse(
            list(crawl.eligible("Scrum Master", BODY + " US citizenship required", "US remote"))
        )
