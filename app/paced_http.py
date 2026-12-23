"""The last gate before I/O, including robots, inline requests and browser assets."""

import runlog
import asyncio
from urllib.parse import urlsplit

from scrapy.core.downloader import Downloader
from scrapy.core.downloader.handlers.http11 import HTTP11DownloadHandler
from scrapy.exceptions import IgnoreRequest

import pacing


class SharedSlots(Downloader):
    def get_slot_key(self, request):
        # Choose the same key at scheduler admission and at actual transfer.
        return pacing.service(urlsplit(request.url).hostname or "")


class PacedHTTPS(HTTP11DownloadHandler):
    def __init__(self, crawler):
        super().__init__(crawler)
        # Give the explicit retry budget sole ownership of retries.
        self._pool.retryAutomatically = False

    async def download_request(self, request):
        policy = pacing.current
        waiting = runlog.time.monotonic()
        request.meta["diag_step"] = "pacing"
        host = urlsplit(request.url).hostname.rstrip(".")
        try:
            # The slot has concurrency one. Earlier middleware checks cannot
            # see a 429 from the request just ahead of us in the same slot.
            while delay := policy.wait(host):
                await asyncio.sleep(delay)
        except pacing.DeferredSite as exc:
            raise IgnoreRequest("cooldown") from exc
        policy.start(host)
        request.meta.update(
            diag_step="transfer",
            diag_wait=runlog.elapsed(waiting),
            diag_transfer=runlog.time.monotonic(),
        )
        robots = (
            request.meta.get("is_robotstxt_request") or urlsplit(request.url).path == "/robots.txt"
        )
        try:
            # Also bound a stuck connection close independently of Scrapy's timer.
            async with asyncio.timeout(request.meta.get("download_timeout", 22) + 10):
                response = await super().download_request(request)
        except Exception as exc:
            policy.result(host, type(exc).__name__)
            if robots:
                policy.closed.add(("host", host))
            raise
        policy.result(
            host, response.status, response.headers, challenge="cf-mitigated" in response.headers
        )
        if robots and response.status >= 500:
            policy.closed.add(("host", host))
        return response
