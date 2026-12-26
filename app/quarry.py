"""Initialize, import, and browse a local RoleQuarry archive."""

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import duckdb
import lake_index as lake
from role_scope import today

DB = "history.sqlite"
FEED_COLUMNS = (
    "title",
    "company",
    "location",
    "url",
    "posted_at",
    "application_deadline",
    "ats_type",
    "description",
)


def initialize(store):
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = store / DB
    target.touch(mode=0o600, exist_ok=False)
    with closing(lake.database(target)) as db:
        db.executescript(lake.SCHEMA)


LAYERS = (
    "Library",
    "Browser",
    "Discovery",
    "Weekly",
    "Queue",
    "Recovery",
    "Assessment",
    "BA review",
    "Source text",
)


def import_rows(store, profile, source, layer="Library"):
    """Take one coherent snapshot per input. Replaying a file has no effect."""
    with source.open("rb") as stream, closing(lake.database(store / DB)) as db, db:
        fingerprint = hashlib.file_digest(stream, "sha256").hexdigest()
        origin = f"jsonl/{profile}/{layer}/{fingerprint}"
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM sources WHERE path=?", (origin,)).fetchone():
            return 0
        count = 0
        digest = hashlib.sha256()
        stream.seek(0)
        for number, line in enumerate(stream, 1):
            digest.update(line)
            if not line.strip():
                continue
            entry = json.loads(line)
            if not isinstance(entry, dict) or not lake.field(
                entry, "title", "job_title", "jobTitle"
            ):
                raise ValueError(f"Missing job title on line {number}")
            job = lake.add(db, profile, layer, entry, origin, number)
            if (
                layer == "Assessment"
                and not db.execute("SELECT 1 FROM reviewed WHERE job=?", (job,)).fetchone()
            ):
                assessment = entry.get("assessment") or entry
                if not isinstance(assessment, dict):
                    raise ValueError(f"Invalid assessment on line {number}")
                fields = (
                    "grade",
                    "rank",
                    "title",
                    "employer",
                    "location",
                    "category",
                    "reason",
                    "pitch",
                    "cautions",
                    "status",
                    "url",
                )
                values = [lake.field(assessment, k) or lake.field(entry, k) for k in fields]
                key = db.execute(
                    "INSERT INTO assessments VALUES (NULL,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (*values, json.dumps(assessment)),
                ).lastrowid
                db.execute("INSERT INTO reviewed VALUES(?,?)", (key, job))
            count += 1
        if digest.hexdigest() != fingerprint:
            raise ValueError("Input changed during import")
        db.execute(
            "INSERT INTO sources VALUES(?,?,?,?,?)",
            (origin, fingerprint, stream.tell(), count, "JSONL"),
        )
    return count


