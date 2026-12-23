"""Recover archived captures offline. No network lookups or execution of page scripts."""

import csv
import gzip
import hashlib
from html.parser import HTMLParser
import json
import re
import shutil
from urllib.parse import urlsplit, parse_qs

import details
import lake_index as lake


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024**2), b""):
            h.update(chunk)
    return h.hexdigest()


def line(out, row):
    print(json.dumps(row, ensure_ascii=False, allow_nan=False, default=str), file=out)


def public_url(url):
    if not isinstance(url, str) or any(c.isspace() or ord(c) < 32 for c in url) or "\\" in url:
        return False
    try:
        u = urlsplit(url)
        return bool(
            u.scheme == "https"
            and u.hostname
            and "." in u.hostname
            and u.username is None
            and u.port in (None, 443)
            and not re.search(r"(?:token|signature|password|api[_-]?key|credential)=", url, re.I)
        )
    except ValueError:
        return False


def platform_id(url):
    """Only an explicit provider ID may join variant links in the recovery register."""
    if not public_url(url):
        return ""
    parts = urlsplit(url)
    host = parts.hostname.lower().removeprefix("www.")
    query = parse_qs(parts.query)
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        m = re.search(r"/jobs/view/(?:[^/]*-)?(\d{8,15})/?$", parts.path)
        if m:
            return "linkedin/" + m[1]
    for site, key in (("glassdoor.com", "jl"), ("indeed.com", "jk")):
        if host == site or host.endswith("." + site):
            values = query.get(key, [])
            if len(values) == 1 and re.fullmatch(r"[a-zA-Z0-9_-]{6,64}", values[0]):
                return site.split(".")[0] + "/" + values[0]
    return ""


