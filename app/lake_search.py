"""Read-only job search and assessment joins for the shared archive."""

import json
import re
import zlib
from datetime import date

import lake_index as idx

JOB_LAYERS = ("Library", "Weekly", "Queue", "Browser", "Recovery", "Discovery")
REVIEWS = ("Assessment", "BA review")
DOCUMENTS = "Source text"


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


def search_jobs(db, q, limit):
    mode = q.get("mode", "active")
    view = "active" if mode == "active" else "history"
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
        where.append("+j.person=?" if mode == "history" else "j.person=?")
        params.append(q["person"])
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
        for row in rows:
            row["reviews"] = matches(db, row["person"], row["posting"])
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
    return dict(
        record=data,
        body=idx.body(data),
        origins=origins,
        sha=row["digest"],
        capture=json.loads(zlib.decompress(capture[0])) if capture else None,
        review=json.loads(review[0]) if review else None,
        linked=linked,
    )
