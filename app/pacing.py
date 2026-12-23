"""Shared request policy for the sequential feed reader and Scrapy worker.

Only host/service keys and timing metadata are persisted. A limit closes the
service for this process. No thread or Scrapy slot sleeps through a long pause.
"""

from collections import Counter
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import random
import sqlite3
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import regional

DAY = 86400
FLOOR = 1.2
TRANSIENT = {408, 500, 502, 503, 504}
NETWORK = {
    "DownloadTimeoutError",
    "TimeoutError",
    "ConnectError",
    "ConnectionLost",
    "ConnectionRefusedError",
    "ResponseFailed",
    "ResponseNeverReceived",
    "TCPTimedOutError",
    "URLError",
    "ConnectionResetError",
}


class DeferredSite(Exception):
    """No wire request was issued."""


def service(host):
    # Include APIs and web tenants, regardless of how the crawler found them.
    host = host.lower().rstrip(".")
    for domain in (
        "ashbyhq.com",
        "lever.co",
        "oraclecloud.com",
        "myworkdayjobs.com",
        "dayforcehcm.com",
        "paycomonline.net",
        "clearcompany.com",
        "successfactors.com",
        "smartrecruiters.com",
        "adp.com",
    ):
        if regional.belongs(host, (domain,)):
            return domain
    return regional.service(host)


def retry_after(value, now):
    """Minimum seconds to wait, for either HTTP-date or delta-seconds."""
    if isinstance(value, bytes):
        value = value.decode("latin1")
    value = (value or "").strip()
    if value.isascii() and value.isdecimal():
        # An absurdly long header must never turn into an immediate retry.
        return int(value) if len(value) < 15 else 10**15
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0, math.ceil(when.timestamp() - now))
    except (TypeError, ValueError, IndexError, OverflowError, OSError):
        return 0


def quota(headers, now):
    """Observe common remaining/reset pairs without guessing a quota from HTTP 403."""
    if headers is None:
        return None
    for prefix in ("RateLimit-", "X-RateLimit-"):
        raw = headers.get(prefix + "Remaining")
        if raw is None:
            continue
        try:
            remaining = int(raw)
        except (TypeError, ValueError):
            continue
        if remaining < 0:
            continue
        reset = retry_after(headers.get(prefix + "Reset"), now)
        if prefix.startswith("X-") and reset >= 1_000_000_000:
            reset = max(0, math.ceil(reset - now))
        return remaining, reset
    return None


