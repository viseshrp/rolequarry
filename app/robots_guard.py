"""Bound robots ownership and waits, including cancelled inline renderer requests."""

import asyncio
from urllib.parse import urlsplit

from scrapy.downloadermiddlewares.robotstxt import RobotsTxtMiddleware
from scrapy.exceptions import IgnoreRequest
from twisted.internet.defer import Deferred

import pacing
import runlog


class GuardedRobots(RobotsTxtMiddleware):
    # Download timeouts don't cover a request waiting on another robots parser.
    wait_seconds = 300

    async def robot_parser(self, request):
        url = urlsplit(request.url)
        key = url.netloc
        parser = self._parsers.get(key)
        if isinstance(parser, Deferred):
            # Avoid propagating cancellation from a render timeout to other waiters.
            ready = asyncio.Event()

            def wake(value):
                ready.set()
                return value

            parser.addBoth(wake)
            request.meta["diag_step"] = "robots wait"
            try:
                async with asyncio.timeout(self.wait_seconds):
                    await ready.wait()
            except TimeoutError as exc:
                runlog.event("watchdog", "robots wait expired", url=request.url, exc=exc)
                raise IgnoreRequest("robots wait expired") from exc
            if isinstance(self._parsers.get(key), Deferred) or pacing.current.blocked(url.hostname):
                raise IgnoreRequest("robots unavailable")
        request.meta["diag_step"] = "robots lookup"
        try:
            return await super().robot_parser(request)
        except asyncio.CancelledError:
            # Scrapy catches Exception, not CancelledError. An abandoned owner
            # otherwise leaves this host waiting forever with no socket open.
            pending = self._parsers.get(key)
            if isinstance(pending, Deferred) and not pending.called:
                pacing.current.closed.add(("host", url.hostname.rstrip(".")))
                self._parsers[key] = None
                pending.callback(None)
                runlog.event("watchdog", "robots owner cancelled", url=request.url)
            raise


MIDDLEWARE = {
    "scrapy.downloadermiddlewares.robotstxt.RobotsTxtMiddleware": None,
    GuardedRobots: 100,
}
