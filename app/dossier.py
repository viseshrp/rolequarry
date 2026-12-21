"""Optional Dossier OAuth and application tracking. Nothing is submitted or drafted by AI."""

import asyncio
import base64
import hashlib
import http.client
import ipaddress
import json
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlencode, urlsplit

import lake_index as index
from lake_search import JOB_LAYERS, REVIEWS, detail

PREFIX = "/api/dossier/"
SESSION_TTL = 8 * 3600
MAX_RESPONSE = 8 * 1024 * 1024


class Problem(Exception):
    """A fixed, non-sensitive message safe to return to the calling browser."""


class Unauthorized(Problem):
    pass


def validate_origin(value, allow_http=False):
    u = urlsplit(value)
    if (
        not u.hostname
        or u.username is not None
        or u.password is not None
        or (value != f"{u.scheme}://{u.netloc}" or not u.port and u.netloc.endswith(":"))
    ):
        raise ValueError("Expected a web origin")
    if u.scheme == "https":
        return
    if allow_http and u.scheme == "http":
        ip = ipaddress.ip_address(u.hostname)
        if ip.is_loopback or any(
            ip in ipaddress.ip_network(net)
            for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        ):
            return
    raise ValueError("Use HTTPS or explicitly allow a private Dossier IP")


def post(base, endpoint, fields, token=None):
    """No redirects, proxies, browser cookies, token logs or user-supplied targets."""
    u = urlsplit(base)
    transport = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers.update(
            {
                "Authorization": "Bearer " + token,
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-06-18",
            }
        )
    with closing(transport(u.hostname, u.port, timeout=12)) as client:
        client.request("POST", endpoint, json.dumps(fields).encode(), headers)
        with client.getresponse() as response:
            if response.status in (401, 403) or (
                endpoint == "/api/oauth/token" and response.status == 400
            ):
                raise Unauthorized("Reconnect to Dossier.")
            if response.status not in (200, 201):
                raise Problem("Dossier is unavailable. Check the connector in Settings.")
            data = response.read(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE:
                raise Problem("Dossier returned too much data.")
            if response.getheader("Content-Type", "").startswith("text/event-stream"):
                for event in data.decode().replace("\r\n", "\n").split("\n\n"):
                    payload = "\n".join(
                        line[5:].lstrip() for line in event.splitlines() if line.startswith("data:")
                    )
                    if payload and (obj := json.loads(payload)).get("id") == fields.get("id"):
                        return obj
                raise Problem("Dossier did not return a result.")
            return json.loads(data)


def tool(session, name, **arguments):
    if name not in {"list_applications", "get_application", "track_application"}:
        raise ValueError("Unknown operation")
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    reply = post(session["base"], "/api/mcp", request, session["access_token"])
    result = reply.get("result", {})
    if reply.get("id") != 1 or result.get("isError") or not result.get("content"):
        raise Problem("Dossier could not confirm this application. Check Dossier before retrying.")
    return json.loads(result["content"][0]["text"])


def job_record(db, person, q, feed):
    """Read trusted metadata by record ID. Never accept pasted write parameters."""
    if "file" in q:
        data = feed(db, q, True)
        if not data:
            raise Problem("Feed row unavailable.")
        item = data["record"]
        return dict(
            title=item.get("title"),
            employer=item.get("company"),
            url=item.get("url"),
            location=item.get("location"),
            source=item.get("ats_type"),
            closes=index.day(item.get("application_deadline")),
            body=data.get("body"),
        )
    row = db.execute(
        "SELECT id,person,layer,kind,title,employer,url,location,source,closes FROM jobs WHERE id=?",
        (int(q["id"]),),
    ).fetchone()
    if (
        not row
        or row["person"] not in (person, "shared")
        or row["layer"] not in JOB_LAYERS + REVIEWS
        or row["kind"] not in ("Description", "Card", "Review")
    ):
        raise Problem("Choose a job in the matching profile.")
    return dict(row, body=detail(db, row["id"])["body"])


def tracking_fields(job):
    url = (job["url"] or "").strip()
    u = urlsplit(url)
    if (
        u.scheme not in ("https", "http")
        or not u.hostname
        or u.username is not None
        or u.password is not None
    ):
        raise Problem("A posting link is required for Dossier.")
    title = (job["title"] or "").strip()
    company = (job["employer"] or "").strip()
    body = (job["body"] or "").strip()
    if not title:
        raise Problem("A job title is required for Dossier.")
    if any(
        len(x.encode("utf-16-le")) > 2 * limit
        for x, limit in ((title, 200), (company, 200), (body, 100000), (url, 2000))
    ):
        raise Problem(
            "This record exceeds Dossier’s limits. The complete original is still in the archive."
        )
    result = dict(
        role=title, company=company, posting_url=url, posting_text=body, stands="not_sent"
    )
    deadline = index.day(job["closes"])
    if deadline:
        result["apply_by"] = deadline
    result["note"] = " · ".join(
        str(v) for v in ("RoleQuarry", job.get("location"), job.get("source")) if v
    )[:1800]
    return result


def identity(url):
    return index.identity(url.strip(), "")


def application(base, item):
    key = item.get("application_id") or item.get("id")
    if not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,100}", key):
        raise Problem("Dossier did not confirm the application ID.")
    return {"status": item.get("status") or "Draft", "url": base + "/applications/" + key}


