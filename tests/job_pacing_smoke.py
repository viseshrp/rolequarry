"""Exercise the installed Scrapy engine, middleware, robots and render fetches offline."""

import asyncio
from collections import Counter
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, sys.argv[1])
import collect
import diagnose
import runlog
import pacing
from scrapy import Request
from scrapy.crawler import CrawlerProcess
from scrapy.core.downloader.handlers.http11 import HTTP11DownloadHandler
from scrapy.http import HtmlResponse

sent = []
events = []
outcomes = []


async def fake_wire(self, request):
    url = urlsplit(request.url)
    sent.append((url.hostname, url.path, time.monotonic()))
    status = 200
    body = b"<html>test</html>"
    headers = {}
    if url.path == "/robots.txt":
        body = b"User-agent: *\nDisallow: /private\n"
        if url.hostname == "robots.example.org":
            status = 429
    elif url.hostname == "flaky.example.org":
        if sum(h == url.hostname and p == url.path for h, p, _ in sent) == 1:
            status = 503
    elif url.hostname.endswith(".myworkdayjobs.com"):
        status = 429
        headers["Retry-After"] = "259200"
    elif url.hostname == "denied.example.org":
        status = 403
    elif url.hostname == "challenge.example.org":
        headers["cf-mitigated"] = "challenge"
    elif url.hostname == "asset.example.org":
        status = 429
    await asyncio.sleep(0.01)
    return HtmlResponse(url=request.url, status=status, body=body, headers=headers, encoding="utf8")


class Probe(collect.PublicSearch):
    name = "check_transport"

    async def start(self):
        yield collect.request("https://flaky.example.org/test", self.done, "detail/example")
        for url in [
            "https://one.wd1.myworkdayjobs.com/jobs",
            "https://two.wd2.myworkdayjobs.com/jobs",
            "https://denied.example.org/jobs",
            "https://denied.example.org/jobs2",
            "https://robots.example.org/jobs",
            "https://ok.example.org/private",
            "https://ok.example.org/public",
            "https://challenge.example.org/jobs",
        ]:
            yield Request(
                url, callback=self.done, errback=self.error, cb_kwargs={"p": "detail/example"}
            )
        pool = collect.browser_fallback.Pool(self, events.append, collect.browser_stopped, None)
        stats = Counter()
        for i in range(2):
            await pool.fetch(
                "https://asset.example.org/",
                f"https://asset.example.org/{i}.js",
                "script",
                None,
                stats,
            )
        outcomes.append(stats)

    def done(self, response, p):
        outcomes.append(response.url)

    def error(self, failure):
        outcomes.append(type(failure.value).__name__)


with tempfile.TemporaryDirectory() as tmp:
    runlog.begin(Path(tmp), "2026-12-20", "trial")
    pacing.configure(Path(tmp), events.append)
    collect.stopped = set()
    collect.results = collect.batches.Results(Path(tmp), "2026-12-20")
    collect.report = events.append

    async def public_dns(*args, **kwargs):
        return [(None, None, None, None, ("8.8.8.8", 443))]

    with (
        patch.object(HTTP11DownloadHandler, "download_request", fake_wire),
        patch.object(asyncio.BaseEventLoop, "getaddrinfo", public_dns),
    ):
        process = CrawlerProcess(
            settings={
                "ROBOTSTXT_OBEY": True,
                "RETRY_ENABLED": False,
                "REDIRECT_ENABLED": False,
                "DOWNLOADER_MIDDLEWARES": {
                    **collect.robots_guard.MIDDLEWARE,
                    runlog.Observe: 40,
                    collect.PublicOnly: 50,
                },
                "DOWNLOADER": "paced_http.SharedSlots",
                "DOWNLOAD_HANDLERS": {"https": "paced_http.PacedHTTPS"},
                "SCHEDULER_PRIORITY_QUEUE": "scrapy.pqueues.DownloaderAwarePriorityQueue",
                "CONCURRENT_REQUESTS_PER_DOMAIN": 1,
                "DOWNLOAD_DELAY": 0,
                "USER_AGENT": "pacing-check",
                "LOG_LEVEL": "ERROR",
                "TELNETCONSOLE_ENABLED": False,
            }
        )
        crawler = process.create_crawler(Probe)
        process.crawl(crawler)
        process.start()
        assert crawler.stats.get_value("finish_reason") == "finished"
    requests = [(h, path) for h, path, _ in sent if path != "/robots.txt"]
    assert len([h for h, path in requests if h.endswith(".myworkdayjobs.com")]) == 1, sent
    assert len([h for h, path in requests if h == "denied.example.org"]) == 1, sent
    assert not any(h == "robots.example.org" or path == "/private" for h, path in requests), sent
    assert "https://ok.example.org/public" in outcomes, outcomes
    assert any(isinstance(r, Counter) and r["429"] == r["stopped"] == 1 for r in outcomes), outcomes
    assert pacing.current.blocked("challenge.example.org"), events
    assert pacing.current.blocked("another.wd4.myworkdayjobs.com"), events
    assert any(e.get("seconds", 0) >= 259200 for e in events), events
    times = [t for h, path, t in sent if h.endswith("myworkdayjobs.com")]
    assert all(b - a >= 1.19 for a, b in zip(times, times[1:])), sent
    retry = [t for h, p, t in sent if h == "flaky.example.org" and p == "/test"]
    assert len(retry) == 2 and retry[1] - retry[0] >= 2.99, (sent, events)
    assert "https://flaky.example.org/test" in outcomes, outcomes
    runlog.snapshot()
    report = diagnose.summarize(runlog.current.path.parent)
    assert report["counts"]["network_attempts"] == len(sent), report
    assert report["counts"]["successful_retries"] == 1, report
    assert report["transport"]["HTTP 503"] == 1, report
    assert report["transport"]["HTTP 429"] == 3, report
    assert report["transport"]["robots excluded"] == 1, report
    assert report["transport"]["cooldown"] >= 1, report
    assert report["transport"]["challenge"] == 1, report
    assert not runlog.current.inflight
    runlog.finish()
    collect.results.db.close()
    pacing.current.db.close()
    print("transport checks passed", len(sent), "synthetic transfers")
