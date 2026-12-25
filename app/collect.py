"""NC-first public search, with independent discovery and job detail outcomes."""

import runlog
import asyncio
import html
import ipaddress
import json
import os
import re
import socket
import sys
from collections import Counter, defaultdict
from itertools import zip_longest
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlsplit

import batches
import browser_fallback
import bulk
import crawl
import details
import discovery
import crawl_guard
import robots_guard
import pacing
import product
import research_screen
import regional
import local_directories
import routes
from discovery import public, stamp
from role_scope import active
from scrapy import Request, Spider, signals
from scrapy.crawler import CrawlerProcess
from scrapy.exceptions import DontCloseSpider, IgnoreRequest, NotSupported
from scrapy.http import HtmlResponse, TextResponse
from storage import packed

# Keep eligible job-board evidence even when the detail site is a browser shell,
# a redirect, or unavailable. It cannot outrank a verified employer object.
ALTERNATES = frozenset(
    """
icims careerplug adp jibe zoho_recruit amazon welcometothejungle gem catsone
clearcompany recruiterbox cornerstone taleo_enterprise meta peopleadmin apple
darwinbox tesla keka getonbrd join_com pageup google talentsoft applitrack
""".split()
)
RSS = (
    "product",
    "software-development",
    "customer-service",
    "project-management",
    "data",
    "marketing",
)
budget = routes.TransientBudget()
alternate = defaultdict(Counter)


def browser_stopped(url):
    host = urlsplit(url).hostname
    return host in stopped or pacing.current.blocked(host)


def html_response(response):
    # Some sites label HTML as an octet stream. Never try to render a PDF,
    # a download, or an arbitrary binary as a browser document.
    if (
        not isinstance(response, HtmlResponse)
        and "Content-Disposition" not in response.headers
        and browser_fallback.HTML.search(response.body[:1024])
    ):
        return response.replace(cls=HtmlResponse)
    return response


class PublicOnly:
    def __init__(self):
        self.checked = set()

    async def process_request(self, request):
        request.meta["diag_step"] = "policy"
        host = urlsplit(request.url).hostname
        if not public(request.url):
            raise IgnoreRequest("non-public target")
        if host in stopped:
            raise IgnoreRequest("host stopped")
        if pacing.current.blocked(host):
            raise IgnoreRequest("cooldown")
        if host not in self.checked:
            request.meta["diag_step"] = "dns"
            started = runlog.time.monotonic()
            try:
                addresses = await asyncio.wait_for(
                    asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM),
                    timeout=12,
                )
            except TimeoutError:
                pacing.current.result(host, "TimeoutError")
                raise
            if not addresses or any(not ipaddress.ip_address(x[4][0]).is_global for x in addresses):
                raise IgnoreRequest("non-public address")
            self.checked.add(host)
            request.meta["diag_dns"] = runlog.elapsed(started)
        request.meta["diag_step"] = "robots"

    def process_response(self, request, response):
        host = urlsplit(request.url).hostname.rstrip(".")
        if response.status == 200:
            if browser_fallback.CHALLENGE.search(response.body[:8192]):
                if not pacing.current.blocked(host):
                    pacing.current.result(host, 200, challenge=True)
                runlog.network(request, "challenge", pacing.current, response=response)
                raise IgnoreRequest("challenge")
            if (
                request.meta.get("is_robotstxt_request")
                or urlsplit(request.url).path == "/robots.txt"
            ):
                pacing.current.robots_delay(
                    host,
                    response.body[:512000],
                    request.headers.get("User-Agent", b"*").decode("latin1"),
                )
        return response


def report(data):
    runlog.outcome(data)
    p = data["p"]
    outcome = data["status"]
    summary[p][outcome] += 1
    data.setdefault("checked", stamp())
    log.write(packed(data) + "\n")
    if p in ("stapply", "jobdatalabs") or sum(summary[p].values()) % 250 == 0:
        print(
            p,
            data.get("slug", "") if p in ("stapply", "jobdatalabs") else "",
            dict(summary[p]),
            "candidates",
            results.count,
        )