class Dossier:
    """A single-process connector with per-profile, per-browser OAuth sessions."""

    def __init__(self, config, store, connect, feed):
        self.targets = config["accounts"]
        self.origins = set(config["origins"])
        if (
            not self.targets
            or not self.origins
            or not set(self.targets).issubset(index.PEOPLE)
            or len(set(self.targets.values())) != len(self.targets)
        ):
            raise ValueError("Use a distinct Dossier instance per profile")
        for origin in self.origins:
            validate_origin(origin)
        for target in self.targets.values():
            validate_origin(target, config.get("allow_lan_http") is True)
        self.connect, self.feed = connect, feed
        self.path = store / "dossier-links.sqlite"
        self.sessions = {}
        self.guard = threading.Lock()
        self.accounts = {person: threading.Lock() for person in self.targets}

    def session(self, cookie, person, origin):
        with self.guard:
            now = time.monotonic()
            self.sessions = {k: v for k, v in self.sessions.items() if v["until"] > now}
            entry = self.sessions.get(cookie)
            if entry and entry["person"] == person and entry["origin"] == origin:
                return entry

    def remember(self, entry, ttl):
        key = secrets.token_urlsafe(32)
        with self.guard:
            if len(self.sessions) >= 512:
                raise Problem("Too many connections. Try again later.")
            self.sessions[key] = dict(entry, until=time.monotonic() + ttl)
        return key

    def forget(self, key):
        with self.guard:
            return self.sessions.pop(key, None)

    def begin(self, origin, person):
        base = self.targets[person]
        redirect = origin + PREFIX + "callback/" + person
        client = post(
            base, "/api/oauth/register", {"redirect_uris": [redirect], "client_name": "RoleQuarry"}
        )
        verifier = secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        state = secrets.token_urlsafe(32)
        params = dict(
            client_id=client["client_id"],
            redirect_uri=redirect,
            scope="dossier",
            response_type="code",
            resource=base + "/api/mcp",
            code_challenge_method="S256",
            code_challenge=challenge,
            state=state,
        )
        key = self.remember(
            dict(
                person=person,
                origin=origin,
                base=base,
                client_id=client["client_id"],
                redirect_uri=redirect,
                verifier=verifier,
                state=state,
            ),
            300,
        )
        return base + "/oauth/authorize?" + urlencode(params), key

    def exchange(self, entry, **grant):
        result = post(
            entry["base"], "/api/oauth/token", dict(client_id=entry["client_id"], **grant)
        )
        entry.update(
            access_token=result["access_token"],
            refresh_token=result["refresh_token"],
            expires=time.monotonic() + int(result["expires_in"]) - 60,
        )

    def complete(self, entry, cookie, q):
        if (
            not entry
            or "state" not in entry
            or not secrets.compare_digest(entry["state"], q.get("state", ""))
            or not self.forget(cookie)
            or not q.get("code")
        ):
            raise Problem("Dossier authorization failed.")
        self.exchange(
            entry,
            grant_type="authorization_code",
            code=q["code"],
            redirect_uri=entry.pop("redirect_uri"),
            code_verifier=entry.pop("verifier"),
        )
        del entry["state"]
        return self.remember(entry, SESSION_TTL)

    def track(self, entry, person, fields, save):
        """Serialize the duplicate check and save, retaining only a posting key and application ID."""
        base = entry["base"]
        key = identity(fields["posting_url"])
        with self.accounts[person], closing(sqlite3.connect(self.path)) as db:
            if entry["expires"] <= time.monotonic():
                self.exchange(
                    entry, grant_type="refresh_token", refresh_token=entry["refresh_token"]
                )
            db.execute("""CREATE TABLE IF NOT EXISTS links(
                person TEXT, instance TEXT, posting TEXT, app TEXT,
                PRIMARY KEY(person,instance,posting))""")
            args = (person, base, key)
            link = db.execute(
                "SELECT app FROM links WHERE person=? AND instance=? AND posting=?", args
            ).fetchone()
            if link and link[0]:
                item = tool(entry, "get_application", id=link[0])
                if item.get("id") != link[0] or identity(item.get("posting_url") or "") != key:
                    raise Problem("The linked application changed. Check it in Dossier.")
                return application(base, item)
            rows = tool(entry, "list_applications", include_archived=True, limit=100)
            for item in rows:
                if item.get("posting") and identity(item["posting"]) == key:
                    result = application(base, item)
                    db.execute("INSERT OR REPLACE INTO links VALUES (?,?,?,?)", (*args, item["id"]))
                    db.commit()
                    return result
            if link:
                raise Problem("A save is unconfirmed. Check Dossier before trying again.")
            if not save:
                return None
            # Reserve before the write. If its reply is lost, reconcile from Dossier without resending.
            db.execute("INSERT INTO links VALUES (?,?,?,NULL)", args)
            db.commit()
            item = tool(entry, "track_application", **fields)
            result = application(base, item)
            db.execute(
                "UPDATE links SET app=? WHERE person=? AND instance=? AND posting=?",
                (item["application_id"], *args),
            )
            db.commit()
            return result

    def dispatch(self, action, person, origin, cookie, q):
        entry = self.session(cookie, person, origin)

        def header(key, age):
            value = f"__Secure-rq-{person}={key}; Path={PREFIX}; HttpOnly; Secure; SameSite=Lax; Max-Age={age}"
            return [(b"set-cookie", value.encode())]

        if action == "callback":
            try:
                key = self.complete(entry, cookie, q)
                headers = header(key, SESSION_TTL)
                outcome = "connected"
            except Exception:
                headers = []
                outcome = "cancelled"
            return 303, {}, headers + [(b"location", b"/#dossier-" + outcome.encode())]
        if action == "disconnect":
            if entry:
                self.forget(cookie)
            return 200, {"connected": False}, header("", 0)
        if action == "connect":
            url, key = self.begin(origin, person)
            if entry:
                self.forget(cookie)
            return 200, {"url": url}, header(key, 300)
        if not entry or "access_token" not in entry:
            return 401, {"connected": False}, []
        with closing(self.connect()) as db:
            fields = tracking_fields(job_record(db, person, q, self.feed))
        try:
            match = self.track(entry, person, fields, action == "save")
        except Unauthorized:
            self.forget(cookie)
            return 401, {"connected": False}, header("", 0)
        return 200, {"connected": True, "application": match}, []

    async def handle(self, scope, headers, reply):
        path = scope["path"][len(PREFIX) :]
        origin = "https://" + headers.get(b"host", b"").decode("latin1")
        if scope.get("scheme") != "https" or origin not in self.origins:
            return await reply(403, {})
        if path == "profiles" and scope["method"] == "GET":
            return await reply(200, {"profiles": list(self.targets)})
        action, _, person = path.partition("/")
        if person not in self.targets or action not in {
            "status",
            "save",
            "connect",
            "callback",
            "disconnect",
        }:
            return await reply(404, {})
        if action == "callback":
            if scope["method"] != "GET":
                return await reply(405, {})
        elif (
            scope["method"] != "POST"
            or headers.get(b"origin") != origin.encode()
            or headers.get(b"x-rolequarry") != b"1"
        ):
            return await reply(403, {})
        try:
            cookies = SimpleCookie(headers.get(b"cookie", b"").decode("latin1"))
            cookie = cookies.get("__Secure-rq-" + person)
            q = {
                k: v[0]
                for k, v in parse_qs(
                    scope.get("query_string", b"").decode(), max_num_fields=8
                ).items()
            }
            status, data, extra = await asyncio.to_thread(
                self.dispatch, action, person, origin, cookie.value if cookie else "", q
            )
            return await reply(status, data, extra=extra)
        except Problem as exc:
            return await reply(409, {"error": str(exc)})
        except (ValueError, KeyError, TypeError, OverflowError):
            return await reply(400, {"error": "Invalid job or connector response."})
        except Exception:
            return await reply(
                502, {"error": "Could not confirm the Dossier request. Refresh its status."}
            )


def load(private, store, connect, feed):
    config = private / "dossier.json"
    if config.is_file():
        return Dossier(json.loads(config.read_text()), store, connect, feed)
