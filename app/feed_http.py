"""Pace every feed hop, including CDN redirects. Never log a signed URL."""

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
    for _ in range(7):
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
        while delay := policy.wait(host):
            time.sleep(delay)
        policy.start(host)
        try:
            response = opener.open(request, timeout=timeout)
        except HTTPError as exc:
            policy.result(host, exc.code, exc.headers, challenge="cf-mitigated" in exc.headers)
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
            if retries or policy.blocked(host):
                raise
        else:
            policy.result(
                host,
                response.status,
                response.headers,
                challenge="cf-mitigated" in response.headers,
            )
            if "cf-mitigated" in response.headers:
                response.close()
                raise pacing.DeferredSite("challenge")
            return response
        retries += 1
    raise ValueError("too many feed redirects")


def urlopen(url, *, timeout):
    return open_feed(url, timeout=timeout, redirects=True)
