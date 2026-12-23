"""Read-only summaries and request timelines for local, private diagnostic streams."""

import argparse
from collections import Counter, deque
import gzip
import heapq
import json
from pathlib import Path
import re
import sys
import os
import tempfile
import zlib
import runlog


def available(folder):
    base = folder / "diagnostics"
    return sorted(
        (
            p
            for p in base.glob("*")
            if p.is_dir()
            and not p.is_symlink()
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}-[a-z-]+(?:-[a-f0-9]{12})?", p.name)
            and any(p.glob("*.jsonl.gz"))
        ),
        key=lambda p: max(f.stat().st_mtime_ns for f in p.glob("*.jsonl.gz")),
        reverse=True,
    )


def read_file(path, legacy=False):
    try:
        with path.open("rb") if legacy else gzip.open(path, "rb") as stream:
            for line in stream:
                try:
                    data = json.loads(line)
                    if not isinstance(data, dict):
                        raise ValueError
                    if legacy:
                        # Existing health journals are read-only. Do not forward URLs or arbitrary metadata.
                        yield dict(
                            event="legacy",
                            at=str(data.get("checked", ""))[:25],
                            status=runlog.label(data["status"]),
                            source=runlog.label(data["p"]),
                            **(runlog.location(data["url"]) if data.get("url") else {}),
                        )
                    elif all(isinstance(data.get(k), str) for k in ("event", "at", "status")):
                        yield data
                    else:
                        raise ValueError
                except (ValueError, KeyError, TypeError, UnicodeError):
                    yield dict(at="", event="diagnostics", status="invalid record")
    except (EOFError, gzip.BadGzipFile, zlib.error):
        yield dict(at="", event="diagnostics", status="incomplete block")


def events(path):
    if path.is_file():
        yield from read_file(path, legacy=True)
        return
    logs = [read_file(p) for p in sorted(path.glob("*.jsonl.gz")) if not p.is_symlink()]
    yield from heapq.merge(*logs, key=lambda e: e["at"])


def cause(e):
    err = e.get("cause") or e.get("root_error") or e.get("error")
    if err in (
        "robots excluded",
        "non-public address",
        "non-public target",
        "host stopped",
        "cooldown",
        "challenge",
    ):
        return err
    if e["status"] == "challenge":
        return "challenge"
    code = e.get("http")
    if code is not None and code >= 400:
        return "HTTP " + str(code)
    if code is not None and 300 <= code < 400:
        return ""
    if err:
        return err
    if e["status"] == "failed":
        return "unknown transport"
    return ""


def summarize(path, limit=12, host=None, source=None, ref=None, tail=0):
    counts = Counter()
    breakdown = Counter()
    affected = Counter()
    issues = Counter()
    limits = Counter()
    screens = Counter()
    deliveries = Counter()
    timeline = deque(maxlen=tail)
    phases = deque(maxlen=12)
    failures = deque(maxlen=8)
    directory = {}
    stops = Counter()
    slowest = {}
    builds = {}
    totals = {}
    first = last = None
    for e in events(path):
        stage = e["event"]
        status = e["status"]
        src = e.get("source", "-")
        site = e.get("host", "-")
        if host and host != site:
            continue
        if source and source != src and source != e.get("directory"):
            continue
        if ref and ref not in (e.get("ref"), e.get("parent")):
            continue
        if tail:
            timeline.append(e)
        counts["events"] += 1
        first = first or e["at"]
        last = e["at"] or last
        if stage in ("phase", "run", "watchdog", "heartbeat", "diagnostics"):
            phases.append(e)
            if stage == "run":
                totals[e["worker"]] = status
                if "revision" in e:
                    builds[e["worker"]] = e["revision"]
            if stage == "diagnostics":
                counts[status] += 1
        if stage == "http":
            why = cause(e)
            for name in ("wait_ms", "transfer_ms", "dns_ms"):
                if e.get(name, 0) > slowest.get(name, {}).get(name, 0):
                    slowest[name] = {
                        k: e[k]
                        for k in ("at", "host", "ref", "source", "stage", "status", name)
                        if k in e
                    }
            if "transfer_ms" in e or e.get("http") or e.get("stage") == "transfer":
                counts["network_attempts"] += 1
            else:
                counts["preflight_stops"] += 1
            if why:
                issues[why] += 1
                affected[site, src, e.get("stage", "-"), why] += 1
            elif e.get("http", 0) in range(200, 300):
                counts["http_success"] += 1
                if e.get("attempt", 1) > 1:
                    counts["successful_retries"] += 1
            elif e.get("http", 0) in range(300, 400):
                counts["http_redirects"] += 1
            if e.get("attempt", 1) > 1:
                counts["retry_attempts"] += 1
            if e.get("elapsed_ms", 0) >= 15000:
                counts["slow_attempts_15s"] += 1
        elif stage == "request":
            stops[e.get("decision", status)] += 1
        elif stage == "retry":
            counts["retry_scheduled"] += 1
        elif stage == "directory" and status == "refresh failed":
            failures.append(e)
        elif stage == "parse":
            breakdown["parse / " + status] += 1
            affected[site, src, stage, status] += 1
            if e.get("error"):
                failures.append(e)
        elif stage == "exception":
            failures.append(e)
            breakdown[stage + " / " + status] += 1
        elif stage == "delivery":
            deliveries[status] += 1
            if status == "failed":
                counts["upload_failures"] += 1
            if status != "verified":
                failures.append(e)
        elif stage == "outcome":
            if src.startswith("directory/"):
                directory[src] = e
            if status in (
                "no posting",
                "no relevant links",
                "stale or undated",
                "invalid detail",
                "non-html",
                "empty",
                "invalid feed",
                "partial",
            ):
                breakdown[src + " / " + status] += 1
        elif stage == "legacy":
            counts["legacy_records"] += 1
            if status != "ok":
                breakdown[src + " / " + status] += 1
                if status in (
                    "403",
                    "429",
                    "IgnoreRequest",
                    "Limit",
                    "limit",
                    "robots",
                    "DownloadTimeoutError",
                    "gaierror",
                    "cooldown",
                ):
                    affected[site, src, "legacy", status] += 1
        elif stage == "render":
            counts["browser / " + status] += 1
            if status in ("limit", "queue full", "skipped"):
                limits[e.get("limit", e.get("reason", status))] += 1
        elif stage == "screen":
            screens[status] += e["count"]
        elif stage == "queue":
            counts["queue / " + status] += 1
        elif stage == "package":
            totals[e["profile"]] = {
                k: e[k] for k in ("jobs", "nc_matches", "observed", "parts") if k in e
            }
        elif stage == "backoff":
            counts["policy / " + status] += 1
    return dict(
        run=path.name,
        first=first,
        last=last,
        totals=totals,
        revisions=builds,
        stops=dict(stops),
        slowest=slowest,
        counts=dict(counts),
        transport=dict(issues),
        screening=dict(screens),
        browser_limits=dict(limits),
        delivery=dict(deliveries),
        breakdown=dict(breakdown.most_common(limit)),
        top=[
            dict(host=h, source=s, stage=p, cause=w, count=n)
            for (h, s, p, w), n in affected.most_common(limit)
        ],
        directories=directory,
        failures=list(failures),
        progress=list(phases),
        timeline=list(timeline),
    )


