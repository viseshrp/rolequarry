"""Weekly hard deletion from RoleQuarry. Original evidence lives outside SQLite."""

import gzip
import hashlib
import json
import os
import sqlite3
import time as clock
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from role_scope import calendar_day

EASTERN = ZoneInfo("America/New_York")
FIRST = date(2000, 1, 2)
DAYS = 90


def latest(now):
    """Most recent scheduled Sunday in Eastern time, including missed runs."""
    local = now.astimezone(EASTERN)
    sunday = local.date() - timedelta(days=(local.weekday() + 1) % 7)
    if local < datetime.combine(sunday, time(23), EASTERN):
        sunday -= timedelta(days=7)
    return sunday if sunday >= FIRST else None


def cutoff(day):
    if day < FIRST or day.weekday() != 6:
        raise ValueError("invalid retention date")
    return day - timedelta(days=DAYS)


def expired(value, before):
    posted = calendar_day(value)
    if posted is None and value:
        try:
            posted = datetime.strptime(str(value).strip(), "%m/%d/%Y").date()
        except ValueError:
            pass
    return posted is not None and posted < before


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS retention_runs(
        sunday TEXT PRIMARY KEY, cutoff TEXT NOT NULL, removed INTEGER NOT NULL,
        postings INTEGER NOT NULL, backup TEXT, completed TEXT NOT NULL)""")
    db.execute("CREATE TABLE IF NOT EXISTS retired_refs(digest TEXT PRIMARY KEY) WITHOUT ROWID")
    db.execute(
        "CREATE TABLE IF NOT EXISTS retention_sequence(singleton INTEGER PRIMARY KEY CHECK(singleton=1), last_id INTEGER)"
    )
    db.execute(
        "INSERT OR IGNORE INTO retention_sequence SELECT 1,coalesce(max(id),0) FROM snapshots"
    )


def status(db):
    r = db.execute(
        "SELECT sunday,cutoff,removed,postings,completed FROM retention_runs ORDER BY sunday DESC LIMIT 1"
    ).fetchone()
    return dict(zip(("sunday", "cutoff", "removed", "postings", "completed"), r)) if r else {}


def fingerprint(posting, record):
    return hashlib.sha256(json.dumps([posting, record], ensure_ascii=True).encode()).hexdigest()


def advance(db, high=0):
    # IDs may have been bookmarked or cached. Never reuse a deleted snapshot ID.
    db.execute(
        """UPDATE retention_sequence SET last_id=max(last_id,?,
        coalesce((SELECT max(id) FROM snapshots),0)) WHERE singleton=1""",
        (high,),
    )
    return db.execute("SELECT last_id FROM retention_sequence WHERE singleton=1").fetchone()[0]


def folder(path):
    return Path(path).parent / "retention"


def write_file(target, write):
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".partial")
    with temp.open("wb") as f:
        os.fchmod(f.fileno(), 0o600)
        write(f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, target)
    if os.name == "posix":
        fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def batch(path, sha):
    data = (folder(path) / "journal" / (sha + ".gz")).read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError("retention journal mismatch")
    return data


def preserve(path, sha, data):
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError("invalid journal evidence")
    target = folder(path) / "journal" / (sha + ".gz")
    if not target.exists():
        write_file(target, lambda f: f.write(data))
    if batch(path, sha) != data:
        raise ValueError("cannot verify journal backup")


def archive(path, db, day):
    # Stream recoverable originals and associations. No candidate data in logs.
    target = folder(path) / (day.isoformat() + ".jsonl.gz")
    checksum = hashlib.sha256()

    def save(stream):
        with gzip.GzipFile(fileobj=stream, mode="wb", compresslevel=3, mtime=0) as out:
            for table, key in [
                ("snapshots", "id"),
                ("captures", "snapshot_id"),
                ("observations", "snapshot_id"),
            ]:
                sql = f"SELECT * FROM {table} WHERE {key} IN (SELECT id FROM purge)"
                cursor = db.execute(sql)
                fields = [c[0] for c in cursor.description]
                for row in cursor:
                    line = (
                        json.dumps(
                            [table, dict(zip(fields, row))],
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                        + "\n"
                    ).encode()
                    checksum.update(line)
                    out.write(line)

    write_file(target, save)
    verified = hashlib.sha256()
    with gzip.open(target, "rb") as source:
        while part := source.read(1024**2):
            verified.update(part)
    if verified.digest() != checksum.digest():
        raise ValueError("recovery copy mismatch")
    return checksum.hexdigest()


def run(path, day):
    """One transaction per person and scheduled week. Roll back on any failure."""
    before = cutoff(day)
    with closing(sqlite3.connect(path, timeout=90)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        previous = status(db)
        if previous and previous["sunday"] >= day.isoformat():
            return previous
        db.create_function("older", 1, lambda value: expired(value, before))
        db.execute("CREATE TEMP TABLE purge(id INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO purge SELECT id FROM snapshots WHERE older(published)")
        count, unique = db.execute("""SELECT count(*),count(DISTINCT posting) FROM snapshots
                                   WHERE id IN (SELECT id FROM purge)""").fetchone()
        backup = None
        if count:
            backup = archive(path, db, day)
            # A batch may contain retained AND retired rows. Its original digest
            # and authenticated replay must keep working for offline mirrors.
            affected = db.execute("""SELECT sha FROM hub_runs WHERE payload IS NOT NULL AND day IN
                (SELECT run FROM observations WHERE snapshot_id IN (SELECT id FROM purge))""").fetchall()
            for (sha,) in affected:
                blob = db.execute("SELECT payload FROM hub_runs WHERE sha=?", (sha,)).fetchone()[0]
                preserve(path, sha, blob)
            advance(db)
            db.executemany("UPDATE hub_runs SET payload=NULL WHERE sha=?", affected)
            db.create_function("fingerprint", 2, fingerprint)
            db.execute("""INSERT OR IGNORE INTO retired_refs SELECT fingerprint(posting,record)
                       FROM snapshots WHERE id IN (SELECT id FROM purge)""")
            # FTS5 external content needs its original column values for deletion.
            db.execute("""INSERT INTO search(search,rowid,title,employer,location,category,description)
                SELECT 'delete',id,title,employer,location,category,description
                FROM snapshots WHERE id IN (SELECT id FROM purge)""")
            db.execute("DELETE FROM observations WHERE snapshot_id IN (SELECT id FROM purge)")
            db.execute("DELETE FROM captures WHERE snapshot_id IN (SELECT id FROM purge)")
            deleted = db.execute(
                "DELETE FROM snapshots WHERE id IN (SELECT id FROM purge)"
            ).rowcount
            if count != deleted:
                raise ValueError("retention count mismatch")
        db.execute(
            "INSERT INTO retention_runs VALUES (?,?,?,?,?,?)",
            (
                day.isoformat(),
                before.isoformat(),
                count,
                unique,
                backup,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        return status(db)


def mirror(path, state, now):
    if not state.get("sunday"):
        return {}
    day = date.fromisoformat(state["sunday"])
    due = latest(now)
    if not due or day > due or state["cutoff"] != cutoff(day).isoformat():
        raise ValueError("unexpected retention date")
    return run(path, day)


def next_run(now):
    due = latest(now)
    upcoming = due + timedelta(days=7) if due else FIRST
    return datetime.combine(upcoming, time(23), EASTERN)


def serve(path, person):
    """A service-local clock. No incoming request can trigger deletion."""
    while True:
        try:
            now = datetime.now(EASTERN)
            due = latest(now)
            if due:
                with closing(sqlite3.connect(path, timeout=30)) as db:
                    last = status(db).get("sunday", "")
                if last < due.isoformat():
                    result = run(path, due)
                    print("Weekly retention", person, due, "removed", result["removed"], flush=True)
            target = next_run(now)
            clock.sleep(max(1, min(900, target.timestamp() - clock.time())))
        except Exception as exc:
            print("Retention retry", person, type(exc).__name__, flush=True)
            clock.sleep(300)
