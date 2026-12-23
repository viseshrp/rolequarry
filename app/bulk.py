"""Stream fresh US discovery leads from the live Stapply platform manifest."""

import runlog
import hashlib
import json
import math
import re
import shutil
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.request import Request
from zoneinfo import ZoneInfo

BASE = "https://storage.stapply.ai/jobs/v1/"
MANIFEST = BASE + "manifest.json"
CACHE_LIMIT = 8 * 1024**3
MAX_FILE = 2 * 1024**3
EASTERN = ZoneInfo("America/New_York")
# Large employers with NC campuses and the original NC discovery providers first.
PRIORITY = "workday builtin greenhouse ashby lever smartrecruiters oracle phenom icims successfactors talentbrew eightfold adp dayforce rippling workable".split()
TITLE = (
    r"(?i)\b(engineer\w*|developers?|programmers?|sre|architects?|mlops|"
    r"software|python|full.stack|backend|front.end|technical lead|tech lead|"
    r"analysts?|analysis|requirements?|product owners?|PM|business|systems?|"
    r"clients?|customer|accounts?|partner|onboarding|implementation\w*|"
    r"enablement|adoption|engagement|consult\w*|product|delivery|uat)\b"
)
US = (
    r'(?i)\b(united states|us|usa|u\.s\.a?|"country_iso"\s*:\s*"US|'
    r"north[ -]carolina|n\.?c\.?|raleigh|durham|cary|chapel hill|charlotte|"
    r"morrisville|research triangle park|greensboro|winston.salem|asheville)\b"
)
# Keep nested and unrecognized fields in the original provider record.
QUERY = """
SELECT * FROM read_parquet(?)
 WHERE NOT coalesce(is_stale,false)
 AND regexp_matches(title,?)
 AND (country_iso='US' OR regexp_matches(concat_ws(' ',location,locations,region),?))
 AND try_cast(fetched_at AS TIMESTAMPTZ) BETWEEN ? AND ?
 AND (application_deadline IS NULL OR application_deadline=''
      OR try_cast(left(application_deadline,10) AS DATE)>?)
 AND starts_with(url,'https://')
"""


def fetch(url):
    req = Request(url, headers={"User-Agent": "RoleQuarry/1.0 (job search; public data)"})
    from feed_http import open_feed

    return open_feed(req, timeout=75)


def manifest():
    with fetch(MANIFEST) as response:
        data = json.loads(response.read(2_000_000))
    if not isinstance(data.get("by_ats"), dict) or not data["by_ats"]:
        raise ValueError("missing provider list")
    return data


def file_for(cache, platform, item):
    if not re.fullmatch("[a-z0-9_-]+", platform):
        raise ValueError("invalid platform")
    url = BASE + platform + "/jobs.parquet"
    size = item["parquet_size_bytes"]
    digest = item["parquet_sha256"]
    if (
        item["parquet"] != url
        or not 0 < size <= MAX_FILE
        or not re.fullmatch("[a-f0-9]{64}", digest)
    ):
        raise ValueError("invalid metadata")
    dest = cache / (platform + ".parquet")
    if dest.exists() and dest.stat().st_size == size:
        with dest.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == digest:
                return dest, True
    # Only derived, replaceable public cache files may be evicted. Keep the
    # previous version of this provider until its replacement has verified.
    existing = sorted(cache.glob("*.parquet"), key=lambda p: p.stat().st_mtime)
    used = sum(p.stat().st_size for p in existing)
    for old in existing:
        if used + size <= CACHE_LIMIT:
            break
        if old != dest and re.fullmatch("[a-z0-9_-]+[.]parquet", old.name):
            used -= old.stat().st_size
            old.unlink()
    if used + size > CACHE_LIMIT or shutil.disk_usage(cache).free < size + 1024**3:
        raise OSError("insufficient cache space")
    tmp = cache / "download.partial"
    h = hashlib.sha256()
    try:
        with fetch(url) as response, tmp.open("wb") as out:
            while block := response.read(1024**2):
                if out.tell() + len(block) > size:
                    raise ValueError("oversize parquet")
                h.update(block)
                out.write(block)
        if tmp.stat().st_size != size or h.hexdigest() != digest:
            raise ValueError("parquet checksum mismatch")
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest, False