def add(p, slug, local=False):
    if (
        p in boards
        and isinstance(slug, str)
        and re.fullmatch(r"[\w. +&-]{1,150}", slug)
        and slug not in (".", "..")
    ):
        boards[p].add(slug)
        if local:
            north[p].add(slug)


def lead(item):
    try:
        title = item["title"]
        if not title or crawl.EXCLUDED.search(title) or not research_screen.candidate(title):
            return
        link = item["url"]
        if not public(link):
            return
        local = bool(crawl.nc.search(item["location"]))
        board = discovery.identify(link)
        if board:
            add(*board, local)
        p = item["source"]
        item["source"] = "Stapply/" + p
        if local and not board:
            # Fresh NC discovery also gets an employer check when text is short.
            sites.setdefault(link, dict(url=link, source=p, nc=True, company=item["company"]))
            sites[link]["nc"] = True
        for name, row in discovery.normalize(item):
            if not board and (local or row["scope"] == "US remote" or p == "workday"):
                sites.setdefault(link, dict(url=link, source=p, nc=local, company=item["company"]))
            # A matching public employer object will take precedence in the queue.
            if (
                row["scope"] != "Other US locations"
                or p in ("workday", "builtin", "ycombinator")
                or p in ALTERNATES
                or product.candidate(title, row["scope"])
                or row["category"] == product.CATEGORY
            ):
                results.put(name, row)
                if p in ALTERNATES:
                    alternate[p][name] += 1
    except (KeyError, ValueError, AttributeError, TypeError, OverflowError) as exc:
        runlog.event(
            "exception", "bulk row", source=item.get("source"), url=item.get("url"), exc=exc
        )
        summary["bulk row"]["invalid"] += 1


def request(url, callback, p, **extra):
    if not public(url):
        raise ValueError("bad url")
    return Request(url, callback=callback, errback=failed, cb_kwargs=dict(p=p, **extra))


async def failed(failure):
    req = failure.request
    response = getattr(failure.value, "response", None)
    status = getattr(response, "status", None)
    host = urlsplit(req.url).hostname
    group = req.cb_kwargs["p"]
    runlog.unobserved(req, failure.value, pacing.current)
    reason = str(status or failure.value.__class__.__name__)
    if isinstance(failure.value, IgnoreRequest):
        if str(failure.value) in ("non-public address", "non-public target", "host stopped"):
            reason = str(failure.value)
        if "robots" in str(failure.value).lower():
            reason = "robots"
        elif str(failure.value) in ("cooldown", "challenge"):
            reason = str(failure.value)
    if group.startswith("detail/") and not browser_stopped(req.url):
        if status in (301, 302, 303, 307, 308):
            dest = routes.detail_target(
                req.url, response.headers.get("Location", b"").decode("latin1")
            )
            hops = req.meta.get("job_hops", 0)
            if dest and hops < 3 and public(dest) and not browser_stopped(dest):
                report(dict(p=group, url=req.url, status="redirect " + reason))
                return [req.replace(url=dest, meta={"job_hops": hops + 1, "diag_parent": req.url})]
    if (
        not browser_stopped(req.url)
        and req.method == "GET"
        and not req.meta.get("job_retry")
        and budget.allow(pacing.service(host), group, reason)
    ):
        runlog.event(
            "retry",
            "scheduled",
            source=group,
            url=req.url,
            exc=failure.value,
            attempt=1,
            decision="retry once",
        )
        report(dict(p=group, url=req.url, status="retry " + reason))
        # Return to the scheduler. The transport rechecks the deadline on dispatch.
        return [
            req.replace(
                dont_filter=True,
                priority=req.priority - 1,
                meta={**req.meta, "job_retry": True, "download_timeout": 40},
            )
        ]
    runlog.event(
        "request",
        "stopped",
        url=req.url,
        source=group,
        exc=failure.value,
        reason=reason,
        attempt=2 if req.meta.get("job_retry") else 1,
        decision="cooldown"
        if browser_stopped(req.url)
        else "method not retried"
        if req.method != "GET"
        else "already retried"
        if req.meta.get("job_retry")
        else budget.denial(pacing.service(host), group, reason),
    )
    report(dict(p=group, url=req.url, status=reason))


