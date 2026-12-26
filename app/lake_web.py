"""Private combined Datasette, full-text search, browser capture receiver and Parquet explorer."""

import asyncio
import ctypes
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs

import capture_auth
import capture_store
import dossier
import duckdb
import lake_index as idx
import uvicorn
from datasette.app import Datasette
from lake_bridge import lan_peer
from lake_search import date_limits, detail, search_jobs
from role_scope import today

here = Path(__file__).resolve().parent
local = False
captures_enabled = True
store = Path("/store")
private = Path("/private")
path = store / "history.sqlite"
n = 30
lock = threading.Lock()
scan = threading.Semaphore(1)
last = 0
state = "Starting"
rate_limiter = capture_auth.RateLimiter()

CAPTURE_ROUTE = "/api/v1/captures"
DEEP_LINK_RE = re.compile(r"^/jobs/([A-Za-z0-9_-]{4,80})(?:/versions/([1-9]\d{0,5}))?/?$")
HTML_CSP = (
    b"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    b"connect-src 'self'; img-src 'none'; media-src 'none'; object-src 'none'; "
    b"frame-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
)


def connect():
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def refresh(force=False):
    global last, state
    if local:
        return
    with lock:
        if not force and time.monotonic() - last < 60:
            return
        state = "Syncing"
        try:
            if path.is_file():
                capture_store.ensure_migrated(path)
            amount = idx.refresh(store, private)
            state = "Current"
            last = time.monotonic()
            if amount:
                print("New journal batches", amount)
        except Exception as error:
            state = "Upstream unavailable"
            last = time.monotonic()
            print("Journal check failed", type(error).__name__)


# A relay request must not wait for a multi-batch import. The receipt watcher
# still runs synchronously so it cannot drop an event while a refresh is busy.
dispatch = threading.Lock()
background = None


def request_refresh():
    global background
    with dispatch:
        if local or lock.locked() or time.monotonic() - last < 60:
            return
        if background is not None and background.is_alive():
            return
        background = threading.Thread(target=refresh, name="journal-check", daemon=True)
        background.start()


def watch():
    # Each delivery receipt or ready-file rename can trigger a catch-up. No timer.
    lib = ctypes.CDLL(None, use_errno=True)
    fd = lib.inotify_init1(os.O_CLOEXEC)
    if fd < 0 or lib.inotify_add_watch(fd, b"/receipts", 0x8 | 0x80) < 0:
        print("No receipt watch")
        refresh(True)
        return
    try:
        refresh(True)
        while os.read(fd, 65536):
            time.sleep(2)
            refresh(True)
    finally:
        os.close(fd)


def info(db):
    layers = dict(db.execute("SELECT layer,count(*) FROM jobs GROUP BY layer"))
    return dict(
        layers=layers,
        active=db.execute("SELECT count(*) FROM active").fetchone()[0],
        reviewed=db.execute("select count(*) from assessments").fetchone()[0],
        feeds=db.execute("select coalesce(sum(rows),0) from feeds").fetchone()[0],
        asof=str(today()),
        journals=[
            dict(x)
            for x in db.execute(
                "SELECT person,max(run) latest,count(*) batches FROM runs GROUP BY person"
            )
        ],
        state=state,
    )


def search(db, q):
    if q.get("mode") == "feeds":
        return feeds(db, q)
    return search_jobs(db, q, n + 1)


