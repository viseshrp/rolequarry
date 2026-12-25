"""Attach evidence before delivery. Build a private, verified brief from new observations."""

from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from datetime import date
from hashlib import sha256
from itertools import islice
import gzip
import json
import multiprocessing
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import lake_index
import research
import research_report
import research_rules as rules
import role_scope
import runlog
from research_recovery import platform_id, public_url
from research_signals import CLIENT, CAUTIONS

REGIONS = ("North Carolina", "US remote", "Other US locations")
LIMIT = 12
DEVELOPMENT = {
    "Python": (8, r"python(?:3)?|django|flask|fastapi"),
    "Backend services": (6, r"back[ -]?end|server[ -]?side|microservices?|REST(?:ful)? APIs?|gRPC"),
    "Python frameworks": (5, r"django|flask|fastapi|sqlalchemy"),
    "Data": (3, r"postgres(?:ql)?|sql|redis|data processing"),
    "Scientific applications": (3, r"pyqt\w*|qml|simulation|visualization"),
    "Service design": (3, r"distributed systems|scalab\w+|event.driven|message queues?"),
    "Testing": (2, r"pytest|unit tests?|automated testing"),
}
BUSINESS = {
    "Requirements": (
        5,
        r"requirements? (?:gathering|analysis|elicitation)|business requirements?|user stories|acceptance criteria",
    ),
    "Process": (4, r"process (?:maps?|flows?|improvement)|workshops?|business analysis|UAT"),
    "Delivery": (4, r"scrum|kanban|agile|sprint planning|backlog|user acceptance testing"),
    "Measurement": (3, r"SQL|power BI|tableau|product metrics|KPI[s]?|experimentation"),
}


def patterns(items):
    return {
        k: (weight, re.compile(r"\b(?:" + query + r")\b", re.I))
        for k, (weight, query) in items.items()
    }


TRACKS = (patterns(DEVELOPMENT), {**CLIENT, **patterns(BUSINESS)})
BLOCKERS = {
    "Citizenship or residency rule",
    "Security clearance",
    "License or registration",
    "Language requirement",
    "Student eligibility",
}
WARN = {
    "People leadership",
    "Sales quota",
    "Clinical background",
    "Investment services",
    "Specialist software",
    "Specialist industry",
}
COMMON = {
    "Travel",
    "On-site expectations",
    "People leadership",
    "Citizenship or residency rule",
    "Security clearance",
    "License or registration",
    "Language requirement",
}
PAY = re.compile(
    r"(?:\$\s?\d[\d,.]*(?:[kK]|\s*(?:per|/)\s*(?:hr|hour|year))?|(?:salary|pay|compensation) range)",
    re.I,
)


def analyze(args):
    person, title, text, category, url, scope, verification = args
    dev = person == lake_index.PEOPLE[0]
    a = rules.analyze(person, title, text, category, dev, scope)
    a["description_sha256"] = sha256(text.encode()).hexdigest()
    a["platform_id"] = platform_id(url)
    a["closed"] = bool(rules.closed.search(text))
    flags = a["checks"]
    for name, pattern in [*CAUTIONS.items(), ("Compensation", PAY)]:
        if dev and name not in COMMON and name != "Compensation":
            continue
        if m := pattern.search(text):
            flags[name] = text[max(0, m.start() - 42) : m.end() + 64].strip()
    hits = {}
    score = 4 if verification == "Employer" else 0
    for name, (weight, pattern) in TRACKS[int(not dev)].items():
        if m := pattern.search(text):
            hits[name] = dict(start=m.start(), end=m.end(), text=m.group(), weight=weight)
            score += weight
    if not dev:
        pm = a["product_signals"] or {}
        score += 4 * len(pm.get("duties", ())) + 2 * len(pm.get("themes", ()))
        if a["client_family"] or category == "Business analyst":
            score += 5
    concerns = sorted(BLOCKERS.intersection(flags))
    if "clearance" in flags and "Security clearance" not in concerns:
        concerns.append("clearance")
    warnings = sorted(WARN.intersection(flags))
    if not dev and "Hands-on engineering" in flags:
        warnings.append("Technical depth")
    if rules.level.search(title):
        warnings.append("Leadership scope")
    location = {
        "North Carolina": "Confirm commute and attendance",
        "US remote": "Confirm hiring in NC and travel",
    }.get(scope, "Confirm location and attendance")
    note = " · ".join(["Automated evidence", *concerns, *warnings, location])
    a["priority"] = dict(
        score=score, signals=hits, check_first=concerns, cautions=warnings, note=note
    )
    return a


def attempt(args):
    try:
        return analyze(args), None
    except Exception as exc:
        # A rule failure must not destroy a source capture or expose its text in logs.
        return None, type(exc).__name__


