"""Private, per-run crawler diagnostics. Only typed fields can cross this boundary."""

import atexit
from collections import Counter
from datetime import datetime, timezone
from functools import wraps
from hashlib import sha256
import gzip
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4

# Scheduler and worker have separate streams. Each block is a complete gzip member,
# so a crashed worker doesn't make the earlier part of the trace unreadable.
MAX_BYTES = 64 * 1024**2
current = None
warned = False
SAFE_ERRORS = {
    "incomplete directory",
    "registration pages changed",
    "bad registry page",
    "registry page budget exceeded",
    "oversized directory",
    "missing organization",
    "chamber index changed",
    "unexpected park pagination",
    "empty tenant page",
    "unexpected profile link",
    "empty directory",
    "oversized export",
    "batch receipt",
    "cooldown",
    "challenge",
    "non-public target",
    "host stopped",
    "non-public address",
    "too many feed redirects",
    "unexpected feed host",
    "unsafe feed target",
    "crawler did not run",
    "missing issuer certificate",
    "stale catalog",
    "empty feed",
    "invalid feed",
}
ROUTES = frozenset(
    "robots.txt sitemap.xml jobs job careers career openings postings positions search employment api boards list directory companies company members public apply detail details".split()
)
LABEL = re.compile(r"[A-Za-z0-9][a-zA-Z0-9_ ./+:-]{0,85}\Z")
NAME = re.compile(r"[a-z0-9]([a-z0-9.-]{0,250})\.[a-z]{2,20}\Z")
TEXT = {
    "source",
    "directory",
    "cause",
    "where",
    "error",
    "root_error",
    "decision",
    "scope",
    "profile",
    "kind",
    "stage",
    "method",
    "media",
    "phase",
    "workflow",
    "state",
    "revision",
    "limit",
    "retained",
    "resolution",
    "worker",
    "reason",
    "strategy",
    "step",
    "service",
}
NUMBERS = set(
    """http retry_after_ms attempt redirects elapsed_ms wait_ms transfer_ms dns_ms timeout_ms
 bytes rows kept matched nc nc_targets targets locations organizations leads planned states cached
 seconds strikes active pending browser age_s idle_s exit_code interrupted parts observed errors
 queued helpers count total available minimum matched_nc response_bytes requested served assets
 dropped seen skipped jobs pages links boards sequence pid stage_number duration_ms sample_ms
 inflight rejections failures successes quota_left remaining_ms delay_ms queue_bytes priority cancelled
 nc_matches duplicate newer replaced queued_ms until_ms affected rejected saved""".split()
)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def elapsed(started):
    return max(0, round((time.monotonic() - started) * 1000))


def fingerprint(url):
    return sha256(str(url).encode("utf-8", "replace")).hexdigest()[:20]


def label(value):
    value = str(value)
    return value if LABEL.fullmatch(value) and "://" not in value else "other"


def domain(value):
    host = str(value or "").lower().rstrip(".")
    if NAME.fullmatch(host) and not host.endswith(
        (".internal", ".local", ".localhost", ".lan", ".onion")
    ):
        return host
    return "redacted"


def location(url):
    fields = dict(ref=fingerprint(url))
    try:
        parsed = urlsplit(url)
        fields["host"] = domain(parsed.hostname)
        # Never write query strings, credentials, path IDs, signed locations or fragments.
        parts = [p if p in ROUTES else "_" for p in parsed.path.lower().split("/") if p]
        fields["route"] = "/" + "/".join(parts[:8])
    except (ValueError, TypeError, AttributeError):
        pass
    return fields


def error_fields(exc):
    # Match known messages only. HTTP and parser exceptions can contain entire
    # responses, signed requests, account identifiers and credentials.
    e = exc
    fields = {"error": label(type(exc).__name__)}
    code = getattr(exc, "code", None)
    if isinstance(code, int) and 100 <= code <= 599:
        fields["http"] = code
    tb = exc.__traceback__
    while tb:
        file = Path(tb.tb_frame.f_code.co_filename)
        if file.parent == Path(__file__).parent:
            fields["where"] = label(f"{file.name}:{tb.tb_lineno}:{tb.tb_frame.f_code.co_name}")
        tb = tb.tb_next
    for _ in range(6):
        if type(e).__name__ == "IgnoreRequest":
            message = str(e)
            if message.startswith("Forbidden by robots.txt"):
                fields["cause"] = "robots excluded"
            elif message.startswith("Filtered offsite request"):
                fields["cause"] = "offsite request"
            elif "DOWNLOAD_MAXSIZE" in message:
                fields["cause"] = "response size limit"
            elif "MAX_ENCODING" in message:
                fields["cause"] = "encoding limit"
        if e.args and isinstance(e.args[0], str) and e.args[0] in SAFE_ERRORS:
            fields["cause"] = e.args[0]
        below = e.__cause__ or getattr(e, "reason", None) or e.__context__
        if not isinstance(below, BaseException):
            reasons = getattr(e, "reasons", None)
            below = getattr(reasons[0], "value", None) if reasons else None
        if not isinstance(below, BaseException) or below is e:
            break
        e = below
    fields["root_error"] = label(type(e).__name__.lstrip("_"))
    if isinstance(getattr(e, "errno", None), int):
        fields["errno"] = e.errno
    return fields


