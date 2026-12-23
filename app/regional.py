"""Discover employers independently of job titles. Locations here are leads only."""

import json
import re
import sqlite3
from collections import defaultdict
from datetime import timedelta
from functools import lru_cache
from hashlib import sha256
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

DIRECTORIES = {
    "fdic": "https://api.fdic.gov/banks/institutions?filters=ACTIVE%3A1&fields=NAME,CITY,STALP,WEBADDR&limit=10000&format=json",
    "yc": "https://yc-oss.github.io/api/companies/all.json",
}
STATES = dict(
    zip(
        "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split(),
        "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|District of Columbia|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming".split(
            "|"
        ),
        strict=True,
    )
)
CODES = {v.upper(): k for k, v in STATES.items()} | {k: k for k in STATES}
STATE = re.compile(
    r"(?:^|[,;|]\s*)(" + "|".join(sorted(CODES, key=len, reverse=True)) + r")(?=$|[,;| /-])"
)
USA = re.compile(r"\b(?:united states|USA|US)\b", re.I)
CAREERS = re.compile(
    r"\b(?:job[s]?|career[s]?|opportunit(?:y|ies)|vacancies|positions|openings|employment|join (?:our|us)|work (?:with|for) us|we.re hiring|next page)\b",
    re.I,
)
ROLE = re.compile(
    r"\b(?:product|analyst|analysis|scrum master|customer|implementation|onboarding|client|software|developer|programmer|backend|back end|python|engineer|technical account|full stack)\b",
    re.I,
)
ATS = {
    "jobs.ashbyhq.com": "ashby",
    "jobs.lever.co": "lever",
    "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse",
    "boards.eu.greenhouse.io": "greenhouse",
}
PORTALS = (
    "governmentjobs.com",
    "peopleadmin.com",
    "myworkdayjobs.com",
    "bamboohr.com",
    "applytojob.com",
    "workable.com",
    "smartrecruiters.com",
    "jobvite.com",
    "breezy.hr",
    "hireology.com",
    "rippling.com",
    "careerplug.com",
    "isolvedhire.com",
    "icims.com",
    "paylocity.com",
    "recruitee.com",
    "jobs.ashbyhq.com",
    "jobs.lever.co",
    "greenhouse.io",
)
BLOCKED = (
    "indeed.com",
    "linkedin.com",
    "glassdoor.com",
    "facebook.com",
    "x.com",
    "twitter.com",
    "youtube.com",
    "instagram.com",
    "ycombinator.com",
    "wellfound.com",
    "builtin.com",
    "github.com",
    "linktr.ee",
    "google.com",
)
HOST = re.compile(r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}")
SLUG = re.compile(r"[\w. +&-]{1,150}")
# The extra rotation applies only to non-NC website visits. Known feeds stay daily.
NATIONAL_DAILY = 3000


def belongs(host, domains):
    return any(host == d or host.endswith("." + d) for d in domains)


def service(host):
    """Group tenants for regional throttling, with exact domain boundaries."""
    return next((d for d in PORTALS if host == d or host.endswith("." + d)), host)


def valid(host):
    return bool(
        host
        and HOST.fullmatch(host)
        and not belongs(
            host,
            BLOCKED + ("local", "internal", "localhost", "test", "invalid", "example", "onion"),
        )
    )


@lru_cache(maxsize=50000)
def homepage(value):
    if not value or not isinstance(value, str):
        return
    value = value.strip()
    try:
        u = urlsplit(value if "://" in value else "https://" + value)
        if (
            u.scheme not in ("http", "https")
            or u.username is not None
            or u.port not in (None, 80, 443)
        ):
            return
        if not valid(u.hostname) or belongs(u.hostname, PORTALS):
            return
        return "https://" + u.hostname + "/"
    except ValueError:
        return


def places(value):
    # A bare state code such as OR only counts in a location field.
    for segment in re.split("[;|]", value or ""):
        text = segment.strip().upper()
        codes = list(STATE.finditer(text))
        for m in codes:
            if m.start() == 0 and len(codes) > 1:
                continue
            before = text[: m.start()].strip().split(",")[-1].strip()
            city = re.sub(r"^(?:\d+\s*[-:]\s*|REMOTE\s*[-:]\s*)", "", before)
            if not re.fullmatch(r"[A-Z .'-]{2,55}", city) or city in (
                "REMOTE",
                "UNITED STATES",
                "US",
                "USA",
            ):
                city = ""
            yield city.title(), CODES[m[1]]


def board(url):
    u = urlsplit(url)
    provider = ATS.get(u.hostname)
    if not provider:
        return
    slug = unquote(u.path.strip("/").split("/")[0])
    if slug == "embed":
        slug = parse_qs(u.query).get("for", [""])[0]
    if SLUG.fullmatch(slug) and slug not in (".", "..", "embed", "jobs"):
        return provider, slug


