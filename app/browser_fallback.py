"""A bounded, NC-first queue for public pages that require JavaScript."""

import runlog
import asyncio
import heapq
import json
import re
import zlib
from collections import Counter, OrderedDict
from urllib.parse import unquote, urljoin, urlsplit

import regional

SOCKET = "/browser/render.sock"
MAX_PAGE = 5_000_000
MAX_QUEUE = 96_000_000
MAX_CACHE = 32_000_000
SCRIPTS = (
    "cdn.jsdelivr.net",
    "cdnjs.cloudflare.com",
    "unpkg.com",
    "ajax.googleapis.com",
    "code.jquery.com",
    "cdn.bamboohr.com",
    "static.smartrecruiters.com",
    "cdn.prod.website-files.com",
    "d3e54v103j8qbb.cloudfront.net",
)
VENDORS = {
    "bamboohr.com": ("staticfe.bamboohr.com",),
    "jobvite.com": ("careers.jobvite.com", "d3igejkwe1ucjd.cloudfront.net"),
    "clearcompany.com": ("careers-content.clearcompany.com",),
    "careers-page.com": ("manatal-backend-static.s3.amazonaws.com",),
    "gem.com": ("static.gem.com",),
}
RESTRICTED = re.compile(
    r"login|sign[-_]?in|oauth|captcha|challenge|/cdn-cgi/|"
    r"password|session|access.token|api.key|signature=|/apply(?:/now)?(?:\?|$)|"
    r"analytics|telemetry|doubleclick|googletagmanager|tracking|/logout",
    re.I,
)
CHALLENGE = re.compile(
    rb"cf-chl-|_cf_chl_opt|/challenge-platform/|<title[^>]*>\s*(?:just a moment|"
    rb"access denied|security check|attention required|sign in|verify (?:you|that))|"
    rb"verify (?:that )?you are (?:a )?human|unusual traffic|"
    rb"this (?:position|posting|job) (?:is (?:closed|no longer)|has (?:expired|been filled))",
    re.I,
)
SCRIPT = re.compile(
    rb"<script\b[^>]*(?:\bsrc\s*=|>[^<]*(?:createElement|innerHTML|fetch\(|document\.))", re.I
)
HTML = re.compile(rb"^\s*(?:\xef\xbb\xbf)?\s*(?:<!doctype\s+html|<html\b|<head\b|<body\b)", re.I)


def public_page(url):
    try:
        u = urlsplit(url)
        return bool(
            u.scheme == "https"
            and regional.valid(u.hostname)
            and u.port in (443, None)
            and u.username is None
            and len(url) <= 2048
            and "\\" not in url
            and not RESTRICTED.search(unquote(u.path + "?" + u.query))
        )
    except ValueError:
        return False


def render_exclusion(url, body, headers):
    if not body:
        return "empty response"
    if len(body) > MAX_PAGE:
        return "body too large"
    if not public_page(url):
        return "non-public page"
    if not HTML.search(body[:1024]):
        return "non-html"
    if "Retry-After" in headers:
        return "retry-after"
    if "cf-mitigated" in headers:
        return "challenge header"
    if "Content-Disposition" in headers:
        return "download"
    if not SCRIPT.search(body):
        return "no script"
    if CHALLENGE.search(body):
        return "challenge page"
    return ""


def candidate(url, body, headers):
    return not render_exclusion(url, body, headers)


WORKDAY_ASSETS = re.compile(r"(?:www|(?:prod-)?wd[0-9]+)\.myworkday(?:cdn)?\.com")


def translation(url):
    u = urlsplit(url)
    return bool(
        WORKDAY_ASSETS.fullmatch(u.hostname or "")
        and re.fullmatch(
            r"/wday/asset/candidate-experience-jobs/(?:[\w.-]+/)?compiled-lang/[\w-]+/[\w-]+\.json",
            u.path,
        )
        and not u.query
    )


def asset_ok(base, url, kind):
    if kind not in ("script", "xhr", "fetch") or not public_page(url):
        return False
    host = urlsplit(url).hostname
    parent = urlsplit(base).hostname
    if host == parent:
        return True
    if parent.endswith(".myworkdayjobs.com"):
        if (
            kind == "script"
            and WORKDAY_ASSETS.fullmatch(host)
            and urlsplit(url).path.startswith("/wday/asset/")
        ):
            return True
        if kind == "fetch" and translation(url):
            return True
    if (
        kind in ("xhr", "fetch")
        and parent == "apply.clearcompany.com"
        and host == "careers-api.clearcompany.com"
    ):
        return True
    if kind == "script" and host in SCRIPTS:
        return True
    if kind == "script" and any(
        host in cdns and regional.belongs(parent, (site,)) for site, cdns in VENDORS.items()
    ):
        return True
    if regional.belongs(parent, regional.PORTALS):
        return host in ("api.smartrecruiters.com", "api.hireology.com") and regional.service(
            parent
        ) == regional.service(host)
    root = parent.removeprefix("www.")
    return host.endswith("." + root)