def import_feed(store, source):
    """Copy a Parquet snapshot and catalog its relative path, digest and row count."""
    raw = store / "raw"
    raw.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=raw) as scratch:
        copy = Path(scratch) / "snapshot.parquet"
        shutil.copyfile(source, copy)
        with copy.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
        dest = raw / (sha + ".parquet")
        with closing(
            duckdb.connect(
                config={"autoinstall_known_extensions": False, "autoload_known_extensions": False}
            )
        ) as con:
            rel = con.read_parquet(str(copy))
            missing = set(FEED_COLUMNS) - set(rel.columns)
            if missing:
                raise ValueError("Missing feed columns: " + ", ".join(sorted(missing)))
            if {"filename", "file_row_number"} & set(rel.columns):
                raise ValueError("Feed uses reserved file metadata fields")
            rows = rel.count("*").fetchall()[0][0]
        with closing(lake.database(store / DB)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if dest.exists():
                with dest.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                        raise ValueError("Stored feed differs from its digest")
            else:
                os.replace(copy, dest)
            result = db.execute(
                "INSERT OR IGNORE INTO feeds VALUES(?,?,?,?)",
                (str(dest.relative_to(store)), sha, dest.stat().st_size, rows),
            )
            return rows if result.rowcount else 0


def example(store):
    initialize(store)
    rows = [
        (
            "developer",
            "Python Backend Developer",
            "Juniper Relay",
            "Raleigh, NC",
            2,
            "Build Python and PostgreSQL APIs for a regional rail network. Hybrid, two days per week.",
        ),
        (
            "product",
            "Product Owner",
            "Copper Finch",
            "Durham, NC",
            7,
            "Prioritize the billing roadmap and run customer interviews. Define acceptance criteria for the payments team.",
        ),
        (
            "product",
            "Business Analyst",
            "Willow Ledger",
            "Charlotte, NC",
            12,
            "Translate merchant onboarding requirements into user stories. Lead UAT for a bank reconciliation tool.",
        ),
        (
            "developer",
            "Software Engineer",
            "Meadow Signal",
            "Remote, US",
            96,
            "Maintain Python data pipelines. This older snapshot appears in history only.",
        ),
    ]
    for i, (profile, title, company, location, age, body) in enumerate(rows, 1):
        stamp = str(today() - timedelta(days=age))
        record = dict(
            title=title,
            company=company,
            location=location,
            source="Fictional sample",
            description=body,
            published=stamp,
            checked=stamp,
            url=f"https://example.org/jobs/{i}",
        )
        with closing(lake.database(store / DB)) as db, db:
            lake.add(db, profile, "Library", record, "examples", i)
    with tempfile.TemporaryDirectory() as tmp, closing(duckdb.connect()) as con:
        feed = Path(tmp) / "example.parquet"
        con.execute(
            "CREATE TABLE examples (" + ", ".join(k + " VARCHAR" for k in FEED_COLUMNS) + ")"
        )
        con.execute(
            "INSERT INTO examples VALUES (?,?,?,?,?,?,?,?)",
            [
                "Product Analyst",
                "Granite Birch",
                "Cary, NC",
                "https://example.org/jobs/5",
                str(today()),
                "",
                "Sample feed",
                "Use SQL to measure product adoption.",
            ],
        )
        con.table("examples").write_parquet(str(feed))
        import_feed(store, feed)


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--store", type=Path, default=Path("var/archive"))
    commands = p.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create an empty archive")
    rows = commands.add_parser("import-jsonl", help="Read one JSON object per line")
    rows.add_argument("profile", choices=lake.PEOPLE)
    rows.add_argument("--layer", choices=LAYERS, default="Library")
    rows.add_argument("file", type=Path)
    feed = commands.add_parser("import-feed", help="Keep a local copy of a Parquet feed")
    feed.add_argument("file", type=Path)
    pull = commands.add_parser(
        "sync", help="Replay both authenticated journals into a local archive"
    )
    pull.add_argument("reader_directory", type=Path)
    for verb in ("serve", "demo"):
        web = commands.add_parser(verb)
        web.add_argument("--port", type=int, default=18139)
        if verb == "serve":
            web.add_argument(
                "--enable-captures",
                action="store_true",
                help="Enable authenticated POST/HEAD /api/v1/captures on loopback (test/dev use)",
            )
            web.add_argument(
                "--private",
                type=Path,
                default=None,
                help="Private directory containing extension-keys.json when --enable-captures is set",
            )
    commands.add_parser("migrate", help="Idempotently upgrade archive schema for browser captures")
    rec = commands.add_parser(
        "recover-assessments", help="Re-run failed or pending capture assessments from stored versions"
    )
    rec.add_argument("--private", type=Path, default=None)
    rec.add_argument("--failed-only", action="store_true")
    rep = commands.add_parser(
        "replay-captures", help="Replay persisted browser captures from <store>/captures/captures.jsonl"
    )
    rep.add_argument("--private", type=Path, default=None)
    import research

    research.configure(
        commands.add_parser(
            "research", help="Recover captures, audit sources and export role reports"
        )
    )
    args = p.parse_args()
    if args.command == "research":
        research.run(args)
        return
    store = args.store.resolve()
    if args.command == "demo":
        # The demo never opens an existing archive or starts the crawler.
        with tempfile.TemporaryDirectory(prefix="rolequarry-") as root:
            example(Path(root))
            serve(Path(root), args.port)
        return
    if args.command == "init":
        initialize(store)
        return
    if not (store / DB).is_file():
        p.error("Initialize the archive first with the init command")
    if args.command == "serve":
        serve(
            store,
            args.port,
            enable_captures=getattr(args, "enable_captures", False),
            private_dir=getattr(args, "private", None),
        )
    elif args.command == "migrate":
        import capture_store

        capture_store.ensure_migrated(store / DB)
        print("Migration complete")
    elif args.command == "recover-assessments":
        import capture_store

        out = capture_store.recover_assessments(
            store / DB, private_dir=args.private, include_pending=not args.failed_only
        )
        print(json.dumps({"recovered": out}, indent=2))
    elif args.command == "replay-captures":
        import capture_store

        out = capture_store.replay_recovery_journal(store / DB, store, private_dir=args.private)
        print(json.dumps(out, indent=2))
    elif args.command == "import-jsonl":
        print("Imported records", import_rows(store, args.profile, args.file, args.layer))
    elif args.command == "import-feed":
        print("Imported feed rows", import_feed(store, args.file))
    elif args.command == "sync":
        print("Imported batches", lake.refresh(store, args.reader_directory))


def serve(store, port, enable_captures=False, private_dir=None):
    if not 1 <= port <= 65535:
        raise ValueError("Port outside valid range")
    import time

    os.environ["TZ"] = "America/New_York"
    if hasattr(time, "tzset"):
        time.tzset()
    import lake_web

    print(f"RoleQuarry is starting at http://127.0.0.1:{port}/", flush=True)
    lake_web.serve_offline(store, port, enable_captures=enable_captures, private_dir=private_dir)


if __name__ == "__main__":
    try:
        main()
    except FileExistsError as e:
        sys.exit(f"Already exists: {e.filename}")
