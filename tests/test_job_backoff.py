"""No Internet. Exercise persistence, feed hops, deadlines and actual journal contents."""

import gzip
import importlib.util
import json
import signal
from datetime import datetime, timezone
from email.utils import formatdate
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

APP = Path(__file__).resolve().parents[1] / "app"
with patch.object(sys, "path", [str(APP), *sys.path]):
    import batches
    import crawl_guard
    import feed_http
    import pacing
    import schedule


class BackoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.now = 1800000000
        self.events = []
        self.day = "2026-12-20"

    def tick(self, seconds):
        self.now += seconds

    def policy(self):
        p = pacing.Policy(
            self.folder, self.events.append, clock=lambda: self.now, jitter=lambda a, b: a
        )
        self.addCleanup(p.db.close)
        return p

    def test_retry_after_formats(self):
        for raw, delay in [
            (b" 60 ", 60),
            ("nan", 0),
            ("", 0),
            (None, 0),
            ("-1", 0),
            ("0", 0),
            ("not a date", 0),
            (formatdate(self.now + 174), 174),
            (formatdate(self.now - 120, usegmt=True), 0),
        ]:
            self.assertEqual(pacing.retry_after(raw, self.now), delay)
        self.assertGreater(pacing.retry_after("9" * 5000, self.now), 7 * pacing.DAY)

    def test_slots_for_tenants_api_and_assets(self):
        p = self.policy()
        for first, second in [
            ("a.wd1.myworkdayjobs.com", "b.wd5.myworkdayjobs.com"),
            ("api.lever.co", "jobs.lever.co"),
            ("boards.greenhouse.io", "boards-api.greenhouse.io"),
            ("jobs.ashbyhq.com", "api.ashbyhq.com"),
            ("example.careerplug.com", "two.careerplug.com"),
        ]:
            p.start(first)
            self.assertGreaterEqual(p.wait(second), 1.19)
            self.assertEqual(p.wait("independent.org"), 0)
        self.assertFalse(p.blocked("notcareerplug.com"))

    def test_rate_limit_and_long_server_minimum_survive_restart(self):
        p = self.policy()
        host = "a.careerplug.com"
        other = "b.careerplug.com"
        delay = 12 * pacing.DAY
        p.result(host, 429, {"Retry-After": formatdate(self.now + delay, usegmt=True)})
        self.assertTrue(p.blocked(other))
        self.assertFalse(p.blocked("notcareerplug.com"))
        self.tick(delay - 1)
        with self.assertRaises(pacing.DeferredSite):
            self.policy().wait(other)
        self.tick(3)
        self.assertTrue(p.blocked(other))
        self.assertFalse(self.policy().blocked(other))

    def test_denial_scope_and_escalation(self):
        for status in (401, 403):
            p = self.policy()
            host = str(status) + ".bamboohr.com"
            p.result(host, status)
            self.assertFalse(p.blocked("other.bamboohr.com"))
            self.tick(pacing.DAY + 2)
            p = self.policy()
            self.assertFalse(p.blocked(host))
            p.result(host, status)
            self.assertGreaterEqual(self.events[-1]["seconds"], 2 * pacing.DAY)
        p.result("a.org", 200, challenge=True)
        self.assertTrue(p.blocked("a.org"))
        p.result("b.org", 503, {"Retry-After": "invalid"})
        self.assertTrue(p.blocked("b.org"))

    def test_slow_before_exhaustion_and_stop_at_zero(self):
        p = self.policy()
        p.start("b.org")
        p.result(
            "b.org", 200, {"X-RateLimit-Remaining": b"2", "X-RateLimit-Reset": str(self.now + 20)}
        )
        self.assertEqual(p.wait("b.org"), 10)
        self.tick(10)
        p.start("b.org")
        p.result("b.org", 200)
        self.assertGreaterEqual(p.wait("b.org"), 10)
        p.result("b.org", 200, {"RateLimit-Remaining": "0", "RateLimit-Reset": "123456"})
        self.assertTrue(p.blocked("b.org"))
        self.assertGreaterEqual(self.events[-1]["seconds"], 123456)
        self.assertFalse(p.blocked("c.org"))

    def test_bootstrap_once(self):
        path = self.folder / (self.day + ".health.jsonl")
        record = dict(
            url="https://one.org/job?id=secret",
            status="429",
            checked=datetime.fromtimestamp(self.now - 10, timezone.utc).isoformat(),
        )
        path.write_text(json.dumps(record) + "\n" + json.dumps(record) + "\n" + '{"403"')
        for _ in range(2):
            p = self.policy()
            self.assertTrue(p.blocked("one.org"))
            self.assertEqual(p.pauses["service", "one.org"][1], 1)
            self.assertNotIn("secret", repr(p.pauses))

    def test_transient_slowdown_decay_and_circuit(self):
        p = self.policy()
        for status, delay in [(500, 3), (502, 6), ("DownloadTimeoutError", 12)]:
            p.start("a.org")
            p.result("a.org", status)
            self.assertGreaterEqual(p.wait("a.org"), delay)
            self.assertEqual(p.wait("b.org"), 0)
            self.tick(20)
        p.result("a.org", 504)
        self.assertTrue(p.blocked("a.org"))
        p.result("b.org", 503)
        before = p.gaps["b.org"]
        self.tick(4)
        p.start("b.org")
        p.result("b.org", 200)
        self.assertLess(p.gaps["b.org"], before)
        self.assertFalse(p.errors["b.org"])

    def test_robots_can_only_slow_or_suspend(self):
        p = self.policy()
        p.robots_delay("a.org", b"User-agent: *\nCrawl-delay: 7\n", "test")
        self.assertEqual(p.wait("a.org"), 7)
        p.robots_delay("b.org", b"User-agent: *\nCrawl-delay: 120\n", "test")
        self.assertTrue(p.blocked("b.org"))

    def test_sync_download_obeys_pause_without_second_wire_call(self):
        p = self.policy()
        url = "https://storage.stapply.ai/jobs/v1/manifest.json"
        err = HTTPError(url, 429, "slow", {"Retry-After": "180000"}, BytesIO())
        with patch.object(pacing, "current", p), patch.object(feed_http, "build_opener") as op:
            op.return_value.open.side_effect = err
            with self.assertRaises(HTTPError):
                feed_http.open_feed(url, timeout=2)
            with self.assertRaises(pacing.DeferredSite):
                feed_http.open_feed(url + "/next", timeout=2)
            self.assertEqual(op.return_value.open.call_count, 1)

    def test_feed_retry_and_redirect_cannot_bypass(self):
        p = self.policy()
        url = "https://huggingface.co/data"
        dest = "https://cdn.hf.co/test"
        with (
            patch.object(pacing, "current", p),
            patch.object(feed_http, "build_opener") as op,
            patch.object(feed_http.time, "sleep", self.tick),
        ):
            op.return_value.open.side_effect = [
                HTTPError(url, 503, "bad", {}, BytesIO()),
                HTTPError(url, 302, "moved", {"Location": dest}, BytesIO()),
                HTTPError(dest, 403, "denied", {}, BytesIO()),
            ]
            with self.assertRaises(HTTPError):
                feed_http.urlopen(url, timeout=5)
            self.assertTrue(p.blocked("cdn.hf.co"))
            self.assertGreaterEqual(self.now, 1800000003)
            self.assertEqual(op.return_value.open.call_count, 3)
            with self.assertRaises(ValueError):
                feed_http.urlopen("https://unrelated.org/x", timeout=5)

    def test_watchdog_stall_and_hard_bound(self):
        for moving, expected in [(False, "stalled"), (True, "deadline")]:
            proc = Mock()
            proc.poll.return_value = None
            proc.wait.side_effect = lambda timeout=None: self.tick(timeout or 0)
            with (
                patch.object(crawl_guard.time, "monotonic", lambda: self.now),
                patch.object(
                    crawl_guard, "progress_key", side_effect=lambda *_: self.now if moving else 1
                ),
            ):
                self.assertEqual(crawl_guard.watch(proc, self.folder, self.day, Mock()), expected)
            proc.kill.assert_called_once()
            proc.wait.assert_called_with()

    def test_three_stage_shutdown_can_flush_without_kill(self):
        proc = Mock(pid=101)
        (self.folder / (self.day + ".scrapy-active")).write_text("101")
        (self.folder / (self.day + ".trace-enabled")).write_text("101")
        signals = []
        proc.send_signal.side_effect = signals.append
        proc.poll.side_effect = lambda: 0 if signals.count(signal.SIGINT) == 3 else None
        proc.wait.side_effect = lambda timeout=None: self.tick(timeout or 0)
        proc.returncode = 0
        with patch.object(crawl_guard.time, "monotonic", lambda: self.now):
            self.assertIsNone(crawl_guard.watch(proc, self.folder, self.day, Mock()))
        self.assertEqual(signals, [signal.SIGUSR1] + [signal.SIGINT] * 3)
        proc.kill.assert_not_called()
        mark = json.loads((self.folder / (self.day + ".partial-run")).read_text())
        self.assertEqual(mark, {"reason": "stalled", "stage": 3})

    def test_exact_partial_recovery_for_both_profiles(self):
        day = self.day
        results = batches.Results(self.folder, day)
        for person in schedule.people:
            results.put(
                person,
                dict(
                    posting_url="https://a.org/job/" + person,
                    title="Developer",
                    full_description="complete source text",
                    scope="North Carolina",
                    source="fixture",
                    verification="Employer",
                ),
            )
        results.db.commit()
        results.db.close()
        (self.folder / (day + ".health.jsonl")).write_text('{"p":"direct","status":"ok"}' + "\n")
        self.assertFalse(crawl_guard.salvage(self.folder, "2026-12-21", schedule.people, "stalled"))
        self.assertTrue(crawl_guard.salvage(self.folder, day, schedule.people, "stalled"))
        self.assertTrue((self.folder / (day + ".partial-run")).exists())
        for person in schedule.people:
            body = json.loads(
                gzip.decompress((self.folder / f"{day}-{person}.000001.gz").read_bytes())
            )
            self.assertEqual(body["jobs"][0]["full_description"], "complete source text")
            self.assertEqual(body["summary"]["watchdog"]["partial stalled"], 1)
        self.assertEqual(
            json.loads((self.folder / (day + ".ready")).read_text()),
            dict.fromkeys(schedule.people, 1),
        )

    def test_no_overwrite_on_interrupted_batch(self):
        (self.folder / "queue-day").write_text(self.day)
        dest = self.folder / (self.day + "-person.000001.gz")
        dest.write_bytes(b"existing")
        self.assertFalse(crawl_guard.salvage(self.folder, self.day, schedule.people, "deadline"))
        self.assertEqual(dest.read_bytes(), b"existing")

    @unittest.skipUnless(importlib.util.find_spec("scrapy"), "worker dependencies optional")
    def test_scrapy_last_gate(self):
        test = Path(__file__).with_name("job_pacing_smoke.py")
        result = subprocess.run(
            [sys.executable, "-B", str(test), str(APP)], capture_output=True, text=True, timeout=40
        )
        self.assertEqual(result.returncode, 0, result.stderr[-1600:])
        self.assertIn("transport checks passed", result.stdout)