def script_target(base, url, location, kind="script"):
    """Permit versioned scripts or language files on the original host."""
    if not location or len(location) > 2048 or re.search(r"[\x00-\x20\\]", location):
        return
    try:
        dest = urljoin(url, location)
        target = urlsplit(dest)
        old = urlsplit(url)
        if (
            target.hostname == old.hostname
            and not target.fragment
            and dest != url
            and (
                (kind == "script" and target.path.endswith((".js", ".mjs")))
                or (kind == "fetch" and translation(url) and translation(dest))
            )
            and target.path.split("/")[-1] == old.path.split("/")[-1]
            and asset_ok(base, dest, kind)
        ):
            return dest
    except ValueError:
        return


def list_query(base, url, raw):
    """Only replay the public Workday openings list, never a form submission."""
    if not raw or len(raw) > 1024 or not asset_ok(base, url, "xhr"):
        return
    page = urlsplit(base)
    asset = urlsplit(url)
    if (
        not page.hostname.endswith(".myworkdayjobs.com")
        or page.hostname != asset.hostname
        or asset.query
        or asset.fragment
    ):
        return
    match = re.fullmatch(r"/wday/cxs/([\w-]+)/([\w-]+)/jobs", asset.path)
    if (
        not match
        or match[1].lower() != page.hostname.split(".")[0]
        or match[2] not in page.path.split("/")
    ):
        return
    try:
        data = json.loads(raw)
    except ValueError:
        return
    if not isinstance(data, dict) or type(data.get("limit")) != int or not 1 <= data["limit"] <= 50:
        return
    fixed = dict(appliedFacets={}, limit=data["limit"], offset=0, searchText="")
    if data == fixed:
        return json.dumps(fixed).encode()


def response_headers(headers):
    # Preserve publisher restrictions. Never forward cookies or compressed lengths.
    result = {}
    for key in (
        "Content-Type",
        "Content-Security-Policy",
        "Access-Control-Allow-Origin",
        "Cross-Origin-Resource-Policy",
        "X-Content-Type-Options",
    ):
        value = headers.get(key)
        if value:
            result[key.lower()] = value.decode("latin1")
    return result


