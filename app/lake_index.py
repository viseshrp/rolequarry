"""Shared immutable job history. Source evidence is never removed by the active cutoff."""

import gzip
import hashlib
import json
import os
import re
import sqlite3
import zlib
from contextlib import closing
from datetime import datetime
from pathlib import Path

import storage
from dates import deadline
from role_scope import calendar_day

PEOPLE = ("developer", "product")
SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
 id INTEGER PRIMARY KEY, person TEXT, layer TEXT, kind TEXT, category TEXT, title TEXT,
 employer TEXT, location TEXT, geography TEXT, source TEXT, url TEXT, posted TEXT,
 closes TEXT, checked TEXT, posting TEXT, record TEXT, label TEXT, has_body INTEGER,
 digest TEXT UNIQUE, payload BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS by_profile ON jobs(person,layer,id);
CREATE INDEX IF NOT EXISTS by_type ON jobs(layer,id);
CREATE INDEX IF NOT EXISTS by_job ON jobs(person,posting,layer,checked DESC,id DESC);
CREATE INDEX IF NOT EXISTS by_record ON jobs(person,posting,record);
CREATE INDEX IF NOT EXISTS by_url ON jobs(url);
CREATE VIRTUAL TABLE IF NOT EXISTS terms USING fts5(words,content='',detail=none);
CREATE TABLE IF NOT EXISTS provenance(origin TEXT, position TEXT, job INTEGER REFERENCES jobs(id),
 PRIMARY KEY(origin,position)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS runs(person TEXT,run TEXT,sha TEXT,observed INTEGER,PRIMARY KEY(person,run));
CREATE TABLE IF NOT EXISTS sightings(person TEXT,run TEXT,posting TEXT,job INTEGER REFERENCES jobs(id),checked TEXT,
 PRIMARY KEY(person,run,posting)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS coverage(person TEXT,run TEXT,summary TEXT,PRIMARY KEY(person,run));
CREATE TABLE IF NOT EXISTS evidence(person TEXT,source_id INTEGER,job INTEGER REFERENCES jobs(id),
 sha TEXT,compressed BLOB,PRIMARY KEY(person,source_id));
CREATE TABLE IF NOT EXISTS attachments(person TEXT,path TEXT,sha TEXT,bytes INTEGER,content BLOB,PRIMARY KEY(person,path,sha));
CREATE TABLE IF NOT EXISTS sources(path TEXT PRIMARY KEY,sha TEXT,bytes INTEGER,rows INTEGER,notes TEXT);
CREATE TABLE IF NOT EXISTS feeds(path TEXT PRIMARY KEY,sha TEXT,bytes INTEGER,rows INTEGER);
CREATE TABLE IF NOT EXISTS assessments(number INTEGER PRIMARY KEY,grade TEXT,rank TEXT,title TEXT,employer TEXT,
 location TEXT,category TEXT,reason TEXT,pitch TEXT,cautions TEXT,status TEXT,url TEXT,original TEXT);
CREATE TABLE IF NOT EXISTS reviewed(number INTEGER REFERENCES assessments(number),job INTEGER REFERENCES jobs(id),
 PRIMARY KEY(number,job));
CREATE INDEX IF NOT EXISTS reviewed_job ON reviewed(job);
CREATE INDEX IF NOT EXISTS provenance_job ON provenance(job);
CREATE INDEX IF NOT EXISTS evidence_job ON evidence(job);
CREATE TABLE IF NOT EXISTS capture_postings(
 posting_id TEXT PRIMARY KEY, canonical_url TEXT NOT NULL, site TEXT NOT NULL DEFAULT '',
 tenant TEXT NOT NULL DEFAULT '', external_job_id TEXT NOT NULL DEFAULT '',
 requisition_id TEXT NOT NULL DEFAULT '', current_version INTEGER NOT NULL DEFAULT 0,
 current_job_id INTEGER REFERENCES jobs(id), first_seen_at TEXT NOT NULL,
 last_seen_at TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS capture_versions(
 posting_id TEXT NOT NULL REFERENCES capture_postings(posting_id), version INTEGER NOT NULL,
 job_id INTEGER NOT NULL REFERENCES jobs(id), content_sha TEXT NOT NULL,
 captured_at TEXT NOT NULL, received_at TEXT NOT NULL, posted TEXT NOT NULL DEFAULT '',
 closes TEXT NOT NULL DEFAULT '', is_closed INTEGER NOT NULL DEFAULT 0,
 active_eligible INTEGER NOT NULL DEFAULT 0, eligibility_reason TEXT NOT NULL DEFAULT '',
 request_id TEXT NOT NULL DEFAULT '', PRIMARY KEY(posting_id, version));
CREATE TABLE IF NOT EXISTS capture_observations(
 id INTEGER PRIMARY KEY, posting_id TEXT NOT NULL REFERENCES capture_postings(posting_id),
 version INTEGER NOT NULL, request_id TEXT NOT NULL, observed_url TEXT NOT NULL,
 source_site TEXT NOT NULL DEFAULT '', captured_at TEXT NOT NULL, received_at TEXT NOT NULL,
 outcome TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS capture_aliases(
 alias_key TEXT PRIMARY KEY, posting_id TEXT NOT NULL REFERENCES capture_postings(posting_id),
 source_url TEXT NOT NULL, source_site TEXT NOT NULL DEFAULT '', tenant TEXT NOT NULL DEFAULT '',
 external_job_id TEXT NOT NULL DEFAULT '', requisition_id TEXT NOT NULL DEFAULT '',
 evidence TEXT NOT NULL DEFAULT '', first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS capture_requests(
 request_id TEXT PRIMARY KEY, payload_sha TEXT NOT NULL,
 posting_id TEXT NOT NULL REFERENCES capture_postings(posting_id), version INTEGER NOT NULL,
 result TEXT NOT NULL, detail_path TEXT NOT NULL, received_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS capture_profile_links(
 posting_id TEXT NOT NULL REFERENCES capture_postings(posting_id), profile TEXT NOT NULL,
 job_id INTEGER NOT NULL REFERENCES jobs(id), PRIMARY KEY(posting_id, profile));
CREATE TABLE IF NOT EXISTS capture_assessments(
 posting_id TEXT NOT NULL, version INTEGER NOT NULL, profile TEXT NOT NULL,
 status TEXT NOT NULL, evaluator_version TEXT NOT NULL DEFAULT '',
 fit_label TEXT NOT NULL DEFAULT '', score INTEGER, summary TEXT NOT NULL DEFAULT '',
 details_json TEXT NOT NULL DEFAULT '{}', error_code TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 PRIMARY KEY(posting_id, version, profile),
 FOREIGN KEY(posting_id, version) REFERENCES capture_versions(posting_id, version));
CREATE INDEX IF NOT EXISTS idx_capture_postings_current_job ON capture_postings(current_job_id);
CREATE INDEX IF NOT EXISTS idx_capture_versions_job ON capture_versions(job_id);
CREATE INDEX IF NOT EXISTS idx_capture_versions_sha ON capture_versions(posting_id, content_sha);
CREATE INDEX IF NOT EXISTS idx_capture_observations_posting ON capture_observations(posting_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_capture_aliases_posting ON capture_aliases(posting_id);
CREATE INDEX IF NOT EXISTS idx_capture_aliases_url ON capture_aliases(source_url);
CREATE INDEX IF NOT EXISTS idx_capture_profile_links_profile ON capture_profile_links(profile, job_id);
CREATE INDEX IF NOT EXISTS idx_capture_profile_links_job ON capture_profile_links(job_id);
CREATE INDEX IF NOT EXISTS idx_capture_assessments_status ON capture_assessments(status, updated_at);
CREATE VIEW IF NOT EXISTS history AS SELECT id,person,layer,kind,category,title,employer,location,geography,
 source,url,posted,closes,checked,posting,record,label,has_body,digest FROM jobs;
CREATE VIEW IF NOT EXISTS active AS SELECT * FROM history j WHERE (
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


def database(path):
    db = sqlite3.connect(path, timeout=45)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA cache_size=-60000")
    return db


def sha(data):
    return hashlib.sha256(data).hexdigest()


def day(value):
    out = calendar_day(value)
    if out:
        return out.isoformat()
    if value:
        try:
            return datetime.strptime(str(value).strip(), "%m/%d/%Y").date().isoformat()
        except ValueError:
            pass
    return ""


def field(x, *keys):
    for key in keys:
        v = x.get(key)
        if isinstance(v, dict):
            v = v.get("name") or v.get("text") or v
        if v:
            return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return ""


def body(x):
    return field(
        x,
        "full_description",
        "description",
        "body",
        "descriptionPlain",
        "descriptionHtml",
        "descriptionText",
        "content",
        "jobDescription",
        "card",
        "textBody",
        "description_plain",
    )


def identity(url, fallback):
    try:
        return storage.key(url)
    except (ValueError, TypeError):
        return sha((url or fallback).encode())[:32]


def research_terms(record):
    """Index names of detected skills and families, keeping review text separate."""
    evidence = record.get("research_analysis")
    if not isinstance(evidence, dict):
        return ""
    priority = evidence.get("priority")
    terms = [field(evidence, "family"), field(evidence, "client_family")]
    for hits in (
        evidence.get("skills"),
        priority.get("signals") if isinstance(priority, dict) else None,
    ):
        if isinstance(hits, dict):
            terms.extend(hits)
    return " ".join(terms)


def add(db, who, layer, x, origin, position, label="", hint=""):
    data = json.dumps(x, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
    digest = sha(who.encode() + b"\0" + layer.encode() + b"\0" + data)
    existing = db.execute("SELECT id FROM jobs WHERE digest=?", (digest,)).fetchone()
    if existing:
        i = existing[0]
    else:
        url = field(
            x,
            "posting_url",
            "url",
            "jobUrl",
            "absolute_url",
            "hostedUrl",
            "job_url",
            "link",
            "applyUrl",
            "apply_url",
            "job_link",
        )
        desc = body(x)
        title = field(x, "title", "job_title", "jobTitle", "text", "position", "role", "name")
        employer = (
            field(
                x,
                "employer",
                "company",
                "company_name",
                "companyName",
                "organization",
                "hiringOrganization",
            )
            or hint
        )
        loc = field(
            x,
            "location",
            "locationsText",
            "locationName",
            "place",
            "jobLocation",
            "locations",
            "loc",
        ) or field(
            x.get("categories") or {} if isinstance(x.get("categories"), dict) else {}, "location"
        )
        geo = field(x, "geography", "scope", "geo", "region")
        src = (
            field(x, "source", "site", "provider", "ats_type", "platform", "board")
            or Path(origin).stem
        )
        checked = field(x, "checked", "checked_utc", "fetched_at", "last_seen", "run_at")
        posted = day(
            field(
                x,
                "published",
                "posted_at",
                "datePosted",
                "publishedAt",
                "posted",
                "pub",
                "date_posted",
            )
        )
        closes = day(
            field(
                x,
                "expiry",
                "deadline_or_feed_expiry",
                "application_deadline",
                "expires",
                "validThrough",
                "due",
            )
        )
        if layer == "Library":
            closes = min(filter(None, [closes, deadline(desc)]), default="")
        kind = field(x, "kind") or ("Description" if desc else "Card")
        category = field(x, "category", "family", "job_category")
        key = field(x, "posting") or identity(url, digest)
        record = field(x, "record", "source_id", "id", "global_id", "uuid", "job_id")
        fields = (
            who,
            layer,
            kind,
            category,
            title,
            employer,
            loc,
            geo,
            src,
            url,
            posted,
            closes,
            checked,
            key,
            record,
            label,
            int(bool(desc.strip())),
            digest,
            zlib.compress(data, 2),
        )
        i = db.execute(
            "INSERT INTO jobs VALUES(NULL," + ",".join("?" * len(fields)) + ")", fields
        ).lastrowid
        db.execute(
            "INSERT INTO terms(rowid,words) VALUES(?,?)",
            (
                i,
                " ".join(
                    [
                        title,
                        employer,
                        loc,
                        geo,
                        src,
                        url,
                        category,
                        record,
                        label,
                        desc,
                        research_terms(x) if layer == "Library" else "",
                    ]
                ),
            ),
        )
    db.execute("INSERT INTO provenance VALUES(?,?,?)", (origin, str(position), i))
    return i


def ingest(db, who, run, expected, blob):
    if sha(blob) != expected:
        raise ValueError("batch digest mismatch")
    batch = json.loads(gzip.decompress(blob))
    if batch["person"] != who or batch.get("run", batch["day"]) != run:
        raise ValueError("wrong journal")
    count = 0
    for x in batch["jobs"]:
        if sha(x["full_description"].encode()) != x["description_sha256"]:
            raise ValueError("damaged description")
        key = storage.key(x["posting_url"])
        i = add(db, who, "Library", x, "journal/" + expected, count + 1)
        db.execute("INSERT INTO sightings VALUES(?,?,?,?,?)", (who, run, key, i, x["checked_utc"]))
        count += 1
    for x in batch.get("unchanged", []):
        row = db.execute(
            "SELECT id FROM jobs WHERE person=? AND posting=? AND record=? AND layer='Library' ORDER BY id DESC LIMIT 1",
            (who, x["posting"], x["record"]),
        ).fetchone()
        if not row:
            raise ValueError("missing earlier job")
        db.execute(
            "INSERT INTO sightings VALUES(?,?,?,?,?)",
            (who, run, x["posting"], row[0], x["checked"]),
        )
        count += 1
    if batch.get("summary"):
        db.execute(
            "INSERT INTO coverage VALUES(?,?,?)", (who, run, storage.packed(batch["summary"]))
        )
    db.execute("INSERT INTO runs VALUES(?,?,?,?)", (who, run, expected, count))


def refresh(store, private):
    """Pull both full, immutable journals including externally retained batches."""
    changes = 0
    with closing(database(store / "history.sqlite")) as db:
        for who in PEOPLE:
            wanted = json.loads(storage.request(private, who, "GET", "/runs"))
            known = dict(db.execute("select run,sha from runs where person=?", (who,)))
            if not known.items() <= {r["day"]: r["sha"] for r in wanted}.items():
                raise ValueError("divergent upstream")
            for row in sorted(wanted, key=lambda r: r["day"]):
                run, digest = row["day"], row["sha"]
                if run in known:
                    continue
                if not re.fullmatch("[0-9a-f]{64}", digest):
                    raise ValueError("invalid digest")
                blob = storage.request(private, who, "GET", "/batch/" + digest)
                if sha(blob) != digest:
                    raise ValueError("bad transfer")
                f = store / "journal" / (digest + ".gz")
                f.parent.mkdir(mode=0o700, exist_ok=True)
                if not f.exists():
                    tmp = f.with_suffix(".part")
                    tmp.write_bytes(blob)
                    os.replace(tmp, f)
                if sha(f.read_bytes()) != digest:
                    raise ValueError("journal conflict")
                with db:
                    ingest(db, who, run, digest, blob)
                    if (
                        db.execute("SELECT observed FROM runs WHERE sha=?", (digest,)).fetchone()[0]
                        != row["jobs"]
                    ):
                        raise ValueError("incomplete journal")
                changes += 1
    return changes
