"""Additive schema migration, canonical capture storage, versioning and recovery."""

import hashlib
import json
import os
import re
import sqlite3
import threading
import zlib
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import capture_assess as assess
import capture_sanitize as sanitize
import dates
import lake_index as idx
import product
import role_scope
import storage

SCHEMA_VERSION = 1
MAX_PAYLOAD_BYTES = 1_048_576
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,128}$")
POSTING_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")

ACTIVE_VIEW_SQL = """
CREATE VIEW active AS
SELECT * FROM history j
WHERE (
  layer='Library'
  AND kind='Description' AND has_body=1 AND url LIKE 'https://%'
  AND posted BETWEEN date('now','localtime','-90 days') AND date('now','localtime')
  AND (closes='' OR closes>date('now','localtime'))
  AND j.id=(SELECT id FROM jobs k WHERE k.person=j.person AND k.posting=j.posting
            AND k.layer='Library' ORDER BY checked DESC,id DESC LIMIT 1)
) OR (
  layer='Browser'
  AND kind='Description' AND has_body=1 AND url LIKE 'https://%'
  AND posted BETWEEN date('now','localtime','-90 days') AND date('now','localtime')
  AND (closes='' OR closes>date('now','localtime'))
  AND EXISTS (
    SELECT 1 FROM capture_postings cp
    JOIN capture_versions cv ON cv.posting_id=cp.posting_id AND cv.version=cp.current_version
    WHERE cp.current_job_id=j.id AND cv.is_closed=0
  )
);
"""

MIGRATION_SQL = """
CREATE TABLE IF NOT EXISTS capture_postings(
  posting_id TEXT PRIMARY KEY,
  canonical_url TEXT NOT NULL,
  site TEXT NOT NULL DEFAULT '',
  tenant TEXT NOT NULL DEFAULT '',
  external_job_id TEXT NOT NULL DEFAULT '',
  requisition_id TEXT NOT NULL DEFAULT '',
  current_version INTEGER NOT NULL DEFAULT 0,
  current_job_id INTEGER REFERENCES jobs(id),
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS capture_versions(
  posting_id TEXT NOT NULL REFERENCES capture_postings(posting_id),
  version INTEGER NOT NULL,
  job_id INTEGER NOT NULL REFERENCES jobs(id),
  content_sha TEXT NOT NULL,
  captured_at TEXT NOT NULL,
  received_at TEXT NOT NULL,
  posted TEXT NOT NULL DEFAULT '',
  closes TEXT NOT NULL DEFAULT '',
  is_closed INTEGER NOT NULL DEFAULT 0,
  active_eligible INTEGER NOT NULL DEFAULT 0,
  eligibility_reason TEXT NOT NULL DEFAULT '',
  request_id TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(posting_id, version)
);
CREATE TABLE IF NOT EXISTS capture_observations(
  id INTEGER PRIMARY KEY,
  posting_id TEXT NOT NULL REFERENCES capture_postings(posting_id),
  version INTEGER NOT NULL,
  request_id TEXT NOT NULL,
  observed_url TEXT NOT NULL,
  source_site TEXT NOT NULL DEFAULT '',
  captured_at TEXT NOT NULL,
  received_at TEXT NOT NULL,
  outcome TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS capture_aliases(
  alias_key TEXT PRIMARY KEY,
  posting_id TEXT NOT NULL REFERENCES capture_postings(posting_id),
  source_url TEXT NOT NULL,
  source_site TEXT NOT NULL DEFAULT '',
  tenant TEXT NOT NULL DEFAULT '',
  external_job_id TEXT NOT NULL DEFAULT '',
  requisition_id TEXT NOT NULL DEFAULT '',
  evidence TEXT NOT NULL DEFAULT '',
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS capture_requests(
  request_id TEXT PRIMARY KEY,
  payload_sha TEXT NOT NULL,
  posting_id TEXT NOT NULL REFERENCES capture_postings(posting_id),
  version INTEGER NOT NULL,
  result TEXT NOT NULL,
  detail_path TEXT NOT NULL,
  received_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS capture_profile_links(
  posting_id TEXT NOT NULL REFERENCES capture_postings(posting_id),
  profile TEXT NOT NULL,
  job_id INTEGER NOT NULL REFERENCES jobs(id),
  PRIMARY KEY(posting_id, profile)
);
CREATE TABLE IF NOT EXISTS capture_assessments(
  posting_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  profile TEXT NOT NULL,
  status TEXT NOT NULL,
  evaluator_version TEXT NOT NULL DEFAULT '',
  fit_label TEXT NOT NULL DEFAULT '',
  score INTEGER,
  summary TEXT NOT NULL DEFAULT '',
  details_json TEXT NOT NULL DEFAULT '{}',
  error_code TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(posting_id, version, profile),
  FOREIGN KEY(posting_id, version) REFERENCES capture_versions(posting_id, version)
);
CREATE INDEX IF NOT EXISTS idx_capture_postings_current_job ON capture_postings(current_job_id);
CREATE INDEX IF NOT EXISTS idx_capture_versions_job ON capture_versions(job_id);
CREATE INDEX IF NOT EXISTS idx_capture_versions_sha ON capture_versions(posting_id, content_sha);
CREATE INDEX IF NOT EXISTS idx_capture_observations_posting ON capture_observations(posting_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_capture_aliases_posting ON capture_aliases(posting_id);
CREATE INDEX IF NOT EXISTS idx_capture_aliases_url ON capture_aliases(source_url);
CREATE INDEX IF NOT EXISTS idx_capture_profile_links_profile ON capture_profile_links(profile, job_id);
CREATE INDEX IF NOT EXISTS idx_capture_profile_links_job ON capture_profile_links(job_id);
CREATE INDEX IF NOT EXISTS idx_capture_assessments_status ON capture_assessments(status, updated_at);
"""


