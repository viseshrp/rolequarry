"""Build a source catalog from a board configuration and optional existing libraries."""

import argparse
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from role_scope import EXCLUDED as EXCLUDED_ROLE

PROVIDERS = ("greenhouse", "lever", "ashby")
ATS = {
    "boards-api.greenhouse.io": ("greenhouse", r"/v1/boards/([^/]+)/jobs"),
    "api.ashbyhq.com": ("ashby", r"/posting-api/job-board/([^/]+)"),
    "api.lever.co": ("lever", r"/v0/postings/([^/]+)"),
    "jobs.lever.co": ("lever", r"/([^/]+)"),
    "job-boards.greenhouse.io": ("greenhouse", r"/([^/]+)"),
    "boards.greenhouse.io": ("greenhouse", r"/([^/]+)"),
    "jobs.ashbyhq.com": ("ashby", r"/([^/]+)"),
}
PROVIDER_MAP = {
    "myworkdayjobs.com": "workday",
    "smartrecruiters.com": "smartrecruiters",
    "oraclecloud.com": "oracle",
    "dayforcehcm.com": "dayforce",
    "dayforce.com": "dayforce",
    "workable.com": "workable",
    "ultipro.com": "ukg",
    "builtin.com": "builtin",
    "applytojob.com": "jazzhr",
    "breezy.hr": "breezy",
    "paycomonline.net": "paycom",
    "careers-page.com": "manatal",
    "paylocity.com": "paylocity",
    "jobvite.com": "jobvite",
    "ycombinator.com": "ycombinator",
    "eightfold.ai": "eightfold",
    "dice.com": "dice",
    "isolvedhire.com": "isolved_hire",
    "pinpointhq.com": "pinpoint",
    "adp.com": "adp",
    "icims.com": "icims",
    "talentbrew.com": "talentbrew",
    "recruitee.com": "recruitee",
    "careerplug.com": "careerplug",
    "avature.net": "avature",
    "gem.com": "gem",
    "successfactors.eu": "successfactors",
    "successfactors.com": "successfactors",
    "amazon.jobs": "amazon",
    "bamboohr.com": "bamboohr",
    "taleo.net": "taleo",
    "applicantpro.com": "applicantpro",
    "rippling.com": "rippling",
    "rippling-ats.com": "rippling",
    "wellfound.com": "wellfound",
    "welcometothejungle.com": "welcometothejungle",
}
HOST = re.compile(r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")
EXCLUDED = re.compile(
    r"(^|\.)(?:linkedin\.com|glassdoor\.[a-z.]+|indeed\.com|google\.com|archive\.org|"
    r"facebook\.com|reddit\.com|x\.com|stapply\.ai|himalayas\.app|jobicy\.com|"
    r"localhost|test|example|local|internal|invalid|home|onion|lan|arpa)$"
)
NC = re.compile(
    r"\b(?:north[ -]carolina|NC|Raleigh|Charlotte|Cary|Chapel Hill|Durham|"
    r"Greensboro|Morrisville|Winston.Salem|Asheville|Research Triangle Park|Mooresville)\b",
    re.I,
)
QUERY = set(
    "opportunityid jobid cid ccid lang in_iframe job org cws rid company c partnerid siteid "
    "pagetype applitrackjobid applitracklayoutmode applitrackviewposting gh_jid id board region "
    "embed businessTitle jobTitle hub".lower().split()
)


def public_host(host):
    return bool(host and HOST.fullmatch(host) and not EXCLUDED.search(host))


def site_url(url):
    """Prefer canonical job detail pages. Reject credentials and non-job redirects."""
    if not isinstance(url, str) or len(url) > 1800 or re.search(r"[\x00-\x20\\]", url):
        return None
    try:
        u = urlsplit(url)
        host = u.hostname
    except ValueError:
        return None
    if u.scheme != "https" or not public_host(host) or host != u.netloc.lower():
        return None
    if (
        host in ATS
        or not u.path.strip("/")
        or re.search(
            r"(^|/)(login|logout|signin|sign-in|register|auth|account|oauth|redirect|robots\.txt|job-search|"
            r"reset-password|sitemap\.xml)(/|$)|/apply/?$|\.(?:pdf|zip|xml|docx?)$",
            unquote(u.path),
            re.I,
        )
    ):
        return None
    if not u.query and u.path.strip("/").lower() in ("careers", "jobs", "openings"):
        return None
    if host == "api.smartrecruiters.com":
        m = re.fullmatch(r"/v1/companies/([\w.-]+)/postings/(\d+)/?", u.path)
        return "https://jobs.smartrecruiters.com/" + m[1] + "/" + m[2] if m else None
    if host.endswith(".oraclecloud.com") and "/hcmRestApi/" in u.path:
        m = re.search(r"ById;Id=([\w.-]+),siteNumber=([\w.-]+)", unquote(u.query))
        return f"https://{host}/hcmUI/CandidateExperience/en/sites/{m[2]}/job/{m[1]}" if m else None
    if host == "apply.workable.com" and "/api/" in u.path:
        m = re.fullmatch(r"/api/v2/accounts/([\w.-]+)/jobs/([\w-]+)/?", u.path)
        return f"https://{host}/{m[1]}/j/{m[2]}" if m else None
    args = [
        (k, v)
        for k, v in parse_qsl(u.query)
        if k.lower() in QUERY and len(v) < 160 and not re.search(r"[@:/\\\x00-\x1f]", v)
    ]
    return u._replace(netloc=host, query=urlencode(args), fragment="").geturl()


class Sources:
    def __init__(self):
        self.boards = {p: set() for p in PROVIDERS}
        self.nc = {p: set() for p in PROVIDERS}
        self.sites = {}
        self.maps = set()
        self.hima = {}
        self.observations = Counter()
        self.library = Counter()
        self.filtered = Counter()
        self.stapply = set()
        self.attempted = set()
        self.ledger = Counter()

    def board(self, p, s, nc=False):
        if p not in self.boards or not s:
            return False
        s = unquote(s).strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._&+-]{0,140}", s) or s in {"embed", "jobs"}:
            self.filtered["unsafe or invalid slug"] += 1
            return False
        self.boards[p].add(s)
        if nc:
            self.nc[p].add(s)
        return True

    def feed(self, url, nc=False):
        if not url:
            return False
        u = urlsplit(url)
        if u.hostname in ATS:
            p, pat = ATS[u.hostname]
            m = re.match(pat, u.path)
            return bool(m and self.board(p, m[1], nc))
        if u.hostname == "himalayas.app" and u.path == "/jobs/api/search":
            q = dict(parse_qsl(u.query))
            term = q.get("q", "").lower()
            if re.fullmatch("[a-z0-9 /&+-]{2,85}", term):
                self.hima[term] = max(int(q.get("page", 1)), self.hima.get(term, 0))
            return True
        if u.hostname == "storage.stapply.ai":
            m = re.match("/jobs/v1/([a-z0-9_]+)/jobs.parquet", u.path)
            if m:
                self.stapply.add(m[1])
            return True
        return False

    def detail(self, url, source="", nc=False, company="", location=""):
        if not url or self.feed(url, nc):
            return
        url = site_url(url)
        if not url:
            self.filtered["not a public detail URL"] += 1
            return
        u = urlsplit(url)
        host = u.hostname
        raw = source.lower().removeprefix("stapply/")
        if raw in PROVIDERS and "gh_jid" in u.query:
            return
        inferred = PROVIDER_MAP.get(".".join(host.split(".")[-2:]))
        src = inferred or (
            raw
            if re.fullmatch(r"[a-z_]{2,32}", raw)
            and raw not in {"stapply", "archive", "review", "yubhub"}
            else "career_site"
        )
        if src in PROVIDERS:
            return
        if not nc:
            nc = bool(NC.search(unquote(u.path).replace("_", " ")))
        key = url.rstrip("/")
        if src == "smartrecruiters":
            key = re.sub(r"(/\d{9,})(?:-.*)?$", r"\1", key)
        if src == "workday":
            key = re.sub(r"(?i)^https://([^/]+)/en-us/", r"https://\1/", key).lower()
        if src == "workable" and (m := re.fullmatch(r"/(?:[\w.-]+/)?j/([A-Za-z0-9]+)/?", u.path)):
            key = "workable:" + m[1].upper()
        entry = self.sites.setdefault(key, dict(url=url, source=src, nc=False))
        if src == "workable" and "/j/" in u.path and not u.path.startswith("/j/"):
            entry["url"] = url
        if nc:
            entry["nc"] = True
        for field, value in [("company", company), ("location", location)]:
            if (
                value
                and not entry.get(field)
                and len(value) <= 500
                and not re.search(r"@|https?://|[\r\n]|[0-9]{7,}", value)
            ):
                entry[field] = value
        if entry["source"] == "career_site":
            entry["source"] = src

    def finalized(self, path):
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            for source, kind, geo, url, company, location, req in db.execute(
                "SELECT source,kind,geography,url,employer,location,json_extract(raw_json,'$.source_request') FROM snapshots ORDER BY id"
            ):
                self.library[source] += 1
                if kind != "Description":
                    continue
                nc = geo == "North Carolina"
                if isinstance(req, str):
                    self.feed(req, nc)
                if source.startswith("Stapply/"):
                    self.stapply.add(source.split("/", 1)[1])
                if (url or "").startswith("https://apply.workable.com/j/") and (
                    req or ""
                ).startswith("https://apply.workable.com/api/v2/"):
                    url = site_url(req) or url
                self.detail(url, source, nc, company, location)

    def generate(self, config, libraries=()):
        for archive in libraries:
            self.finalized(archive)
        for provider, slugs in config.get("boards", {}).items():
            for slug in slugs:
                if not self.board(provider, slug):
                    raise ValueError("Invalid board")
        for provider, slugs in config.get("nc_boards", {}).items():
            for slug in slugs:
                if not self.board(provider, slug, True):
                    raise ValueError("Invalid NC board")
        for url in config.get("urls", []):
            if not self.feed(url):
                self.detail(url)
        for domain in config.get("sitemap_domains", []):
            if not public_host(domain):
                raise ValueError("Invalid public sitemap domain")
            self.maps.add(domain)
        for query in config.get("himalayas", []):
            self.hima[query] = 1
        self.hima = {
            term: pages
            for term, pages in self.hima.items()
            if not EXCLUDED_ROLE.search(term) and term.lower() != "platform engineer"
        }
        sites = sorted(
            (
                s
                for s in self.sites.values()
                if not EXCLUDED_ROLE.search(unquote(s["url"]))
                and not re.search(r"dev[\W_]*(?:sec[\W_]*)?ops", unquote(s["url"]), re.I)
            ),
            key=lambda r: (not r["nc"], r["source"], r["url"]),
        )
        summary = dict(
            request_rows=self.observations,
            archived_sources=self.library,
            web_research_references=sum(self.ledger.values()),
            web_reference_domains=len(self.ledger),
            original_detail_domains=len(self.attempted),
            filtered_rows=self.filtered,
            details_by_source=Counter(s["source"] for s in sites),
            nc_details_by_source=Counter(s["source"] for s in sites if s["nc"]),
            direct_domains=len({urlsplit(s["url"]).hostname for s in sites}),
            original_ats_boards={p: len(v) for p, v in self.boards.items()},
            nc_ats_boards={p: len(v) for p, v in self.nc.items()},
            sitemap_domains=len(self.maps),
            himalayas_queries=len(self.hima),
            detail_pages=len(sites),
            nc_detail_pages=sum(s["nc"] for s in sites),
            discovery=[
                "jobdatalabs/ats-job-postings",
                "Stapply",
                "public employer sitemaps",
                "web search",
            ],
            observed_stapply_platforms=sorted(self.stapply),
        )
        return dict(
            boards={p: sorted(v) for p, v in self.boards.items()},
            nc_boards={p: sorted(v) for p, v in self.nc.items()},
            sites=sites,
            himalayas=sorted(self.hima),
            himalayas_pages=self.hima,
            sitemap_domains=sorted(self.maps),
            summary=summary,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--library", type=Path, action="append", default=[])
    args = parser.parse_args()
    data = Sources().generate(json.loads(args.config.read_text()), args.library)
    with args.out.open("x") as f:
        json.dump(data, f, sort_keys=True, indent=2)


if __name__ == "__main__":
    main()
