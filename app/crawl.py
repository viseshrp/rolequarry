"""Public employer feed normalization. No browser, credential or application submission."""

import runlog
import hashlib
import html
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import product
import research_screen
from ats_scrapers.scrapers.ashby import AshbyScraper
from ats_scrapers.scrapers.greenhouse import GreenhouseScraper
from ats_scrapers.scrapers.lever import LeverScraper
from dates import deadline
from role_scope import EXCLUDED, active, calendar_day, developer
from storage import key

providers = {
    "greenhouse": (
        GreenhouseScraper,
        "https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true",
    ),
    "ashby": (
        AshbyScraper,
        "https://api.ashbyhq.com/posting-api/job-board/{}?includeCompensation=true",
    ),
    "lever": (LeverScraper, "https://api.lever.co/v0/postings/{}?mode=json"),
}
nc = re.compile(
    r"\b(NC|North Carolina|Research Triangle Park|Charlotte(?! Amalie)|Raleigh|Cary|Morrisville|Durham(?!, NH)|Greensboro|Winston.Salem|Asheville|Chapel Hill|Mooresville|Huntersville|Hickory|Kannapolis|Gastonia|High Point|Apex|Holly Springs|Wake Forest|Fort Bragg|Fort Liberty|Wilmington,? NC|Fayetteville,? NC)\b",
    re.I,
)
us = re.compile(r"\b(US|USA|U\.S\.?|United States(?: of America)?)\b", re.I)
remote = re.compile(r"\b(remote|work (?:from|at) home|telecommut\w*)\b", re.I)
skip = re.compile(
    r"\b(intern(ship)?|summer|students?|new grad|commission.only|general application|talent (?:pool|community)|future opportunities|forward.deployed|solutions? engineer|sales engineer|account executive|outside sales|principal investigator)\b",
    re.I,
)


def match(title, body):
    if skip.search(title) or EXCLUDED.search(title):
        return
    if developer(title, body):
        yield "developer", "Engineering"
    if re.search(
        r"\b(business (?:systems? |process |data |operations? |intelligence |technology |solutions? )?analyst|(?:systems?|process|functional|requirements?|operations?|reporting|implementation|product|business analysis|data) analyst|business analysis|product owner|technical business analyst|business process consultant|business systems? consultant|applications? analyst|UAT analyst|ERP analyst|salesforce analyst)\b",
        title,
        re.I,
    ):
        yield "product", "Business analyst"
    elif re.search(
        r"\b(client (?:services?|relations|delivery|experience|success|operations|engagement|onboarding|support|implementation)|customer (?:success|onboarding|implementation|experience|operations)|implementation (?:consultant|manager|specialist|coordinator|analyst|lead|project manager)|onboarding (?:manager|specialist)|customer project manager|client project manager|technical account manager|partner success|customer enablement|customer education|engagement manager|customer outcomes|implementation project manager)\b",
        title,
        re.I,
    ):
        yield "product", "Client roles"


def clean(s):
    for _ in range(2):
        if re.search(r"&lt;/?(?:p|div|li|br|span|h[1-6]|strong)\b", s, re.I):
            s = html.unescape(s)
    s = re.sub(r"(?i)</?(?:p|div|li|br|tr|h[1-6])\b[^>]*>", "\n", s)
    return html.unescape(re.sub(r"</?[A-Za-z][^>]{0,500}>", "", s)).strip()


