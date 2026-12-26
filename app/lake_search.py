"""Read-only job search and assessment joins for the shared archive."""

import json
import re
import zlib
from datetime import date

import lake_index as idx

try:
    import capture_sanitize
    import capture_store
except ImportError:  # pragma: no cover - optional when only core search modules are loaded
    capture_sanitize = None
    capture_store = None

JOB_LAYERS = ("Library", "Weekly", "Queue", "Browser", "Recovery", "Discovery")
REVIEWS = ("Assessment", "BA review")
DOCUMENTS = "Source text"


def _has_captures(db):
    return bool(capture_store and capture_store.has_capture_schema(db))


def date_limits(q):
    start, end = (q.get(key, "") for key in ("posted_from", "posted_to"))
    for value in (start, end):
        if value and date.fromisoformat(value).isoformat() != value:
            raise ValueError("Invalid posting date")
    if start and end and start > end:
        raise ValueError("Invalid date range")
    return start, end


def matches(db, person, posting):
    """Look up reviews by profile and stable posting identity, never title alone."""
    if not posting:
        return []
    return [
        dict(row)
        for row in db.execute(
            """SELECT j.id, j.layer, r.number, a.grade
               FROM jobs j LEFT JOIN reviewed r ON j.id=r.job
               LEFT JOIN assessments a USING(number)
               WHERE j.person=? AND j.posting=? AND j.layer IN ('Assessment','BA review')
                 AND j.kind IN ('Description','Card','Review')
               ORDER BY j.id DESC""",
            (person, posting),
        )
    ]


def _capture_summaries(db, job_ids):
    if not job_ids or not _has_captures(db):
        return {}
    placeholders = ",".join("?" for _ in job_ids)
    versions = db.execute(
        f"""SELECT cv.job_id, cv.posting_id, cv.version, cp.current_version,
                   cv.active_eligible, cv.eligibility_reason
            FROM capture_versions cv
            JOIN capture_postings cp ON cp.posting_id=cv.posting_id
            WHERE cv.job_id IN ({placeholders})
            ORDER BY cv.version DESC""",
        job_ids,
    ).fetchall()
    by_job = {}
    pairs = []
    for row in versions:
        if row["job_id"] not in by_job:
            by_job[row["job_id"]] = {
                "posting_id": row["posting_id"],
                "version": row["version"],
                "current_version": row["current_version"],
                "active_eligible": bool(row["active_eligible"]),
                "eligibility_reason": row["eligibility_reason"],
                "assessments": [],
            }
            pairs.append((row["job_id"], row["posting_id"], row["version"]))
    for job_id, posting_id, version in pairs:
        rows = db.execute(
            """SELECT profile, status, fit_label, score
               FROM capture_assessments
               WHERE posting_id=? AND version=? ORDER BY profile""",
            (posting_id, version),
        ).fetchall()
        by_job[job_id]["assessments"] = [dict(r) for r in rows]
    return by_job