def outlet(url):
    """Keep a tenant's public listing page, never a generic multi-employer root."""
    u = urlsplit(url)
    h = u.hostname or ""
    if not valid(h) or u.scheme != "https" or u.username is not None or u.port not in (443, None):
        return
    b = board(url)
    if b:
        return b[0] + ":" + b[1]
    stem = "https://" + h
    for domain, path in (
        (".bamboohr.com", "/careers"),
        (".applytojob.com", "/apply"),
        (".breezy.hr", "/"),
        (".careerplug.com", "/jobs"),
        (".isolvedhire.com", "/jobs/"),
        (".recruitee.com", "/"),
    ):
        if h.endswith(domain):
            return stem + path
    tenant = u.path.strip("/").split("/")[0]
    if re.fullmatch(r"[\w-]{2,90}", tenant):
        if h in ("careers.hireology.com", "jobs.jobvite.com", "ats.rippling.com"):
            return stem + "/" + tenant
        if h == "jobs.smartrecruiters.com":
            return "https://careers.smartrecruiters.com/" + tenant
        if h == "apply.workable.com" and tenant != "j":
            return stem + "/" + tenant + "/"
    if h.endswith(".myworkdayjobs.com") and "/job/" in u.path:
        path = u.path.split("/job/")[0]
        if re.fullmatch(r"(?:/[\w.-]+){1,2}", path):
            return stem + path
    if h.startswith(("jobs.", "careers.")) and not belongs(h, PORTALS):
        return stem + "/"


def safe_link(base, href):
    if not href or len(href) > 1600 or re.search(r"[\x00-\x1f\\]", href):
        return
    try:
        u = urlsplit(urljoin(base, href.strip()))
        h = u.hostname
        if (
            u.scheme != "https"
            or not valid(h)
            or u.port not in (443, None)
            or u.username is not None
        ):
            return
        if re.search(
            r"login|sign[-_]?in|oauth|captcha|challenge|/apply(?:/now)?$|/register|\.pdf$",
            u.path,
            re.I,
        ):
            return
        if re.search("token|signature|password|api.key|session|redirect|returnurl", u.query, re.I):
            return
        root = urlsplit(base).hostname.removeprefix("www.")
        if not (h == root or h.endswith("." + root) or belongs(h, PORTALS)):
            return
        if belongs(h, ("governmentjobs.com",)):
            if h not in ("www.governmentjobs.com", "governmentjobs.com") or not re.fullmatch(
                r"/careers/[\w-]+(?:/jobs/\d+(?:/[\w%-]+)?)?/?", u.path, re.I
            ):
                return
        elif h.startswith("www.") and h[4:] in PORTALS:
            return
        if (
            belongs(h, PORTALS)
            and not u.path.strip("/")
            and not h.endswith((".breezy.hr", ".recruitee.com", ".peopleadmin.com"))
        ):
            return
        return u._replace(fragment="").geturl()
    except (ValueError, AttributeError):
        return


def detail_url(url):
    # JazzHR widgets append a referral to the same /apply/<id>/<title> link.
    u = urlsplit(url)
    if (
        u.hostname
        and u.hostname.endswith(".applytojob.com")
        and re.match(r"^/apply/[\w-]+/", u.path)
        and set(parse_qs(u.query, keep_blank_values=True)) == {"source"}
    ):
        return u._replace(query="").geturl()
    return url


def role_link(base, url, text):
    """A careers page can carry the whole site's navigation, including product catalogs."""
    path = urlsplit(url).path
    if re.search(
        r"/(?:product-category|products|programs|divisions)/", path, re.I
    ) and not re.search(r"/(?:jobs?|postings?|careers?|positions?)/", path, re.I):
        return False
    if not ROLE.search(text):
        return False
    if CAREERS.search(text) or belongs(urlsplit(url).hostname, PORTALS):
        return True
    if not CAREERS.search(base):
        return False
    return bool(
        re.search(
            r"\b(?:analyst|manager|engineer|developer|scientist|programmer|designer|owner|specialist|"
            r"associate|support|architect|consultant|coordinator|lead|director|success|scrum|"
            r"senior|junior|python|backend|back end|full stack|intern|strategist)\b",
            text,
            re.I,
        )
    )


def follow(base, links):
    """Extract boards first, then matching titles and public openings pages."""
    done = set()
    for href, caption in links:
        url = safe_link(base, href)
        if not url or url == base or url in done:
            continue
        done.add(url)
        b = board(url)
        if b:
            yield "board", b
            continue
        path = unquote(urlsplit(url).path).replace("-", " ").replace("_", " ")
        text = caption[:300] + " " + path
        if role_link(base, url, text):
            yield "detail", url
        elif CAREERS.search(caption) or (
            urlsplit(base).hostname != urlsplit(url).hostname
            and belongs(urlsplit(url).hostname, PORTALS)
        ):
            yield "page", url
        elif re.search(
            r"/(?:careers?|jobs?(?:\.aspx)?|employment|openings|positions|join-us|work-with-us|opportunities)/?$",
            urlsplit(url).path,
            re.I,
        ) or re.search(r"[?&](?:page|offset)=\d+", url):
            yield "page", url


