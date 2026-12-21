"""No network or production data required."""

import gzip
import json
import sqlite3
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
try:
    import lake_index as lake
finally:
    sys.path.pop(0)


class LakeTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.executescript(lake.SCHEMA)
        self.addCleanup(self.db.close)

    def test_lifetime_and_age(self):
        now = date.today()
        for i, (age, end) in enumerate(
            [(90, 1), (91, 1), (1, 0), (1, -1), (None, None), (None, 10), (0, None)]
        ):
            job = dict(
                title="Developer",
                description="Python",
                url="https://example.com/" + str(i),
                published=str(now - timedelta(days=age)) if age is not None else "",
                expiry=str(now + timedelta(days=end)) if end is not None else "",
            )
            lake.add(self.db, "developer", "Library", job, "a", i)
            lake.add(self.db, "developer", "Library", job, "b", i)
        self.assertEqual(self.db.execute("select count(*) from active").fetchone()[0], 2)
        self.assertEqual(
            self.db.execute("select count(*) from terms where terms match 'python'").fetchone()[0],
            7,
        )
        self.assertEqual(self.db.execute("select count(*) from provenance").fetchone()[0], 14)

    def test_journal(self):
        job = {
            "title": "Analyst",
            "full_description": "One text",
            "description_sha256": lake.sha(b"One text"),
            "record": "a",
            "posting_url": "https://example.com/2",
            "checked_utc": "2026-11-02",
        }
        for run, jobs in [("2026-11-02", [job]), ("2026-11-03", [])]:
            data = gzip.compress(
                json.dumps(
                    dict(
                        person="product",
                        day=run,
                        jobs=jobs,
                        unchanged=[]
                        if jobs
                        else [
                            dict(
                                posting=lake.storage.key(job["posting_url"]),
                                record="a",
                                checked=run,
                            )
                        ],
                    )
                ).encode()
            )
            with self.assertRaises(ValueError):
                lake.ingest(self.db, "product", run, "bad", data)
            lake.ingest(self.db, "product", run, lake.sha(data), data)
        self.assertEqual(self.db.execute("select count(*) from jobs").fetchone()[0], 1)
        self.assertEqual(self.db.execute("select count(*) from sightings").fetchone()[0], 2)