class Pool:
    """Scrapy owns every HTTP request, including script and data downloads."""

    def __init__(self, spider, report, blocked, consume):
        self.spider = spider
        self.report = report
        self.blocked = blocked
        self.consume = consume
        self.pending = []
        self.tasks = set()
        self.seen = set()
        self.bytes = 0
        self.count = Counter()
        self.cache = OrderedDict()
        self.cached = 0
        self.failures = 0

    def submit(self, response, kind, kwargs, nc):
        url = response.url
        source = "playwright/" + kind
        if response.status != 200:
            reason = "http status"
        elif url in self.seen:
            reason = "already seen"
        elif self.blocked(url):
            reason = "cooldown"
        else:
            reason = render_exclusion(url, response.body, response.headers)
        if reason:
            runlog.event("render", "skipped", source=source, url=url, nc=nc, reason=reason)
            return
        self.seen.add(url)
        host = urlsplit(url).hostname
        service = regional.service(host)
        event = dict(p=source, url=url, nc=nc)
        if self.failures >= 4:
            runlog.event("render", "renderer unavailable", source=source, url=url, nc=nc)
            self.report(dict(event, status="renderer unavailable"))
            return
        caps = [
            ("global", self.count["total"], 1200),
            ("national", self.count["national"] if not nc else 0, 400),
            ("service", self.count[service], 120),
            ("host and kind", self.count[host, kind], 60 if service in regional.PORTALS else 12),
        ]
        for limit, seen, maximum in caps:
            if seen >= maximum:
                runlog.event(
                    "render",
                    "limit",
                    source=source,
                    url=url,
                    nc=nc,
                    limit=limit,
                    seen=seen,
                    total=maximum,
                )
                self.report(dict(event, status="limit"))
                return
        blob = zlib.compress(response.body, 1)
        if self.bytes + len(blob) > MAX_QUEUE or len(self.pending) >= 1600:
            runlog.event(
                "render",
                "queue full",
                url=url,
                source=source,
                pending=len(self.pending),
                queue_bytes=self.bytes,
                limit="bytes" if self.bytes + len(blob) > MAX_QUEUE else "pages",
            )
            self.report(dict(event, status="queue full"))
            return
        self.bytes += len(blob)
        event["_start"] = runlog.time.monotonic()
        self.count.update(["total", service, (host, kind)])
        if not nc:
            self.count["national"] += 1
        headers = response_headers(response.headers)
        headers["content-type"] = "text/html; charset=" + response.encoding
        heapq.heappush(
            self.pending,
            (not nc, kind != "detail", self.count["total"], event, kwargs, headers, blob),
        )
        if len(self.tasks) < 2:
            task = asyncio.create_task(self.drain())
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def drain(self):
        while self.pending:
            _, _, _, event, kwargs, headers, blob = heapq.heappop(self.pending)
            self.bytes -= len(blob)
            url = event["url"]
            started = runlog.time.monotonic()
            queued = runlog.elapsed(event.pop("_start", started))
            if self.blocked(url) or self.failures >= 4:
                runlog.event(
                    "render",
                    "stopped" if self.blocked(url) else "renderer unavailable",
                    url=url,
                    source=event["p"],
                    queued_ms=queued,
                )
                self.report(
                    dict(event, status="stopped" if self.blocked(url) else "renderer unavailable")
                )
                continue
            try:
                async with asyncio.timeout(43):
                    body = await self.document(url, zlib.decompress(blob), headers, event)
                self.failures = 0
                if self.blocked(url) or CHALLENGE.search(body):
                    event["status"] = "stopped"
                elif not body:
                    event["status"] = "no document"
                else:
                    event["status"] = self.consume(url, body, kwargs)
            except Exception as exc:
                runlog.event("exception", "render failed", source=event["p"], url=url, exc=exc)
                if isinstance(exc, (FileNotFoundError, ConnectionRefusedError)):
                    self.failures += 1
                event["status"] = type(exc).__name__
            runlog.event(
                "render",
                event.get("status", "unknown"),
                source=event["p"],
                url=url,
                elapsed_ms=runlog.elapsed(started),
                queued_ms=queued,
                assets=event.get("assets"),
                served=event.get("served"),
            )
            for issue, count in event.get("resources", {}).items():
                if issue not in ("loaded", "cache"):
                    runlog.event("asset", issue, source=event["p"], url=url, count=count)
            self.report(event)

    async def fetch(self, base, url, kind, query, stats):
        from scrapy import Request

        if not asset_ok(base, url, kind):
            stats["scope"] += 1
            return
        if self.blocked(base) or self.blocked(url):
            stats["stopped"] += 1
            return
        reusable = kind == "script" or (kind == "fetch" and query is None and translation(url))
        if reusable and url in self.cache:
            self.cache.move_to_end(url)
            stats["cache"] += 1
            return self.cache[url]
        options = {}
        if query is not None:
            body = list_query(base, url, query)
            if not body:
                stats["scope"] += 1
                return
            options = dict(method="POST", headers={"Content-Type": "application/json"}, body=body)
        req = Request(
            url,
            **options,
            cb_kwargs={"p": "browser asset"},
            meta={
                "diag_parent": base,
                "download_timeout": 9,
                "download_maxsize": MAX_PAGE,
                "dont_redirect": True,
            },
        )
        try:
            r = await self.spider.crawler.engine.download_async(req)
            if (
                reusable
                and r.status in (301, 302, 303, 307, 308)
                and not self.blocked(base)
                and not self.blocked(url)
            ):
                dest = script_target(
                    base, url, r.headers.get("Location", b"").decode("latin1"), kind
                )
                if dest:
                    stats["asset redirect"] += 1
                    r = await self.spider.crawler.engine.download_async(req.replace(url=dest))
        except Exception as exc:
            stats["robots" if "robots" in str(exc).lower() else type(exc).__name__] += 1
            return
        if (
            r.status != 200
            or "Retry-After" in r.headers
            or "cf-mitigated" in r.headers
            or not r.body
            or len(r.body) > MAX_PAGE
            or CHALLENGE.search(r.body[:8192])
        ):
            stats[str(r.status) if r.status != 200 else "unusable"] += 1
            return
        h = response_headers(r.headers)
        if not re.match(
            r"(?:text/|application/(?:[\w.+-]*json|javascript|x-javascript|ecmascript|xml))",
            h.get("content-type", "").lower(),
        ):
            stats["type"] += 1
            return
        if reusable and not re.search(
            rb"private|no-store|no-cache", r.headers.get("Cache-Control", b""), re.I
        ):
            self.cache[url] = (h, r.body)
            if url in self.cache:
                self.cached -= len(self.cache[url][1])
            self.cached += len(r.body)
            while self.cached > MAX_CACHE or len(self.cache) > 400:
                self.cached -= len(self.cache.popitem(last=False)[1][1])
        stats["loaded"] += 1
        return h, r.body

    async def document(self, url, body, headers, event):
        reader, writer = await asyncio.open_unix_connection(SOCKET)
        try:
            job = dict(
                url=url, size=len(body), headers=headers, agent=self.spider.settings["USER_AGENT"]
            )
            writer.write(json.dumps(job).encode() + b"\n" + body)
            await writer.drain()
            event.update(assets=0, served=0, resources=Counter())
            remaining = 10_000_000
            for _ in range(100):
                msg = json.loads(await reader.readline())
                if msg.get("done"):
                    if not 0 <= msg["size"] <= MAX_PAGE:
                        raise ValueError("invalid document size")
                    return await reader.readexactly(msg["size"])
                event["assets"] += 1
                data = None
                if event["assets"] <= 24 and remaining > 0:
                    data = await self.fetch(
                        url, msg["url"], msg["kind"], msg.get("query"), event["resources"]
                    )
                else:
                    event["resources"]["budget"] += 1
                head, asset = data or ({}, b"")
                if len(asset) > remaining:
                    asset = b""
                remaining -= len(asset)
                if asset:
                    event["served"] += 1
                writer.write(
                    json.dumps(dict(headers=head, size=len(asset))).encode() + b"\n" + asset
                )
                await writer.drain()
            return b""
        finally:
            writer.close()
