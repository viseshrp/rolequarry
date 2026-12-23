"""Normalize public directory data without confusing it with employer confirmation."""

import runlog
import gzip
import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit
from feed_http import urlopen
from zoneinfo import ZoneInfo

import crawl
from dates import deadline
from role_scope import active, calendar_day
from storage import key


def stamp():
    return datetime.now(timezone.utc).isoformat()


def iso(x):
    if isinstance(x, (int, float)):
        return datetime.fromtimestamp(x / 1000 if x > 1e11 else x, timezone.utc).isoformat()
    return str(x or "")


def public(url):
    u = urlsplit(url)
    host = u.hostname
    return (
        u.scheme == "https"
        and host
        and "." in host
        and not u.username
        and not u.password
        and u.port in (443, None)
        and not re.search(r"(^|\.)(linkedin|glassdoor|indeed)\.[a-z.]+$", host)
        and not re.search(r"(?i)(access_token|signature|password|api_key)=", u.query)
    )


def identify(url):
    u = urlsplit(url)
    kind = {
        "jobs.ashbyhq.com": "ashby",
        "jobs.lever.co": "lever",
        "boards.greenhouse.io": "greenhouse",
        "job-boards.greenhouse.io": "greenhouse",
    }.get(u.hostname)
    slug = unquote(u.path.strip("/").split("/")[0])
    if kind and slug and slug != "embed":
        return kind, slug


def jobdata(add, report, quick):
    base = "https://huggingface.co"
    repo = "jobdatalabs/ats-job-postings"
    try:
        with urlopen(base + "/api/datasets/" + repo, timeout=25) as res:
            meta = json.loads(res.read(2000000))
        paths = [
            s["rfilename"]
            for s in meta["siblings"]
            if re.fullmatch(r"data/train-\d+.jsonl.gz", s["rfilename"])
        ]
        if not paths or not re.fullmatch("[a-f0-9]{40}", meta["sha"]):
            raise ValueError()
    except Exception as e:
        runlog.event(
            "exception",
            "dataset manifest",
            url=base + "/api/datasets/" + repo,
            source="jobdatalabs",
            exc=e,
        )
        report(dict(p="jobdatalabs", status=type(e).__name__))
        return
    for path in paths[:1] if quick else paths:
        try:
            n = 0
            url = f"{base}/datasets/{repo}/resolve/{meta['sha']}/{path}"
            with urlopen(url, timeout=45) as res, gzip.GzipFile(fileobj=res) as f:
                for line in f:
                    if f.tell() > 250000000:
                        raise ValueError("oversize shard")
                    j = json.loads(line)
                    if j.get("ats") not in crawl.providers:
                        continue
                    loc = j.get("location") or ""
                    if crawl.EXCLUDED.search(j.get("title") or ""):
                        continue
                    if not crawl.nc.search(loc) and not (
                        crawl.us.search(loc)
                        and re.search(
                            "engineer|developer|analyst|implementation|customer|client|onboarding|technical lead|product",
                            j.get("title") or "",
                            re.I,
                        )
                    ):
                        continue
                    add(j["ats"], j["board"], bool(crawl.nc.search(loc)))
                    n += 1
            report(dict(p="jobdatalabs", slug=path, status="ok", leads=n))
        except Exception as e:
            runlog.event(
                "exception", "dataset shard", url=url, source="jobdatalabs", exc=e, leads=n
            )
            report(
                dict(p="jobdatalabs", slug=path, status=str(getattr(e, "code", type(e).__name__)))
            )
            if getattr(e, "code", 0) in (403, 429):
                break


