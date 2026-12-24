import runlog
import hashlib
import json
import os
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from datetime import time as walltime
from pathlib import Path
from zoneinfo import ZoneInfo

import crawl_guard
import research_screen
import retry_run
from storage import packed, request

tz = ZoneInfo("America/New_York")
folder = Path("/data")
private = Path("/private")
people = ("developer", "product")


def due(now):
    return (now.date() if now.hour >= 6 else now.date() - timedelta(days=1)).isoformat()


def send():
    failures = []
    for f in sorted(folder.glob("????-??-??-*.gz")):
        receipt = f.with_suffix(".sent")
        person, sep, part = f.stem[11:].partition(".")
        if sep and not (folder / (f.stem[:10] + ".ready")).exists():
            continue
        if person not in people:
            raise ValueError("unknown recipient")
        if receipt.exists() and receipt.stat().st_size == 64:
            continue
        runlog.scheduled(folder, f.stem[:10])
        started = time.monotonic()
        profile = "engineering" if people.index(person) == 0 else "business"
        try:
            payload = f.read_bytes()
            sha = request(private, person, "POST", "/push", payload).decode()
            if sha != hashlib.sha256(payload).hexdigest():
                raise ValueError("batch receipt")
            receipt.write_text(sha)
            runlog.event(
                "delivery",
                "verified",
                profile=profile,
                sequence=int(part) if part.isdecimal() and len(part) <= 10 else 0,
                elapsed_ms=runlog.elapsed(started),
                bytes=len(payload),
            )
            print("Verified upload", f.stem)
        except Exception as e:
            runlog.event(
                "delivery",
                "failed",
                profile=profile,
                sequence=int(part) if part.isdecimal() and len(part) <= 10 else 0,
                elapsed_ms=runlog.elapsed(started),
                exc=e,
                decision="retain for next sync",
            )
            failures.append((f.stem, type(e).__name__))
    if failures:
        raise RuntimeError(failures)


def progress(day, phase):
    summary = defaultdict(Counter)
    candidates = {}
    log = folder / (day + ".health.jsonl")
    if log.exists():
        with log.open() as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if "board_candidates" in row:
                    candidates[row["p"]] = row["board_candidates"]
                    continue
                summary[row["p"]][row["status"]] += 1
    catalog = json.loads((folder / "sources.json").read_text())
    stats = catalog["summary"]
    planned = {
        k: stats[k]
        for k in (
            "original_ats_boards",
            "nc_ats_boards",
            "detail_pages",
            "nc_detail_pages",
            "sitemap_domains",
            "himalayas_queries",
        )
    }
    planned["himalayas_queries"] = len(list(research_screen.queries(catalog)))
    for p in people:
        counts = {k: v.get(p, 0) for k, v in candidates.items() if v.get(p)}
        data = packed(
            dict(
                day=day,
                phase=phase,
                updated=datetime.now(tz).isoformat(timespec="minutes"),
                planned=planned,
                outcomes=summary,
                board_candidates=counts,
            )
        ).encode()
        try:
            request(private, p, "POST", "/progress", data)
        except Exception as exc:
            runlog.event(
                "delivery",
                "progress failed",
                phase=phase,
                exc=exc,
                profile="engineering" if people.index(p) == 0 else "business",
            )
            print("Progress delivery delayed", type(exc).__name__)


def cycle():
    try:
        with retry_run.exclusive(folder):
            process_day(due(datetime.now(tz)))
    except retry_run.CollectionBusy:
        # No attempt marker until we actually own this collection.
        print("Another collection owns the queue. Will recheck on the next tick.", flush=True)


def process_day(day):
    runlog.scheduled(folder, day)
    attempt = folder / (day + ".expanded.attempt")
    if not attempt.exists():
        attempt.touch()
        runlog.event("run", "scheduled")
        with subprocess.Popen(
            [sys.executable, "collect.py", day, str(folder), "--scheduled"]
        ) as proc:
            reason = crawl_guard.watch(proc, folder, day, progress)
        runlog.event("watchdog", reason or "child exited", exit_code=proc.returncode)
        if reason:
            print("Collector stopped", reason, proc.returncode)
            if not crawl_guard.salvage(folder, day, people, reason):
                runlog.event("run", "recovery failed", reason=reason)
                progress(day, "failed")
                raise RuntimeError("collection failed: " + reason)
            runlog.event("watchdog", "checkpoint recovered", reason=reason)
    ready = folder / (day + ".ready")
    pending = ready.exists() and not (folder / (day + ".delivered")).exists()
    if pending:
        progress(day, "syncing")
    send()
    runlog.scheduled(folder, day)
    if pending:
        progress(day, "partial" if (folder / (day + ".partial-run")).exists() else "complete")
        (folder / (day + ".delivered")).touch()
        runlog.event(
            "run", "partial" if (folder / (day + ".partial-run")).exists() else "delivered"
        )

        runlog.snapshot()


def healthy():
    now = datetime.now(tz)
    day = due(now)
    attempt = folder / (day + ".expanded.attempt")
    ready = folder / (day + ".ready")
    if not attempt.exists():
        return retry_run.in_progress(folder)
    if not ready.exists():
        return time.time() - attempt.stat().st_mtime < 18 * 3600 and any(
            b"collect.py" in f.read_bytes()
            for f in Path("/proc").glob("[0-9]*/cmdline")
            if f.exists()
        )
    parts = json.loads(ready.read_text())
    return all(
        (folder / (day + "-" + p + f".{n:06d}.sent")).is_file()
        for p in people
        for n in range(1, parts[p] + 1)
    )


if __name__ == "__main__":
    if sys.argv[1:] == ["health"]:
        sys.exit(0 if healthy() else 1)
    os.umask(0o077)
    while True:
        try:
            cycle()
        except Exception as exc:
            runlog.event("exception", "cycle failed", exc=exc)
            runlog.snapshot()
            print("Cycle failed", type(exc).__name__)
        now = datetime.now(tz)
        target = datetime.combine(now.date() + timedelta(days=now.hour >= 6), walltime(6), tz)
        time.sleep(min(900, max(1, target.timestamp() - time.time())))
