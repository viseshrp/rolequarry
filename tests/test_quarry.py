"""Exercise the public CLI's storage and search paths with fictional data."""

import json
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
with patch.object(sys, "path", [str(APP), *sys.path]):
    import lake_index
    import lake_web
    import quarry


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "store"
        for key, value in {
            "store": self.store,
            "local": True,
            "path": self.store / quarry.DB,
        }.items():
            stub = patch.object(lake_web, key, value)
            stub.start()
            self.addCleanup(stub.stop)

    def test_demo(self):
        quarry.example(self.store)
        stats = lake_web.api("/api/status", {})
        self.assertEqual((stats["layers"]["Library"], stats["active"], stats["feeds"]), (4, 3, 1))
        self.assertEqual(len(lake_web.api("/api/search", {"mode": "active"})), 3)
        rows = lake_web.api("/api/search", {"person": "developer", "nc": "1", "q": "Python"})
        self.assertEqual(len(rows), 1)
        detail = lake_web.api("/api/detail", {"id": rows[0]["id"]})
        self.assertIn("PostgreSQL", detail["body"])
        feed = lake_web.api("/api/search", {"mode": "feeds"})[0]
        window = {"posted_from": feed["posted"], "posted_to": feed["posted"]}
        self.assertEqual(lake_web.api("/api/search", {"mode": "feeds", **window}), [feed])
        self.assertEqual(
            lake_web.api("/api/search", {"mode": "feeds", "posted_to": "2000-01-01"}), []
        )
        self.assertEqual(lake_web.api("/api/detail", feed)["record"]["title"], "Product Analyst")
        self.assertEqual(quarry.import_feed(self.store, self.store / feed["file"]), 0)
        with self.assertRaises(FileExistsError):
            quarry.initialize(self.store)

    def test_replay_and_rollback(self):
        quarry.initialize(self.store)
        self.assertEqual(lake_web.api("/api/search", {"mode": "feeds"}), [])
        source = self.root / "in.jsonl"
        data = {"title": "Product Owner", "url": "https://example.org/1", "custom": {"a": [1, 2]}}
        source.write_text(json.dumps(data) + "\n{}\n")
        with self.assertRaises(ValueError):
            quarry.import_rows(self.store, "product", source)
        self.assertEqual(lake_web.api("/api/search", {}), [])
        source.write_text(json.dumps(data) + "\n")
        self.assertEqual(quarry.import_rows(self.store, "product", source), 1)
        self.assertEqual(quarry.import_rows(self.store, "product", source), 0)
        self.assertEqual(lake_web.api("/api/detail", {"id": 1})["record"], data)
        with closing(lake_index.database(self.store / quarry.DB)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall()[0][0], "ok")

    def test_assessment_replay(self):
        quarry.initialize(self.store)
        source = self.root / "assessment.jsonl"
        source.write_text(
            json.dumps(
                {"title": "Product Owner", "assessment": {"grade": "Good", "reason": "Payments"}}
            )
        )
        for expected in (1, 0):
            self.assertEqual(
                quarry.import_rows(self.store, "product", source, "Assessment"), expected
            )
        review = lake_web.api("/api/search", {"mode": "Assessment"})[0]
        self.assertEqual(review["grade"], "Good")
        self.assertEqual(
            lake_web.api("/api/detail", {"id": review["id"]})["review"]["reason"], "Payments"
        )