class CaptureError(Exception):
    def __init__(self, status, code, message, recovery, retryable=False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.recovery = recovery
        self.retryable = retryable


def _utc_now(clock=None):
    dt = clock() if clock else datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(value, field_name):
    if not isinstance(value, str) or not value.strip():
        raise CaptureError(
            400,
            "invalid_request",
            f"Missing or invalid {field_name}.",
            "Retry from the extension with a valid UTC ISO-8601 timestamp.",
        )
    text = value.strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise CaptureError(
            400,
            "invalid_request",
            f"Invalid ISO timestamp for {field_name}.",
            "Ensure captured_at is an ISO-8601 UTC timestamp.",
        ) from exc
    if dt.tzinfo is None:
        raise CaptureError(
            400,
            "invalid_request",
            f"Timestamp {field_name} must include a timezone.",
            "Send captured_at in UTC (Z suffix).",
        )
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def migrate(db):
    """Idempotently add capture tables, indexes and upgrade the active view."""
    db.executescript(MIGRATION_SQL)
    row = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='view' AND name='active'"
    ).fetchone()
    existing_sql = row[0] if row else ""
    if "capture_postings" not in (existing_sql or ""):
        db.execute("DROP VIEW IF EXISTS active")
        db.execute(ACTIVE_VIEW_SQL)


def ensure_migrated(db_path):
    with closing(idx.database(db_path)) as db, db:
        migrate(db)


def has_capture_schema(db):
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='capture_postings'"
    ).fetchone()
    return bool(row)


def _is_specific_detail_url(url):
    """Return True if a URL identifies a specific posting rather than a generic search/careers root."""
    if not url:
        return False
    u = urlsplit(url)
    path = u.path.rstrip("/")
    query = parse_qs(u.query)
    if any(k in query for k in ("gh_jid", "jk", "vjk", "jl", "jobListingId", "currentJobId", "opportunityId", "jobId")):
        return True
    segments = [s for s in path.split("/") if s]
    if not segments:
        return False
    generic_roots = {
        "jobs",
        "careers",
        "search",
        "job-search",
        "jobs/search",
        "openings",
        "apply",
    }
    if "/".join(segments).lower() in generic_roots:
        return False
    return len(segments) >= 2 or bool(re.search(r"\d|[0-9a-f]{8}", segments[-1], re.I))


def _url_alias_key(url):
    if not url:
        return ""
    try:
        return "url:" + storage.key(url)
    except ValueError:
        return "url:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]


def _provider_keys(source, canonical_url):
    """Build stable provider alias keys scoped by site and tenant/host."""
    site = re.sub(r"[^a-z0-9._-]+", "-", str(source.get("site") or "").strip().lower()).strip("-")
    tenant = re.sub(r"[^a-z0-9._-]+", "-", str(source.get("tenant") or "").strip().lower()).strip("-")
    host = (urlsplit(canonical_url).hostname or "").lower().removeprefix("www.")
    job_id = str(source.get("job_id") or "").strip()
    req_id = str(source.get("requisition_id") or "").strip()

    global_boards = {"linkedin", "indeed", "glassdoor"}
    keys = []
    if site in global_boards and job_id:
        keys.append((f"provider:{site}:{job_id}", "provider_job_id"))
    elif site and (tenant or host) and job_id:
        scope = tenant or host
        keys.append((f"provider:{site}:{scope}:job:{job_id}", "provider_tenant_job_id"))
    # Aggregators host many unrelated employers that can reuse the same requisition number.
    if site and (tenant or host) and req_id and (site not in global_boards or tenant):
        scope = tenant or host
        keys.append((f"provider:{site}:{scope}:req:{req_id}", "provider_tenant_req_id"))
    return keys


def _derive_posting_id(source, canonical_url):
    pkeys = _provider_keys(source, canonical_url)
    if pkeys:
        digest = hashlib.sha256(pkeys[0][0].encode("utf-8")).hexdigest()[:24]
        return f"cap_{digest}"
    try:
        return "cap_" + storage.key(canonical_url)[:24]
    except ValueError:
        return "cap_" + hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:24]


def _normalize_posted_date(job, captured_at_iso, today_date, warnings):
    raw_date = str(job.get("date_posted") or "").strip()
    basis = str(job.get("date_posted_basis") or "").strip().lower()
    uncertain = bool(job.get("date_posted_uncertain"))
    raw_label = str(job.get("date_posted_raw") or "").strip()

    if basis == "missing":
        return "", "missing", "missing_date"
    if basis == "unreliable" or uncertain:
        return "", "unreliable", "unreliable_date" if raw_date or raw_label else "missing_date"

    parsed = idx.day(raw_date)
    if not parsed:
        # Never invent posting date from capture timestamp.
        return "", basis or "missing", "missing_date"
    if parsed > today_date.isoformat():
        warnings.append("Posting date is in the future relative to hub clock")
        return parsed, basis or "structured", "future_date"
    cutoff = (today_date - timedelta(days=90)).isoformat()
    if parsed < cutoff:
        return parsed, basis or "structured", "older_than_90_days"
    return parsed, basis or "structured", ""