def interleave(groups):
    for row in zip_longest(*groups):
        for r in row:
            if r:
                yield r


class PublicSearch(Spider):
    name = "public_jobs"

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        spider.browser = browser_fallback.Pool(spider, report, browser_stopped, spider.rendered)
        crawler.signals.connect(spider.wait_for_browser, signal=signals.spider_idle)
        crawler.signals.connect(spider.begin_checkpoints, signal=signals.spider_opened)
        crawler.signals.connect(spider.end_checkpoints, signal=signals.spider_closed)
        crawler.signals.connect(runlog.spider_error, signal=signals.spider_error, weak=False)
        crawler.signals.connect(runlog.dropped, signal=signals.request_dropped, weak=False)
        return spider

    def begin_checkpoints(self):
        runlog.heartbeat(self)
        # A stalled engine can otherwise strand the final block of <200 captures.
        if results.db.in_transaction:
            results.checkpoint()
        self.checkpoint = asyncio.get_running_loop().call_later(30, self.begin_checkpoints)
        if "log" in globals():
            size = log.tell()
            self.idle_ticks = (
                getattr(self, "idle_ticks", 0) + 1
                if size == getattr(self, "last_size", None)
                else 0
            )
            self.last_size = size
            if self.idle_ticks == 50:
                crawl_guard.diagnose(self)

    def end_checkpoints(self):
        if hasattr(self, "checkpoint"):
            self.checkpoint.cancel()
        results.checkpoint(final=True)

    def wait_for_browser(self):
        if self.browser.tasks:
            raise DontCloseSpider()

    def rendered(self, url, body, kwargs):
        response = HtmlResponse(url=url, body=body, encoding="utf-8", request=Request(url))
        if "site" in kwargs:
            return self.detail(response, **kwargs, rendered=True)
        found = 0
        for req in self.careers(response, **kwargs, rendered=True):
            self.crawler.engine.crawl(req)
            found += 1
        return "links found" if found else "no links"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.visited = []
        self.page_count = Counter()

    async def regional(self):
        runlog.phase("regional directories")
        # Replay only the supplied snapshot in isolated regional checks.
        for name, url in () if local_trial else regional.DIRECTORIES.items():
            try:
                resp = await self.crawler.engine.download_async(
                    Request(
                        url, meta={"download_maxsize": 20000000, "diag_source": "directory/" + name}
                    )
                )
                if resp.status != 200:
                    report(dict(p="directory/" + name, url=url, status=str(resp.status)))
                    continue
                n = directory.refresh(name, regional.directory(name, resp.json()))
                report(dict(p="directory/" + name, url=url, status="ok", locations=n))
            except Exception as e:
                runlog.event(
                    "exception", "invalid directory", exc=e, source="directory/" + name, url=url
                )
                report(dict(p="directory/" + name, url=url, status=type(e).__name__))
        if not local_trial:
            try:
                await local_directories.refresh(directory, self.crawler.engine, report)
            except Exception as exc:
                runlog.event("exception", "directory refresh", exc=exc)
                # Directory outages must not prevent the regular employer and job feeds.
                report(dict(p="directory/local", status=type(exc).__name__))
        runlog.phase("employer plan")
        plan = directory.plan()
        local = sum(int(s["nc"]) for _, s in plan)
        report(
            dict(
                p="employer index",
                status="ok" if plan else "empty",
                planned=len(plan),
                nc_targets=local,
                states=len({s["state"] for _, s in plan}),
            )
        )
        print("Employer discovery", len(plan), "NC", local)
        runlog.phase("careers")
        for target, seed in plan:
            if local_trial and not seed["nc"]:
                continue
            if target.startswith("https://"):
                if target in attempted:
                    continue
                seed["root"] = target
                self.visited.append(target)
                yield self.landing(target, seed, 0)
            else:
                provider, slug = target.split(":", 1)
                req = self.employer_board(provider, slug, seed)
                if req:
                    yield req

    def employer_board(self, provider, slug, seed):
        url = crawl.providers[provider][1].format(quote(slug, safe=""))
        if url in attempted:
            return
        if not local_trial and slug in boards[provider]:
            if seed["nc"]:
                north[provider].add(slug)
            return
        return request(url, self.board, provider, slug=slug).replace(
            priority=12 if seed["nc"] else 1
        )

    def landing(self, url, seed, depth):
        return request(url, self.careers, "employer careers", seed=seed, depth=depth).replace(
            priority=11 if seed["nc"] else -1,
            meta={
                "handle_httpstatus_list": [301, 302, 303, 307, 308],
                "download_timeout": 14,
                "download_maxsize": 5000000,
            },
        )

    def careers(self, response, p, seed, depth, rendered=False):
        if rendered:
            p = "rendered careers"
        info = dict(
            p=p,
            url=response.url,
            city=seed["city"],
            state=seed["state"],
            directory=seed["directory"],
            nc=seed["nc"],
        )
        if response.status != 200:
            dest = regional.safe_link(
                response.url, response.headers.get("Location", b"").decode("latin1")
            )
            report(dict(info, status="redirect " + str(response.status)))
            if dest and depth < 4:
                b = regional.board(dest)
                if b:
                    req = self.employer_board(*b, seed)
                    if req:
                        yield req
                else:
                    yield self.landing(dest, seed, depth + 1)
            return
        response = html_response(response)
        if not isinstance(response, TextResponse):
            report(dict(info, status="non-html"))
            return
        try:
            nodes = response.xpath(
                '//a[@href] | //iframe[@src] | //script[contains(@src,"greenhouse.io")]'
            )
            links = [
                (
                    node.attrib.get("href") or node.attrib.get("src"),
                    node.xpath("string(.)").get(default="")[:300],
                )
                for node in nodes[:3000]
            ]
        except (ValueError, AttributeError, TypeError, NotSupported):
            report(dict(info, status="non-html"))
            return
        counts = Counter()
        for kind, value in regional.follow(response.url, links):
            if kind == "board":
                req = self.employer_board(*value, seed)
                if req:
                    yield req
            elif kind == "page":
                if depth >= 4 or counts[kind] >= 5 or self.page_count[seed["root"]] >= 10:
                    continue
                self.page_count[seed["root"]] += 1
                yield self.landing(value, seed, depth + 1)
            else:
                original = value
                value = regional.detail_url(value)
                if value in attempted or crawl.EXCLUDED.search(unquote(urlsplit(value).path)):
                    continue
                site = dict(
                    url=value,
                    company=seed["company"],
                    source="career_site",
                    nc=seed["nc"],
                    discovery=dict(
                        directory=seed["directory"],
                        employer=seed["root"],
                        linked_url=original,
                        city=seed["city"],
                        state=seed["state"],
                        careers_url=response.url,
                    ),
                )
                if rendered:
                    site["discovery"]["rendered_by"] = "Playwright"
                try:
                    yield request(
                        details.request_url(value, "career_site"),
                        self.detail,
                        "detail/regional",
                        site=site,
                    )
                except (ValueError, TypeError):
                    report(dict(p="detail/regional", status="invalid URL"))
            counts[kind] += 1
        report(dict(info, status="ok", found=dict(counts)))
        if not rendered and not counts:
            self.browser.submit(response, "careers", dict(p=p, seed=seed, depth=depth), seed["nc"])

    async def start(self):
        if directory is not None:
            try:
                async for req in self.regional():
                    yield req
                directory.mark(self.visited)
            except Exception as exc:
                runlog.event("exception", "employer plan", exc=exc)
                report(dict(p="employer index", status=type(exc).__name__))
                if local_trial:
                    raise
        if local_trial:
            return
        runlog.phase("boards and details")
        for local in (True, False):
            groups = []
            for p, pool in boards.items():
                selected = sorted(north[p] if local else pool - north[p])
                if quick:
                    selected = selected[:3]
                groups.append(
                    [
                        request(
                            crawl.providers[p][1].format(quote(slug, safe="")),
                            self.board,
                            p,
                            slug=slug,
                        )
                        for slug in selected
                    ]
                )
            if local:
                domains = catalog["sitemap_domains"]
                if quick:
                    domains = domains[:2]
                groups.append(
                    [
                        request("https://" + h + "/robots.txt", self.robots, "sitemap", host=h)
                        for h in domains
                    ]
                )
                terms = list(research_screen.queries(catalog))
                groups.append(
                    [
                        self.hima(term, 1)
                        for term in (
                            ["software engineer", "business analyst", "customer success"]
                            if quick
                            else terms
                        )
                    ]
                )
                groups.append(
                    [
                        request(
                            "https://himalayas.app/jobs/api?limit=20",
                            self.feed,
                            "himalayas",
                            page=1,
                        )
                    ]
                )
                groups.append(
                    [
                        request(u, self.feed, p, page=1)
                        for p, u in [
                            ("jobicy", "https://jobicy.com/api/jobs?count=100"),
                            ("remoteok", "https://remoteok.com/api"),
                        ]
                    ]
                )
                groups.append(
                    [
                        request(
                            "https://remotive.com/remote-jobs/feed/" + section,
                            self.feed,
                            "remotive",
                            page=1,
                        )
                        for section in RSS
                    ]
                )
                cats = [
                    "consulting",
                    "operations",
                    "product-management",
                    "marketing",
                    "customer-service",
                    "sales",
                    "it",
                    "finance",
                ]
                groups.append(
                    [
                        request(
                            "https://feeds.yubhub.co/facet/category/" + c + ".json",
                            self.feed,
                            "yubhub",
                            page=1,
                        )
                        for c in (cats[:1] if quick else cats)
                    ]
                )
            buckets = defaultdict(list)
            for s in sites.values():
                if bool(s["nc"]) != local:
                    continue
                if crawl.EXCLUDED.search(unquote(urlsplit(s["url"]).path)):
                    continue
                p = s["source"]
                if quick and (
                    not local
                    or p
                    not in ("workday", "smartrecruiters", "career_site", "oracle", "successfactors")
                    or len(buckets[p]) >= 3
                ):
                    continue
                try:
                    buckets[p].append(
                        request(
                            details.request_url(s["url"], p), self.detail, "detail/" + p, site=s
                        )
                    )
                except (ValueError, TypeError):
                    report(dict(p="detail/" + p, status="invalid URL"))
            groups.extend(buckets.values())
            for req in interleave(groups):
                yield req.replace(priority=10 if local else 0)

    def board(self, response, p, slug):
        h = dict(p=p, slug=slug, status="parse error", url=response.url, errors=0)
        try:
            data = response.json()
            rows = data if p == "lever" else data["jobs"]
            if not isinstance(rows, list):
                return
            parser = crawl.providers[p][0](slug)
            h.update(total=len(rows), status="ok")
            checked = stamp()
            for raw in rows:
                try:
                    for name, row in crawl.make(p, slug, parser, raw, response.url, checked, day):
                        results.put(name, row)
                except (
                    ValueError,
                    TypeError,
                    AttributeError,
                    KeyError,
                    IndexError,
                    OverflowError,
                ) as e:
                    if not h["errors"]:
                        runlog.event("exception", "board entry", source=p, url=response.url, exc=e)
                    h["errors"] += 1
                    h["error_type"] = type(e).__name__
            if h["errors"]:
                h["status"] = "partial"
        except (ValueError, KeyError, TypeError) as exc:
            runlog.event("exception", "board parse", source=p, url=response.url, exc=exc)
        finally:
            report(h)

    def detail(self, response, p, site, rendered=False, redirected=False):
        response = html_response(response)
        if not isinstance(response, TextResponse):
            report(dict(p=p, url=response.url, status="non-html", nc=site.get("nc", False)))
            return
        redirected = redirected or response.meta.get("job_hops", 0)
        obj = details.parse(
            response,
            response.url if redirected else site["url"],
            site["source"],
            company=site.get("company", ""),
            observe=runlog.event,
        )
        h = dict(
            p=p, url=response.url, status="ok" if obj else "no posting", nc=site.get("nc", False)
        )
        if not obj and not rendered and (redirected or site["url"] == response.url):
            self.browser.submit(
                response, "detail", dict(p=p, site=site, redirected=redirected), h["nc"]
            )
        if rendered:
            h["p"] = "rendered " + p
        if obj:
            if redirected:
                # Keep the original URL identity for deduplication and retain
                # the resolved public URL in source_request.
                obj["url"] = site["url"]
            if not active(obj["published"], discovery.closing(obj)):
                h["status"] = "stale or undated"
            if not obj["location"] and site.get("location"):
                obj["location"] = site["location"] + " (earlier listing, confirm location)"
            source = site["source"].lower()
            employer = source not in (
                "dice",
                "builtin",
                "wellfound",
                "ycombinator",
                "welcometothejungle",
                "jobicy",
                "himalayas",
                "remoteok",
                "linkedin",
                "glassdoor",
                "getonbrd",
                "join_com",
            ) and not re.search(
                r"(^|\.)(dice|builtin|wellfound|ycombinator|welcometothejungle)\.com$",
                urlsplit(response.url).hostname,
            )
            try:
                for name, row in discovery.normalize(obj, employer):
                    if site.get("discovery"):
                        row["employer_discovery"] = site["discovery"]
                    if rendered:
                        row["source_fields"]["rendered_by"] = "Playwright"
                    results.put(name, row)
                    h["matched"] = h.get("matched", 0) + 1
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                h["status"] = "invalid detail"
                runlog.event("exception", "invalid detail", url=response.url, source=p, exc=exc)
        report(h)
        if rendered:
            return "matched" if h.get("matched") else h["status"]

    def robots(self, response, p, host):
        maps = [
            u
            for u in re.findall(r"(?im)^sitemap:\s*(https?://\S+)", response.text)
            if urlsplit(u).hostname == host
        ]
        for u in maps[:8] or ["https://" + host + "/sitemap.xml"]:
            yield request(u.replace("http://", "https://"), self.sitemap, p, host=host, depth=0)

    def sitemap(self, response, p, host, depth):
        links = re.findall(
            r"<loc>\s*([^<]+?)\s*</loc>", response.body.decode("utf8", "replace"), re.I
        )
        report(dict(p=p, url=response.url, status="ok" if links else "no loc", rows=len(links)))
        count = 0
        for link in links:
            link = html.unescape(link).replace("http://", "https://")
            if urlsplit(link).hostname != host or not public(link):
                continue
            path = unquote(urlsplit(link).path)
            if (
                ".xml" in path
                and depth < 2
                and re.search("job|vacanc|position|opportun", path, re.I)
            ):
                if count < 8:
                    yield request(link, self.sitemap, p, host=host, depth=depth + 1)
                count += 1
            elif (
                not crawl.EXCLUDED.search(path)
                and research_screen.candidate(path)
                and crawl.nc.search(path.replace("_", " "))
            ):
                if quick and count >= 3:
                    break
                yield request(
                    link,
                    self.detail,
                    "detail/sitemap",
                    site=dict(url=link, source="career_site", nc=True),
                )
                count += 1

    def hima(self, term, page):
        url = "https://himalayas.app/jobs/api/search?" + urlencode(
            dict(q=term, country="US", sort="recent")
        )
        return request(url, self.feed, "himalayas", page=page, term=term)

    def feed(self, response, p, page, term=None):
        try:
            if p == "remotive":
                if not response.xpath("/rss/channel"):
                    raise ValueError()
                data = [
                    {
                        child.xpath("name()").get(): child.xpath("string(.)").get()
                        for child in node.xpath("./*")
                    }
                    for node in response.xpath("/rss/channel/item")
                ]
            else:
                data = response.json()
            rows = data if isinstance(data, list) else data["jobs"]
            if not isinstance(rows, list):
                raise ValueError()
        except (ValueError, KeyError, TypeError) as exc:
            runlog.event("exception", "invalid feed", url=response.url, source=p, exc=exc)
            report(dict(p=p, url=response.url, status="invalid feed"))
            return
        errors = 0
        for raw in rows:
            try:
                obj = discovery.board_item(p, raw, response.url)
                if obj:
                    for name, row in discovery.normalize(obj):
                        results.put(name, row)
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
                runlog.event("exception", "feed row", url=response.url, source=p, exc=exc)
                errors += 1
        report(
            dict(
                p=p,
                url=response.url,
                status="partial" if errors else "ok" if rows else "empty",
                rows=len(rows),
                errors=errors,
            )
        )
        if quick:
            return
        if (
            p == "himalayas"
            and not term
            and data.get("nextCursor")
            and page < sum(catalog["himalayas_pages"].values())
        ):
            yield request(
                "https://himalayas.app/jobs/api?"
                + urlencode(dict(limit=20, cursor=data["nextCursor"])),
                self.feed,
                p,
                page=page + 1,
            )
        if p == "jobicy" and data.get("nextCursor") and page < 80:
            yield request(
                "https://jobicy.com/api/jobs?"
                + urlencode(dict(count=100, cursor=data["nextCursor"])),
                self.feed,
                p,
                page=page + 1,
            )


