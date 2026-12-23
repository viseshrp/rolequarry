"""Regression tests for run-level evidence and fail-open diagnostics."""

import contextlib
import hashlib
import io
import json
import sys
import time
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
try:
    import details
    import diagnose
    import feed_http
    import pacing
    import runlog
    import schedule
finally:
    sys.path.pop(0)

DAY = "2026-12-23"
URL = "https://jobs.example.org/jobs/private-id?signature=UNSAFE#token"


class Diagnostics(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = Path(d.name)
        self.enterContext(patch.object(sys, "path", [str(APP), *sys.path]))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(runlog, "warned", False))
        runlog.begin(self.folder, DAY, "scheduled")
        self.addCleanup(runlog.finish)
        self.root = runlog.current.path.parent

    def read(self):
        runlog.current.drain()
        return list(diagnose.events(self.root))

    def test_redaction_and_nested_cause(self):
        try:
            try:
                raise OSError(50, "UNSAFE")
            except OSError as cause:
                raise ValueError("UNSAFE") from cause
        except ValueError as exc:
            runlog.event(
                "exception",
                "delivery",
                url=URL.replace("jobs.example", "UNSAFE:UNSAFE@jobs.example"),
                parent=URL,
                exc=exc,
                cookie="UNSAFE",
                headers="UNSAFE",
                body="UNSAFE",
            )
        row = self.read()[-1]
        self.assertEqual(row["route"], "/jobs/_")
        self.assertEqual(row["host"], "jobs.example.org")
        self.assertEqual(row["errno"], 50)
        self.assertEqual(row["root_error"], "OSError")
        self.assertEqual(row["parent"], runlog.fingerprint(URL))
        self.assertNotIn("UNSAFE", json.dumps(row))
        self.assertNotIn("private-id", json.dumps(row))
        self.assertEqual(runlog.current.path.stat().st_mode & 0o077, 0)

    def test_summary_cap_rotation_and_fail_open(self):
        with patch.object(runlog, "MAX_BYTES", 0):
            for _ in range(3):
                runlog.event("http", "response", url=URL)
                runlog.screen(dict(source="board"), "missing posting date")
            runlog.event("run", "packaged")
        runlog.snapshot()
        summary = self.root / "summary.json"
        data = json.loads(summary.read_text())
        self.assertEqual(summary.stat().st_mode & 0o077, 0)
        self.assertEqual(data["screening"], {"missing posting date": 3})
        self.assertEqual(data["counts"]["detail cap reached"], 1)
        self.assertEqual(data["totals"]["collector"], "packaged")
        with (
            patch.object(runlog.os, "open", side_effect=OSError("UNSAFE")),
            contextlib.redirect_stderr(io.StringIO()) as log,
        ):
            runlog.event("phase", "packaging")
            runlog.snapshot()
            self.assertEqual(log.getvalue().count("Diagnostics degraded"), 1)
            self.assertNotIn("UNSAFE", log.getvalue())
        runlog.begin(self.folder, DAY, "directories", "refresh")
        self.assertNotEqual(self.root, runlog.current.path.parent)
        self.assertEqual(json.loads(summary.read_text()), data)

    def test_legacy_and_interrupted_gzip(self):
        legacy = self.folder / (DAY + ".health.jsonl")
        legacy.write_text(json.dumps(dict(p="detail", status="IgnoreRequest", url=URL)) + "\n[]\n")
        prior = diagnose.summarize(legacy, tail=2)
        self.assertEqual(prior["counts"]["invalid record"], 1)
        self.assertNotIn("UNSAFE", json.dumps(prior))
        self.assertFalse(prior["transport"])
        with runlog.current.path.open("ab") as out:
            out.write(b"\x1f\x8b")
        report = diagnose.summarize(self.root)
        self.assertEqual(report["totals"]["collector"], "started")
        self.assertEqual(report["counts"]["incomplete block"], 1)

    def test_diagnose_previous_same_type_and_filter(self):
        runlog.event("http", "response", url=URL, http=403, stage="transfer", source="careers")
        runlog.begin(self.folder, DAY, "directories", "refresh")
        runlog.begin(self.folder, "2026-12-24", "scheduled")
        runlog.event("http", "response", url=URL, http=200, stage="transfer", source="careers")
        runlog.event("http", "response", url="https://other.example.org", http=503)
        runlog.finish()
        with (
            patch.object(
                sys,
                "argv",
                [
                    "diagnose",
                    str(self.folder),
                    "--run",
                    "2026-12-24",
                    "--compare",
                    "previous",
                    "--url-stdin",
                    "--json",
                ],
            ),
            patch.object(sys, "stdin", io.StringIO(URL + "\n")),
            contextlib.redirect_stdout(io.StringIO()) as o,
        ):
            diagnose.main()
        data = json.loads(o.getvalue())
        self.assertEqual(data["comparison"]["transport_delta"], {"HTTP 403": -1})
        self.assertEqual(len(data["timeline"]), 1)
        self.assertNotIn("UNSAFE", o.getvalue())

    def test_upload_retry_both_profiles(self):
        payload = b"UNSAFE"
        (self.folder / (DAY + ".ready")).touch()
        for person in schedule.people:
            (self.folder / f"{DAY}-{person}.001.gz").write_bytes(payload)
        sha = hashlib.sha256(payload).hexdigest().encode()
        with (
            patch.object(schedule, "folder", self.folder),
            patch.object(schedule, "request", side_effect=[b"bad", sha, sha]) as request,
        ):
            with self.assertRaises(RuntimeError):
                schedule.send()
            schedule.send()
            schedule.send()
            self.assertEqual(request.call_count, 3)
        rows = [e for e in self.read() if e["event"] == "delivery"]
        self.assertEqual(rows[0]["cause"], "batch receipt")
        self.assertEqual(rows[0]["decision"], "retain for next sync")
        self.assertEqual(
            {e["profile"] for e in rows if e["status"] == "verified"}, {"engineering", "business"}
        )
        self.assertEqual(diagnose.summarize(self.root)["delivery"], {"failed": 1, "verified": 2})
        self.assertNotIn("UNSAFE", json.dumps(rows))

    def test_feed_redirect_and_recovery(self):
        fake = SimpleNamespace(headers={}, status=200)
        policy = pacing.Policy(self.folder, runlog.outcome)
        self.addCleanup(policy.db.close)
        with (
            patch.object(pacing, "current", policy),
            patch.object(policy, "wait", return_value=0),
            patch.object(feed_http, "build_opener") as opener,
        ):
            opener.return_value.open.side_effect = [
                HTTPError(URL, 302, "UNSAFE", {"Location": "https://hf.co/jobs/UNSAFE"}, None),
                HTTPError(URL, 503, "UNSAFE", {}, None),
                fake,
            ]
            self.assertIs(
                feed_http.open_feed(
                    "https://huggingface.co/jobs/UNSAFE", timeout=10, redirects=True
                ),
                fake,
            )
        self.read()
        data = diagnose.summarize(self.root, tail=20)
        self.assertEqual(data["transport"], {"HTTP 503": 1})
        self.assertEqual(data["counts"]["successful_retries"], 1)
        self.assertEqual(data["counts"]["http_redirects"], 1)
        self.assertNotIn("UNSAFE", json.dumps(data))

    def test_detail_parser(self):
        for text in ("<p>This position has been filled</p>", "<p>UNSAFE</p>"):
            response = SimpleNamespace(status=200, url=URL, text=text)
            self.assertIsNone(details.parse(response, URL, "careers", observe=runlog.event))
        rows = [e["status"] for e in self.read() if e["event"] == "parse"]
        self.assertEqual(rows, ["posting marked closed", "no recognized posting"])

    @unittest.skipUnless(find_spec("scrapy"), "worker only")
    def test_scrapy_limit_robots_and_cooldown(self):
        from scrapy import Request
        from scrapy.http import Response
        from scrapy.exceptions import IgnoreRequest

        policy = pacing.Policy(self.folder, runlog.outcome)
        self.addCleanup(policy.db.close)
        self.enterContext(patch.object(pacing, "current", policy))
        observer = runlog.Observe()
        req = Request(URL, cb_kwargs={"p": "careers"})
        observer.process_request(req)
        req.meta.update(diag_step="transfer", diag_transfer=time.monotonic(), diag_wait=31)
        response = Response(
            URL, status=429, headers={"Retry-After": "60", "Content-Type": "UNSAFE"}, body=b"UNSAFE"
        )
        policy.result("jobs.example.org", 429, response.headers)
        self.assertIs(observer.process_response(req, response), response)
        for stage, reason in [("robots", "Forbidden by robots.txt"), ("policy", "cooldown")]:
            observer.process_request(req)
            req.meta.update(diag_step=stage)
            observer.process_exception(req, IgnoreRequest(reason))
        rows = [e for e in self.read() if e["event"] == "http"]
        self.assertEqual(rows[0]["wait_ms"], 31)
        self.assertEqual(rows[0]["scope"], "service")
        self.assertEqual(rows[0]["retry_after_ms"], 60000)
        self.assertNotIn("UNSAFE", json.dumps(rows))
        report = diagnose.summarize(self.root)
        self.assertEqual(report["transport"], {"robots excluded": 1, "cooldown": 1, "HTTP 429": 1})
        self.assertEqual(report["counts"]["network_attempts"], 1)
        self.assertEqual(report["counts"]["preflight_stops"], 2)

    @unittest.skipUnless(find_spec("scrapy"), "worker only")
    def test_browser_capacity_and_script(self):
        import browser_fallback as browser
        from scrapy.http import HtmlResponse

        pool = browser.Pool(None, runlog.outcome, lambda u: False, None)
        pool.count["total"] = 1200
        for body in [
            b"<html><p>empty</p></html>",
            b"<html><script src='/js/app.js'></script></html>",
        ]:
            pool.submit(
                HtmlResponse("https://jobs.example.org/jobs/1234", body=body), "detail", {}, True
            )
        self.read()
        self.assertEqual(
            diagnose.summarize(self.root)["browser_limits"], {"no script": 1, "global": 1}
        )
