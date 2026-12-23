"""Bound collection without rerunning a crawl or losing the committed queue."""

import runlog
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import os
import signal
import subprocess
import time

import batches
from storage import packed

HARD_LIMIT = 18 * 3600
STALL = 35 * 60
TICK = 60


def event(folder, day, status):
    entry = dict(p="watchdog", status=status, checked=datetime.now(timezone.utc).isoformat())
    with (folder / (day + ".health.jsonl")).open("a") as log:
        log.write(packed(entry) + "\n")


def progress_key(folder, day):
    # Renderer limits and cooldown skips are still real scheduler progress.
    names = [
        day + ".health.jsonl",
        "queue.sqlite3",
        "queue.sqlite3-journal",
        "cache/stapply/download.partial",
    ]
    files = [folder / name for name in names]
    files.extend(folder.glob(day + "-*.gz"))
    result = []
    for path in files:
        try:
            stat = path.stat()
            result.append((path.name, stat.st_size, stat.st_mtime_ns))
        except FileNotFoundError:
            pass
    return sorted(result)


def watch(proc, folder, day, progress):
    started = changed = update = time.monotonic()
    previous = None
    diagnosed = False
    interrupts = 0
    active = folder / (day + ".scrapy-active")
    while proc.poll() is None:
        now = time.monotonic()
        current = progress_key(folder, day)
        if previous != current:
            previous, changed, diagnosed = current, now, False
        if now - started >= HARD_LIMIT or now - changed >= STALL:
            why = "deadline" if now - started >= HARD_LIMIT else "stalled"
            # Reap before reading SQLite or deciding whether the child failed.
            runlog.event(
                "watchdog",
                why,
                elapsed_ms=int((now - started) * 1000),
                idle_s=int(now - changed),
                decision="kill",
            )
            proc.kill()
            proc.wait()
            return why
        remaining = min(STALL - (now - changed), HARD_LIMIT - (now - started))
        if not diagnosed and remaining <= 300 and (folder / (day + ".trace-enabled")).exists():
            runlog.event(
                "watchdog",
                "request stack",
                elapsed_ms=int((now - started) * 1000),
                idle_s=int(now - changed),
            )
            proc.send_signal(signal.SIGUSR1)
            diagnosed = True
        # Scrapy implements graceful, fast, then reactor stop. The third path
        # still returns from CrawlerProcess.start() and drains the SQLite tail.
        if (
            interrupts < 3
            and remaining <= 240 - interrupts * 60
            and active.exists()
            and active.read_text() == str(proc.pid)
            and not any(folder.glob(day + "-*.gz"))
        ):
            reason = "deadline" if now - started >= HARD_LIMIT - 240 else "stalled"
            batches.atomic(
                folder / (day + ".partial-run"),
                packed(dict(reason=reason, stage=interrupts + 1)).encode(),
            )
            runlog.event(
                "watchdog",
                "interrupt",
                reason=reason,
                stage_number=interrupts + 1,
                idle_s=int(now - changed),
            )
            proc.send_signal(signal.SIGINT)
            interrupts += 1
            print("Scrapy shutdown request", reason, interrupts)
        if now >= update:
            progress(day, "collecting")
            update = now + 900
        try:
            proc.wait(timeout=max(1, min(TICK, HARD_LIMIT - (time.monotonic() - started))))
        except subprocess.TimeoutExpired:
            pass
    return "exited" if proc.returncode else None


def salvage(folder, day, people, reason):
    """Only the scheduler-owned queue for this day, never previously published parts."""
    ready = folder / (day + ".ready")
    if ready.exists():
        return True
    marker = folder / "queue-day"
    if (
        not marker.exists()
        or marker.read_text() != day
        or any(folder.glob(day + "-*.gz"))
        or any(folder.glob(day + "-*.sent"))
    ):
        return False
    event(folder, day, "partial " + reason)
    summary = defaultdict(Counter)
    with (folder / (day + ".health.jsonl")).open() as log:
        for line in log:
            try:
                row = json.loads(line)
                if "board_candidates" not in row:
                    summary[row["p"]][row["status"]] += 1
            except (KeyError, TypeError, ValueError):
                continue
    if not any(v["ok"] for v in summary.values()):
        return False
    result = batches.Results.resume(folder, day)
    try:
        count = result.db.execute("SELECT count(*) FROM queue").fetchone()[0]
        if not count or result.db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            return False
        if result.db.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
            return False
        parts = {p: result.finish(p, summary) for p in people}
        if sum(parts.values()) == 0:
            return False
        batches.atomic(
            folder / (day + ".partial-run"), packed(dict(reason=reason, rows=count)).encode()
        )
        batches.atomic(ready, packed(parts).encode())
        return True
    finally:
        result.db.close()


def diagnose(spider):
    """Emit function names and counts only, never request URLs or task locals."""
    import asyncio

    waits = Counter()
    for task in asyncio.all_tasks():
        frame = task.get_coro()
        names = []
        while frame is not None and len(names) < 12:
            names.append(getattr(frame, "__qualname__", type(frame).__name__))
            frame = getattr(frame, "cr_await", None)
        waits["/".join(names)] += 1
    engine = spider.crawler.engine
    for wait, count in waits.most_common(12):
        runlog.event("watchdog", "async wait", where=wait[-84:], count=count)
    print(
        "Idle diagnostics",
        packed(
            dict(
                active=len(engine.downloader.active),
                browser=len(spider.browser.tasks),
                pending=len(spider.browser.pending),
                waits=waits.most_common(12),
            )
        ),
    )


def enable_trace(folder, day):
    # Stack locations only. No locals, HTTP bodies or credentials.
    import faulthandler

    faulthandler.register(signal.SIGUSR1)
    batches.atomic(folder / (day + ".trace-enabled"), str(os.getpid()).encode())