def warn(exc):
    global warned
    if not warned:
        warned = True
        print("Diagnostics degraded:", type(exc).__name__, file=sys.stderr, flush=True)


def guarded(func):
    @wraps(func)
    def safe(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as exc:
            warn(exc)

    return safe


class Stream:
    def __init__(self, folder, run, worker):
        self.run = run
        self.worker = worker
        if not re.fullmatch(r"[\d-]{10}-[a-z-]+(?:-[a-f0-9]{12})?", run) or worker not in (
            "collector",
            "scheduler",
            "refresh",
        ):
            raise ValueError("invalid diagnostic stream")
        root = Path(folder) / "diagnostics" / run
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = root / (worker + ".jsonl.gz")
        self.written = self.path.stat().st_size if self.path.exists() else 0
        self.buffer = bytearray()
        self.updated = self.start = time.monotonic()
        self.counters = Counter()
        self.capped = False
        self.sequence = 0
        self.inflight = {}
        self.last = "startup"

    def write(self, data, urgent=False):
        self.sequence += 1
        data.update(at=now(), run=self.run, worker=self.worker, seq=self.sequence)
        self.buffer.extend(
            (json.dumps(data, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
        )
        if urgent or len(self.buffer) >= 65536 or time.monotonic() - self.updated >= 5:
            self.flush()

    def flush(self):
        if not self.buffer:
            return
        payload = gzip.compress(bytes(self.buffer), compresslevel=1, mtime=0)
        self.buffer.clear()
        self.updated = time.monotonic()
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "ab") as f:
            f.write(payload)
        self.written += len(payload)

    def drain(self):
        counts, self.counters = self.counters, Counter()
        for (source, reason), n in counts.items():
            self.write(dict(event="screen", source=source, status=reason, count=n))
        self.flush()


@guarded
def snapshot():
    if current:
        import diagnose

        current.drain()
        diagnose.save(current.path.parent)


@guarded
def finish():
    global current
    if current:
        completed = current
        current = None
        completed.drain()


atexit.register(finish)


@guarded
def begin(folder, day, mode, worker="collector"):
    global current
    finish()
    run = day + "-" + mode
    if mode != "scheduled":
        run += "-" + uuid4().hex[:12]
    current = Stream(folder, run, worker)
    build = sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        build.update(path.name.encode() + b"\0" + path.read_bytes())
    event("run", "started", workflow=mode, pid=os.getpid(), revision=build.hexdigest()[:16])
    print("Diagnostics", run, flush=True)


@guarded
def scheduled(folder, day):
    global current
    if not current or current.run != day + "-scheduled":
        finish()
        current = Stream(folder, day + "-scheduled", "scheduler")


@guarded
def event(event_type, status, *, url=None, host=None, exc=None, parent=None, **fields):
    if not current:
        return
    urgent = event_type in ("run", "phase", "watchdog", "delivery", "heartbeat", "exception")
    if current.written >= MAX_BYTES and not urgent:
        if not current.capped:
            current.capped = True
            current.write(dict(event="diagnostics", status="detail cap reached"), True)
        return
    data = dict(event=label(event_type), status=label(status))
    if url:
        data.update(location(url))
    elif host:
        data["host"] = domain(host)
    if parent:
        data["parent"] = fingerprint(parent)
    if exc is not None:
        data.update(error_fields(exc))
    for k, v in fields.items():
        if k in NUMBERS and isinstance(v, (int, float)):
            data[k] = int(v)
        elif k in TEXT and isinstance(v, str) and v:
            data[k] = label(v)
    if event_type == "phase":
        current.last = data["status"]
    if event_type == "run":
        data["duration_ms"] = elapsed(current.start)
    current.write(data, urgent)


@guarded
def phase(name):
    if current:
        current.drain()
        event("phase", name, elapsed_ms=elapsed(current.start))


@guarded
def screen(item, reason):
    if current:
        source = label(item.get("source", "unknown"))
        if len(current.counters) > 4096:
            current.drain()
        current.counters[source, label(reason)] += 1
        if item.get("url") and not source.lower().startswith("stapply/"):
            event("decision", reason, url=item["url"], source=source)


@guarded
def outcome(data):
    if not current:
        return
    p = data["p"]
    status = data["status"]
    info = {
        k: v
        for k, v in data.items()
        if k in NUMBERS or k in ("url", "host", "scope", "directory", "limit", "reason", "decision")
    }
    if p == "stapply" and data.get("slug"):
        p += "/" + data["slug"]
    if p in ("employer careers", "rendered careers") and status == "ok":
        found = data.get("found", {})
        info.update(
            links=sum(found.values()),
            jobs=found.get("detail", 0),
            boards=found.get("board", 0),
            pages=found.get("page", 0),
        )
        if not found:
            status = "no relevant links"
    event("backoff" if p == "backoff" else "outcome", status, source=p, **info)


@guarded
def heartbeat(spider):
    if not current:
        return
    current.drain()
    active = spider.crawler.engine.downloader.active
    event(
        "heartbeat",
        "crawler",
        phase=current.last,
        active=len(active),
        browser=len(spider.browser.tasks),
        pending=len(spider.browser.pending),
        inflight=len(current.inflight),
    )
    for request in sorted(active, key=lambda r: r.meta.get("diag_start", float("inf")))[:4]:
        if "diag_start" in request.meta and elapsed(request.meta["diag_start"]) >= 30000:
            event(
                "watchdog",
                "outstanding",
                url=request.url,
                source=source_of(request),
                step=request.meta.get("diag_step"),
                elapsed_ms=elapsed(request.meta["diag_start"]),
            )


def source_of(req):
    if req.meta.get("is_robotstxt_request") or urlsplit(req.url).path == "/robots.txt":
        return "robots"
    return req.meta.get("diag_source") or req.cb_kwargs.get("p") or "inline"


@guarded
def network(req, status, policy, *, response=None, exc=None):
    if not current:
        return
    import pacing

    host = urlsplit(req.url).hostname.rstrip(".")
    group = pacing.service(host)
    meta = req.meta
    seed = req.cb_kwargs.get("seed") or {}
    site = req.cb_kwargs.get("site") or {}
    discovery = site.get("discovery") or {}
    info = dict(
        source=source_of(req),
        url=req.url,
        method=req.method,
        directory=seed.get("directory") or discovery.get("directory"),
        nc=seed.get("nc", site.get("nc")),
        service=domain(group),
        stage=meta.get("diag_step", "admission"),
        attempt=1 + int(bool(meta.get("job_retry"))),
        redirects=meta.get("job_hops", 0),
        parent=meta.get("diag_parent") or seed.get("root") or discovery.get("careers_url"),
        elapsed_ms=elapsed(meta.get("diag_start", time.monotonic())),
        dns_ms=meta.get("diag_dns"),
        wait_ms=meta.get("diag_wait"),
        timeout_ms=round(meta.get("download_timeout", 22) * 1000),
    )
    current.inflight.pop(id(req), None)
    if "diag_transfer" in meta:
        info["transfer_ms"] = elapsed(meta["diag_transfer"])
    elif info["stage"] == "dns":
        info["dns_ms"] = info["elapsed_ms"]
        info["timeout_ms"] = 12000
    if response is not None:
        headers = response.headers
        media = headers.get("Content-Type", b"").decode("latin1").split(";")[0].strip().lower()
        if media not in {
            "text/html",
            "application/json",
            "text/plain",
            "application/xml",
            "text/xml",
            "application/pdf",
            "application/octet-stream",
            "text/javascript",
            "text/css",
            "application/javascript",
            "application/xhtml+xml",
        }:
            media = "other"
        info.update(http=response.status, bytes=len(response.body), media=media)
        after = pacing.retry_after(headers.get("Retry-After"), policy.clock())
        if after:
            info["retry_after_ms"] = round(after * 1000)
        if "cf-mitigated" in headers:
            status = "challenge"
    for scope, name in (("host", host), ("service", group)):
        until = policy.pauses.get((scope, name), (0,))[0]
        if until > policy.clock():
            info.update(until_ms=int(until * 1000), scope=scope, decision="cooldown")
            break
        if (scope, name) in policy.closed:
            info.update(scope=scope, decision="closed for run")
            break
    event("http", status, exc=exc, **info)


@guarded
def unobserved(req, exc, policy):
    # Errors inside Scrapy response middleware skip process_exception.
    if current and id(req) in current.inflight:
        req.meta["diag_step"] = "response validation"
        network(req, "failed", policy, exc=exc)


class Observe:
    """Run before public-address and robots checks and after response validation."""

    def process_request(self, request):
        if current:
            current.inflight[id(request)] = time.monotonic()
            for k in ("diag_wait", "diag_transfer", "diag_dns"):
                request.meta.pop(k, None)
            request.meta.update(diag_start=time.monotonic(), diag_step="admission")

    def process_exception(self, request, exception):
        import pacing

        network(request, "failed", pacing.current, exc=exception)

    def process_response(self, request, response):
        import pacing

        if current and id(request) in current.inflight:
            network(request, "response", pacing.current, response=response)
        return response


@guarded
def spider_error(failure, response, spider, **signal_kwargs):
    event("exception", "spider callback", url=getattr(response, "url", None), exc=failure.value)


@guarded
def dropped(request, spider, **signal_kwargs):
    event("request", "scheduler dropped", url=request.url, source=source_of(request))


@guarded
def fatal(exc):
    if current:
        event("exception", "unhandled", exc=exc, phase=current.last)
        event("run", "failed", phase=current.last)
        snapshot()
        finish()


def guard_process():
    original = sys.excepthook

    def on_exception(kind, value, tb):
        fatal(value)
        original(kind, value, tb)

    sys.excepthook = on_exception


def date_failure(published, expiry, on, parse):
    posted = parse(published)
    if posted and (posted - on).days > 1:
        return "future posting"
    if parse(expiry):
        return "expired"
    return "older than 90 days" if posted else "missing posting date"
