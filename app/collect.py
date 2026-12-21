"""NC-first public search, with independent discovery and job detail outcomes."""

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
import product
import regional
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
RSS = ("product", "software-development", "customer-service", "project-management", "data")
budget = routes.TransientBudget()
alternate = defaultdict(Counter)
limited = set()


def browser_stopped(url):
    host = urlsplit(url).hostname
    return host in stopped or regional.service(host) in limited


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
        self.limited = limited

    def group(self, request, host):
        # A shared portal may meter traffic across tenant subdomains. Preserve
        # independent direct employer checks on other sites.
        if (
            request.cb_kwargs.get("p") in ("employer careers", "detail/regional", "browser asset")
            or regional.service(host) == "careerplug.com"
        ):
            return regional.service(host)
        return host

    async def process_request(self, request):
        host = urlsplit(request.url).hostname
        if not public(request.url) or host in stopped:
            raise IgnoreRequest("not public or stopped")
        group = self.group(request, host)
        if group in self.limited or regional.service(host) in self.limited:
            raise IgnoreRequest("shared portal rate limited")
        if group != host:
            request.meta["download_slot"] = group
        if host not in self.checked:
            addresses = await asyncio.get_running_loop().getaddrinfo(
                host, 443, type=socket.SOCK_STREAM
            )
            if not addresses or any(not ipaddress.ip_address(x[4][0]).is_global for x in addresses):
                raise IgnoreRequest("non-public address")
            self.checked.add(host)

    def process_response(self, request, response):
        if (
            response.status in (401, 403, 429)
            or "Retry-After" in response.headers
            or "cf-mitigated" in response.headers
        ):
            host = urlsplit(request.url).hostname
            stopped.add(host)
            if response.status == 429 or "Retry-After" in response.headers:
                self.limited.add(regional.service(host))
        return response


def report(data):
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
        if (
            not title
            or crawl.EXCLUDED.search(title)
            or not re.search(
                r"engineer|developer|architect|SRE|analyst|business analysis|product|client|customer|implementation|onboarding|account manager|partner success|engagement manager|(?:growth|payments|platform|technical) PM\b",
                title,
                re.I,
            )
        ):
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
                or product.candidate(title)
            ):
                results.put(name, row)
                if p in ALTERNATES:
                    alternate[p][name] += 1
    except (KeyError, ValueError, AttributeError, TypeError, OverflowError):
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
    if status in (429, 403):
        stopped.add(host)
    reason = (
        "robots" if "robots" in str(failure.value).lower() else failure.value.__class__.__name__
    )
    reason = str(status or reason)
    if group.startswith("detail/") and host not in stopped:
        if status in (301, 302, 303, 307, 308):
            dest = routes.detail_target(
                req.url, response.headers.get("Location", b"").decode("latin1")
            )
            hops = req.meta.get("job_hops", 0)
            if dest and hops < 3 and public(dest) and urlsplit(dest).hostname not in stopped:
                report(dict(p=group, url=req.url, status="redirect " + reason))
                return [req.replace(url=dest, meta={"job_hops": hops + 1})]
    if (
        host not in stopped
        and not req.meta.get("job_retry")
        and not (response and "Retry-After" in response.headers)
        and budget.allow(host, group, reason)
    ):
        report(dict(p=group, url=req.url, status="retry " + reason))
        await asyncio.sleep(5)
        if host not in stopped:
            return [
                req.replace(
                    dont_filter=True,
                    priority=req.priority - 1,
                    meta={**req.meta, "job_retry": True, "download_timeout": 40},
                )
            ]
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
        return spider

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
        for name, url in regional.DIRECTORIES.items():
            try:
                resp = await self.crawler.engine.download_async(
                    Request(url, meta={"download_maxsize": 20000000})
                )
                if resp.status != 200:
                    report(dict(p="directory/" + name, url=url, status=str(resp.status)))
                    continue
                n = directory.refresh(name, regional.directory(name, resp.json()))
                report(dict(p="directory/" + name, url=url, status="ok", locations=n))
            except Exception as e:
                report(dict(p="directory/" + name, url=url, status=type(e).__name__))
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
                report(dict(p="employer index", status=type(exc).__name__))
                if local_trial:
                    raise
        if local_trial:
            return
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
                terms = [
                    term
                    for term in dict.fromkeys((*product.QUERIES, *catalog["himalayas"]))
                    if not crawl.EXCLUDED.search(term)
                ]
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
                    h["errors"] += 1
                    h["error_type"] = type(e).__name__
            if h["errors"]:
                h["status"] = "partial"
        except (ValueError, KeyError, TypeError):
            pass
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
            except (ValueError, TypeError, KeyError, AttributeError):
                h["status"] = "invalid detail"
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
                and re.search(
                    r"engineer|developer|architect|analyst|implementation|client|customer|onboarding|product",
                    path,
                    re.I,
                )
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
        except (ValueError, KeyError, TypeError):
            report(dict(p=p, url=response.url, status="invalid feed"))
            return
        errors = 0
        for raw in rows:
            try:
                obj = discovery.board_item(p, raw, response.url)
                if obj:
                    for name, row in discovery.normalize(obj):
                        results.put(name, row)
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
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
        discovery.jobdata(add, report, quick)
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
    proc = CrawlerProcess(
        settings={
            "ROBOTSTXT_OBEY": True,
            "RETRY_ENABLED": False,
            "REDIRECT_ENABLED": False,
            "DOWNLOADER_MIDDLEWARES": {PublicOnly: 50},
            "SCHEDULER_PRIORITY_QUEUE": "scrapy.pqueues.DownloaderAwarePriorityQueue",
            "COOKIES_ENABLED": False,
            "CONCURRENT_REQUESTS": 14,
            "CONCURRENT_REQUESTS_PER_DOMAIN": 1,
            "DOWNLOAD_DELAY": 1.2,
            "RANDOMIZE_DOWNLOAD_DELAY": False,
            "DOWNLOAD_MAXSIZE": 48000000,
            "LOG_LEVEL": "ERROR",
            "USER_AGENT": "RoleQuarry/1.0 (job search; public posting feeds)",
            "DOWNLOAD_TIMEOUT": 22,
        }
    )
    crawler = proc.create_crawler(PublicSearch)
    proc.crawl(crawler)
    proc.start()
    if directory:
        directory.db.close()
    if not crawler.stats or not crawler.stats.get_value("downloader/request_count"):
        raise RuntimeError("crawler did not run")
    if crawler.stats.get_value("spider_exceptions/count", 0):
        summary["spider"]["exceptions"] = crawler.stats.get_value("spider_exceptions/count")
    log.close()
    parts = {
        p: results.finish(p, summary)
        for p in (("product",) if pm_only else ("developer", "product"))
    }
    batches.atomic(folder / (day + ".ready"), packed(parts).encode())
    print("Published to outbox", day, parts)
