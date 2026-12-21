"""No internet, browser or Scrapy installation required for policy checks."""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
try:
    import browser_fallback as web
finally:
    sys.path.pop(0)

URL = "https://work.example.com/careers"
PAGE = b'<!DOCTYPE html><html><script src="/jobs.js"></script></html>'


class BrowserTests(unittest.TestCase):
    def test_shell(self):
        self.assertTrue(web.candidate(URL, PAGE, {}))
        for body in (
            b"%PDF-1.6",
            b"<html>static",
            PAGE + b"Verify you are human",
            PAGE + b"<title>Just a moment...</title>",
            PAGE + b"This position has been filled",
        ):
            self.assertFalse(web.candidate(URL, body, {}))
        for h in ("cf-mitigated", "Content-Disposition", "Retry-After"):
            self.assertFalse(web.candidate(URL, PAGE, {h: b"value"}))

    def test_network(self):
        self.assertTrue(web.asset_ok(URL, URL + "/jobs.json", "xhr"))
        for url in (
            "https://example.com/data",
            "http://work.example.com/data",
            URL + "/login",
            URL + "?access_token=value",
            URL + "/challenge",
            "https://localhost/",
            URL.replace("work.", "user@work."),
            URL.replace("com/", "com:444/"),
        ):
            self.assertFalse(web.asset_ok(URL, url, "script"))
        self.assertFalse(web.asset_ok(URL, URL, "document"))
        self.assertTrue(web.asset_ok(URL, "https://cdn.jsdelivr.net/a.js", "script"))
        self.assertFalse(web.asset_ok(URL, "https://cdn.jsdelivr.net/a.js", "fetch"))
        self.assertFalse(web.asset_ok(URL, "https://www.linkedin.com/jobs", "script"))
        self.assertFalse(
            web.asset_ok("https://a.bamboohr.com/jobs", "https://b.bamboohr.com/x", "xhr")
        )

    def test_headers(self):
        self.assertEqual(
            web.response_headers(
                {
                    "Set-Cookie": b"a",
                    "Content-Type": b"text/html",
                    "Authorization": b"b",
                    "Content-Encoding": b"gzip",
                }
            ),
            {"content-type": "text/html"},
        )

    def test_public_search_only(self):
        base = "https://firm.wd1.myworkdayjobs.com/Careers"
        url = "https://firm.wd1.myworkdayjobs.com/wday/cxs/firm/Careers/jobs"
        query = json.dumps(dict(appliedFacets={}, limit=20, offset=0, searchText=""))
        self.assertEqual(json.loads(web.list_query(base, url, query)), json.loads(query))
        for target in (
            url + "?key=x",
            url.replace("firm/", "other/"),
            url.replace("/jobs", "/apply"),
        ):
            self.assertIsNone(web.list_query(base, target, query))
        for data in ("invalid", "{}", query.replace("20", "200"), query.replace('""', '"value"')):
            self.assertIsNone(web.list_query(base, url, data))
        self.assertTrue(
            web.asset_ok(base, "https://www.myworkday.com/wday/asset/vendor.js", "script")
        )
        self.assertFalse(
            web.asset_ok(URL, "https://www.myworkday.com/wday/asset/vendor.js", "script")
        )
        self.assertIsNone(
            web.regional.safe_link(
                "https://recruiting.paylocity.com/jobs", "https://www.paylocity.com/"
            )
        )

    def test_asset_redirect(self):
        js = "https://work.example.com/asset/vendor.js"
        self.assertEqual(
            web.script_target(URL, js, "/asset/2/vendor.js"), js.replace("vendor", "2/vendor")
        )
        for target in (
            "//other.example.com/vendor.js",
            "/login/vendor.js",
            "/asset/main.js",
            "http://work.example.com/vendor.js",
            "/asset/vendor.js",
            "/asset/2/vendor.js#login",
        ):
            self.assertIsNone(web.script_target(URL, js, target))
        page = "https://bank.wd2.myworkdayjobs.com/Careers"
        locale = "https://wd2.myworkday.com/wday/asset/candidate-experience-jobs/compiled-lang/generic/en-US.json"
        self.assertTrue(web.asset_ok(page, locale, "fetch"))
        self.assertTrue(
            web.asset_ok(
                page, locale.replace("wd2.myworkday.com", "prod-wd2.myworkdaycdn.com"), "fetch"
            )
        )
        self.assertFalse(web.asset_ok(page, locale.replace(".com/", ".com.attacker.org/"), "fetch"))
        self.assertFalse(web.asset_ok(URL, locale, "fetch"))
        self.assertFalse(web.asset_ok(page, locale.replace("compiled-lang", "private"), "fetch"))
        dest = locale.replace("compiled-lang", "2.0/compiled-lang")
        self.assertEqual(web.script_target(page, locale, dest, "fetch"), dest)


class BrowserQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_socket_and_policy(self):
        class Spider:
            settings = {"USER_AGENT": "RoleQuarry"}

        class Response:
            url = URL
            status = 200
            headers = {}
            body = PAGE
            encoding = "utf-8"

        seen = []

        def consume(url, body, kwargs):
            seen.append(body)
            return "matched"

        events = []
        pool = web.Pool(Spider(), events.append, lambda url: False, consume)

        async def serve(reader, writer):
            job = json.loads(await reader.readline())
            self.assertEqual(await reader.readexactly(job["size"]), PAGE)
            writer.write(b'{"done":true,"size":6}\nresult')
            await writer.drain()
            writer.close()

        with tempfile.TemporaryDirectory() as root, patch.object(web, "SOCKET", root + "/pw"):
            async with await asyncio.start_unix_server(serve, web.SOCKET):
                for _ in range(2):
                    pool.submit(Response(), "detail", {}, True)
                await asyncio.gather(*pool.tasks)
                self.assertEqual(seen, [b"result"])
                self.assertEqual(events[-1]["status"], "matched")
                self.assertEqual(pool.bytes, 0)
            pool = web.Pool(Spider(), events.append, lambda url: True, consume)
            pool.submit(Response(), "careers", {}, False)
            self.assertFalse(pool.tasks)
