"""Offline tests for weekly deletion, journal catch-up and search integrity."""

import gzip
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
try:
    import retention
    import storage
finally:
    sys.path.pop(0)

DAY = date(2026, 12, 20)
FIRST = datetime(2026, 12, 21, 4, tzinfo=timezone.utc)


def job(n, posted):
    text = "uniqueword" + n + " product analytics and discovery"
    return dict(
        posting_url="https://careers.example.com/jobs/" + n,
        record=n,
        title="Product Manager",
        category="Product management",
        company="Example",
        source="test",
        location="Cary, NC",
        scope="North Carolina",
        published=posted,
        deadline_or_feed_expiry="2027-03-12",
        checked_utc="2026-12-20T21:00:00Z",
        full_description=text,
        raw_record={"id": n},
        description_sha256=hashlib.sha256(text.encode()).hexdigest(),
    )


def blob(n, jobs, unchanged=()):
    data = dict(
        day="2026-12-20",
        run="2026-12-20." + str(n).zfill(6),
        person="product",
        jobs=jobs,
        unchanged=unchanged,
        boards=[{"status": "ok"}],
    )
    return gzip.compress(storage.packed(data).encode(), mtime=0)


def init(path):
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE snapshots(id INTEGER PRIMARY KEY,collection,record,posting,kind,evidence,
         employer,title,location,category,geography,source,url,checked,published,expiry,description,origin,line,raw_json);
        CREATE VIRTUAL TABLE search USING fts5(title, employer, location, category, description,
            content=snapshots, content_rowid=id);
        CREATE TABLE captures(snapshot_id INTEGER PRIMARY KEY REFERENCES snapshots(id),source_json);
        """)
    db.close()
    storage.setup(path)


class RetentionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "jobs.sqlite3"
        init(self.path)
        self.old = job("old", "2026-09-20")
        self.initial = blob(1, [job("boundary", "2026-09-21"), job("undated", ""), self.old])
        self.sha = storage.apply(self.path, "product", self.initial)
        self.db = storage.connect(self.path, True)
        self.addCleanup(self.db.close)
        with self.db:
            self.db.execute("INSERT INTO captures VALUES(3,'{}')")

    def test_time_and_boundary(self):
        self.assertEqual(
            retention.latest(datetime(2026, 12, 21, 3, 59, 59, tzinfo=timezone.utc)),
            date(2026, 12, 13),
        )
        self.assertEqual(retention.latest(FIRST), DAY)
        self.assertEqual(
            retention.latest(datetime(2026, 12, 27, 21, tzinfo=retention.EASTERN)), DAY
        )
        # EDT and EST both operate at 23:00 local, even across DST changes.
        self.assertEqual(
            retention.latest(datetime(2027, 3, 15, 3, tzinfo=timezone.utc)), date(2027, 3, 14)
        )
        self.assertEqual(
            retention.latest(datetime(2027, 11, 8, 3, 59, tzinfo=timezone.utc)), date(2027, 10, 31)
        )
        self.assertEqual(
            retention.latest(datetime(2027, 11, 8, 4, tzinfo=timezone.utc)), date(2027, 11, 7)
        )
        self.assertTrue(retention.expired("09/20/2026", retention.cutoff(DAY)))
        self.assertFalse(retention.expired("unknown", retention.cutoff(DAY)))
        self.assertFalse(
            retention.expired("2026-09-21 (estimated from 90 days ago)", retention.cutoff(DAY))
        )

    def test_prune_once_with_archives(self):
        result = retention.run(self.path, DAY)
        self.assertEqual(result["removed"], 1)
        self.assertEqual(retention.run(self.path, DAY), result)
        self.assertEqual(
            [r[0] for r in self.db.execute("select record from snapshots order by id")],
            ["boundary", "undated"],
        )
        self.assertEqual(self.db.execute("SELECT count(*) FROM observations").fetchone()[0], 2)
        self.assertFalse(self.db.execute("SELECT * FROM captures").fetchall())
        self.assertFalse(
            self.db.execute(
                "SELECT rowid FROM search WHERE search MATCH 'uniquewordold'"
            ).fetchall()
        )
        self.assertEqual(
            self.db.execute(
                "SELECT rowid FROM search WHERE search MATCH 'uniquewordboundary'"
            ).fetchone()[0],
            1,
        )
        self.assertIsNone(self.db.execute("SELECT payload FROM hub_runs").fetchone()[0])
        self.assertEqual(retention.batch(self.path, self.sha), self.initial)
        with gzip.open(self.path.parent / "retention/2026-12-20.jsonl.gz") as f:
            items = dict(map(json.loads, f))
        self.assertEqual(set(items), {"captures", "snapshots", "observations"})
        self.assertEqual(items["snapshots"]["record"], "old")
        self.assertEqual(storage.apply(self.path, "product", self.initial), self.sha)
        self.assertEqual(retention.run(self.path, date(2026, 12, 27))["removed"], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM snapshots").fetchone()[0], 1)

    def test_automatic_start_and_catchup(self):
        self.assertEqual(retention.next_run(FIRST).isoformat(), "2026-12-27T23:00:00-05:00")
        self.assertEqual(retention.mirror(self.path, {"enabled": True}, FIRST), {})
        with (
            patch.object(retention, "FIRST", DAY),
            patch.object(retention, "datetime", wraps=datetime) as fake,
            patch.object(retention.clock, "sleep", side_effect=SystemExit),
        ):
            fake.now.return_value = datetime(2026, 12, 20, 22, 59, tzinfo=retention.EASTERN)
            with self.assertRaises(SystemExit):
                retention.serve(self.path, "test")
            self.assertEqual(retention.status(self.db), {})
            fake.now.return_value = datetime(2026, 12, 21, 8, tzinfo=retention.EASTERN)
            with self.assertRaises(SystemExit):
                retention.serve(self.path, "test")
            self.assertEqual(retention.status(self.db)["removed"], 1)
            with self.assertRaises(SystemExit):
                retention.serve(self.path, "test")
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM retention_runs").fetchone()[0], 1
            )

    def test_rollback_if_copy_fails(self):
        with patch.object(retention, "preserve", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                retention.run(self.path, DAY)
        self.assertEqual(retention.status(self.db), {})
        self.assertEqual(self.db.execute("SELECT count(*) FROM snapshots").fetchone()[0], 3)
        self.assertEqual(
            self.db.execute("SELECT payload FROM hub_runs").fetchone()[0], self.initial
        )
        self.assertEqual(retention.run(self.path, DAY)["removed"], 1)

    def test_missing_refs_and_dormant_mirror(self):
        state = retention.run(self.path, DAY)
        ref = dict(posting=storage.key(self.old["posting_url"]), record="old", checked="later")
        later = blob(2, [job("late", "2026-04-15"), job("new", "2026-12-20")], [ref])
        sha = storage.apply(self.path, "product", later)
        self.assertEqual(retention.batch(self.path, sha), later)
        self.assertEqual(
            self.db.execute("select id from snapshots where record='new'").fetchone()[0], 5
        )
        self.assertFalse(self.db.execute("select * from snapshots where record='late'").fetchall())
        with self.assertRaises(ValueError):
            storage.apply(self.path, "product", blob(3, [], [dict(ref, record="missing")]))
        peer = self.path.parent / "mirror" / "jobs.sqlite3"
        peer.parent.mkdir()
        init(peer)
        for payload in (self.initial, later):
            storage.apply(peer, "product", payload)
        with self.assertRaises(ValueError):
            retention.mirror(peer, dict(state, cutoff="2030-01-01"), FIRST)
        self.assertEqual(retention.mirror(peer, state, FIRST)["removed"], 2)
        db = storage.connect(peer)
        self.addCleanup(db.close)
        for table in ("snapshots", "observations", "retired_refs", "hub_runs"):
            query = (
                f"select * from {table} order by 1,2"
                if table != "retired_refs"
                else f"select * from {table} order by 1"
            )
            self.assertEqual(self.db.execute(query).fetchall(), db.execute(query).fetchall(), table)
