"""Identical atomic journal replay on the host and the local mirror."""

import gzip
import hashlib
import io
import json
import re
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import retention


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def key(url):
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname:
        raise ValueError("unsafe link")
    host = u.netloc.lower().removeprefix("www.")
    if host == "boards.greenhouse.io":
        host = "job-boards.greenhouse.io"
    args = sorted(
        (k, v)
        for k, v in parse_qsl(u.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in ("gh_src", "trackingid")
    )
    # Embedded Greenhouse boards can identify the entire vacancy by query.
    if not u.path.strip("/") and not (
        u.path in ("", "/")
        and not u.fragment
        and u.username is None
        and u.port in (443, None)
        and len(args) == 1
        and args[0][0] == "gh_jid"
        and re.fullmatch("[0-9]{5,16}", args[0][1])
    ):
        raise ValueError("unsafe link")
    return hashlib.sha256(
        packed([host, u.path.rstrip("/"), args, u.fragment]).encode()
    ).hexdigest()[:32]


def connect(path, write=False):
    db = sqlite3.connect(
        Path(path).resolve().as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=20
    )
    db.row_factory = sqlite3.Row
    return db


def setup(path):
    with closing(connect(path, True)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS hub_runs(day TEXT PRIMARY KEY, sha TEXT UNIQUE, jobs INTEGER, ok INTEGER, boards INTEGER, payload BLOB)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS hub_newest ON snapshots(posting,checked DESC,id DESC)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS observations(run TEXT, posting TEXT, snapshot_id INTEGER, checked TEXT, PRIMARY KEY(run,posting))"
        )
        db.execute("CREATE TABLE IF NOT EXISTS coverage(run TEXT PRIMARY KEY, summary TEXT)")
        retention.setup(db)


def apply(path, person, data):
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
        raw = f.read(64000001)
        if len(raw) > 64000000:
            raise ValueError("batch too large")
    b = json.loads(raw)
    day = b["day"]
    jobs = b["jobs"]
    boards = b["boards"]
    if b["person"] != person or not re.fullmatch(r"20\d\d-\d\d-\d\d", day) or not boards:
        raise ValueError("wrong batch")
    sha = hashlib.sha256(data).hexdigest()
    run = b.get("run", day)
    if run != day and not re.fullmatch(re.escape(day) + r"[.][0-9]{6}", run):
        raise ValueError("invalid run")
    with closing(connect(path, True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        present = db.execute("select sha from hub_runs where day=?", (run,)).fetchone()
        if present:
            if present[0] != sha:
                raise ValueError("immutable day conflict")
            return sha
        ok = sum(x["status"] == "ok" for x in boards)
        if not ok:
            raise ValueError("no successful sources")
        policy = retention.status(db)
        before = date.fromisoformat(policy["cutoff"]) if policy else None
        high = retention.advance(db)
        external = False
        for ref in b.get("unchanged", []):
            prior = db.execute(
                "SELECT id FROM snapshots WHERE posting=? AND record=?",
                (ref["posting"], ref["record"]),
            ).fetchone()
            if (
                not prior
                and before
                and db.execute(
                    "SELECT 1 FROM retired_refs WHERE digest=?",
                    (retention.fingerprint(ref["posting"], ref["record"]),),
                ).fetchone()
            ):
                external = True
                continue
            if not prior:
                raise ValueError("prior capture missing")
            db.execute(
                "INSERT INTO observations VALUES(?,?,?,?)",
                (run, ref["posting"], prior[0], ref["checked"]),
            )
        for i, x in enumerate(jobs, 1):
            if (
                not x["raw_record"]
                or not x["full_description"].strip()
                or hashlib.sha256(x["full_description"].encode()).hexdigest()
                != x["description_sha256"]
            ):
                raise ValueError("incomplete capture")
            url = x["posting_url"]
            family = {
                "Client roles": "client",
                "Business analyst": "business-analyst",
                "Engineering": "engineering",
                "Product management": "product-management",
            }[x["category"]]
            if (family == "engineering") != (person == "developer"):
                raise ValueError("wrong library")
            evidence = x.get("verification", "Employer")
            if evidence not in ("Employer", "Job board"):
                raise ValueError("unrecognized evidence")
            high += 1
            if before and retention.expired(x["published"], before):
                db.execute(
                    "INSERT OR IGNORE INTO retired_refs VALUES(?)",
                    (retention.fingerprint(key(url), x["record"]),),
                )
                external = True
                continue
            values = (
                day + "-daily-" + family,
                x["record"],
                key(url),
                "Description",
                evidence,
                x["company"],
                x["title"],
                x["location"],
                x["category"],
                x["scope"],
                x["source"],
                url,
                x["checked_utc"],
                x["published"],
                x["deadline_or_feed_expiry"],
                x["full_description"],
                "daily/" + day,
                i,
                packed(x),
            )
            row = db.execute(
                "INSERT INTO snapshots VALUES(?," + ",".join(["?"] * len(values)) + ")",
                (high, *values),
            )
            db.execute(
                "INSERT INTO observations VALUES(?,?,?,?)",
                (run, values[2], row.lastrowid, x["checked_utc"]),
            )
            db.execute(
                "INSERT INTO search(rowid,title,employer,location,category,description) VALUES(?,?,?,?,?,?)",
                (row.lastrowid, values[6], values[5], values[7], values[8], values[15]),
            )
        if b.get("summary"):
            db.execute("INSERT INTO coverage VALUES(?,?)", (run, packed(b["summary"])))
        retention.advance(db, high)
        if external:
            retention.preserve(path, sha, data)
        db.execute(
            "INSERT INTO hub_runs VALUES(?,?,?,?,?,?)",
            (
                run,
                sha,
                len(jobs) + len(b.get("unchanged", [])),
                ok,
                len(boards),
                None if external else data,
            ),
        )
    return sha


def runs(db):
    return [dict(r) for r in db.execute("SELECT day,sha,ok,boards,jobs FROM hub_runs ORDER BY day")]


def request(config, person, method, route, payload=None):
    import http.client
    import ssl

    options = json.loads((config / (person + ".json")).read_text())
    ctx = ssl.create_default_context(cafile=str(config / "hub.crt"))
    conn = http.client.HTTPSConnection(options["host"], options["port"], timeout=240, context=ctx)
    try:
        conn.request(
            method, route, body=payload, headers={"Authorization": "Bearer " + options["token"]}
        )
        res = conn.getresponse()
        if res.status != 200:
            raise RuntimeError("hub response " + str(res.status))
        return res.read()
    finally:
        conn.close()


def create_library(path):
    """Create a working library from scratch, refusing to replace a prior one."""
    path.touch(mode=0o600, exist_ok=False)
    with closing(connect(path, True)) as db:
        db.executescript("""
        CREATE TABLE snapshots(id INTEGER PRIMARY KEY,collection,record,posting,kind,evidence,
            employer,title,location,category,geography,source,url,checked,published,expiry,
            description,origin,line,raw_json);
        CREATE VIRTUAL TABLE search USING fts5(title, employer, location, category, description,
            content=snapshots, content_rowid=id);
        CREATE TABLE captures(snapshot_id INTEGER PRIMARY KEY REFERENCES snapshots(id),source_json);
        """)
    setup(path)
