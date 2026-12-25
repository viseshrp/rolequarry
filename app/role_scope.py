"""Share the candidate screen between discovery and live search."""

import json
import re
import threading
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import product
from dates import deadline

EASTERN = ZoneInfo("America/New_York")


def today():
    return datetime.now(EASTERN).date()


def calendar_day(value):
    """Read the source's calendar day. A crawl timestamp cannot stand in for publication."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not value:
        return None
    text = str(value).strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        try:
            return parsedate_to_datetime(text).date()
        except (TypeError, ValueError, OverflowError):
            return None


def active(published, expiry, on=None, body=None):
    on = on or today()
    posted = calendar_day(published)
    closes = calendar_day(expiry)
    if body:
        written = calendar_day(deadline(body))
        if written and (not closes or written < closes):
            closes = written
    if posted and posted > on + timedelta(days=1):
        return False
    if closes:
        return closes > on
    return posted is not None and posted >= on - timedelta(days=90)


EXCLUDED = re.compile(
    r"(?:^|[\W_])(?:dev[\W_]*(?:sec[\W_]*)?ops|sre|site[\W_]+reliability|"
    r"ml[\W_]*ops|cloud[\W_]+ops|sysadmin|systems?[\W_]+administrat\w*|"
    r"(?:build|release|infrastructure|operations|network|cloud|observability|production support)[\W_]+engineer)"
    r"(?:$|[\W_])",
    re.I,
)
DEVELOPER = re.compile(
    r"\b(?:developer|programmer|software|full.stack|back.end|backend|server.side|"
    r"python|django|fastapi|web application|API|R&D|research and development|"
    r"simulation|visualization|scientific computing|developer tools|application engineer|"
    r"AI engineer|applied AI|machine learning engineer|technical lead|tech lead)\b",
    re.I,
)
OFF_TARGET = re.compile(
    r"\b(?:mobile|android|ios|firmware|electrical|mechanical|embedded|sales|presales|"
    r"support|help desk|test automation|quality assurance|qa|sdet|consultant|director|"
    r"manager|AI trainer|forward.deployed|front.end|frontend|manual test|in test|"
    r"new grad|intern(?:ship)?|cybersecurity|data center|systems administrator)\b",
    re.I,
)
PRODUCT = re.compile(
    r"\b(?:REST(?:ful)?|APIs?|Django|Flask|FastAPI|SQLAlchemy|GraphQL|gRPC|microservices?|"
    r"back.?end|server.side|web (?:applications?|services?)|distributed systems|"
    r"data.processing|software libraries|SDKs?|scientific computing|simulations?|"
    r"visualization|PyQt\w*|Qt|QML|developer tools|full.stack)\b",
    re.I,
)
CODE = re.compile(
    r"\b(?:python|django|flask|fastapi|pyqt\w*|javascript|typescript|node\.?js|express\.?js|"
    r"java|react|qml|qt|c\+\+|coding|writing code|software development|software engineering)\b",
    re.I,
)
BUILD = re.compile(
    r"\b(?:build|design|develop|implement|write|architect|maintain|extend|create|deliver)"
    r"\w*\b[^.!?\n]{0,160}\b(?:software|code|APIs?|SDKs?|microservices?|services?|"
    r"back.?ends?|applications?|libraries|features|frameworks?|data processing|"
    r"developer tools|web apps?|distributed systems|endpoints?)\b",
    re.I,
)


def developer(title, body):
    return bool(
        DEVELOPER.search(title)
        and not EXCLUDED.search(title)
        and not OFF_TARGET.search(title)
        and PRODUCT.search(body)
        and CODE.search(body)
        and BUILD.search(body)
    )


def included(person, title, body, category=""):
    if EXCLUDED.search(category or ""):
        return False
    if person == "developer":
        return developer(title or "", body or "")
    return not EXCLUDED.search(title or "")


class Archive:
    """Cache IDs only. Storage never reuses IDs after weekly deletion."""

    def __init__(self, person):
        self.person = person
        self.lock = threading.Lock()
        self.last = 0
        self.hidden = []
        self.encoded = "[]"
        self.day = None
        self.pm = {}

    def exclusions(self, db):
        with self.lock:
            on = today()
            if self.day != on:
                self.last = 0
                self.hidden = []
                self.encoded = "[]"
                self.day = on
                self.pm.clear()
            previous = self.last
            cols = "id,title,description"
            for key, title, body, category, pub, expiry, geography in db.execute(
                "SELECT "
                + cols
                + ",category,published,expiry,geography FROM snapshots WHERE id>? ORDER BY id",
                (previous,),
            ):
                if not active(pub, expiry, on, body) or not included(
                    self.person, title, body, category
                ):
                    self.hidden.append(key)
                elif self.person == "product":
                    review = product.assess(title, body, geography)
                    if review:
                        self.pm[key] = review["tier"]
                self.last = key
            if self.last != previous:
                self.encoded = json.dumps(self.hidden)
            return self.encoded

    def product_ids(self, db, tier):
        self.exclusions(db)
        with self.lock:
            return json.dumps([k for k, v in self.pm.items() if tier == "all" or v == tier])

    def visible_count(self, db, day):
        return db.execute(
            "SELECT count(*) FROM observations WHERE run BETWEEN ? AND ? "
            "AND snapshot_id NOT IN (SELECT value FROM json_each(?))",
            (day + ".000000", day + ".999999", self.exclusions(db)),
        ).fetchone()[0]