def feeds(db, q, single=False):
    files = {r[0]: r[1] for r in db.execute("select path,rows from feeds order by path")}
    if single:
        f = q["file"]
        row = int(q["row"])
        if f not in files or not 0 <= row < files[f]:
            raise ValueError()
        files = {f: files[f]}
    if not files:
        return []
    if not scan.acquire(timeout=60):
        raise TimeoutError()
    try:
        with closing(
            duckdb.connect(
                config={
                    "threads": 2,
                    "memory_limit": "850MB",
                    "autoload_known_extensions": False,
                    "autoinstall_known_extensions": False,
                }
            )
        ) as con:
            names = [str(store / f) for f in files]
            source = "read_parquet(?,union_by_name=true,file_row_number=true,filename=true)"
            if single:
                val = con.execute(
                    "SELECT to_json(t) FROM " + source + " t WHERE file_row_number=?", [names, row]
                ).fetchone()
                if not val:
                    return None
                x = json.loads(val[0])
                x.pop("filename", None)
                return dict(record=x, origins=[[f, row]], body=x.get("description"), review=None)
            params = [names]
            filters = []
            start, end = date_limits(q)
            if start or end:
                filters.append(
                    "try_cast(posted_at AS DATE) BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)"
                )
                params.extend((start or "0001-01-01", end or "9999-12-31"))
            for key, col in [
                ("title", "title"),
                ("employer", "company"),
                ("location", "location"),
                ("source", "ats_type"),
            ]:
                if q.get(key):
                    filters.append("contains(lower(" + col + "),lower(?))")
                    params.append(q[key])
            if q.get("nc"):
                filters.append(r"regexp_matches(location,'(?i)(\bNC\b|North Carolina|Raleigh)')")
            if q.get("q", "").strip():
                scope = "title,company,location,ats_type" + (
                    ",description" if q.get("deep") else ""
                )
                if q["q"].startswith(("https://", "http://")):
                    filters.append("url=?")
                    params.append(q["q"].strip())
                else:
                    for word in q["q"].split()[:10]:
                        filters.append("contains(lower(concat_ws(' '," + scope + ")),lower(?))")
                        params.append(word)
            sql = (
                "SELECT filename,file_row_number,title,company,location,url,posted_at,application_deadline,ats_type FROM "
                + source
            )
            if filters:
                sql += " WHERE " + " AND ".join(filters)
            sql += " LIMIT ? OFFSET ?"
            con.execute(sql, params + [n + 1, max(0, int(q.get("offset", 0)))])
            return [
                dict(
                    file=str(Path(f).relative_to(store)),
                    row=row,
                    title=t,
                    employer=c,
                    location=l,
                    url=u,
                    posted=p,
                    closes=e,
                    source=a,
                    layer="Feed",
                    person="shared",
                )
                for f, row, t, c, l, u, p, e, a in con.fetchall()
            ]
    finally:
        scan.release()


def api(route, q):
    if route == "/api/status":
        request_refresh()
    with closing(connect()) as db:
        if route == "/api/status":
            return info(db)
        if route == "/api/search":
            return search(db, q)
        if route == "/api/detail":
            return feeds(db, q, True) if "file" in q else detail(db, int(q["id"]))
        if route == "/api/capture":
            posting_id = q.get("posting_id", "").strip()
            if not capture_store.POSTING_ID_RE.fullmatch(posting_id):
                raise ValueError("Invalid posting_id")
            version = int(q["version"]) if q.get("version") else None
            return capture_store.get_capture_detail(db, posting_id, version)
        if route == "/api/receipts":
            request_refresh()
            return dict(
                runs=[
                    tuple(r)
                    for r in db.execute("select person,run,sha from runs order by person,run")
                ],
                state=state,
            )
    return None


def _capture_writable():
    return (not local) or captures_enabled


def _check_capture_ready():
    if not path.is_file():
        return False
    if not os.access(path, os.R_OK | os.W_OK):
        return False
    try:
        with closing(connect()) as db:
            db.execute("SELECT 1").fetchone()
        return True
    except sqlite3.Error:
        return False


def _correlation_id():
    return "cap_" + hashlib.sha256(f"{time.time_ns()}:{os.getpid()}".encode()).hexdigest()[:12]


def _error_payload(code, message, recovery, retryable=False, correlation_id=None):
    return {
        "schema_version": capture_store.SCHEMA_VERSION,
        "error": {
            "code": code,
            "message": message,
            "recovery": recovery,
            "retryable": retryable,
        },
        "correlation_id": correlation_id or _correlation_id(),
    }


async def _read_bounded_body(receive, max_bytes):
    chunks = []
    total = 0
    while True:
        event = await receive()
        if event["type"] != "http.request":
            break
        chunk = event.get("body", b"")
        if chunk:
            total += len(chunk)
            if total > max_bytes:
                raise capture_store.CaptureError(
                    413,
                    "payload_too_large",
                    f"Capture payload exceeds the {max_bytes} byte limit.",
                    "Ensure only the job posting text and sanitized HTML are submitted, not the entire page DOM.",
                )
            chunks.append(chunk)
        if not event.get("more_body", False):
            break
    return b"".join(chunks)