def directory(name, raw):
    if name == "fdic":
        if len(raw["data"]) != int(raw["meta"]["total"]):
            raise ValueError("incomplete bank list")
        for r in raw["data"]:
            item = r["data"]
            state = item["STALP"]
            if state in STATES:
                yield item["NAME"], item["CITY"], state, homepage(item.get("WEBADDR"))
    elif name == "yc":
        for item in raw:
            loc = item.get("all_locations") or ""
            if not USA.search(loc) or item.get("status") == "Inactive":
                continue
            site = homepage(item.get("website"))
            for city, state in places(loc):
                yield item["name"], city, state, site


# No opening title, fit or applicant filter in the directory scan.
SQL = r"""SELECT company,company_website,location,
  CASE WHEN regexp_matches(coalesce(locations,''),'North Carolina|[," ]NC[," ]') THEN locations END,
  url
  FROM read_parquet(?) WHERE NOT coalesce(is_stale,false)
  AND (country_iso='US' OR regexp_matches(location,'North Carolina|, NC\b|United States'))
  AND try_cast(fetched_at AS TIMESTAMPTZ) BETWEEN ? AND ?
  AND company IS NOT NULL"""


def leads(db, path, now):
    cur = db.execute(SQL, [str(path), now - timedelta(hours=72), now + timedelta(minutes=10)])
    while rows := cur.fetchmany(500):
        for company, website, loc, extra, link in rows:
            if not website and not re.search(
                "^https://(?:careers?\\.|jobs\\.|job-boards\\.|boards\\.|apply\\.workable|ats\\.rippling|[^/]+\\.(?:bamboohr|applytojob|breezy|careerplug|isolvedhire|recruitee|myworkdayjobs)\\.)",
                link or "",
            ):
                continue
            try:
                target = outlet(link or "")
            except (ValueError, TypeError):
                target = None
            home = homepage(website)
            if not target and not home:
                continue
            areas = set(places(loc))
            if extra:
                try:
                    for label in json.loads(extra):
                        if isinstance(label, dict) and label.get("country_iso", "US") == "US":
                            areas.update(places(label.get("label")))
                except (ValueError, TypeError):
                    pass
            for city, state in areas or {("", "US")}:
                if target:
                    yield company, city, state, target
                if home:
                    yield company, city, state, home


class Index:
    def __init__(self, folder, day):
        self.db = sqlite3.connect(folder / "employers.sqlite3")
        self.day = day
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sites(source,employer,city,state,target,
                PRIMARY KEY(source,employer,city,state,target)) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS target_idx ON sites(target,state);
            CREATE TABLE IF NOT EXISTS visits(target PRIMARY KEY,day);
        """)

    def refresh(self, source, rows):
        # Replace one source atomically. A failed refresh retains the last successful list.
        with self.db:
            self.db.execute("DELETE FROM sites WHERE source=?", (source,))
            n = 0
            for name, city, state, target in rows:
                if not target or not name:
                    continue
                n += self.db.execute(
                    "INSERT OR IGNORE INTO sites VALUES(?,?,?,?,?)",
                    (source, name[:200], (city or "")[:75], state, target),
                ).rowcount
            if not n and source in DIRECTORIES:
                raise ValueError("empty directory")
            return n

    def plan(self, limit=NATIONAL_DAILY):
        # Pick a real city/state pair per endpoint. NC leads always win.
        sql = """SELECT target,employer,city,state,source FROM sites INDEXED BY target_idx ORDER BY target"""
        visited = dict(self.db.execute("SELECT target,day FROM visits"))
        chosen = {}
        for target, company, city, state, source in self.db.execute(sql):
            score = (state == "NC", bool(city), state != "US")
            if target not in chosen or score > chosen[target][0]:
                chosen[target] = (score, company, city, state, source)
        groups = defaultdict(list)
        full = []
        for target, (_, company, city, state, source) in chosen.items():
            seen = visited.get(target, "")
            seed = dict(company=company, city=city, state=state, directory=source, nc=state == "NC")
            if state == "NC" or not target.startswith("https://"):
                full.append((target, seed))
            else:
                groups[state].append(
                    (seen, sha256((city + target).encode()).hexdigest(), target, seed)
                )
        # Least recently attempted first, with a round robin over states.
        by_state = [sorted(g, reverse=True) for k, g in sorted(groups.items())]
        national = []
        while by_state and len(national) < limit:
            for group in by_state:
                if group and len(national) < limit:
                    _, _, target, seed = group.pop()
                    national.append((target, seed))
            by_state = [g for g in by_state if g]
        return sorted(full, key=lambda row: not row[1]["nc"]) + national

    def mark(self, targets):
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO visits VALUES(?,?)", ((t, self.day) for t in targets)
            )