class Daily:
    def __init__(self, folder, day, person, size):
        self.size = size
        self.folder, self.day, self.person = Path(folder), day, person
        self.track = "engineering" if person == lake_index.PEOPLE[0] else "business"
        self.counts = defaultdict(Counter)
        self.best = defaultdict(dict)
        self.seen = set()
        self.audit = sha256()

    def rows(self, cursor):
        # No SQLite handles or raw provider objects cross the process boundary.
        with (
            ProcessPoolExecutor(max_workers=3, mp_context=multiprocessing.get_context("spawn"))
            if self.size > 300
            else nullcontext()
        ) as pool:
            cursor = iter(cursor)
            while batch := list(islice(cursor, 48)):
                records = [json.loads(gzip.decompress(item[1])) for item in batch]
                inputs = [
                    (
                        self.person,
                        *(
                            row.get(k) or ""
                            for k in (
                                "title",
                                "full_description",
                                "category",
                                "posting_url",
                                "scope",
                                "verification",
                            )
                        ),
                    )
                    for row in records
                ]
                try:
                    analyzed = list(
                        pool.map(attempt, inputs, chunksize=4) if pool else map(attempt, inputs)
                    )
                except Exception as exc:
                    runlog.event("exception", "research pool", exc=exc, profile=self.track)
                    analyzed = list(map(attempt, inputs))
                for item, row, (a, err) in zip(batch, records, analyzed, strict=True):
                    if err:
                        self.counts["errors"][err] += 1
                        runlog.event(
                            "exception",
                            "research rule",
                            error=err,
                            profile=self.track,
                            source=row.get("source"),
                        )
                    elif row.get("full_description"):
                        if (
                            row.get("description_sha256")
                            and a["description_sha256"] != row["description_sha256"]
                        ):
                            raise ValueError("Queued description digest mismatch")
                        row["research_analysis"] = a
                    yield (*item, row)

    def observe(self, key, row, previous, unchanged):
        change = "unchanged" if unchanged else ("updated" if previous else "new")
        geo = row.get("scope", "")
        a = row.get("research_analysis")
        c = self.counts
        c["changes"][change] += 1
        c["regions"][geo] += 1
        c["sources"][row.get("source", "")] += 1
        self.audit.update((key + "\t" + row.get("description_sha256", "") + "\n").encode())
        if not a:
            c["status"]["unavailable"] += 1
            return
        c["families"][a["family"]] += 1
        c["skills"].update(a["skills"].keys())
        c["checks"].update(a["checks"].keys())
        c["signals"].update(a["priority"]["signals"].keys())
        c["experience"].update({str(v["years"]) for v in a["experience"]})
        url = row.get("posting_url", "")
        identity = a["platform_id"] or (
            str(row.get("company") or "").casefold(),
            row.get("title", "").casefold(),
            a["description_sha256"],
        )
        if identity in self.seen:
            c["duplicates"]["same provider or content"] += 1
        self.seen.add(identity)
        valid = role_scope.active(
            row.get("published"),
            row.get("deadline_or_feed_expiry"),
            date.fromisoformat(self.day),
            row["full_description"],
        )
        priority = a["priority"]
        if not valid or a["closed"] or not a["in_scope"] or not public_url(url):
            status = "archive or invalid"
        elif priority["check_first"]:
            status = "check first"
        elif unchanged:
            status = "unchanged"
        elif geo not in REGIONS or not priority["signals"] and not a["product_signals"]:
            status = "other"
        else:
            status = "eligible"
        c["status"][status] += 1
        if status != "eligible":
            return
        rank = (
            not priority["cautions"],
            change == "new",
            priority["score"],
            str(row.get("published", "")),
            key,
        )
        selection = self.best[geo]
        if identity in selection and rank <= selection[identity][0]:
            return
        selection[identity] = (
            rank,
            dict(
                person=self.person,
                id=row["record"],
                posting=key,
                observation_day=self.day,
                title=row["title"],
                employer=row.get("company", ""),
                location=row.get("location", ""),
                source=row["source"],
                layer="Library",
                kind="Description",
                url=url,
                change=change,
                posted=row.get("published", ""),
                closes=row.get("deadline_or_feed_expiry", ""),
                evidence=dict(record=row, body=row["full_description"]),
                analysis=a,
                reviews=[],
                platform_id=a["platform_id"],
            ),
        )
        if len(selection) > LIMIT:
            del selection[min(selection, key=lambda k: selection[k][0])]

    def publish(self):
        import importlib.util

        rows = []
        identities = set()
        for region in REGIONS:
            for ident, (_, row) in sorted(
                self.best[region].items(), key=lambda kv: kv[1][0], reverse=True
            ):
                if ident not in identities:
                    identities.add(ident)
                    rows.append(row)
        if sum(self.counts["changes"].values()) != self.size:
            raise ValueError("Incomplete daily research")
        root = self.folder / "research" / self.day
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        dest = root / self.track
        pdf = all(importlib.util.find_spec(m) for m in ("reportlab", "pypdf"))
        options = SimpleNamespace(
            pdf=pdf,
            pdf_bytes=3000000,
            layer="Library",
            since=self.day,
            until=self.day,
            limit=LIMIT * len(REGIONS),
        )
        with TemporaryDirectory(dir=root) as temp:
            out = Path(temp) / "ready"
            out.mkdir(mode=0o700)
            stats = research_report.write_rows(out, {self.person: rows}, options)
            stats["daily"] = dict(
                observations=self.size, inventory_sha256=self.audit.hexdigest(), **self.counts
            )
            research.seal(out, "report", stats)
            if dest.exists():
                # A recovery attempt must not overwrite an earlier verified result.
                if research.verify(dest) == stats:
                    return
                dest = root / (
                    self.track
                    + "-"
                    + sha256(json.dumps(stats, sort_keys=True).encode()).hexdigest()[:16]
                )
                if dest.exists() and research.verify(dest) == stats:
                    return
            out.rename(dest)
        runlog.event(
            "package",
            "research verified",
            profile=self.track,
            jobs=self.size,
            observed=len(rows),
            parts=stats["pdfs"],
        )

    def finish(self):
        try:
            self.publish()
        except Exception as exc:
            runlog.event("exception", "research export", exc=exc, profile=self.track)
            print("Daily research export failed", self.track, type(exc).__name__, flush=True)
