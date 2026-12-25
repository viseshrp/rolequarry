"""Keep peak memory independent of total daily results. Publish immutable parts."""

import runlog
import gzip
import hashlib
import json
import os
import sqlite3

import time
import product
import retry_run
from daily_research import Daily
from storage import key, packed


def atomic(path, data):
    tmp = path.with_suffix(".partial")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class Results:
    def __init__(self, folder, day, pm_only=False):
        self.pm_only = pm_only
        self.folder = folder
        self.day = day
        self.base = retry_run.offset(folder)
        self.db = sqlite3.connect(folder / "queue.sqlite3")
        self.db.executescript("""
            PRAGMA cache_size=-10000;
            CREATE TABLE IF NOT EXISTS queue(person,posting,rank,local,blob,PRIMARY KEY(person,posting));
            CREATE TABLE IF NOT EXISTS active(person,posting,digest,record,PRIMARY KEY(person,posting));
            CREATE TABLE IF NOT EXISTS pending(person,posting,digest,record,receipt,PRIMARY KEY(person,posting));
            DELETE FROM queue;
        """)
        for (receipt,) in self.db.execute("SELECT DISTINCT receipt FROM pending").fetchall():
            path = folder / receipt
            if path.exists() and path.stat().st_size == 64:
                self.db.execute(
                    "INSERT OR REPLACE INTO active SELECT person,posting,digest,record FROM pending WHERE receipt=?",
                    (receipt,),
                )
        self.db.execute("DELETE FROM pending")
        self.db.commit()
        self.count = 0
        self.last_commit = time.monotonic()
        atomic(folder / "queue-day", day.encode())

    @classmethod
    def resume(cls, folder, day):
        # Reopening via __init__ would clear the very queue being recovered.
        if (folder / "queue-day").read_text() != day:
            raise ValueError("wrong queue day")
        result = cls.__new__(cls)
        result.folder, result.day = folder, day
        result.base = retry_run.offset(folder)
        result.db = sqlite3.connect(
            (folder / "queue.sqlite3").resolve().as_uri() + "?mode=rw", uri=True
        )
        return result

    def put(self, person, row):
        pm = (
            product.assess(row["title"], row["full_description"], row["scope"])
            if person == "product"
            else None
        )
        if self.pm_only and not pm:
            return
        if pm:
            row["product_review"] = pm
        k = key(row["posting_url"])
        prefix = f"R{self.base}-" if self.base else "E-"
        row["record"] = prefix + self.day.replace("-", "") + "-" + k[:20]
        rank = 2 if row["verification"] == "Employer" else 1
        nc = int(row["scope"] == "North Carolina")
        cursor = self.db.execute(
            """INSERT INTO queue VALUES(?,?,?,?,?)
            ON CONFLICT(person,posting) DO UPDATE SET rank=excluded.rank,local=excluded.local,blob=excluded.blob
            WHERE (excluded.rank,excluded.local)>(queue.rank,queue.local)""",
            (person, k, rank, nc, gzip.compress(packed(row).encode(), compresslevel=1, mtime=0)),
        )
        runlog.event(
            "queue",
            "saved" if cursor.rowcount else "duplicate",
            url=row.get("posting_url"),
            source=row.get("source"),
            nc=nc,
            profile="engineering" if person == "developer" else "business",
        )
        self.count += 1
        if self.count % 200 == 0 or time.monotonic() - self.last_commit >= 30:
            self.checkpoint()

    def checkpoint(self, *, final=False):
        """A busy COMMIT leaves SQLite's pending rows intact. Do not replay the callback."""
        try:
            self.db.commit()
        except sqlite3.OperationalError as exc:
            if (
                getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY
                or not self.db.in_transaction
            ):
                raise
            runlog.event("watchdog", "queue commit busy", exc=exc, decision="retry commit")
            if not final:
                # Retry on the next checkpoint or after five seconds of new results.
                self.last_commit = time.monotonic() - 25
                return
            # Do not package or acknowledge the crawl until the last writer succeeds.
            self.db.execute("PRAGMA busy_timeout=60000")
            self.db.commit()
        self.last_commit = time.monotonic()

    def finish(self, person, summary):
        day = self.day
        # Processing failures remain in the journal but are not source groups.
        boards = [
            dict(p=k, status="ok" if v.get("ok") else "failed", **v)
            for k, v in summary.items()
            if k not in ("bulk row", "spider", "backoff", "watchdog")
        ]
        if not any(b["status"] == "ok" for b in boards):
            raise ValueError("no successful sources")
        seq = 0

        def write(entries):
            nonlocal seq
            jobs = [e[0] for e in entries if e[0] is not None]
            refs = [e[1] for e in entries if e[1] is not None]
            if self.base and seq >= 99999:
                raise ValueError("Retry range exhausted")
            run = f"{day}.{self.base + seq + 1:06d}"
            body = packed(
                dict(
                    day=day,
                    run=run,
                    person=person,
                    boards=boards,
                    jobs=jobs,
                    unchanged=refs,
                    summary=summary if seq == 0 else {},
                )
            ).encode()
            data = gzip.compress(body, compresslevel=5, mtime=0)
            if len(body) > 24000000 or len(data) > 10000000:
                if len(entries) < 2:
                    raise ValueError("capture too large for receiver")
                mid = len(entries) // 2
                write(entries[:mid])
                write(entries[mid:])
                return
            seq += 1
            dest = self.folder / f"{day}-{person}.{self.base + seq:06d}.gz"
            if dest.exists():
                raise FileExistsError(dest)
            atomic(dest, data)
            for row, _, k, digest in entries:
                if row:
                    self.db.execute(
                        "INSERT INTO pending VALUES(?,?,?,?,?)",
                        (person, k, digest, row["record"], dest.with_suffix(".sent").name),
                    )

        chunk = []
        size = 0
        unchanged = 0
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS queue_order ON queue(person,local DESC,rank DESC,posting)"
        )
        daily = Daily(
            self.folder,
            day,
            person,
            self.db.execute("SELECT count(*) FROM queue WHERE person=?", (person,)).fetchone()[0],
        )
        cursor = self.db.execute(
            """SELECT q.posting,q.blob,a.digest,a.record FROM queue q
                LEFT JOIN active a USING(person,posting) WHERE q.person=? ORDER BY q.local DESC,q.rank DESC,q.posting""",
            (person,),
        )
        for k, blob, old, record, row in daily.rows(cursor):
            capture = {n: x for n, x in row.items() if n not in ("record", "checked_utc")}
            source_check = None
            parser_check = None
            if "fetched_at" in row.get("source_fields", {}):
                capture["source_fields"] = dict(row["source_fields"])
                parser_check = capture["source_fields"].pop("fetched_at")
            if row["source"].startswith("Stapply/"):
                capture["raw_record"] = dict(row["raw_record"])
                source_check = capture["raw_record"].pop("fetched_at", None)
            digest = hashlib.sha256(
                json.dumps(capture, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()
            daily.observe(k, row, old, old == digest)
            if old == digest:
                chunk.append(
                    (
                        None,
                        dict(
                            posting=k,
                            record=record,
                            checked=row["checked_utc"],
                            source_check=source_check,
                            parser_check=parser_check,
                        ),
                        k,
                        digest,
                    )
                )
                unchanged += 1
            else:
                chunk.append((row, None, k, digest))
                size += len(blob)
            if len(chunk) >= 350 or size >= 4000000:
                write(chunk)
                chunk = []
                size = 0
        if chunk or not seq:
            write(chunk)
        self.db.commit()
        daily.finish()
        stats = self.db.execute(
            "SELECT count(*),coalesce(sum(local),0) FROM queue WHERE person=?", (person,)
        ).fetchone()
        print(
            "Ready",
            person,
            "matches",
            stats[0],
            "NC",
            stats[1],
            "unchanged",
            unchanged,
            "parts",
            seq,
        )
        runlog.event(
            "package",
            "ready",
            profile="engineering" if person == "developer" else "business",
            jobs=stats[0],
            nc_matches=stats[1],
            observed=unchanged,
            parts=seq,
        )
        return seq