class Schema(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.current = None
        self.canonical = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if (
            tag == "script"
            and (a.get("type") or "").lower().split(";")[0].strip() == "application/ld+json"
        ):
            self.current = []
        if tag == "link" and a.get("rel") == "canonical" and public_url(a.get("href")):
            self.canonical = a["href"]

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.current is not None:
            self.scripts.append("".join(self.current))
            self.current = None


def parse_html(text):
    doc = Schema()
    doc.feed(text)
    doc.close()
    found = []
    for data in doc.scripts:
        try:
            obj = json.loads(data.strip().rstrip(";"))
        except ValueError:
            continue
        found.extend(details._schema_nodes(obj))
    for job in found:
        if len(found) == 1 and doc.canonical and not job.get("url"):
            job = {**job, "url": doc.canonical}
        yield job


def rows(obj):
    if isinstance(obj, list):
        yield from obj
    elif isinstance(obj, dict):
        for name in (
            "jobs",
            "jobPostings",
            "results",
            "items",
            "postings",
            "data",
            "@graph",
            "content",
            "records",
        ):
            if isinstance(obj.get(name), list):
                yield from obj[name]
                return
        if isinstance(obj.get("jobPostingInfo"), dict):
            yield {**obj, **obj["jobPostingInfo"]}
        else:
            yield obj
    else:
        raise ValueError("Unsupported source record")


def read(path, suffixes):
    kind = suffixes[-1].lower()
    if kind == ".parquet":
        import duckdb

        with duckdb.connect(
            config={
                "autoinstall_known_extensions": False,
                "autoload_known_extensions": False,
                "threads": 1,
            }
        ) as db:
            cur = db.execute("SELECT * FROM read_parquet(?)", [str(path)])
            names = [r[0] for r in cur.description]
            while block := cur.fetchmany(100):
                for record in block:
                    yield dict(zip(names, record))
        return
    compressed = kind == ".gz"
    if compressed and len(suffixes) > 1:
        kind = suffixes[-2].lower()
    with (gzip.open if compressed else open)(
        path, "rt", encoding="utf-8-sig", newline=""
    ) as stream:
        if kind == ".csv":
            yield from csv.DictReader(stream)
        elif kind in (".jsonl", ".ndjson", ".gz") or compressed and kind != ".json":
            for text in stream:
                if text.strip():
                    yield from rows(json.loads(text))
        else:
            text = stream.read()
            if text.lstrip().startswith("<"):
                yield from parse_html(text)
            else:
                yield from rows(json.loads(text))


def normalize(raw, ref):
    """A snippet, review, source file or search card never supplies a full posting."""
    if not isinstance(raw, dict):
        return
    field = lake.field
    url = field(
        raw,
        "posting_url",
        "url",
        "job_url",
        "jobUrl",
        "absolute_url",
        "hostedUrl",
        "applyUrl",
        "externalUrl",
        "job_link",
        "link",
        "applicationLink",
        "canonicalModelUrl",
        "apply_url",
        "jobPostingUrl",
    )
    title = field(raw, "title", "jobTitle", "job_title", "position", "role", "text")
    if not title or not public_url(url):
        return
    name = field(
        raw,
        "company",
        "companyName",
        "company_name",
        "employer",
        "hiringOrganization",
        "organization",
    )
    loc = (
        raw.get("jobLocation")
        or raw.get("location")
        or raw.get("locationsText")
        or raw.get("locations")
    )
    if not loc and isinstance(raw.get("categories"), dict):
        loc = raw["categories"].get("location")
    if isinstance(loc, list):
        loc = " | ".join(details._address(x) for x in loc)
    else:
        loc = details._address(loc)
    description = field(
        raw,
        "full_description",
        "descriptionPlain",
        "description",
        "descriptionText",
        "descriptionHtml",
        "description_plain",
        "jobDescription",
        "body",
        "content",
    )
    audit = raw.get("audit")
    if not isinstance(audit, dict):
        audit = {}
    normalized = " ".join(description.split()).casefold()
    digest = hashlib.sha256(normalized.encode()).hexdigest()
    original = hashlib.sha256(description.encode()).hexdigest()
    if (
        audit.get("normalized_description_sha256")
        and audit["normalized_description_sha256"] != digest
    ):
        raise ValueError("Historical normalized description checksum mismatch")
    if (
        raw.get("full_description")
        and raw.get("description_sha256")
        and raw["description_sha256"] != original
    ):
        raise ValueError("Historical description checksum mismatch")
    body = description if raw.get("full_description") else details._plain(description)
    card = field(raw, "card", "snippet", "summary", "excerpt")
    partial = (
        str(raw.get("kind", "")).lower() in ("card", "review", "snippet", "document")
        or raw.get("has_body") == 0
    )
    partial = (
        partial
        or not body.strip()
        or body.rstrip().endswith(("...", "…"))
        or bool(raw.get("partial"))
    )
    missing = [
        key
        for key, v in (("company", name), ("location", loc), ("description", body))
        if not v.strip()
    ]
    if partial and "description" not in missing:
        missing.append("complete description")
    provider_id = platform_id(url)
    posting = field(raw, "posting") or lake.identity(
        url, ref["sha256"] + "/" + str(ref["position"])
    )
    entry = dict(
        title=title,
        company=name,
        location=loc,
        posting_url=url,
        posting=posting,
        kind="Card" if partial else "Description",
        source=field(raw, "source", "provider", "ats_type", "platform") or "Recovery",
        published=field(
            raw, "published", "posted", "posted_at", "datePosted", "date_posted", "postedDate"
        ),
        expiry=field(
            raw,
            "expiry",
            "expires",
            "deadline_or_feed_expiry",
            "application_deadline",
            "validThrough",
        ),
        checked=field(raw, "checked", "checked_utc", "fetched_at", "last_seen", "run_at"),
        category=field(raw, "category", "family"),
        scope=field(raw, "geography", "scope", "geo"),
        missing_fields=missing,
        normalized_description_sha256=digest if body else "",
        recovery=ref,
        platform_id=provider_id,
        raw_record=raw,
    )
    if partial:
        entry["card"] = card or body
    else:
        entry["full_description"] = body
    return entry


def recover(files, out):
    """Copy each input once, keep every variant and separately index exact matches."""
    raw = out / "inputs"
    raw.mkdir()
    counts = dict(files=0, rows=0, cards=0, descriptions=0, unmatched=0, repeated=0)
    seen = set()
    with (
        (out / "records.jsonl").open("x", encoding="utf8") as jobs,
        (out / "register.jsonl").open("x", encoding="utf8") as register,
    ):
        for number, file in enumerate(files, 1):
            if file.is_symlink() or not file.is_file():
                raise ValueError("A regular capture file is required")
            captured = raw / f"{number:05}.bin"
            shutil.copyfile(file, captured)
            digest = sha(captured)
            if digest != sha(file):
                raise ValueError("Capture changed during copy")
            counts["files"] += 1
            ref = dict(sha256=digest, file=file.name, copy=captured.relative_to(out).as_posix())
            n = 0
            for n, obj in enumerate(read(captured, file.suffixes or [""]), 1):
                counts["rows"] += 1
                where = dict(ref, position=n)
                item = normalize(obj, where)
                if not item:
                    line(register, {**where, "status": "unmatched"})
                    counts["unmatched"] += 1
                    continue
                key = item["platform_id"] or item["posting"]
                counts["repeated"] += int(key in seen)
                seen.add(key)
                counts["incomplete"] = counts.get("incomplete", 0) + int(
                    bool(item["missing_fields"])
                )
                line(jobs, item)
                line(
                    register,
                    {
                        **where,
                        "identity": key,
                        "status": item["kind"],
                        "url": item["posting_url"],
                        "missing": item["missing_fields"],
                        "description_sha256": item["normalized_description_sha256"],
                    },
                )
                counts["cards" if item["kind"] == "Card" else "descriptions"] += 1
            if not n:
                line(register, {**ref, "status": "empty or no job schema"})
    return counts
