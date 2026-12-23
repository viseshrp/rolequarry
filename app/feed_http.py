"""Pace every feed hop, including CDN redirects. Never log a signed URL."""

import runlog
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import pacing


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def open_feed(request, *, timeout, redirects=False):
    policy = pacing.current
    opener = build_opener(NoRedirect)
    if isinstance(request, str):
        request = Request(request)
    retries = 0
    origin = request.full_url
    for hop in range(7):
        parsed = urlsplit(request.full_url)
        host = parsed.hostname
        if (
            parsed.scheme != "https"
            or not host
            or parsed.port not in (None, 443)
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("unsafe feed target")
        if redirects and not any(
            host == h or host.endswith("." + h) for h in ("huggingface.co", "hf.co", "xethub.hf.co")
        ):
            raise ValueError("unexpected feed host")
        started = time.monotonic()
        try:
            while delay := policy.wait(host):
                time.sleep(delay)
        except pacing.DeferredSite as exc:
            runlog.event(
                "http",
                "failed",
                url=request.full_url,
                source="feed",
                stage="pacing",
                exc=exc,
                decision="cooldown",
            )
            raise
        wait_ms = runlog.elapsed(started)

        @runlog.guarded
        def trace(status, code=None, exc=None):
            headers = getattr(exc, "headers", None) or {}
            after = pacing.retry_after(headers.get("Retry-After"), time.time())
            runlog.event(
                "http",
                status,
                url=request.full_url,
                parent=origin if hop else None,
                source="feed",
                stage="transfer",
                elapsed_ms=runlog.elapsed(started),
                wait_ms=wait_ms,
                transfer_ms=max(0, runlog.elapsed(started) - wait_ms),
                timeout_ms=round(timeout * 1000),
                retry_after_ms=round(after * 1000) if after else None,
                attempt=retries + 1,
                redirects=hop - retries,
                http=code,
                exc=exc,
                decision="cooldown" if policy.blocked(host) else "",
            )

        policy.start(host)
        try:
            response = opener.open(request, timeout=timeout)
        except HTTPError as exc:
            policy.result(host, exc.code, exc.headers, challenge="cf-mitigated" in exc.headers)
            trace("response", exc.code, exc)
            exc.close()
            if policy.blocked(host):
                raise
            if redirects and exc.code in (301, 302, 303, 307, 308) and exc.headers.get("Location"):
                request = Request(urljoin(request.full_url, exc.headers["Location"]))
                continue
            if exc.code not in pacing.TRANSIENT or retries:
                raise
        except (URLError, TimeoutError, ConnectionError) as exc:
            policy.result(host, type(exc).__name__)
            trace("failed", exc=exc)
            if retries or policy.blocked(host):
                raise
        else:
            policy.result(
                host,
                response.status,
                response.headers,
                challenge="cf-mitigated" in response.headers,
            )
            trace(
                "challenge" if "cf-mitigated" in response.headers else "response", response.status
            )
            if "cf-mitigated" in response.headers:
                response.close()
                raise pacing.DeferredSite("challenge")
            return response
        runlog.event("retry", "scheduled", source="feed", url=request.full_url, attempt=retries + 1)
        retries += 1
    raise ValueError("too many feed redirects")


def urlopen(url, *, timeout):
    return open_feed(url, timeout=timeout, redirects=True)
