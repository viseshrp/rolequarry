"""Private combined Datasette, full-text search and raw Parquet explorer."""

import asyncio
import ctypes
import json
import os
import re
import sqlite3
import threading
import time
import zlib
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs

import duckdb
import lake_index as idx
import uvicorn
from datasette.app import Datasette
from lake_bridge import lan_peer
from role_scope import today

here = Path(__file__).resolve().parent
local = False
store = Path("/store")
private = Path("/private")
path = store / "history.sqlite"
n = 30
lock = threading.Lock()
scan = threading.Semaphore(1)
last = 0
state = "Starting"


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
        try:
            amount = idx.refresh(store, private)
            state = "Current"
            last = time.monotonic()
            if amount:
                print("New journal batches", amount)
        except Exception as error:
            state = "Upstream unavailable"
            last = time.monotonic()
            print("Journal check failed", type(error).__name__)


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
    mode = q.get("mode", "history")
    if mode == "feeds":
        return feeds(db, q)
    view = "active" if mode == "active" else "history"
    where = []
    params = []
    if mode in (
        "Library",
        "Weekly",
        "Queue",
        "Browser",
        "Recovery",
        "Discovery",
        "Assessment",
        "BA review",
        "Source text",
    ):
        where.append("j.layer=?")
        params.append(mode)
    if q.get("person"):
        where.append("j.person=?")
        params.append(q["person"])
    if q.get("nc"):
        where.append("""(j.geography IN ('NC','North Carolina') OR j.location LIKE '%North Carolina%'
        OR (' '||replace(replace(replace(j.location,',',' '),'/',' '),')',' ')||' ') LIKE '% NC %'
        OR j.location LIKE '%Raleigh%' OR j.location LIKE '%Charlotte, NC%')""")
    text = q.get("q", "").strip()
    if mode == "history" and not any(
        q.get(k)
        for k in ("q", "person", "nc", "title", "employer", "location", "source", "posting")
    ):
        where.append("j.layer='Library'")
    if text:
        if text.startswith(("http://", "https://")):
            where.append("j.url=?")
            params.append(text)
        else:
            tokens = re.findall(r"\w+", text)[:16]
            if not tokens:
                return []
            where.append("j.id IN (SELECT rowid FROM terms WHERE terms MATCH ?)")
            params.append(" AND ".join('"' + word + '"' for word in tokens))
    for key in ("title", "employer", "location", "source"):
        if q.get(key):
            where.append("instr(lower(j." + key + "),lower(?))>0")
            params.append(q[key])
    if q.get("posting"):
        where.append("j.posting=?")
        params.append(q["posting"])
    fields = "j.id,person,layer,kind,j.category,j.title,j.employer,j.location,j.source,j.url,j.posted,j.closes,j.checked,j.has_body,j.posting"
    sql = (
        "SELECT "
        + fields
        + ",r.number,a.grade FROM "
        + view
        + " j LEFT JOIN reviewed r ON j.id=r.job LEFT JOIN assessments a USING(number)"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += (
        " ORDER BY " + ("r.number," if mode == "Assessment" else "") + "j.id DESC LIMIT ? OFFSET ?"
    )
    return [dict(row) for row in db.execute(sql, params + [n + 1, max(0, int(q.get("offset", 0)))])]


def detail(db, i):
    r = db.execute("select payload,digest,layer,person from jobs where id=?", (i,)).fetchone()
    if not r:
        return None
    raw = zlib.decompress(r[0])
    if idx.sha(r[3].encode() + b"\0" + r[2].encode() + b"\0" + raw) != r[1]:
        raise ValueError("corrupt")
    data = json.loads(raw)
    origins = [
        list(x) for x in db.execute("SELECT origin,position FROM provenance WHERE job=?", (i,))
    ]
    capture = db.execute("select compressed from evidence where job=?", (i,)).fetchone()
    review = db.execute(
        "SELECT original FROM assessments JOIN reviewed USING(number) WHERE job=?", (i,)
    ).fetchone()
    return dict(
        record=data,
        body=idx.body(data),
        origins=origins,
        sha=r[1],
        capture=json.loads(zlib.decompress(capture[0])) if capture else None,
        review=json.loads(review[0]) if review else None,
    )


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
        refresh()
    with closing(connect()) as db:
        if route == "/api/status":
            return info(db)
        if route == "/api/search":
            return search(db, q)
        if route == "/api/detail":
            return feeds(db, q, True) if "file" in q else detail(db, int(q["id"]))
        if route == "/api/receipts":
            refresh()
            return dict(
                runs=[
                    tuple(r)
                    for r in db.execute("select person,run,sha from runs order by person,run")
                ],
                state=state,
            )
    return None


def application():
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
        headers = dict(scope["headers"])

        async def reply(status, value, mime=b"application/json", extra=None):
            data = (
                value
                if isinstance(value, bytes)
                else json.dumps(value, ensure_ascii=True, default=str).encode()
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
        if local and headers.get(b"host", b"").split(b":")[0] != b"127.0.0.1":
            return await reply(403, {})
        if scope["method"] != "GET":
            return await reply(405, {})
        if route == "/":
            return await reply(
                200,
                html,
                b"text/html; charset=utf-8",
                [
                    (
                        b"content-security-policy",
                        b"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'",
                    )
                ],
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


def serve_offline(directory, port):
    """Run the viewer on loopback without contacting either working library."""
    global local, store, path, state
    local = True
    store = directory
    path = directory / "history.sqlite"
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
