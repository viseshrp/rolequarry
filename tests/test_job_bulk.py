"""Bulk discovery cache, source boundaries and geographic evidence."""

import hashlib
import importlib.util
import unittest
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "job_bulk", Path(__file__).resolve().parents[1] / "app/bulk.py"
)
bulk = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bulk)


class BulkTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.meta = dict(
            parquet=bulk.BASE + "workday/jobs.parquet",
            parquet_size_bytes=4,
            parquet_sha256=hashlib.sha256(b"feed").hexdigest(),
        )

    def test_verified_cache_and_corruption_recovery(self):
        with patch.object(bulk, "fetch", side_effect=[BytesIO(b"feed"), BytesIO(b"feed")]) as req:
            path, hit = bulk.file_for(self.folder, "workday", self.meta)
            self.assertFalse(hit)
            self.assertEqual(bulk.file_for(self.folder, "workday", self.meta), (path, True))
            path.write_bytes(b"oops")
            self.assertEqual(bulk.file_for(self.folder, "workday", self.meta), (path, False))
            self.assertEqual(req.call_count, 2)
            self.assertEqual(path.read_bytes(), b"feed")

    def test_wrong_download_never_replaces_a_prior_file(self):
        old = self.folder / "workday.parquet"
        old.write_bytes(b"prior")
        for payload in (b"bad", b"data", b"oversize"):
            with patch.object(bulk, "fetch", return_value=BytesIO(payload)):
                with self.assertRaises(ValueError):
                    bulk.file_for(self.folder, "workday", self.meta)
                self.assertEqual(old.read_bytes(), b"prior")
                self.assertFalse((self.folder / "download.partial").exists())

    def test_manifest_cannot_choose_a_host_or_cache_path(self):
        with patch.object(bulk, "fetch") as req:
            for platform, meta in (
                ("../workday", self.meta),
                ("workday", self.meta | {"parquet": "https://example.org/file"}),
            ):
                with self.assertRaises(ValueError):
                    bulk.file_for(self.folder, platform, meta)
            req.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec("duckdb"), "DuckDB runs in worker image")
    def test_secondary_nc_and_currentness(self):
        import duckdb

        path = self.folder / "fixture.parquet"
        with duckdb.connect() as db:
            db.execute("""
                CREATE TABLE fixture AS SELECT 'US' country_iso, 'Boston, MA' location,
                  '[{"label":"Raleigh, NC"}]' locations, 'North America' region,
                  'Client Success Manager' title, 'https://example.org/post' url,
                  '2026-12-18T13:00:00Z' fetched_at, '2026-12-17' posted_at,
                  false is_stale, '' application_deadline, 'Employer' company,
                  'details' description, false is_remote, 'hybrid' workplace_type,
                  'kept intact' extra
            """)
            for field, value in [
                ("is_stale", "true"),
                ("fetched_at", "'2026-12-15'"),
                ("application_deadline", "'2026-12-19'"),
                ("title", "'Bartender'"),
            ]:
                db.execute(
                    f"INSERT INTO fixture SELECT * REPLACE ({value} AS {field}) FROM fixture LIMIT 1"
                )
            db.execute("COPY fixture TO ? (FORMAT PARQUET)", [str(path)])
            kept = []
            n = bulk.scan(
                db,
                path,
                "workday",
                self.meta,
                kept.append,
                datetime(2026, 12, 19, 11, tzinfo=timezone.utc),
            )
            self.assertEqual(n, 1)
            self.assertIn("Raleigh, NC", kept[0]["location"])
            self.assertEqual(kept[0]["raw"]["extra"], "kept intact")