def _validate_and_normalize_payload(payload, idempotency_key, clock=None):
    if not isinstance(payload, dict):
        raise CaptureError(
            400,
            "invalid_request",
            "Request body must be a JSON object.",
            "Send a valid schema_version 1 capture JSON payload.",
        )

    schema_version = payload.get("schema_version")
    if schema_version != SCHEMA_VERSION:
        raise CaptureError(
            422,
            "unsupported_schema_version",
            f"Unsupported schema_version: {schema_version!r}. Expected {SCHEMA_VERSION}.",
            "Update RoleQuarry for Chrome or the RoleQuarry hub so both support capture schema v1.",
        )

    request_id = str(payload.get("request_id") or "").strip()
    if not REQUEST_ID_RE.fullmatch(request_id):
        raise CaptureError(
            400,
            "invalid_request",
            "Invalid or missing request_id.",
            "Generate an opaque UUID request_id matching Idempotency-Key.",
        )
    if idempotency_key and idempotency_key.strip() != request_id:
        raise CaptureError(
            400,
            "invalid_request",
            "Idempotency-Key header must match request_id.",
            "Retry with matching Idempotency-Key and request_id values.",
        )

    captured_at = _parse_iso_utc(payload.get("captured_at"), "captured_at")

    source = payload.get("source")
    job = payload.get("job")
    extraction = payload.get("extraction")
    if not isinstance(source, dict) or not isinstance(job, dict) or not isinstance(extraction, dict):
        raise CaptureError(
            400,
            "invalid_request",
            "Missing required object sections: source, job and extraction.",
            "Send complete source, job and extraction objects.",
        )

    warnings = [str(w)[:240] for w in (extraction.get("warnings") or []) if str(w).strip()][:25]

    if extraction.get("complete") is not True:
        missing = [str(m) for m in (extraction.get("missing_fields") or []) if str(m).strip()]
        detail_msg = (
            f"Capture is incomplete (missing: {', '.join(missing)})."
            if missing
            else "Capture is marked incomplete."
        )
        raise CaptureError(
            422,
            "incomplete_capture",
            detail_msg,
            "Open the complete job posting, wait for the description to finish loading, and save again.",
        )

    original_url = sanitize.clean_url(source.get("original_url"), allow_http=True, record_warnings=warnings)
    canonical_url = sanitize.clean_url(
        source.get("canonical_url") or source.get("original_url"),
        allow_http=True,
        record_warnings=warnings,
    )
    if not canonical_url:
        raise CaptureError(
            400,
            "invalid_request",
            "A valid HTTP(S) canonical_url or original_url is required.",
            "Navigate to a supported job posting page and retry.",
        )
    if not original_url:
        original_url = canonical_url

    apply_url = sanitize.clean_url(source.get("apply_url"), allow_http=True, record_warnings=warnings)
    if source.get("apply_url") and not apply_url:
        warnings.append("Dropped unsafe apply_url")

    alternate_urls = []
    for alt in source.get("alternate_urls") or []:
        cleaned = sanitize.clean_url(alt, allow_http=True, record_warnings=warnings)
        if cleaned and cleaned not in alternate_urls and cleaned != canonical_url:
            alternate_urls.append(cleaned)

    title = " ".join(str(job.get("title") or "").split())[:300]
    employer = " ".join(str(job.get("employer") or job.get("hiring_organization") or "").split())[:240]
    full_text = sanitize.normalize_text(job.get("full_text") or "")
    raw_html = str(job.get("sanitized_html") or "")
    sanitized_html = sanitize.sanitize_html(raw_html) if raw_html.strip() else sanitize.html_from_text(full_text)

    if not title:
        raise CaptureError(
            422,
            "incomplete_capture",
            "Capture is incomplete: job title is missing.",
            "Wait for the job title to load and save again.",
        )
    if not full_text.strip():
        raise CaptureError(
            422,
            "incomplete_capture",
            "Capture is incomplete: full job description text is missing.",
            "Expand the full job description and save again.",
        )
    if full_text.rstrip().endswith(("...", "…")) and len(full_text) < 400:
        raise CaptureError(
            422,
            "incomplete_capture",
            "Capture appears truncated rather than a complete job description.",
            "Open the full posting detail page before saving.",
        )

    raw_locations = job.get("locations")
    if isinstance(raw_locations, str):
        locations = [" ".join(raw_locations.split())] if raw_locations.strip() else []
    elif isinstance(raw_locations, list):
        locations = []
        for item in raw_locations[:30]:
            cleaned = " ".join(str(item).split())[:180]
            if cleaned and cleaned not in locations:
                locations.append(cleaned)
    else:
        locations = []

    now_dt = clock() if clock else datetime.now(timezone.utc)
    eastern_today = (
        now_dt.astimezone(role_scope.EASTERN).date()
        if now_dt.tzinfo
        else role_scope.today()
    )

    posted_day, posted_basis, date_reason = _normalize_posted_date(
        job, captured_at, eastern_today, warnings
    )
    valid_through = idx.day(job.get("valid_through"))
    text_deadline = dates.deadline(full_text)
    closes = min(filter(None, [valid_through, text_deadline]), default="")

    is_closed = bool(job.get("closed")) or bool(product.CLOSED.search(full_text))
    eligibility_reason = ""
    if is_closed:
        eligibility_reason = "closed_or_expired"
    elif closes and closes <= eastern_today.isoformat():
        eligibility_reason = "closed_or_expired"
    elif not canonical_url.startswith("https://"):
        eligibility_reason = "non_https_link"
    elif date_reason:
        eligibility_reason = date_reason
    active_eligible = not eligibility_reason

    def _str(container, key, max_len=300):
        val = container.get(key)
        return " ".join(str(val).split())[:max_len] if val not in (None, "") else ""

    def _num(container, key):
        val = container.get(key)
        if val in (None, ""):
            return None
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return val
        raise CaptureError(
            400,
            "invalid_request",
            f"Field job.{key} must be a number or null.",
            "Fix numeric field formatting and retry.",
        )

    normalized_source = {
        "site": _str(source, "site", 80) or (urlsplit(canonical_url).hostname or "web"),
        "tenant": _str(source, "tenant", 120),
        "job_id": _str(source, "job_id", 120),
        "requisition_id": _str(source, "requisition_id", 120),
        "original_url": original_url,
        "canonical_url": canonical_url,
        "apply_url": apply_url,
        "alternate_urls": alternate_urls,
    }
    normalized_job = {
        "title": title,
        "employer": employer,
        "hiring_organization": _str(job, "hiring_organization", 240) or employer,
        "staffing_agency": _str(job, "staffing_agency", 240),
        "department": _str(job, "department", 160),
        "team": _str(job, "team", 160),
        "job_family": _str(job, "job_family", 160),
        "seniority": _str(job, "seniority", 120),
        "employment_type": _str(job, "employment_type", 120),
        "contract_duration": _str(job, "contract_duration", 120),
        "schedule": _str(job, "schedule", 120),
        "locations": locations,
        "work_mode": _str(job, "work_mode", 80),
        "attendance_days": _str(job, "attendance_days", 160),
        "time_zones": _str(job, "time_zones", 160),
        "geographic_restrictions": _str(job, "geographic_restrictions", 240),
        "relocation": _str(job, "relocation", 160),
        "travel": _str(job, "travel", 160),
        "salary_text": _str(job, "salary_text", 240),
        "salary_min": _num(job, "salary_min"),
        "salary_max": _num(job, "salary_max"),
        "currency": _str(job, "currency", 16),
        "pay_period": _str(job, "pay_period", 32),
        "equity_text": _str(job, "equity_text", 240),
        "bonus_text": _str(job, "bonus_text", 240),
        "benefits_text": _str(job, "benefits_text", 1200),
        "sponsorship_text": _str(job, "sponsorship_text", 400),
        "authorization_text": _str(job, "authorization_text", 400),
        "clearance_text": _str(job, "clearance_text", 300),
        "citizenship_text": _str(job, "citizenship_text", 300),
        "date_posted": posted_day,
        "date_posted_raw": _str(job, "date_posted_raw", 120),
        "date_posted_basis": posted_basis,
        "date_posted_uncertain": bool(job.get("date_posted_uncertain")),
        "repost_text": _str(job, "repost_text", 160),
        "valid_through": valid_through or None,
        "closes": closes,
        "closed": is_closed,
        "full_text": full_text,
        "sanitized_html": sanitized_html,
    }
    normalized_extraction = {
        "adapter": _str(extraction, "adapter", 80) or "unknown",
        "adapter_version": _str(extraction, "adapter_version", 32) or "1",
        "method": _str(extraction, "method", 80) or "dom",
        "complete": True,
        "confidence": _str(extraction, "confidence", 32) or "medium",
        "warnings": warnings,
        "evidence": extraction.get("evidence")
        if isinstance(extraction.get("evidence"), dict)
        else {},
        "timing_ms": extraction.get("timing_ms")
        if isinstance(extraction.get("timing_ms"), dict)
        else {},
    }

    for field in ("parent_url", "frame_url"):
        if extraction.get(field):
            cleaned = sanitize.clean_url(extraction[field], allow_http=True, record_warnings=warnings)
            if cleaned:
                normalized_extraction[field] = cleaned

    content_sha = sanitize.content_fingerprint(normalized_job, sanitized_html, apply_url)
    payload_sha = hashlib.sha256(
        json.dumps(
            {
                "source": normalized_source,
                "content_sha": content_sha,
                "captured_at": captured_at,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()

    return {
        "schema_version": SCHEMA_VERSION,
        "request_id": request_id,
        "captured_at": captured_at,
        "source": normalized_source,
        "job": normalized_job,
        "extraction": normalized_extraction,
        "content_sha": content_sha,
        "payload_sha": payload_sha,
        "posted_for_index": posted_day if date_reason not in ("unreliable_date", "missing_date") else "",
        "closes": closes,
        "is_closed": is_closed,
        "active_eligible": active_eligible,
        "eligibility_reason": eligibility_reason,
    }


def _collect_alias_candidates(source, parent_url=""):
    candidates = []
    canonical_url = source["canonical_url"]
    for key, evidence in _provider_keys(source, canonical_url):
        candidates.append((key, canonical_url, evidence))
    if _is_specific_detail_url(canonical_url):
        candidates.append((_url_alias_key(canonical_url), canonical_url, "canonical_url"))
    # Split panes can keep one search URL for many selected jobs. Keep the
    # original URL for provenance, without treating it as a stable identifier.
    board_result = source["site"].lower() in {"glassdoor", "indeed", "linkedin"} and source["job_id"]
    if (not board_result and source["original_url"] not in (canonical_url, parent_url)
            and _is_specific_detail_url(source["original_url"])):
        candidates.append((_url_alias_key(source["original_url"]), source["original_url"], "original_url"))
    if source["apply_url"] and _is_specific_detail_url(source["apply_url"]):
        # Strip /apply suffix when linking a board listing to a direct employer posting URL.
        apply_base = re.sub(r"/apply/?$", "", source["apply_url"], flags=re.I)
        candidates.append((_url_alias_key(source["apply_url"]), source["apply_url"], "apply_url"))
        if apply_base != source["apply_url"] and _is_specific_detail_url(apply_base):
            candidates.append((_url_alias_key(apply_base), apply_base, "apply_url_base"))
    for alt in source.get("alternate_urls") or []:
        if alt != parent_url and _is_specific_detail_url(alt):
            candidates.append((_url_alias_key(alt), alt, "alternate_url"))
    # Deduplicate preserving order
    seen = set()
    unique = []
    for key, url, evidence in candidates:
        if key not in seen:
            seen.add(key)
            unique.append((key, url, evidence))
    return unique


def _resolve_existing_posting(db, alias_candidates):
    for alias_key, _, _ in alias_candidates:
        row = db.execute(
            "SELECT posting_id FROM capture_aliases WHERE alias_key=?", (alias_key,)
        ).fetchone()
        if row:
            return row["posting_id"]
    return None


def _same_version(db, current, normalized):
    """Keep exact retry hashes but ignore day-to-day drift between relative estimates."""
    if current["content_sha"] == normalized["content_sha"]:
        return True
    job = normalized["job"]
    if (job["date_posted_basis"] != "relative_observed" or not current["posted"]
            or not job["date_posted"] or current["posted"] == job["date_posted"]):
        return False
    with_original_day = dict(job, date_posted=current["posted"])
    if sanitize.content_fingerprint(
        with_original_day, job["sanitized_html"], normalized["source"]["apply_url"]
    ) != current["content_sha"]:
        return False
    row = db.execute("SELECT payload FROM jobs WHERE id=?", (current["job_id"],)).fetchone()
    return bool(row and json.loads(zlib.decompress(row["payload"])).get("date_posted_basis")
                == "relative_observed")


def _insert_shared_job_row(db, posting_id, normalized, received_at, key_id):
    source = normalized["source"]
    job = normalized["job"]
    loc_display = " | ".join(job["locations"])
    loc_info = assess.classify_location(job)
    record_payload = {
        "schema_version": SCHEMA_VERSION,
        "posting": posting_id,
        "content_sha": normalized["content_sha"],
        "title": job["title"],
        "company": job["employer"],
        "employer": job["employer"],
        "hiring_organization": job["hiring_organization"],
        "staffing_agency": job["staffing_agency"],
        "department": job["department"],
        "team": job["team"],
        "category": job["job_family"],
        "seniority": job["seniority"],
        "employment_type": job["employment_type"],
        "contract_duration": job["contract_duration"],
        "schedule": job["schedule"],
        "location": loc_display,
        "locations": job["locations"],
        "geography": loc_info["region"],
        "work_mode": job["work_mode"],
        "attendance_days": job["attendance_days"],
        "time_zones": job["time_zones"],
        "geographic_restrictions": job["geographic_restrictions"],
        "relocation": job["relocation"],
        "travel": job["travel"],
        "salary_text": job["salary_text"],
        "salary_min": job["salary_min"],
        "salary_max": job["salary_max"],
        "currency": job["currency"],
        "pay_period": job["pay_period"],
        "equity_text": job["equity_text"],
        "bonus_text": job["bonus_text"],
        "benefits_text": job["benefits_text"],
        "sponsorship_text": job["sponsorship_text"],
        "authorization_text": job["authorization_text"],
        "clearance_text": job["clearance_text"],
        "citizenship_text": job["citizenship_text"],
        "source": source["site"],
        "tenant": source["tenant"],
        "record": source["job_id"] or source["requisition_id"],
        "requisition_id": source["requisition_id"],
        "posting_url": source["canonical_url"],
        "url": source["canonical_url"],
        "original_url": source["original_url"],
        "apply_url": source["apply_url"],
        "links": [
            u
            for u in dict.fromkeys(
                [source["canonical_url"], source["original_url"], source["apply_url"], *source["alternate_urls"]]
            )
            if u
        ],
        "published": normalized["posted_for_index"],
        "date_posted_raw": job["date_posted_raw"],
        "date_posted_basis": job["date_posted_basis"],
        "date_posted_uncertain": job["date_posted_uncertain"],
        "repost_text": job["repost_text"],
        "expiry": normalized["closes"],
        "closed": normalized["is_closed"],
        "checked": normalized["captured_at"],
        "received_at": received_at,
        "kind": "Description",
        "full_description": job["full_text"],
        "sanitized_html": job["sanitized_html"],
        "extraction": normalized["extraction"],
        "eligibility_reason": normalized["eligibility_reason"],
    }
    raw_bytes = json.dumps(record_payload, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8", "replace"
    )
    digest = idx.sha(b"shared\0Browser\0" + raw_bytes)
    existing = db.execute("SELECT id FROM jobs WHERE digest=?", (digest,)).fetchone()
    if existing:
        job_id = existing["id"]
    else:
        fields = (
            "shared",
            "Browser",
            "Description",
            job["job_family"],
            job["title"],
            job["employer"],
            loc_display,
            loc_info["region"],
            source["site"],
            source["canonical_url"],
            normalized["posted_for_index"],
            normalized["closes"],
            normalized["captured_at"],
            posting_id,
            source["job_id"] or source["requisition_id"],
            f"capture:{key_id or 'local'}",
            1,
            digest,
            zlib.compress(raw_bytes, 2),
        )
        job_id = db.execute(
            "INSERT INTO jobs VALUES(NULL," + ",".join("?" * len(fields)) + ")", fields
        ).lastrowid
        fts_words = " ".join(
            part
            for part in (
                job["title"],
                job["employer"],
                job["hiring_organization"],
                job["staffing_agency"],
                job["department"],
                job["team"],
                job["job_family"],
                job["seniority"],
                job["employment_type"],
                job["contract_duration"],
                job["schedule"],
                loc_display,
                loc_info["region"],
                source["site"],
                source["tenant"],
                source["canonical_url"],
                source["job_id"],
                source["requisition_id"],
                job["work_mode"],
                job["attendance_days"],
                job["time_zones"],
                job["geographic_restrictions"],
                job["salary_text"],
                job["bonus_text"],
                job["equity_text"],
                job["benefits_text"],
                job["sponsorship_text"],
                job["authorization_text"],
                job["citizenship_text"],
                job["clearance_text"],
                job["full_text"],
            )
            if part
        )
        db.execute("INSERT INTO terms(rowid,words) VALUES(?,?)", (job_id, fts_words))
    db.execute(
        "INSERT OR IGNORE INTO provenance VALUES(?,?,?)",
        (f"capture/{posting_id}", normalized["request_id"], job_id),
    )
    return job_id


def _append_recovery_journal(store_dir, entry):
    if not store_dir:
        return
    journal_dir = Path(store_dir) / "captures"
    journal_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    journal_path = journal_dir / "captures.jsonl"
    line = (json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(journal_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)


def _assessment_summary_state(db, posting_id, version):
    rows = db.execute(
        "SELECT status FROM capture_assessments WHERE posting_id=? AND version=?",
        (posting_id, version),
    ).fetchall()
    if not rows:
        return "pending"
    statuses = {r["status"] for r in rows}
    if statuses == {"ready"}:
        return "ready"
    if statuses == {"unavailable"}:
        return "unavailable"
    if "pending" in statuses:
        return "pending"
    if "failed" in statuses and "ready" in statuses:
        return "partial"
    if "failed" in statuses:
        return "failed"
    return "ready"


def run_assessments_for_version(db_path, posting_id, version, private_dir=None, clock=None):
    """Run independent dual-profile assessments outside the capture write lock.

    Failures never roll back a committed capture; failed profiles are recorded for recovery.
    """
    if not Path(db_path).is_file():
        return "failed"
    with closing(idx.database(db_path)) as db:
        row = db.execute(
            """SELECT cv.job_id, j.payload
               FROM capture_versions cv JOIN jobs j ON j.id=cv.job_id
               WHERE cv.posting_id=? AND cv.version=?""",
            (posting_id, version),
        ).fetchone()
        if not row:
            return "failed"
        record = json.loads(zlib.decompress(row["payload"]))
    job_input = {
        "title": record.get("title", ""),
        "employer": record.get("employer", ""),
        "job_family": record.get("category", ""),
        "seniority": record.get("seniority", ""),
        "locations": record.get("locations") or ([record["location"]] if record.get("location") else []),
        "work_mode": record.get("work_mode", ""),
        "attendance_days": record.get("attendance_days", ""),
        "geographic_restrictions": record.get("geographic_restrictions", ""),
        "sponsorship_text": record.get("sponsorship_text", ""),
        "authorization_text": record.get("authorization_text", ""),
        "citizenship_text": record.get("citizenship_text", ""),
        "clearance_text": record.get("clearance_text", ""),
        "full_text": record.get("full_description", ""),
    }

    profiles = assess.load_profiles(private_dir)
    outcomes = []
    for profile in profiles:
        try:
            evaluated = assess.evaluate_profile(profile, job_input)
            outcomes.append((profile["id"], evaluated, ""))
        except Exception as exc:
            outcomes.append((profile["id"], None, type(exc).__name__))

    now = _utc_now(clock)
    if not Path(db_path).is_file():
        return "failed"
    try:
        with closing(idx.database(db_path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for profile_id, evaluated, err_code in outcomes:
                if err_code:
                    db.execute(
                        """UPDATE capture_assessments
                           SET status='failed', evaluator_version=?, fit_label='Failed',
                               summary='Automated assessment failed; capture remains readable.',
                               error_code=?, updated_at=?
                           WHERE posting_id=? AND version=? AND profile=?""",
                        (assess.EVALUATOR_VERSION, err_code, now, posting_id, version, profile_id),
                    )
                else:
                    db.execute(
                        """UPDATE capture_assessments
                           SET status=?, evaluator_version=?, fit_label=?, score=?, summary=?,
                               details_json=?, error_code='', updated_at=?
                           WHERE posting_id=? AND version=? AND profile=?""",
                        (
                            evaluated["status"],
                            evaluated["evaluator_version"],
                            evaluated["fit_label"],
                            evaluated["score"],
                            evaluated["summary"],
                            json.dumps(evaluated, ensure_ascii=False, separators=(",", ":")),
                            now,
                            posting_id,
                            version,
                            profile_id,
                        ),
                    )
            return _assessment_summary_state(db, posting_id, version)
    except sqlite3.OperationalError:
        return "failed"


def recover_assessments(db_path, private_dir=None, include_pending=True, clock=None):
    """Re-run failed (and optionally pending) assessments from stored versions without re-uploading."""
    if not Path(db_path).is_file():
        return "failed"
    with closing(idx.database(db_path)) as db:
        migrate(db)
        statuses = ("failed", "pending") if include_pending else ("failed",)
        placeholders = ",".join("?" for _ in statuses)
        targets = db.execute(
            f"""SELECT DISTINCT posting_id, version FROM capture_assessments
                WHERE status IN ({placeholders}) ORDER BY posting_id, version""",
            statuses,
        ).fetchall()
    recovered = []
    for row in targets:
        state = run_assessments_for_version(
            db_path, row["posting_id"], row["version"], private_dir=private_dir, clock=clock
        )
        recovered.append(
            {"posting_id": row["posting_id"], "version": row["version"], "state": state}
        )
    return recovered


def ingest_capture(
    db_path,
    payload,
    *,
    idempotency_key="",
    key_id="",
    store_dir=None,
    private_dir=None,
    run_assessments="async",
    clock=None,
):
    """Atomically commit one browser capture with deduplication, versioning and recovery logging."""
    normalized = _validate_and_normalize_payload(payload, idempotency_key, clock=clock)
    received_at = _utc_now(clock)
    correlation_id = "cap_" + hashlib.sha256(
        f"{normalized['request_id']}:{received_at}".encode("utf-8")
    ).hexdigest()[:12]
    profiles = assess.load_profiles(private_dir)
    alias_candidates = _collect_alias_candidates(
        normalized["source"], normalized["extraction"].get("parent_url", "")
    )

    need_assess = False
    try:
        with closing(idx.database(db_path)) as db:
            if not has_capture_schema(db):
                with db:
                    migrate(db)
            db.isolation_level = None
            db.execute("BEGIN IMMEDIATE")
            try:
                # 1. Request idempotency check
                prior_req = db.execute(
                    "SELECT payload_sha, posting_id, version, result, detail_path, received_at FROM capture_requests WHERE request_id=?",
                    (normalized["request_id"],),
                ).fetchone()
                if prior_req:
                    if prior_req["payload_sha"] != normalized["payload_sha"]:
                        raise CaptureError(
                            409,
                            "idempotency_conflict",
                            "This request_id was already committed with different capture data.",
                            "Start a new save attempt with a fresh request_id.",
                        )
                    ver_row = db.execute(
                        "SELECT active_eligible, eligibility_reason FROM capture_versions WHERE posting_id=? AND version=?",
                        (prior_req["posting_id"], prior_req["version"]),
                    ).fetchone()
                    receipt = {
                        "schema_version": SCHEMA_VERSION,
                        "request_id": normalized["request_id"],
                        "correlation_id": correlation_id,
                        "result": prior_req["result"],
                        "posting_id": prior_req["posting_id"],
                        "version": prior_req["version"],
                        "detail_path": prior_req["detail_path"],
                        "assessment_state": _assessment_summary_state(
                            db, prior_req["posting_id"], prior_req["version"]
                        ),
                        "active_eligible": bool(ver_row["active_eligible"]) if ver_row else False,
                        "eligibility_reason": ver_row["eligibility_reason"] if ver_row else "",
                        "received_at": prior_req["received_at"],
                        "replayed": True,
                        "warnings": normalized["extraction"]["warnings"],
                    }
                    db.execute("COMMIT")
                    return receipt

                # 2. Resolve canonical posting identity or create new posting
                posting_id = _resolve_existing_posting(db, alias_candidates) or _derive_posting_id(
                    normalized["source"], normalized["source"]["canonical_url"]
                )
                existing_posting = db.execute(
                    "SELECT * FROM capture_postings WHERE posting_id=?", (posting_id,)
                ).fetchone()

                if not existing_posting:
                    version = 1
                    job_id = _insert_shared_job_row(db, posting_id, normalized, received_at, key_id)
                    db.execute(
                        """INSERT INTO capture_postings
                           (posting_id, canonical_url, site, tenant, external_job_id, requisition_id,
                            current_version, current_job_id, first_seen_at, last_seen_at, created_at, updated_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            posting_id,
                            normalized["source"]["canonical_url"],
                            normalized["source"]["site"],
                            normalized["source"]["tenant"],
                            normalized["source"]["job_id"],
                            normalized["source"]["requisition_id"],
                            version,
                            job_id,
                            normalized["captured_at"],
                            normalized["captured_at"],
                            received_at,
                            received_at,
                        ),
                    )
                    db.execute(
                        """INSERT INTO capture_versions
                           (posting_id, version, job_id, content_sha, captured_at, received_at,
                            posted, closes, is_closed, active_eligible, eligibility_reason, request_id)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            posting_id,
                            version,
                            job_id,
                            normalized["content_sha"],
                            normalized["captured_at"],
                            received_at,
                            normalized["posted_for_index"],
                            normalized["closes"],
                            int(normalized["is_closed"]),
                            int(normalized["active_eligible"]),
                            normalized["eligibility_reason"],
                            normalized["request_id"],
                        ),
                    )
                    for prof in profiles:
                        db.execute(
                            "INSERT OR REPLACE INTO capture_profile_links VALUES (?,?,?)",
                            (posting_id, prof["id"], job_id),
                        )
                        db.execute(
                            """INSERT INTO capture_assessments
                               (posting_id, version, profile, status, evaluator_version, created_at, updated_at)
                               VALUES (?,?,?,?,?,?,?)""",
                            (posting_id, version, prof["id"], "pending", assess.EVALUATOR_VERSION, received_at, received_at),
                        )
                    result = "saved"
                    need_assess = True
                else:
                    current_version = existing_posting["current_version"]
                    current_ver = db.execute(
                        "SELECT * FROM capture_versions WHERE posting_id=? AND version=?",
                        (posting_id, current_version),
                    ).fetchone()
                    latest_seen = max(existing_posting["last_seen_at"], normalized["captured_at"])

                    if _same_version(db, current_ver, normalized):
                        # Unchanged save: update last_seen and observation/provenance only.
                        version = current_version
                        result = "already_saved"
                        db.execute(
                            "UPDATE capture_postings SET last_seen_at=?, updated_at=? WHERE posting_id=?",
                            (latest_seen, received_at, posting_id),
                        )
                        db.execute(
                            "INSERT OR IGNORE INTO provenance VALUES(?,?,?)",
                            (f"capture/{posting_id}", normalized["request_id"], current_ver["job_id"]),
                        )
                    elif normalized["captured_at"] < current_ver["captured_at"]:
                        # Delayed earlier observation must not replace a newer current version.
                        version = current_version
                        result = "already_saved"
                        normalized["extraction"]["warnings"].append(
                            "Delayed earlier observation recorded without replacing newer current version"
                        )
                        db.execute(
                            "UPDATE capture_postings SET first_seen_at=MIN(first_seen_at, ?), updated_at=? WHERE posting_id=?",
                            (normalized["captured_at"], received_at, posting_id),
                        )
                    else:
                        # Meaningful change -> new version. Reuse immutable job row if content matches
                        # an earlier version (A -> B -> A) while preserving full version sequence.
                        version = current_version + 1
                        reused = db.execute(
                            "SELECT job_id FROM capture_versions WHERE posting_id=? AND content_sha=? ORDER BY version ASC LIMIT 1",
                            (posting_id, normalized["content_sha"]),
                        ).fetchone()
                        if reused:
                            job_id = reused["job_id"]
                            db.execute(
                                "INSERT OR IGNORE INTO provenance VALUES(?,?,?)",
                                (f"capture/{posting_id}", normalized["request_id"], job_id),
                            )
                        else:
                            job_id = _insert_shared_job_row(
                                db, posting_id, normalized, received_at, key_id
                            )
                        db.execute(
                            """INSERT INTO capture_versions
                               (posting_id, version, job_id, content_sha, captured_at, received_at,
                                posted, closes, is_closed, active_eligible, eligibility_reason, request_id)
                               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (
                                posting_id,
                                version,
                                job_id,
                                normalized["content_sha"],
                                normalized["captured_at"],
                                received_at,
                                normalized["posted_for_index"],
                                normalized["closes"],
                                int(normalized["is_closed"]),
                                int(normalized["active_eligible"]),
                                normalized["eligibility_reason"],
                                normalized["request_id"],
                            ),
                        )
                        db.execute(
                            """UPDATE capture_postings
                               SET current_version=?, current_job_id=?, last_seen_at=?, updated_at=?
                               WHERE posting_id=?""",
                            (version, job_id, latest_seen, received_at, posting_id),
                        )
                        for prof in profiles:
                            db.execute(
                                "INSERT OR REPLACE INTO capture_profile_links VALUES (?,?,?)",
                                (posting_id, prof["id"], job_id),
                            )
                            db.execute(
                                """INSERT INTO capture_assessments
                                   (posting_id, version, profile, status, evaluator_version, created_at, updated_at)
                                   VALUES (?,?,?,?,?,?,?)""",
                                (
                                    posting_id,
                                    version,
                                    prof["id"],
                                    "pending",
                                    assess.EVALUATOR_VERSION,
                                    received_at,
                                    received_at,
                                ),
                            )
                        result = "updated"
                        need_assess = True

                # Record observation
                db.execute(
                    """INSERT INTO capture_observations
                       (posting_id, version, request_id, observed_url, source_site, captured_at, received_at, outcome)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (
                        posting_id,
                        version,
                        normalized["request_id"],
                        normalized["source"]["original_url"],
                        normalized["source"]["site"],
                        normalized["captured_at"],
                        received_at,
                        result,
                    ),
                )

                # Upsert verified source aliases
                for alias_key, alias_url, evidence in alias_candidates:
                    db.execute(
                        """INSERT INTO capture_aliases
                           (alias_key, posting_id, source_url, source_site, tenant, external_job_id,
                            requisition_id, evidence, first_seen_at, last_seen_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(alias_key) DO UPDATE SET
                             last_seen_at=MAX(capture_aliases.last_seen_at, excluded.last_seen_at)""",
                        (
                            alias_key,
                            posting_id,
                            alias_url,
                            normalized["source"]["site"],
                            normalized["source"]["tenant"],
                            normalized["source"]["job_id"],
                            normalized["source"]["requisition_id"],
                            evidence,
                            normalized["captured_at"],
                            normalized["captured_at"],
                        ),
                    )

                detail_path = f"/jobs/{posting_id}/versions/{version}"
                db.execute(
                    """INSERT INTO capture_requests
                       (request_id, payload_sha, posting_id, version, result, detail_path, received_at)
                       VALUES (?,?,?,?,?,?,?)""",
                    (
                        normalized["request_id"],
                        normalized["payload_sha"],
                        posting_id,
                        version,
                        result,
                        detail_path,
                        received_at,
                    ),
                )

                ver_meta = db.execute(
                    "SELECT active_eligible, eligibility_reason FROM capture_versions WHERE posting_id=? AND version=?",
                    (posting_id, version),
                ).fetchone()
                active_eligible = bool(ver_meta["active_eligible"])
                eligibility_reason = ver_meta["eligibility_reason"]
                assessment_state = _assessment_summary_state(db, posting_id, version)
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise

        # Persist durable recovery log outside SQLite lock after commit.
        if store_dir:
            _append_recovery_journal(
                store_dir,
                {
                    "received_at": received_at,
                    "key_id": key_id,
                    "payload": payload,
                },
            )
    except sqlite3.OperationalError as exc:
        raise CaptureError(
            503,
            "storage_busy",
            "Archive database is temporarily busy.",
            "Wait a moment and retry manually from the extension.",
            retryable=True,
        ) from exc

    if need_assess:
        if run_assessments == "sync":
            assessment_state = run_assessments_for_version(
                db_path, posting_id, version, private_dir=private_dir, clock=clock
            )
        elif run_assessments == "async":
            thread = threading.Thread(
                target=run_assessments_for_version,
                args=(db_path, posting_id, version),
                kwargs={"private_dir": private_dir, "clock": clock},
                name=f"assess-{posting_id[:12]}-v{version}",
                daemon=True,
            )
            thread.start()

    return {
        "schema_version": SCHEMA_VERSION,
        "request_id": normalized["request_id"],
        "correlation_id": correlation_id,
        "result": result,
        "posting_id": posting_id,
        "version": version,
        "detail_path": detail_path,
        "assessment_state": assessment_state,
        "active_eligible": active_eligible,
        "eligibility_reason": eligibility_reason,
        "received_at": received_at,
        "warnings": normalized["extraction"]["warnings"],
    }


def replay_recovery_journal(db_path, store_dir, private_dir=None):
    """Replay persisted browser captures from <store>/captures/captures.jsonl idempotently."""
    journal_path = Path(store_dir) / "captures" / "captures.jsonl"
    if not journal_path.is_file():
        return {"replayed": 0, "saved": 0, "updated": 0, "already_saved": 0}
    counts = {"replayed": 0, "saved": 0, "updated": 0, "already_saved": 0}
    with journal_path.open("r", encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            entry = json.loads(line)
            res = ingest_capture(
                db_path,
                entry["payload"],
                idempotency_key=entry["payload"].get("request_id", ""),
                key_id=entry.get("key_id", "replay"),
                store_dir=None,  # Do not re-append during replay
                private_dir=private_dir,
                run_assessments="sync",
            )
            counts["replayed"] += 1
            counts[res["result"]] = counts.get(res["result"], 0) + 1
    return counts


def get_capture_detail(db, posting_id, version=None):
    """Return full versioned capture detail, sanitized HTML, aliases, observations and assessments."""
    if not has_capture_schema(db):
        return None
    posting = db.execute(
        "SELECT * FROM capture_postings WHERE posting_id=?", (posting_id,)
    ).fetchone()
    if not posting:
        return None
    target_version = int(version) if version is not None else int(posting["current_version"])
    ver = db.execute(
        "SELECT * FROM capture_versions WHERE posting_id=? AND version=?",
        (posting_id, target_version),
    ).fetchone()
    if not ver:
        return None

    job_row = db.execute(
        "SELECT id, payload, digest, layer, person, posting FROM jobs WHERE id=?",
        (ver["job_id"],),
    ).fetchone()
    if not job_row:
        return None
    raw = zlib.decompress(job_row["payload"])
    if idx.sha(job_row["person"].encode() + b"\0" + job_row["layer"].encode() + b"\0" + raw) != job_row["digest"]:
        raise ValueError("corrupt")
    record = json.loads(raw)

    versions = [
        dict(r)
        for r in db.execute(
            """SELECT cv.version, cv.job_id, cv.content_sha, cv.captured_at, cv.received_at,
                      cv.posted, cv.closes, cv.is_closed, cv.active_eligible, cv.eligibility_reason,
                      j.title, j.employer, j.location
               FROM capture_versions cv JOIN jobs j ON j.id=cv.job_id
               WHERE cv.posting_id=? ORDER BY cv.version DESC""",
            (posting_id,),
        )
    ]
    observations = [
        dict(r)
        for r in db.execute(
            """SELECT id, version, observed_url, source_site, captured_at, received_at, outcome
               FROM capture_observations WHERE posting_id=? ORDER BY id DESC LIMIT 100""",
            (posting_id,),
        )
    ]
    aliases = [
        dict(r)
        for r in db.execute(
            """SELECT source_url, source_site, tenant, external_job_id, requisition_id,
                      evidence, first_seen_at, last_seen_at
               FROM capture_aliases WHERE posting_id=? ORDER BY first_seen_at ASC""",
            (posting_id,),
        )
    ]
    assessments = []
    for a in db.execute(
        """SELECT profile, status, evaluator_version, fit_label, score, summary,
                  details_json, error_code, created_at, updated_at
           FROM capture_assessments WHERE posting_id=? AND version=? ORDER BY profile""",
        (posting_id, target_version),
    ):
        item = dict(a)
        try:
            item["details"] = json.loads(item.pop("details_json") or "{}")
        except ValueError:
            item["details"] = {}
        assessments.append(item)

    origins = [
        list(x)
        for x in db.execute("SELECT origin,position FROM provenance WHERE job=?", (ver["job_id"],))
    ]

    return {
        "id": ver["job_id"],
        "posting_id": posting_id,
        "version": target_version,
        "current_version": posting["current_version"],
        "first_seen_at": posting["first_seen_at"],
        "last_seen_at": posting["last_seen_at"],
        "active_eligible": bool(ver["active_eligible"]),
        "eligibility_reason": ver["eligibility_reason"],
        "is_closed": bool(ver["is_closed"]),
        "record": record,
        "body": record.get("full_description") or idx.body(record),
        "sanitized_html": record.get("sanitized_html") or sanitize.html_from_text(record.get("full_description") or ""),
        "sha": job_row["digest"],
        "content_sha": ver["content_sha"],
        "origins": origins,
        "versions": versions,
        "observations": observations,
        "aliases": aliases,
        "capture_assessments": assessments,
        "review": None,
        "linked": [],
        "capture": None,
    }


def get_capture_for_job_id(db, job_id):
    """If a jobs.id belongs to a browser capture, return its capture enrichment metadata."""
    if not has_capture_schema(db):
        return None
    row = db.execute(
        """SELECT posting_id, version FROM capture_versions
           WHERE job_id=? ORDER BY version DESC LIMIT 1""",
        (job_id,),
    ).fetchone()
    if not row:
        return None
    return get_capture_detail(db, row["posting_id"], row["version"])