def board_item(provider, r, url):
    title = r.get("jobTitle") or r.get("title") or r.get("position")
    link = r.get("applicationLink") or r.get("url") or r.get("link") or r.get("guid")
    if not title or not link:
        return runlog.screen({"source": provider}, "missing title" if not title else "missing URL")
    company = (
        r.get("companyName") or r.get("company") or (r.get("hiringOrganization") or {}).get("name")
    )
    loc = (
        r.get("jobGeo")
        or r.get("location")
        or r.get("candidate_required_location")
        or ", ".join(r.get("locationRestrictions") or [])
    )
    if provider == "yubhub":
        from details import _address, _many

        loc = " | ".join(
            map(
                _address,
                _many(r.get("jobLocation")) + _many(r.get("applicantLocationRequirements")),
            )
        )
    published = (
        r.get("pubDate") or r.get("datePosted") or r.get("date") or r.get("publication_date")
    )
    if provider == "remotive":
        from details import _date

        if urlsplit(link).hostname not in ("remotive.com", "www.remotive.com"):
            return
        published = _date(published)
    return dict(
        source=provider,
        company=company,
        title=title,
        location=loc,
        description=crawl.clean(r.get("jobDescription") or r.get("description") or ""),
        url=link,
        raw=r,
        published=published,
        expiry=r.get("expiryDate") or r.get("validThrough"),
        request=url,
        remote=provider != "yubhub" or r.get("jobLocationType") == "TELECOMMUTE",
    )


def closing(j):
    return min(
        (d for d in (iso(j.get("expiry")), deadline(j["description"])) if calendar_day(d)),
        key=calendar_day,
        default="",
    )


def normalize(j, verified=False):
    title = j["title"]
    loc = j["location"]
    link = j["url"]
    if not title or not loc or not j["company"] or not link:
        return runlog.screen(
            j,
            "missing title"
            if not title
            else "missing location"
            if not loc
            else "missing employer"
            if not j["company"]
            else "missing URL",
        )
    if not public(link):
        return runlog.screen(j, "unsafe URL")
    if crawl.skip.search(title):
        return runlog.screen(j, "excluded title")
    wp = "remote" if j.get("remote") else ""
    scope = crawl.geography(loc, wp, title)
    if not scope:
        return runlog.screen(j, "out of scope location")
    desc = j["description"].strip()
    if not desc or len(desc) < 750:
        return runlog.screen(j, "short description")
    rows = list(crawl.eligible(title, desc, scope))
    if not rows:
        return runlog.screen(j, "no profile match")
    if re.search(r"<(?:p|div|br|li|ul|h\d)\b", desc, re.I):
        desc = crawl.clean(desc)
    if len(desc) < 1100 or len(desc.split()) < 160 or desc.endswith(("...", "…")):
        return runlog.screen(
            j, "truncated description" if desc.endswith(("...", "…")) else "short description"
        )
    if re.search(
        r"no longer accepting applications|position (?:has been filled|is closed)|posting has expired|evergreen posting",
        desc,
        re.I,
    ):
        return runlog.screen(j, "closed or evergreen")
    now = datetime.now(ZoneInfo("America/New_York"))
    pub = iso(j.get("published"))
    expiry = closing(j)
    if not active(pub, expiry, now.date()):
        return runlog.screen(j, runlog.date_failure(pub, expiry, now.date(), calendar_day))
    k = key(link)
    runlog.screen(j, "accepted")
    for person, category in rows:
        yield (
            person,
            dict(
                source=j["source"],
                company=j["company"],
                title=title,
                location=loc,
                scope=scope,
                category=category,
                verification="Employer" if verified else "Job board",
                checked_utc=stamp(),
                posting_url=link,
                source_request=j["request"],
                source_id=j["source"] + ":" + k,
                published=pub,
                deadline_or_feed_expiry=expiry,
                full_description=desc,
                word_count=len(desc.split()),
                description_sha256=hashlib.sha256(desc.encode()).hexdigest(),
                raw_record=j["raw"],
                source_fields=dict(remote=j.get("remote"), location=loc),
                arrangement=wp,
                nc_check="Confirm attendance, hiring states, eligibility, deadlines and current availability.",
            ),
        )