def save(path):
    """Atomically replace a private summary. Streams remain authoritative during a run."""
    fd, tmp = tempfile.mkstemp(dir=path, prefix=".summary-")
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(summarize(path), out, indent=2, sort_keys=True)
            out.write("\n")
        os.replace(tmp, path / "summary.json")
    finally:
        Path(tmp).unlink(missing_ok=True)


def diff(current, previous):
    def changes(key):
        a, b = current[key], previous[key]
        return {
            k: a.get(k, 0) - b.get(k, 0) for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)
        }

    return {
        "previous": previous["run"],
        "transport_delta": changes("transport"),
        "stop_delta": changes("stops"),
        "screening_delta": changes("screening"),
        "delivery_delta": changes("delivery"),
        "browser_limit_delta": changes("browser_limits"),
        "count_delta": changes("counts"),
    }


def output(report):
    print(report["run"], report["first"], "to", report["last"])
    for k in (
        "totals",
        "revisions",
        "counts",
        "stops",
        "slowest",
        "transport",
        "browser_limits",
        "screening",
        "delivery",
        "breakdown",
        "comparison",
    ):
        if report.get(k):
            print(k, json.dumps(report[k], sort_keys=True))
    for row in report["top"]:
        print(row["count"], row["host"], row["source"], row["stage"], row["cause"])
    for src, row in sorted(report["directories"].items()):
        print(
            src, row["status"], "targets", row.get("targets", "-"), "NC", row.get("nc_targets", "-")
        )
    for k in ("failures", "progress", "timeline"):
        for e in report[k]:
            print(k, json.dumps(e, separators=(",", ":")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", default=Path("/data"))
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--run", default="latest", help="Run ID or scheduled YYYY-MM-DD")
    parser.add_argument("--legacy", help="Read an older YYYY-MM-DD health journal")
    parser.add_argument("--compare", help="Run ID or previous")
    parser.add_argument("--host")
    parser.add_argument("--source")
    parser.add_argument("--ref")
    parser.add_argument(
        "--url-stdin", action="store_true", help="Fingerprint a known URL locally from stdin"
    )
    parser.add_argument("--tail", type=int, default=0)
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    runs = available(args.folder)
    if args.list:
        print("\n".join(p.name for p in runs))
        return

    def resolve(name):
        for p in runs:
            if name in ("latest", p.name) or p.name == name + "-scheduled":
                return p
        parser.error("run not found, check --list")

    if args.legacy:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.legacy) or args.compare:
            parser.error("use YYYY-MM-DD for a single legacy log")
        path = args.folder / (args.legacy + ".health.jsonl")
        if not path.is_file() or path.is_symlink():
            parser.error("health journal not found")
    else:
        path = resolve(args.run)
    if args.url_stdin:
        args.ref = runlog.fingerprint(sys.stdin.readline().strip())
    kwargs = dict(
        limit=max(1, min(100, args.limit)),
        host=args.host,
        source=args.source,
        ref=args.ref,
        tail=max(0, min(500, args.tail or (25 if args.ref else 0))),
    )
    report = summarize(path, **kwargs)
    if args.compare:
        if args.compare == "previous":

            def kind(p):
                return re.sub("-[a-f0-9]{12}$", "", p.name[11:])

            prior = next((p for p in runs[runs.index(path) + 1 :] if kind(p) == kind(path)), None)
            if prior is None:
                parser.error("no previous run of this type")
        else:
            prior = resolve(args.compare)
        report["comparison"] = diff(report, summarize(prior, **kwargs))
    if args.json:
        print(json.dumps(report))
    else:
        output(report)


if __name__ == "__main__":
    main()