def make(p, slug, parser, r, url, stamp, day):
    if r.get("isListed") is False:
        return runlog.screen({"source": p}, "unlisted")
    title = r.get("text" if p == "lever" else "title") or ""
    if not title or skip.search(title):
        return runlog.screen({"source": p}, "excluded title" if title else "missing title")
    if p == "lever":
        cat = r.get("categories") or {}
        parts = [cat.get("location"), *(cat.get("allLocations") or []), r.get("country")]
        body = [r.get("openingPlain"), r.get("descriptionPlain") or clean(r.get("description", ""))]
        for v in r.get("lists", []):
            body.extend([v.get("text"), clean(v.get("content", ""))])
        body.extend(
            [
                r.get("additionalPlain") or clean(r.get("additional", "")),
                r.get("salaryDescriptionPlain"),
            ]
        )
        desc = "\n\n".join(dict.fromkeys(v.strip() for v in body if v and v.strip()))
        pub = (
            datetime.fromtimestamp(r["createdAt"] / 1000, timezone.utc).isoformat()
            if r.get("createdAt")
            else ""
        )
    elif p == "ashby":
        parts = [r.get("location")]
        for v in [r] + (r.get("secondaryLocations") or []):
            if not isinstance(v, dict):
                continue
            a = (v.get("address") or {}).get("postalAddress") or {}
            parts.extend(
                [
                    v.get("location"),
                    ", ".join(
                        a[k]
                        for k in ("addressLocality", "addressRegion", "addressCountry")
                        if a.get(k)
                    ),
                ]
            )
        desc = (r.get("descriptionPlain") or clean(r.get("descriptionHtml", ""))).strip()
        pub = r.get("publishedAt", "")
    else:
        parts = [(r.get("location") or {}).get("name")]
        desc = clean(r.get("content") or "")
        pub = r.get("first_published", "")
    loc = " | ".join(dict.fromkeys(x for x in parts if isinstance(x, str) and x))
    wp = str(r.get("workplaceType") or ("remote" if r.get("isRemote") else ""))
    scope = geography(loc, wp, title)
    if not scope:
        return runlog.screen({"source": p}, "out of scope location" if loc else "missing location")
    if (
        len(desc) < 750
        or desc.endswith(("...", "…"))
        or re.search(
            r"no longer accepting applications|position (?:has been filled|is closed)|posting has expired|evergreen posting",
            desc,
            re.I,
        )
    ):
        return runlog.screen(
            {"source": p},
            "short description"
            if len(desc) < 750
            else "truncated description"
            if desc.endswith(("...", "…"))
            else "closed or evergreen",
        )
    matches = list(eligible(title, desc, scope))
    if not matches:
        return runlog.screen({"source": p}, "no profile match")
    job = parser._parse_job(r.copy()).model_dump(mode="json")
    link = job["url"]
    k = key(link)
    expiry = str(r.get("expiresAt") or r.get("deadline") or job.get("application_deadline") or "")
    written = deadline(desc)
    today = datetime.fromisoformat(stamp).astimezone(ZoneInfo("America/New_York")).date()
    if written and (not calendar_day(expiry) or calendar_day(written) < calendar_day(expiry)):
        expiry = written
    if not active(pub, expiry, today):
        return runlog.screen({"source": p}, runlog.date_failure(pub, expiry, today, calendar_day))
    runlog.screen({"source": p}, "accepted")
    for person, role in matches:
        yield (
            person,
            dict(
                record="D-" + day.replace("-", "") + "-" + k[:14],
                source=p,
                company=r.get("company_name") or job.get("company") or slug,
                title=title,
                location=loc,
                scope=scope,
                category=role,
                verification="Employer",
                checked_utc=stamp,
                posting_url=link,
                source_request=url,
                source_id=p + ":" + slug + ":" + str(job["ats_id"]),
                published=pub or "",
                deadline_or_feed_expiry=expiry,
                full_description=desc,
                word_count=len(desc.split()),
                description_sha256=hashlib.sha256(desc.encode()).hexdigest(),
                raw_record=r,
                source_fields=job,
                arrangement=wp,
                nc_check="Review attendance, hiring states and application dates. Eligibility has not been confirmed.",
            ),
        )


def geography(loc, wp, title):
    if nc.search(loc) and not re.search(
        r"Port Charlotte|Charlotte County|Durham,? (UK|England|ON|NH)|Cary, IL|Morrisville, (VT|PA)",
        loc,
        re.I,
    ):
        return "North Carolina"
    if us.search(loc + " " + title) or re.search(
        r",\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY)\b",
        loc,
    ):
        return "US remote" if remote.search(loc + " " + wp + " " + title) else "Other US locations"


def eligible(title, desc, scope):
    if re.search(
        r"\b(?:US citizenship (?:is )?required|must be (?:a )?U\.?S\.? citizen|active (?:secret|top secret) clearance)\b",
        desc,
        re.I,
    ):
        return
    assigned = False
    for person, role in match(title, desc):
        if person == "developer" and scope == "Other US locations":
            if not re.search(r"\b(?:python|django|fastapi|flask|pyqt)\b", desc, re.I):
                continue
            if (
                sum(
                    bool(re.search(x, desc, re.I))
                    for x in (
                        "django|fastapi|flask",
                        "kubernetes|docker",
                        "terraform|CI/CD",
                        "microservices|RESTful|APIs",
                        "distributed systems|observability",
                        "LLMs?|machine learning|agentic",
                        "Qt|simulation",
                        "React|TypeScript",
                    )
                )
                < 3
            ):
                continue
        if role == "Business analyst" and not re.search(
            r"requirements|user stor(y|ies)|workshops?|acceptance (?:testing|criteria)|process (?:maps?|improvement|flows?)|\bUAT\b|business analysis",
            desc,
            re.I,
        ):
            continue
        if person == "product":
            assigned = True
        yield person, role
    if not assigned and not skip.search(title) and not EXCLUDED.search(title):
        if product.assess(title, desc, scope):
            yield "product", product.CATEGORY
        elif family := research_screen.additional(title, desc, scope):
            yield "product", family
