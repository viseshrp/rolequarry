"""One library per LAN listener. Transfers use separate reader and writer tokens."""

import asyncio
import hmac
import json
import os
import re
import secrets
import threading
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs

import product
import retention
import uvicorn
from datasette.app import Datasette
from lake_bridge import lan_peer
from role_scope import Archive
from storage import apply, connect, packed, runs, setup

person = os.environ["PERSON"]
weekly = None
archive = Archive(person)
path = Path(os.environ.get("RQ_DATA", "/data")) / "jobs.sqlite3"
private = Path(os.environ.get("RQ_PRIVATE", "/private"))
auth = json.loads((private / "access.json").read_text())
setup(path)
# Keep listing scans off the pages holding captures and full descriptions.
with closing(connect(path, True)) as db, db:
    db.execute(
        "CREATE INDEX IF NOT EXISTS hub_browse ON snapshots(checked DESC,id DESC,posting,collection,geography,kind,evidence)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS hub_priority ON snapshots(posting,checked DESC,(evidence='Employer') DESC,id DESC)"
    )
    db.execute("CREATE INDEX IF NOT EXISTS hub_record ON snapshots(record)")
    db.execute("CREATE INDEX IF NOT EXISTS hub_url ON snapshots(url)")
ds = Datasette(
    files=[str(path)],
    settings={
        "base_url": "/data/",
        "allow_download": False,
        "default_allow_sql": False,
        "max_returned_rows": 100,
        "sql_time_limit_ms": 4000,
        "num_sql_threads": 2,
    },
)
explore = ds.app()
html = Path("index.html").read_bytes()
titles = {"developer": "Developer", "product": "Product"}
columns = (
    "id,record,posting,title,employer,location,checked,evidence,category,geography,kind,source"
)


def query(db, q):
    where = []
    args = []
    if q.get("history"):
        where.append("posting=?")
        args.append(q["history"])
    else:
        if q.get("mode") != "all" or q.get("recent"):
            where.append("s.id NOT IN (SELECT value FROM json_each(?))")
            args.append(archive.exclusions(db))
        if q.get("mode") != "all":
            where.append(
                "s.id=(SELECT t.id FROM snapshots t WHERE t.posting=s.posting ORDER BY t.checked DESC,(t.evidence='Employer') DESC,t.id DESC LIMIT 1)"
            )
        for field, k in [("geography", "geo"), ("collection", "collection")]:
            if q.get(k):
                where.append(field + "=?")
                args.append(q[k])
        if q.get("recent"):
            if db.execute("SELECT instr(max(day),'.') FROM hub_runs").fetchone()[0]:
                where.append(
                    "s.id IN (SELECT snapshot_id FROM observations WHERE run >= (SELECT substr(max(day),1,10)||'.' FROM hub_runs))"
                )
            else:
                where.append("collection LIKE (SELECT max(day) FROM hub_runs)||'-daily-%'")
        if q.get("pm"):
            where.append("s.id IN (SELECT value FROM json_each(?))")
            args.append(archive.product_ids(db, q["pm"]))
        if q.get("kind"):
            where.append(("kind" if q["kind"] in ("Review", "Card") else "evidence") + "=?")
            args.append(q["kind"])
        term = q.get("q", "").strip()[:2048]
        words = re.findall(r'"([^"]+)"|([^\s"]+)', term)
        if words:
            where.append(
                "s.id IN (SELECT rowid FROM search WHERE search MATCH ? UNION SELECT id FROM snapshots WHERE record=? UNION SELECT id FROM snapshots WHERE url=?)"
            )
            args.extend(
                [
                    " AND ".join('"' + (a or b).replace('"', '""') + '"' for a, b in words[:14]),
                    term,
                    term,
                ]
            )
    clause = " FROM snapshots s WHERE " + (" AND ".join(where) or "1")
    count = db.execute("SELECT count(*)" + clause, args).fetchone()[0]
    offset = max(0, int(q.get("offset") or 0))
    page = "SELECT s.id" + clause + " ORDER BY checked DESC,id DESC LIMIT 30 OFFSET ?"
    rows = db.execute(
        "SELECT "
        + columns
        + " FROM snapshots WHERE id IN ("
        + page
        + ") ORDER BY checked DESC,id DESC",
        args + [offset],
    )
    return dict(
        count=count,
        total=db.execute("select count(*) from snapshots").fetchone()[0],
        rows=[dict(x) for x in rows],
    )


