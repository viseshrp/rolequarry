"""Isolation, cancellation and replay safety for a same-day rerun."""

import asyncio
import gzip
import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
try:
    import batches
    import retry_run
    import schedule
finally:
    sys.path.pop(0)


class Retry(unittest.TestCase):
    def test_busy_commit_preserves_capture_and_retries_only_the_commit(self):
        import sqlite3

        def unavailable():
            raise sqlite3.OperationalError("disk I/O error")

        with TemporaryDirectory() as tmp:
            q = batches.Results(Path(tmp), "2026-12-23")
            reader = sqlite3.connect(Path(tmp) / "queue.sqlite3")
            try:
                reader.execute("BEGIN")
                reader.execute("SELECT count(*) FROM queue").fetchone()
                q.db.execute("PRAGMA busy_timeout=1")
                q.count = 199
                row = dict(
                    posting_url="https://example.org/job/12",
                    verification="Employer",
                    scope="North Carolina",
                )
                with patch.object(batches.runlog, "event") as log:
                    q.put("example", row.copy())
                    self.assertTrue(q.db.in_transaction)
                    self.assertEqual(log.call_args.args, ("watchdog", "queue commit busy"))
                reader.rollback()
                q.checkpoint(final=True)
                self.assertFalse(q.db.in_transaction)
                self.assertEqual(reader.execute("SELECT count(*) FROM queue").fetchone()[0], 1)
                self.assertEqual(q.count, 200)
                with self.assertRaises(sqlite3.OperationalError):
                    batches.Results.checkpoint(
                        SimpleNamespace(db=SimpleNamespace(commit=unavailable))
                    )
            finally:
                reader.close()
                q.db.close()

    @unittest.skipUnless(find_spec("scrapy"), "requires Scrapy")
    def test_real_signal_dispatch_preserves_errors(self):
        from scrapy import signals
        from scrapy.signalmanager import SignalManager
        from twisted.python.failure import Failure

        log = batches.runlog
        manager = SignalManager(sender=object())
        manager.connect(log.spider_error, signal=signals.spider_error, weak=False)
        manager.connect(log.dropped, signal=signals.request_dropped, weak=False)
        req = SimpleNamespace(url="https://example.org/job/12", meta={}, cb_kwargs={})
        with patch.object(log, "event") as event, patch.object(log, "warn") as warn:
            manager.send_catch_log(
                signal=signals.spider_error,
                failure=Failure(ValueError("invalid")),
                response=req,
                spider=None,
            )
            manager.send_catch_log(signal=signals.request_dropped, request=req, spider=None)
            self.assertEqual(
                [call.args[1] for call in event.call_args_list],
                ["spider callback", "scheduler dropped"],
            )
            warn.assert_not_called()

    def test_schedule_waits_without_claiming_the_day(self):
        with (
            TemporaryDirectory() as tmp,
            patch.object(schedule, "folder", Path(tmp)),
            patch.object(schedule, "process_day") as process,
        ):
            self.assertFalse(schedule.healthy())
            with retry_run.exclusive(schedule.folder):
                schedule.cycle()
                process.assert_not_called()
                self.assertTrue(schedule.healthy())
            self.assertFalse(schedule.healthy())
            schedule.cycle()
            process.assert_called_once()

    def test_isolated_delivery(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            day = "2026-12-23"
            marker = root / (day + ".delivered")
            marker.touch()
            with retry_run.exclusive(root):
                with self.assertRaises(BlockingIOError), retry_run.exclusive(root):
                    pass
            raw = b"earlier"
            earlier = root / (day + "-first.000001.gz")
            earlier.write_bytes(raw)
            ack = earlier.with_suffix(".sent")
            ack.write_text(hashlib.sha256(raw).hexdigest())
            q = batches.Results(root, day)
            self.addCleanup(q.db.close)
            q.db.execute("INSERT INTO pending VALUES('a','b','c','d',?)", (ack.name,))
            q.db.commit()
            dest = retry_run.prepare(root, day, 100000)
            self.assertEqual((dest / "cache").resolve(), (root / "cache").resolve())
            with self.assertRaises(FileExistsError):
                retry_run.prepare(root, day, 100000)
            new = batches.Results(dest, day)
            self.addCleanup(new.db.close)
            self.assertEqual(new.db.execute("select count(*) from active").fetchone()[0], 1)
            ready = {}
            for p in schedule.people:
                new.put(
                    p,
                    dict(
                        title="Product Owner",
                        full_description="Requirements",
                        checked_utc=day,
                        posting_url="https://example.org/jobs/1",
                        verification="Employer",
                        scope="North Carolina",
                        source="example",
                    ),
                )
                ready[p] = new.finish(p, {"example": {"ok": 1}})
                path = dest / f"{day}-{p}.100001.gz"
                row = json.loads(gzip.decompress(path.read_bytes()))
                self.assertEqual(row["run"], day + ".100001")
                self.assertTrue(row["jobs"][0]["record"].startswith("R100000-"))
                path.with_suffix(".sent").write_text(hashlib.sha256(path.read_bytes()).hexdigest())
            (dest / (day + ".ready")).write_text(json.dumps(ready))
            (dest / marker.name).touch()
            retry_run.confirm(root, dest, day, schedule.people)
            self.assertEqual(q.db.execute("select count(*) from pending").fetchone()[0], 3)
            self.assertEqual(earlier.read_bytes(), raw)
            path.write_bytes(b"damaged")
            with self.assertRaises(ValueError):
                retry_run.confirm(root, dest, day, schedule.people)

    @unittest.skipUnless(find_spec("scrapy"), "requires Scrapy")
    def test_cancelled_inline_robots_and_waiters(self):
        sys.path.insert(0, str(APP))
        self.addCleanup(sys.path.pop, 0)
        from robots_guard import GuardedRobots, pacing, IgnoreRequest, Deferred
        from scrapy import Request

        async def test():
            started = asyncio.Event()

            async def wait(req):
                started.set()
                await asyncio.Event().wait()

            robot = object.__new__(GuardedRobots)
            robot.crawler = SimpleNamespace(engine=SimpleNamespace(download_async=wait))
            robot._parsers = {}
            req = Request("https://example.org/detail")
            owner = asyncio.create_task(robot.robot_parser(req))
            await started.wait()
            blocked = asyncio.create_task(robot.robot_parser(req))
            await asyncio.sleep(0)
            owner.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await owner
            with self.assertRaises(IgnoreRequest):
                await asyncio.wait_for(blocked, 1)
            self.assertTrue(pacing.current.blocked("example.org"))
            robot._parsers["example.org"] = Deferred()
            robot.wait_seconds = 0.01
            with self.assertRaisesRegex(IgnoreRequest, "expired"):
                await robot.robot_parser(req)
            robot._parsers["example.org"].callback(None)

        with (
            TemporaryDirectory() as tmp,
            patch.object(pacing, "current", pacing.Policy(Path(tmp), lambda *_: None)),
        ):
            asyncio.run(test())