def application():
    connector = None if local else dossier.load(private, store, connect, feeds)
    html = (here / "lake.html").read_bytes()
    ds = Datasette(
        files=[str(path)],
        settings={
            "base_url": "/data/",
            "allow_download": False,
            "default_allow_sql": False,
            "max_returned_rows": 100,
            "sql_time_limit_ms": 10000,
            "num_sql_threads": 2,
        },
    )
    explore = ds.app()

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        route = scope["path"]
        method = scope["method"]
        headers = {k.lower(): v for k, v in scope["headers"]}

        async def reply(status, value, mime=b"application/json", extra=None, head_only=False):
            data = (
                b""
                if head_only
                else (
                    value
                    if isinstance(value, bytes)
                    else json.dumps(value, ensure_ascii=True, default=str).encode()
                )
            )
            await send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [
                        (b"content-type", mime),
                        (b"cache-control", b"no-store"),
                        (b"X-Content-Type-Options", b"nosniff"),
                        (b"referrer-policy", b"no-referrer"),
                        (b"x-frame-options", b"DENY"),
                    ]
                    + (extra or []),
                }
            )
            await send({"type": "http.response.body", "body": data})

        if not lan_peer(scope.get("client")):
            return await reply(403, {})
        if route == "/health":
            return await reply(200, {"ok": True})
        if local and headers.get(b"host", b"").split(b":")[0] not in (b"127.0.0.1", b"localhost"):
            return await reply(403, {})

        # Scoped write endpoint for browser captures
        if route == CAPTURE_ROUTE:
            started = time.monotonic()
            corr = _correlation_id()
            if not _capture_writable():
                return await reply(
                    405,
                    _error_payload(
                        "method_not_allowed",
                        "Capture writes are disabled in read-only viewer mode.",
                        "Connect the extension to the writable RoleQuarry hub.",
                        correlation_id=corr,
                    ),
                    head_only=(method == "HEAD"),
                )
            if method not in ("HEAD", "POST"):
                return await reply(
                    405,
                    _error_payload(
                        "method_not_allowed",
                        "Only HEAD and POST are supported on /api/v1/captures.",
                        "Use HEAD for connection verification and POST for saving captures.",
                        correlation_id=corr,
                    ),
                    extra=[(b"allow", b"HEAD, POST")],
                )

            key_id, auth_err = capture_auth.verify_authorization(
                private, headers.get(b"authorization", b"")
            )
            if auth_err:
                msg = (
                    "This save key has been revoked."
                    if auth_err == "auth_revoked"
                    else "A valid save-only Bearer key is required."
                )
                rec = (
                    "Issue a new save-only key on the hub and update the extension settings."
                    if auth_err == "auth_revoked"
                    else "Check the save-only key in RoleQuarry for Chrome settings."
                )
                return await reply(
                    401,
                    _error_payload(auth_err, msg, rec, correlation_id=corr),
                    extra=[(b"x-rolequarry-error-code", auth_err.encode("ascii"))],
                    head_only=(method == "HEAD"),
                )

            if method == "HEAD":
                ready = await asyncio.to_thread(_check_capture_ready)
                if not ready:
                    return await reply(
                        503,
                        b"",
                        extra=[
                            (b"x-rolequarry-capture-protocol", str(capture_store.SCHEMA_VERSION).encode()),
                            (b"x-rolequarry-capture-ready", b"false"),
                            (b"x-rolequarry-error-code", b"storage_unavailable"),
                        ],
                        head_only=True,
                    )
                return await reply(
                    204,
                    b"",
                    extra=[
                        (b"x-rolequarry-capture-protocol", str(capture_store.SCHEMA_VERSION).encode()),
                        (b"x-rolequarry-capture-ready", b"true"),
                        (
                            b"x-rolequarry-max-payload-bytes",
                            str(capture_store.MAX_PAYLOAD_BYTES).encode(),
                        ),
                    ],
                    head_only=True,
                )

            # POST /api/v1/captures
            peer_ip = (scope.get("client") or ("",))[0]
            allowed, retry_after = rate_limiter.allow(f"{key_id}:{peer_ip}")
            if not allowed:
                return await reply(
                    429,
                    _error_payload(
                        "rate_limited",
                        "Too many capture requests in a short period.",
                        f"Wait {retry_after} seconds and retry manually.",
                        retryable=True,
                        correlation_id=corr,
                    ),
                    extra=[(b"retry-after", str(retry_after).encode("ascii"))],
                )

            content_type = headers.get(b"content-type", b"").decode("latin1").split(";", 1)[0].strip().lower()
            if content_type != "application/json":
                return await reply(
                    415,
                    _error_payload(
                        "unsupported_media_type",
                        "Content-Type must be application/json.",
                        "Send capture requests with Content-Type: application/json.",
                        correlation_id=corr,
                    ),
                )

            raw_len = headers.get(b"content-length")
            if raw_len:
                try:
                    if int(raw_len.decode("ascii")) > capture_store.MAX_PAYLOAD_BYTES:
                        return await reply(
                            413,
                            _error_payload(
                                "payload_too_large",
                                f"Capture payload exceeds the {capture_store.MAX_PAYLOAD_BYTES} byte limit.",
                                "Submit only the extracted job posting rather than the full page.",
                                correlation_id=corr,
                            ),
                        )
                except ValueError:
                    return await reply(
                        400,
                        _error_payload(
                            "invalid_request",
                            "Malformed Content-Length header.",
                            "Retry the request from the extension.",
                            correlation_id=corr,
                        ),
                    )

            try:
                body = await _read_bounded_body(receive, capture_store.MAX_PAYLOAD_BYTES)
                try:
                    payload = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    raise capture_store.CaptureError(
                        400,
                        "malformed_json",
                        "Request body is not valid UTF-8 JSON.",
                        "Retry saving the posting from RoleQuarry for Chrome.",
                    ) from exc

                idem_key = headers.get(b"idempotency-key", b"").decode("ascii", "replace").strip()
                receipt = await asyncio.to_thread(
                    capture_store.ingest_capture,
                    path,
                    payload,
                    idempotency_key=idem_key,
                    key_id=key_id,
                    store_dir=store,
                    private_dir=private,
                    run_assessments="async",
                )
                elapsed_ms = int((time.monotonic() - started) * 1000)
                print(
                    json.dumps(
                        {
                            "event": "capture_commit",
                            "correlation_id": receipt["correlation_id"],
                            "result": receipt["result"],
                            "version": receipt["version"],
                            "assessment_state": receipt["assessment_state"],
                            "duration_ms": elapsed_ms,
                        },
                        separators=(",", ":"),
                    ),
                    flush=True,
                )
                http_status = 201 if receipt["result"] == "saved" and not receipt.get("replayed") else 200
                return await reply(http_status, receipt)
            except capture_store.CaptureError as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                print(
                    json.dumps(
                        {
                            "event": "capture_reject",
                            "correlation_id": corr,
                            "code": exc.code,
                            "status": exc.status,
                            "duration_ms": elapsed_ms,
                        },
                        separators=(",", ":"),
                    ),
                    flush=True,
                )
                return await reply(
                    exc.status,
                    _error_payload(exc.code, exc.message, exc.recovery, exc.retryable, corr),
                )
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                print(
                    json.dumps(
                        {
                            "event": "capture_error",
                            "correlation_id": corr,
                            "error_type": type(exc).__name__,
                            "duration_ms": elapsed_ms,
                        },
                        separators=(",", ":"),
                    ),
                    flush=True,
                )
                return await reply(
                    503,
                    _error_payload(
                        "storage_unavailable",
                        "Could not durably commit the capture right now.",
                        "Verify the hub status and retry manually.",
                        retryable=True,
                        correlation_id=corr,
                    ),
                )

        if route.startswith(dossier.PREFIX):
            if connector is not None:
                return await connector.handle(scope, headers, reply)
            if route == dossier.PREFIX + "profiles" and method == "GET":
                return await reply(200, {"profiles": []})
            return await reply(404, {})
        if method != "GET":
            return await reply(405, {})
        if route == "/" or DEEP_LINK_RE.fullmatch(route):
            return await reply(
                200,
                html,
                b"text/html; charset=utf-8",
                [(b"content-security-policy", HTML_CSP)],
            )
        if route.startswith("/data/"):
            return await explore(scope, receive, send)
        try:
            q = {
                k: v[0][:500]
                for k, v in parse_qs(scope["query_string"].decode(), max_num_fields=25).items()
            }
            value = await asyncio.to_thread(api, route, q)
            if value is None:
                return await reply(404, {})
            return await reply(200, value)
        except (ValueError, KeyError, OverflowError):
            return await reply(400, {"error": "Invalid query"})
        except Exception as e:
            print("API error", route[:32], type(e).__name__)
            return await reply(500, {"error": "Search failed"})

    return app


def serve_offline(directory, port, enable_captures=False, private_dir=None):
    """Run the viewer on loopback without contacting either working library."""
    global local, captures_enabled, store, private, path, state
    local = True
    captures_enabled = bool(enable_captures)
    store = Path(directory)
    if private_dir is not None:
        private = Path(private_dir)
    path = store / "history.sqlite"
    if captures_enabled and path.is_file():
        capture_store.ensure_migrated(path)
    state = "Offline"
    uvicorn.run(
        application(),
        host="127.0.0.1",
        port=port,
        access_log=False,
        lifespan="off",
        proxy_headers=False,
    )


if __name__ == "__main__":
    os.umask(0o077)
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    if path.is_file():
        try:
            capture_store.ensure_migrated(path)
        except Exception as exc:
            print("Startup migration note", type(exc).__name__, flush=True)
    threading.Thread(target=watch, daemon=True).start()
    uvicorn.run(
        application(),
        host="0.0.0.0",
        port=8443,
        ssl_certfile="/private/lake.crt",
        ssl_keyfile="/private/lake.key",
        access_log=False,
        lifespan="off",
        proxy_headers=False,
        limit_concurrency=14,
    )