def place(row):
    values = [row["location"]]
    if row.get("locations"):
        try:
            for loc in json.loads(row["locations"]):
                if isinstance(loc, dict):
                    values.append(loc.get("label"))
                elif isinstance(loc, str):
                    values.append(loc)
        except (TypeError, ValueError):
            pass
    if row.get("country_iso") == "US":
        values.append("US")
    return " | ".join(dict.fromkeys(x for x in values if isinstance(x, str) and x))


def scan(db, path, platform, item, emit, now):
    # 06:00 ET normally precedes the day's manifest refresh. Use fetched_at
    # instead of assuming that the file's modification time proves freshness.
    cur = db.execute(
        QUERY,
        [
            str(path),
            TITLE,
            US,
            now - timedelta(hours=72),
            now + timedelta(minutes=10),
            now.astimezone(EASTERN).date(),
        ],
    )
    cols = [c[0] for c in cur.description]
    n = 0
    while rows := cur.fetchmany(32):
        for values in rows:
            row = dict(zip(cols, values))
            for k, v in row.items():
                if isinstance(v, float) and not math.isfinite(v):
                    row[k] = None
            emit(
                dict(
                    source=platform,
                    company=row["company"] or "",
                    title=row["title"],
                    location=place(row),
                    description=row["description"] or "",
                    url=row["url"],
                    raw=row,
                    published=row["posted_at"] or "",
                    expiry=row["application_deadline"] or "",
                    request=item["parquet"],
                    remote=bool(row["is_remote"] or str(row["workplace_type"]).lower() == "remote"),
                )
            )
            n += 1
    return n


def run(folder, emit, report, quick=False, employers=None):
    import duckdb

    cache = folder / "cache" / "stapply"
    cache.mkdir(parents=True, exist_ok=True)
    try:
        data = manifest()
    except Exception as exc:
        runlog.event("exception", "manifest", source="stapply", url=MANIFEST, exc=exc)
        report(dict(p="stapply", slug="manifest", status=type(exc).__name__, url=MANIFEST))
        return
    feeds = data["by_ats"]
    order = [p for p in PRIORITY if p in feeds] + sorted(set(feeds) - set(PRIORITY))
    if quick:
        order = (
            ["google"]
            if "google" in feeds
            else [min(feeds, key=lambda k: feeds[k]["parquet_size_bytes"])]
        )
    config = {
        "threads": "1",
        "memory_limit": "320MB",
        "preserve_insertion_order": "false",
        "max_temp_directory_size": "0B",
        "autoinstall_known_extensions": "false",
        "autoload_known_extensions": "false",
    }
    with duckdb.connect(config=config) as db:
        for platform in order:
            runlog.event("phase", "bulk platform", source="stapply/" + platform)
            started = runlog.time.monotonic()
            now = datetime.now(timezone.utc)
            item = feeds[platform]
            result = dict(
                p="stapply",
                slug=platform,
                checked=now.isoformat(),
                updated=data.get("updated_at"),
                url=item.get("parquet"),
                sha256=item.get("parquet_sha256"),
                rows=item.get("rows"),
            )
            try:
                if platform in (data.get("stale_sources") or {}):
                    result["status"] = "stale"
                else:
                    path, cached = file_for(cache, platform, item)
                    n = scan(db, path, platform, item, emit, now)
                    result.update(status="ok", leads=n, cached=cached)
                    if employers is not None:
                        # Do not let an employer-index error hide a successful jobs feed.
                        try:
                            import regional

                            result["employer_locations"] = employers.refresh(
                                platform, regional.leads(db, path, now)
                            )
                        except Exception as exc:
                            runlog.event(
                                "exception", "index refresh", source="stapply/" + platform, exc=exc
                            )
                            report(
                                dict(p="employer index", slug=platform, status=type(exc).__name__)
                            )
            except HTTPError as exc:
                result["status"] = str(exc.code)
            except Exception as exc:
                runlog.event("exception", "feed processing", source="stapply/" + platform, exc=exc)
                result["status"] = type(exc).__name__
            runlog.event(
                "feed",
                result["status"],
                source="stapply/" + platform,
                elapsed_ms=runlog.elapsed(started),
                cached=result.get("cached"),
                rows=result.get("rows"),
                leads=result.get("leads"),
            )
            report(result)
