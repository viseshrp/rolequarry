"""Regression checks for job filtering against a synthetic archive."""

import json
import sqlite3
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
with patch.object(sys, "path", [str(APP), *sys.path]):
    import lake_index
    import lake_search


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(lake_index.SCHEMA)
        self.day = date.fromisoformat(
            self.db.execute("SELECT date('now','localtime')").fetchone()[0]
        )
        self.seq = 0

    def add(self, profile, layer, **values):
        self.seq += 1
        rec = dict(
            title="Analyst",
            company="Example",
            location="Raleigh, NC",
            source="Board",
            url="https://example.org/job/1",
            description="Python analytics",
            published=str(self.day),
        )
        rec.update(values)
        return lake_index.add(self.db, profile, layer, rec, "fixture", self.seq)

    def search(self, **q):
        return lake_search.search_jobs(self.db, q, 31)

    def test_documents_cannot_reenter_by_filter_or_offset(self):
        for profile in ("one", "two"):
            for n in range(35):
                self.add(profile, "Library", url=f"https://example.org/job/{n}")
            for n in range(33):
                self.add(profile, "Source text", title=f"Analyst-{n}.txt", kind="Document")
            self.add(profile, "Source text", title="Report with a real link")
            self.add(
                profile,
                "Library",
                kind="Document",
                title="README.md",
                url="https://example.org/report",
            )
        for profile in ("one", "two", ""):
            for query in (
                {},
                {"nc": "1"},
                {"q": "Python"},
                {"title": "Analyst"},
                {"source": "Board"},
                {"employer": "Example"},
                {"location": "Raleigh"},
                {"offset": "30"},
                {"q": "https://example.org/job/1"},
                {"posted_from": str(self.day)},
            ):
                rows = self.search(mode="history", person=profile, **query)
                self.assertTrue(rows)
                self.assertEqual(
                    {(r["layer"], r["kind"]) for r in rows}, {("Library", "Description")}
                )
            self.assertEqual(len(self.search(mode="history", person=profile)), 31)
            self.assertFalse(self.search(mode="history", person=profile, q="README"))
            self.assertTrue(self.search(mode="Source text", person=profile, q="Analyst"))
        with self.assertRaises(ValueError):
            self.search(mode="typo")
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 140)

    def test_active_by_default_and_inclusive_posting_dates(self):
        past = str(self.day - timedelta(days=120))
        valid = str(self.day - timedelta(days=90))
        self.add("one", "Library", published=past, checked=past)
        newest = self.add("one", "Library", published=valid, checked=valid)
        self.add("one", "Library", published="", url="https://example.org/job/2")
        self.add("one", "Library", expiry=str(self.day), url="https://example.org/job/3")
        self.add("one", "Library", published=past, url="https://example.org/job/4")
        self.add("one", "Browser", published=past)
        self.assertEqual([r["id"] for r in self.search()], [newest])
        self.assertEqual(len(self.search(mode="history")), 6)
        self.assertEqual(len(self.search(mode="history", posted_to=past)), 3)
        self.assertEqual(len(self.search(mode="history", posted_from=valid, posted_to=valid)), 1)
        self.assertEqual(len(self.search(mode="history", posted_from=valid)), 2)
        for query in ({"posted_from": valid, "posted_to": past}, {"posted_to": "bad"}):
            with self.assertRaises(ValueError):
                self.search(**query)

    def test_assessments_follow_posting_and_profile(self):
        original = self.add("one", "Library")
        different_person = self.add("two", "Library")
        different_posting = self.add("one", "Library", url="https://example.org/job/2")
        assessed = self.add("one", "Assessment", url="https://example.org/job/1?utm_source=demo")
        self.db.execute(
            "INSERT INTO assessments(number,grade,original) VALUES(1,?,?)",
            ("Strong", json.dumps({"grade": "Strong", "reason": "Analysis"})),
        )
        self.db.execute("INSERT INTO reviewed VALUES(1,?)", (assessed,))
        self.add(
            "one", "BA review", assessment={"current": "Review", "resume_support": "Analytics"}
        )
        self.assertEqual(len(self.search(mode="assessments")), 2)
        self.assertEqual(len(self.search(mode="Assessment")), 1)
        self.assertEqual(len(self.search(mode="BA review")), 1)
        rows = {r["id"]: r for r in self.search()}
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(rows[original]["reviews"]), 2)
        detail = lake_search.detail(self.db, original)
        self.assertEqual(detail["body"], "Python analytics")
        self.assertEqual(detail["linked"][0]["assessment"]["current"], "Review")
        self.assertEqual(detail["linked"][1]["assessment"]["grade"], "Strong")
        self.assertEqual(lake_search.detail(self.db, assessed)["review"]["reason"], "Analysis")
        for i in (different_person, different_posting):
            self.assertEqual(rows[i]["reviews"], [])
            self.assertEqual(lake_search.detail(self.db, i)["linked"], [])