def search_jobs(db, q, limit):
    mode = q.get("mode", "active")
    view = "active" if mode == "active" else "history"
    captures_ready = _has_captures(db)
    where, params = [], []
    if mode in (*JOB_LAYERS, *REVIEWS, DOCUMENTS):
        where.append("j.layer=?")
        params.append(mode)
    elif mode == "assessments":
        where.append("j.layer IN ('Assessment','BA review')")
    elif mode == "history":
        # SQLite otherwise sorts the entire history via by_profile/by_type before
        # returning page one. Unary + preserves the rowid scan and FTS lookups.
        layers = JOB_LAYERS + REVIEWS
        where.append("+j.layer IN (" + ",".join("?" for _ in layers) + ")")
        params.extend(layers)
    elif mode != "active":
        raise ValueError("Unknown collection")

    # Apply the boundary before searching, sorting and paging. A source document
    # can have a real job URL, matching keywords and even a description.
    if mode != DOCUMENTS:
        where.append("j.kind IN ('Description','Card','Review')")
    if q.get("person"):
        person = q["person"]
        if captures_ready and person != "shared" and mode != DOCUMENTS:
            col = "+j.person" if mode == "history" else "j.person"
            if mode == "active":
                where.append(
                    f"({col}=? OR (j.layer='Browser' AND EXISTS ("
                    "SELECT 1 FROM capture_profile_links pl WHERE pl.job_id=j.id AND pl.profile=?)))"
                )
                params.extend((person, person))
            else:
                where.append(
                    f"({col}=? OR (j.layer='Browser' AND EXISTS ("
                    "SELECT 1 FROM capture_versions cv "
                    "JOIN capture_profile_links pl ON pl.posting_id=cv.posting_id "
                    "WHERE cv.job_id=j.id AND pl.profile=?)))"
                )
                params.extend((person, person))
        else:
            where.append("+j.person=?" if mode == "history" else "j.person=?")
            params.append(person)
    if q.get("nc"):
        where.append("""(j.geography IN ('NC','North Carolina') OR j.location LIKE '%North Carolina%'
        OR (' '||replace(replace(replace(j.location,',',' '),'/',' '),')',' ')||' ') LIKE '% NC %'
        OR j.location LIKE '%Raleigh%' OR j.location LIKE '%Charlotte, NC%')""")
    start, end = date_limits(q)
    if start or end:
        where.append("j.posted BETWEEN ? AND ?")
        params.extend((start or "0001-01-01", end or "9999-12-31"))
    text = q.get("q", "").strip()
    if text.startswith(("http://", "https://")):
        cleaned = capture_sanitize.clean_url(text, allow_http=True) if capture_sanitize else ""
        if captures_ready:
            urls = [text] + ([cleaned] if cleaned and cleaned != text else [])
            placeholders = ",".join("?" for _ in urls)
            where.append(
                f"(j.url IN ({placeholders}) OR (j.layer='Browser' AND EXISTS ("
                f"SELECT 1 FROM capture_aliases ca WHERE ca.posting_id=j.posting AND ca.source_url IN ({placeholders}))))"
            )
            params.extend(urls)
            params.extend(urls)
        else:
            where.append("j.url=?")
            params.append(text)
    elif text:
        tokens = re.findall(r"\w+", text)[:16]
        if not tokens:
            return []
        where.append("j.id IN (SELECT rowid FROM terms WHERE terms MATCH ?)")
        params.append(" AND ".join('"' + word + '"' for word in tokens))
    for key in ("title", "employer", "location", "source"):
        if q.get(key):
            where.append("instr(lower(j." + key + "),lower(?))>0")
            params.append(q[key])
    if q.get("posting"):
        where.append("j.posting=?")
        params.append(q["posting"])
    sql = (
        """SELECT j.id, j.person, j.layer, j.kind, j.category, j.title, j.employer,
                    j.location, j.source, j.url, j.posted, j.closes, j.checked, j.has_body,
                    j.posting, r.number, a.grade FROM """
        + view
        + """
             j LEFT JOIN reviewed r ON j.id=r.job LEFT JOIN assessments a USING(number)
             WHERE """
        + " AND ".join(where)
    )
    order = "r.number, j.id DESC" if mode == "Assessment" else "j.id DESC"
    sql += " ORDER BY " + order + " LIMIT ? OFFSET ?"
    rows = [dict(row) for row in db.execute(sql, params + [limit, max(0, int(q.get("offset", 0)))])]
    # Only look up links for the current page, without multiplying job rows.
    if mode != DOCUMENTS:
        browser_ids = [row["id"] for row in rows if row["layer"] == "Browser"]
        summaries = _capture_summaries(db, browser_ids)
        for row in rows:
            row["reviews"] = matches(db, row["person"], row["posting"])
            if row["id"] in summaries:
                row["capture"] = summaries[row["id"]]
    return rows


def read_record(db, job):
    r = db.execute(
        "SELECT payload,digest,layer,person,posting FROM jobs WHERE id=?", (job,)
    ).fetchone()
    if not r:
        return None, None
    raw = zlib.decompress(r["payload"])
    if idx.sha(r["person"].encode() + b"\0" + r["layer"].encode() + b"\0" + raw) != r["digest"]:
        raise ValueError("corrupt")
    return r, json.loads(raw)


def detail(db, i):
    row, data = read_record(db, i)
    if not row:
        return None
    origins = [
        list(x) for x in db.execute("SELECT origin,position FROM provenance WHERE job=?", (i,))
    ]
    capture = db.execute("SELECT compressed FROM evidence WHERE job=?", (i,)).fetchone()
    review = db.execute(
        "SELECT original FROM assessments JOIN reviewed USING(number) WHERE job=?", (i,)
    ).fetchone()
    linked = []
    if row["layer"] != DOCUMENTS:
        for item in matches(db, row["person"], row["posting"]):
            if item["id"] == i:
                continue
            if item["number"] is not None:
                original = db.execute(
                    "SELECT original FROM assessments WHERE number=?", (item["number"],)
                ).fetchone()[0]
                item["assessment"] = json.loads(original)
            else:
                _, record = read_record(db, item["id"])
                item["assessment"] = record.get("assessment") or record
            linked.append(item)
    result = dict(
        record=data,
        body=idx.body(data),
        origins=origins,
        sha=row["digest"],
        capture=json.loads(zlib.decompress(capture[0])) if capture else None,
        review=json.loads(review[0]) if review else None,
        linked=linked,
    )
    if row["layer"] == "Browser" and _has_captures(db):
        enriched = capture_store.get_capture_for_job_id(db, i)
        if enriched:
            for k in (
                "posting_id",
                "version",
                "current_version",
                "first_seen_at",
                "last_seen_at",
                "active_eligible",
                "eligibility_reason",
                "is_closed",
                "sanitized_html",
                "content_sha",
                "versions",
                "observations",
                "aliases",
                "capture_assessments",
            ):
                result[k] = enriched[k]
    return result