def read(route, q):
    with closing(connect(path)) as db:
        if route == "/coverage":
            f = path.with_name("progress.json")
            if f.exists():
                return json.loads(f.read_text())
            return dict(phase="awaiting first expanded run", planned={}, outcomes={})
        if route == "/runs":
            return runs(db)
        if route == "/retention":
            now = datetime.now(retention.EASTERN)
            return dict(
                retention.status(db),
                enabled=bool(weekly and weekly.is_alive()),
                next_run=retention.next_run(now).isoformat(),
                days=retention.DAYS,
            )
        if re.fullmatch("/batch/[0-9a-f]{64}", route):
            row = db.execute("select payload from hub_runs where sha=?", (route[7:],)).fetchone()
            if not row:
                return None
            return row[0] if row[0] is not None else retention.batch(path, route[7:])
        if route == "/info":
            recent = runs(db)
            r = recent[-1] if recent else None
            if r and "." in r["day"]:
                date = r["day"][:10]
                matches = archive.visible_count(db, date)
                return dict(
                    name=titles[person],
                    run=f"{date} · {matches:,} matches · {r['ok']}/{r['boards']} source groups responding",
                    collection=[
                        x[0]
                        for x in db.execute(
                            "SELECT DISTINCT collection FROM snapshots ORDER BY collection DESC"
                        )
                    ],
                    geo=[
                        x[0]
                        for x in db.execute(
                            "SELECT DISTINCT geography FROM snapshots INDEXED BY hub_browse WHERE geography!='' ORDER BY geography"
                        )
                    ],
                )
            return dict(
                name=titles[person],
                run=(
                    f"{r['day']} · {r['ok']}/{r['boards']} feeds · {r['jobs']} matches"
                    if r
                    else "Imported archive"
                ),
                collection=[
                    x[0]
                    for x in db.execute(
                        "SELECT DISTINCT collection FROM snapshots ORDER BY collection DESC"
                    )
                ],
                geo=[
                    x[0]
                    for x in db.execute(
                        "SELECT DISTINCT geography FROM snapshots INDEXED BY hub_browse WHERE geography!='' ORDER BY geography"
                    )
                ],
            )
        if route == "/search":
            return query(db, q)
        if re.fullmatch("/(record|download)/[0-9]+", route):
            row = db.execute(
                "SELECT s.*,c.source_json capture FROM snapshots s LEFT JOIN captures c ON c.snapshot_id=s.id WHERE s.id=?",
                (int(route.split("/")[-1]),),
            ).fetchone()
            if not row:
                return None
            if route.startswith("/download/"):
                return (
                    '{"record":'
                    + row["raw_json"]
                    + ',"capture":'
                    + (row["capture"] or "null")
                    + "}"
                ).encode()
            result = dict(row)
            if person == "product":
                result["product_review"] = product.assess(
                    row["title"], row["description"], row["geography"]
                )
            return result
        return None


async def app(scope, receive, send):
    if scope["type"] != "http":
        return
    route = scope["path"]
    method = scope["method"]
    headers = dict(scope["headers"])

    async def reply(status, value, mime=b"application/json", extra=None):
        body = value if isinstance(value, bytes) else packed(value).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", mime),
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"x-frame-options", b"DENY"),
                ]
                + (extra or []),
            }
        )
        await send({"type": "http.response.body", "body": body})

    if not lan_peer(scope.get("client")):
        return await reply(403, {})
    if route == "/health" and method == "GET":
        return await reply(200, {"ok": True})
    token = headers.get(b"authorization", b"")
    if route in ("/push", "/progress", "/runs", "/retention") or route.startswith("/batch/"):
        group = "writer" if route in ("/push", "/progress") else "reader"
        if not hmac.compare_digest(token, ("Bearer " + auth[group]).encode()):
            return await reply(403, {})
    try:
        if method == "POST" and route in ("/push", "/progress"):
            buf = bytearray()
            while True:
                event = await receive()
                if event["type"] != "http.request":
                    return
                buf.extend(event["body"])
                if len(buf) > 16000000:
                    return await reply(413, {})
                if not event["more_body"]:
                    break
            if route == "/progress":
                if len(buf) > 256000 or not isinstance(json.loads(buf), dict):
                    return await reply(400, {})
                tmp = path.with_name("progress." + secrets.token_hex(8))
                tmp.write_bytes(buf)
                os.replace(tmp, path.with_name("progress.json"))
                return await reply(200, {"ok": True})
            digest = await asyncio.to_thread(apply, path, person, bytes(buf))
            return await reply(200, digest.encode(), b"text/plain")
        if method != "GET":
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
        q = {k: v[0] for k, v in parse_qs(scope["query_string"].decode()).items()}
        result = await asyncio.to_thread(read, route, q)
        if result is None:
            return await reply(404, {})
        if route.startswith("/batch/"):
            return await reply(200, result, b"application/gzip")
        if route.startswith("/download/"):
            return await reply(
                200,
                result,
                extra=[
                    (
                        b"content-disposition",
                        b'attachment; filename="posting-' + route[10:].encode() + b'.json"',
                    )
                ],
            )
        return await reply(200, result)
    except (KeyError, ValueError, OverflowError, TypeError):
        return await reply(400, {"error": "Invalid request"})
    except Exception as e:
        print("Request failure", type(e).__name__)
        return await reply(500, {"error": "Service error"})


if __name__ == "__main__":
    os.umask(0o077)
    weekly = threading.Thread(
        target=retention.serve, args=(path, person), name="weekly-retention", daemon=True
    )
    weekly.start()
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=8443,
        ssl_certfile=str(private / "hub.crt"),
        ssl_keyfile=str(private / "hub.key"),
        lifespan="off",
        proxy_headers=False,
        access_log=False,
        limit_concurrency=12,
    )