class Policy:
    def __init__(self, folder, report, *, clock=time.time, jitter=random.uniform):
        self.clock = clock
        self.jitter = jitter
        self.report = report
        self.started = {}
        self.next_time = {}
        self.gaps = {}
        self.quotas = {}
        self.robots = {}
        self.errors = Counter()
        self.closed = set()
        self.pauses = {}
        self.db = sqlite3.connect(folder / "backoff.sqlite3")
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS pauses(
                scope TEXT, name TEXT, until REAL, strikes INTEGER, last REAL,
                PRIMARY KEY(scope,name))""")
            self.db.execute("CREATE TABLE IF NOT EXISTS initialized(version INTEGER PRIMARY KEY)")
            if not self.db.execute("SELECT 1 FROM initialized").fetchone():
                self._seed(folder)
                self.db.execute("INSERT INTO initialized VALUES(1)")
        for scope, name, until, strikes, last in self.db.execute("SELECT * FROM pauses"):
            self.pauses[scope, name] = (until, strikes, last)
            if scope == "service" and last > clock() - 7 * DAY:
                self.gaps[name] = min(5, FLOOR * (1 + strikes))

    def _seed(self, folder):
        # Carry denials from the previous worker into the first deployment.
        now = self.clock()
        seen = set()
        for path in sorted(folder.glob("????-??-??.health.jsonl"))[-7:]:
            with path.open(encoding="utf-8", errors="replace") as lines:
                for line in lines:
                    if not any(code in line for code in ('"403"', '"401"', '"429"')):
                        continue
                    try:
                        row = json.loads(line)
                        status = row["status"]
                        host = urlsplit(row["url"]).hostname
                        stamp = datetime.fromisoformat(row["checked"]).timestamp()
                        if (
                            not host
                            or status not in ("403", "401", "429")
                            or not now - 7 * DAY < stamp <= now
                        ):
                            continue
                    except (KeyError, ValueError, TypeError, OSError, OverflowError):
                        continue
                    key = ("service", service(host)) if status == "429" else ("host", host)
                    if (path, key) not in seen:
                        seen.add((path, key))
                        self._pause(key, stamp, 0, status, historical=True)

    def _pause(self, key, now, minimum, reason, historical=False):
        until, strikes, last = self.pauses.get(key, (0, 0, 0))
        strikes = min(6, strikes + 1) if now - max(last, until) < 7 * DAY else 1
        base = DAY if key[0] == "host" else 6 * 3600
        delay = min(7 * DAY, base * 2 ** (strikes - 1))
        delay = max(minimum, delay) + self.jitter(1, min(3600, delay / 10))
        until = max(until, now + delay)
        self.pauses[key] = until, strikes, now
        self.db.execute(
            "INSERT OR REPLACE INTO pauses VALUES(?,?,?,?,?)", (*key, until, strikes, now)
        )
        if not historical:
            self.closed.add(key)
            self.db.commit()
            self.report(
                dict(
                    p="backoff",
                    status=reason,
                    scope=key[0],
                    host=key[1],
                    seconds=math.ceil(until - now),
                    strikes=strikes,
                )
            )

    def blocked(self, host):
        now = self.clock()
        host = host.lower().rstrip(".")
        return any(
            key in self.closed or self.pauses.get(key, (0,))[0] > now
            for key in (("host", host), ("service", service(host)))
        )

    def wait(self, host):
        if self.blocked(host):
            raise DeferredSite("cooldown")
        now = self.clock()
        return max(
            0,
            self.next_time.get(service(host), 0) - now,
            self.next_time.get(("host", host), 0) - now,
        )

    def start(self, host):
        group = service(host)
        now = self.clock()
        self.started[group] = now
        quota_gap, expiry = self.quotas.get(group, (0, 0))
        gap = max(self.gaps.get(group, FLOOR), quota_gap if expiry > now else 0)
        self.next_time[group] = now + gap + self.jitter(0, gap * 0.15)
        self.next_time["host", host] = now + self.robots.get(host, 0)

    def robots_delay(self, host, body, agent):
        parser = RobotFileParser()
        parser.parse(body.decode("utf-8", "replace").splitlines())
        rate = parser.request_rate(agent)
        delay = max(
            parser.crawl_delay(agent) or 0,
            rate.seconds / rate.requests if rate and rate.requests else 0,
        )
        # The RTP sitemap and profiles share one dedicated slot. Allow its
        # full minute of spacing without changing the policy for shared hosts.
        if delay > (60 if host == "www.rtp.org" else 30):
            # A single slow host must not occupy a shared slot for minutes.
            self.closed.add(("host", host))
            self.report(dict(p="backoff", status="robots delay deferred", host=host))
        elif delay:
            self.robots[host] = delay
            self.next_time["host", host] = self.clock() + delay

    def result(self, host, status, headers=None, *, challenge=False):
        group = service(host)
        now = self.clock()
        after = headers.get("Retry-After") if headers is not None else None
        minimum = retry_after(after, now)
        if status in (401, 403) or challenge:
            self._pause(("host", host), now, minimum, "denied" if not challenge else "challenge")
        limits = quota(headers, now)
        if limits and limits[0] == 0:
            self._pause(
                ("service", group),
                now,
                max(minimum, limits[1]),
                "throttled" if status == 429 else "quota exhausted",
            )
            return
        if status == 429 or after is not None:
            self._pause(("service", group), now, minimum, "throttled")
            return
        if status in (401, 403) or challenge:
            return
        if status in TRANSIENT or status in NETWORK:
            self.errors[host] += 1
            n = self.errors[host]
            if n >= 4:
                self.closed.add(("host", host))
                self.report(dict(p="backoff", status="outage", host=host))
                return
            delay = 3 * 2 ** (n - 1) * self.jitter(1, 1.5)
            self.next_time["host", host] = max(self.next_time.get(("host", host), 0), now + delay)
            self.gaps[group] = min(5.0, 1.5 * self.gaps.get(group, FLOOR))
            self.report(dict(p="backoff", status="transient", host=host, seconds=math.ceil(delay)))
        elif isinstance(status, int) and 200 <= status < 400:
            self.errors.pop(host, None)
            # Smooth recovery after a slow response. Errors never speed a site up.
            latency = max(0, now - self.started.get(group, now))
            target = min(5, max(FLOOR, latency))
            self.gaps[group] = 0.8 * self.gaps.get(group, FLOOR) + 0.2 * target
            self.next_time[group] = max(
                self.next_time.get(group, 0), self.started.get(group, now) + self.gaps[group]
            )
            if limits and limits[1] and limits[0] > 0:
                gap = limits[1] / limits[0]
                if gap > 30:
                    self._pause(("service", group), now, limits[1], "quota deferred")
                elif gap > self.gaps[group]:
                    self.quotas[group] = (gap, now + limits[1])
                    self.next_time[group] = max(self.next_time[group], now + gap)
                    self.report(
                        dict(p="backoff", status="quota pacing", host=group, seconds=math.ceil(gap))
                    )


current = None


def configure(folder, report):
    global current
    current = Policy(folder, report)
    report(
        dict(
            p="backoff",
            status="loaded",
            active=sum(v[0] > current.clock() for v in current.pauses.values()),
        )
    )