if __name__ == "__main__":
    os.umask(0o077)
    day = sys.argv[1]
    folder = Path(sys.argv[2])
    mode = (
        "scheduled"
        if "--scheduled" in sys.argv
        else "trial"
        if "--regional-nc" in sys.argv
        else "quick"
        if "--quick" in sys.argv
        else "product"
        if "--pm-only" in sys.argv
        else "manual"
    )
    runlog.begin(folder, day, mode)
    runlog.guard_process()
    runlog.phase("catalog")
    quick = "--quick" in sys.argv
    folder.mkdir(parents=True, exist_ok=True)
    catalog = json.loads(Path("/data/sources.json").read_text())
    boards = {p: set() for p in crawl.providers}
    north = {p: set() for p in crawl.providers}
    for p, slugs in catalog["boards"].items():
        for slug in slugs:
            add(p, slug, slug in catalog["nc_boards"][p])
    sites = {s["url"]: s for s in catalog["sites"]}
    pm_only = "--pm-only" in sys.argv
    local_trial = "--regional-nc" in sys.argv
    if (pm_only or local_trial) and (
        folder.resolve() == Path("/data") or (folder / "queue.sqlite3").exists()
    ):
        raise ValueError("PM replay requires a fresh isolated outbox")
    results = batches.Results(folder, day, pm_only=pm_only)
    log = (folder / (day + ".health.jsonl")).open("a", buffering=1)
    summary = defaultdict(Counter)
    stopped = set()
    crawl_guard.enable_trace(folder, day)
    pacing.configure(folder, report)
    print(
        "Starting",
        day,
        "quick" if quick else "full",
        sum(map(len, boards.values())),
        "boards",
        len(sites),
        "details",
    )
    directory = None if quick else regional.Index(folder, day)
    attempted = set()
    if local_trial:
        if not directory.db.execute("SELECT 1 FROM sites LIMIT 1").fetchone():
            raise ValueError("regional trial requires a local employer index")
        with (Path("/past") / (day + ".health.jsonl")).open() as past:
            for line in past:
                event = json.loads(line)
                if event.get("url"):
                    attempted.add(event["url"])
                    if event["status"] in ("403", "429"):
                        stopped.add(urlsplit(event["url"]).hostname)
    else:
        runlog.phase("discovery feeds")
        discovery.jobdata(add, report, quick)
        runlog.phase("bulk feeds")
        bulk.run(folder, lead, report, quick, employers=directory)
    for source, counts in alternate.items():
        log.write(
            packed(
                dict(
                    p="detail/" + source,
                    checked=stamp(),
                    status="board candidates",
                    board_candidates=dict(counts),
                )
            )
            + "\n"
        )
    print("After discovery", sum(map(len, boards.values())), "boards", len(sites), "details")
    runlog.phase("scrapy")
    proc = CrawlerProcess(
        settings={
            "ROBOTSTXT_OBEY": True,
            "RETRY_ENABLED": False,
            "REDIRECT_ENABLED": False,
            "DOWNLOADER_MIDDLEWARES": {
                **robots_guard.MIDDLEWARE,
                runlog.Observe: 40,
                PublicOnly: 50,
            },
            "DOWNLOADER": "paced_http.SharedSlots",
            "DOWNLOAD_HANDLERS": {"https": "paced_http.PacedHTTPS"},
            "METAREFRESH_ENABLED": False,
            "SCHEDULER_PRIORITY_QUEUE": "scrapy.pqueues.DownloaderAwarePriorityQueue",
            "COOKIES_ENABLED": False,
            "CONCURRENT_REQUESTS": 14,
            "CONCURRENT_REQUESTS_PER_DOMAIN": 1,
            "DOWNLOAD_DELAY": 0,
            "RANDOMIZE_DOWNLOAD_DELAY": False,
            "DOWNLOAD_MAXSIZE": 48000000,
            "LOG_LEVEL": "ERROR",
            "USER_AGENT": "RoleQuarry/1.0 (job search; public posting feeds)",
            "DOWNLOAD_TIMEOUT": 22,
        }
    )
    crawler = proc.create_crawler(PublicSearch)
    proc.crawl(crawler)
    active_marker = folder / (day + ".scrapy-active")
    batches.atomic(active_marker, str(os.getpid()).encode())
    try:
        proc.start()
    finally:
        batches.atomic(active_marker, b"closed")
        results.checkpoint(final=True)
    reason = crawler.stats.get_value("finish_reason") if crawler.stats else None
    runlog.event("run", "spider closed", reason=reason or "unknown")
    if reason != "finished" and not (folder / (day + ".partial-run")).exists():
        batches.atomic(
            folder / (day + ".partial-run"), packed(dict(reason="abnormal spider close")).encode()
        )
    if (folder / (day + ".partial-run")).exists():
        report(dict(p="watchdog", status="partial shutdown"))
    if directory:
        directory.db.close()
    if not crawler.stats or not crawler.stats.get_value("downloader/request_count"):
        raise RuntimeError("crawler did not run")
    if crawler.stats.get_value("spider_exceptions/count", 0):
        summary["spider"]["exceptions"] = crawler.stats.get_value("spider_exceptions/count")
    runlog.phase("packaging")
    log.close()
    parts = {
        p: results.finish(p, summary)
        for p in (("product",) if pm_only else ("developer", "product"))
    }
    batches.atomic(folder / (day + ".ready"), packed(parts).encode())
    print("Published to outbox", day, parts)
    runlog.event(
        "run",
        "packaged",
        parts=sum(parts.values()),
        queued=results.count,
        failures=crawler.stats.get_value("spider_exceptions/count", 0),
    )
    if mode != "scheduled":
        runlog.snapshot()
    runlog.finish()
