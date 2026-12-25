"""Normalize public job details exported manually from job boards."""

import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import product
import role_scope
import storage

BOARDS = {"LinkedIn": "linkedin.com", "Glassdoor": "glassdoor.com", "Indeed": "indeed.com"}


def absolute(value):
    value = str(value or "").strip()
    parsed = role_scope.calendar_day(value)
    if parsed:
        return parsed
    for fmt in ("%m/%d/%Y", "%d %b %Y", "%d %B %Y", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass


AGE = re.compile(
    r"(?:(?:re)?posted\s+)?(\d+)\s*(minute|hour|day|week|month|year|min|hr|wk|mo|d|h|w)s?(?: ago)?",
    re.I,
)
NC = re.compile(
    r"\b(?:North Carolina|NC|Charlotte|Raleigh|Durham|Mooresville|Greensboro|Asheville|Cary|Winston.Salem|Research Triangle Park|Chapel Hill|Morrisville|Wilmington, NC)\b",
    re.I,
)
CLOSED = re.compile(
    r"no longer accepting applications|position (?:has been filled|is closed)|posting has expired|job expired|no longer available for applications",
    re.I,
)
US_METRO = re.compile(
    r"^(?:San Francisco Bay Area|Greater Seattle Area|New York City Metropolitan Area|"
    r"Dallas-Fort Worth Metroplex|Greater Tampa Bay Area|Greater Chicago Area|"
    r"Kansas City Metropolitan Area|Greater Houston|"
    r"Austin, Texas Metropolitan Area)(?: \((?:Remote|Hybrid|On-site)\))?$",
    re.I,
)


def date_label(value, checked):
    value = (value or "").strip()
    posted = absolute(value)
    if posted:
        return posted.isoformat()
    stamp = datetime.fromisoformat(checked.replace("Z", "+00:00")).astimezone(role_scope.EASTERN)
    if value.lower() in ("today", "just posted", "posted today"):
        return stamp.date().isoformat()
    if value.lower() in ("yesterday", "posted yesterday"):
        return (stamp.date() - timedelta(days=1)).isoformat()
    m = AGE.fullmatch(value)
    if not m:
        return ""
    n = int(m[1])
    if n > 10000:
        return ""
    unit = m[2].lower()
    if unit.startswith("h"):
        delta = timedelta(hours=n)
    elif unit in ("min", "minute"):
        delta = timedelta(minutes=n)
    elif unit.startswith("w"):
        delta = timedelta(days=n * 7)
    elif unit.startswith("mo"):
        delta = timedelta(days=n * 31)
    elif unit == "year":
        delta = timedelta(days=n * 365)
    else:
        delta = timedelta(days=n)
    return (stamp - delta).date().isoformat()


def prepare(item, pm_only=True):
    site = item["source"]
    u = urlsplit(item["url"])
    domain = BOARDS[site]
    if (
        u.scheme != "https"
        or u.hostname not in (domain, "www." + domain)
        or u.username is not None
        or u.port
        or u.fragment
    ):
        return "bad link", None
    if site == "Indeed" and (
        u.path != "/viewjob"
        or not re.fullmatch("jk=[a-f0-9]{16}", u.query)
        or item["raw"].get("id") != u.query[3:]
    ):
        return "bad link", None
    if re.search(r"(?:token|password|credential|signature)=", u.query, re.I):
        return "bad link", None
    key = storage.key(item["url"])
    body = item["description"].strip()
    title = item["title"]
    if not body or len(body) < 750 or len(body.split()) < 110 or body.endswith(("...", "…")):
        return "short or partial", None
    if CLOSED.search(body) or re.search(
        "no longer accepting applications", item["raw"].get("header", ""), re.I
    ):
        return "closed", None
    if role_scope.EXCLUDED.search(title) or re.search(
        r"\b(?:internship|intern|new grad|students?)\b", title, re.I
    ):
        return "excluded title", None
    location = item["location"]
    header = item["raw"].get("header", "")
    remote = bool(re.search(r"\bremote\b", location + " " + header, re.I))
    search = urlsplit(item["raw"].get("searchUrl") or item["url"])
    if (
        search.scheme != "https"
        or search.hostname not in (domain, "www." + domain)
        or search.username is not None
        or search.port
    ):
        return "bad search", None
    remote_us = (
        site == "Glassdoor"
        and search.hostname in ("www.glassdoor.com", "glassdoor.com")
        and search.path.lower().startswith("/job/remote-us-")
    )
    if (
        NC.search(location) or location.startswith("New Bern-Morehead City Area")
    ) and not re.search(
        r"Port Charlotte|Charlotte County|Durham, (?:UK|NH|ON)|Cary, IL|Morrisville, (?:VT|PA)",
        location,
        re.I,
    ):
        scope = "North Carolina"
    elif (
        US_METRO.fullmatch(location)
        or re.search(r"\b(?:United States|US|USA)\b", location, re.I)
        or re.search(r",\s*[A-Z]{2}\b", location)
    ):
        scope = "US remote" if remote else "Other US locations"
    elif location.strip().lower() == "remote" and (
        remote_us or re.search(r"\b(?:United States|US|USA|U\.S)\b", header + " " + body, re.I)
    ):
        scope = "US remote"
    else:
        return "verify geography", None
    review = product.assess(title, body, scope)
    if pm_only and not review:
        return "outside product screen", None
    checked = item["checked_utc"]
    pub = date_label(item.get("published"), checked)
    supplied = absolute(item.get("expiry"))
    text = role_scope.deadline(body)
    closing = min((d for d in (text, supplied.isoformat() if supplied else "") if d), default="")
    status = "active" if role_scope.active(pub, closing) else "archive"
    keep = {
        "keywords",
        "geoId",
        "start",
        "currentJobId",
        "fromAge",
        "location",
        "f_WT",
        "f_TPR",
        "jl",
        "q",
        "l",
        "fromage",
        "jk",
    }
    search = search._replace(
        query=urlencode([(k, v) for k, v in parse_qsl(search.query) if k in keep]), fragment=""
    ).geturl()
    item = dict(item, raw=dict(item["raw"], searchUrl=search))
    estimate = bool(pub and not absolute(item.get("published")))
    if estimate:
        pub += " (estimated from " + item["published"] + ")"
    record = dict(
        source=site,
        source_request=search,
        source_id=site + ":" + key,
        title=title,
        company=item["company"],
        category=product.CATEGORY if pm_only else "",
        verification="Job board",
        posting_url=item["url"],
        scope=scope,
        location=location,
        full_description=body,
        description_sha256=hashlib.sha256(body.encode()).hexdigest(),
        word_count=len(body.split()),
        raw_record=item,
        checked_utc=checked,
        published=pub,
        deadline_or_feed_expiry=closing,
        source_fields=dict(posted_as_displayed=item.get("published") or "", estimated=estimate),
        arrangement="remote" if remote else "",
        nc_check="Confirm location, attendance and hiring eligibility.",
    )
    if review:
        record.update(product_review=review, nc_check=review["check"])
    return status, record


def scan(folder, pm_only=True):
    counts = Counter()
    records = {}
    for source in map(str.lower, BOARDS):
        path = folder / (source + ".jsonl")
        if not path.is_file():
            continue
        # An employer description may contain U+2028 or U+2029 inside a JSON string.
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                item = json.loads(line)
                if item["source"].lower() != source:
                    raise ValueError("mixed board input")
                status, row = prepare(item, pm_only)
                counts[source + " " + status] += 1
                if row:
                    k = storage.key(row["posting_url"])
                    if k not in records or status == "active":
                        records[k] = row
    return counts, records


if __name__ == "__main__":
    import argparse
    import os

    os.umask(0o077)
    cli = argparse.ArgumentParser(
        description="Normalize complete Mac board captures for the shared role screen"
    )
    cli.add_argument("folder", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    counts, rows = scan(args.folder, pm_only=False)
    if not rows:
        raise ValueError("no complete descriptions")
    with args.output.open("x") as out:
        for r in rows.values():
            out.write(storage.packed(r) + "\n")
    print(dict(counts))
