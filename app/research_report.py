"""Read-only role research, evidence-backed excerpts and portable report exports."""

from collections import Counter
from contextlib import closing
import csv
import html
from datetime import datetime
import re
import sqlite3
from zoneinfo import ZoneInfo

import lake_index as lake
import lake_search
import research_rules as rules
from research_recovery import line, public_url, platform_id

EASTERN = ZoneInfo("America/New_York")


def day(stamp):
    try:
        dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return (dt.astimezone(EASTERN) if dt.tzinfo else dt).date().isoformat()
    except (ValueError, TypeError, AttributeError):
        return ""


def extract(db, profile, options):
    """Scan one snapshot. Include fresh sightings of unchanged descriptions."""
    mode = options.layer
    where = ["j.person=?", "j.kind IN ('Description','Card')"]
    params = [profile]
    view = "active" if mode == "active" else "history"
    if mode == "history":
        where.append("j.layer IN (" + ",".join("?" for _ in lake_search.JOB_LAYERS) + ")")
        params.extend(lake_search.JOB_LAYERS)
    elif mode != "active":
        if mode not in lake_search.JOB_LAYERS:
            raise ValueError("Invalid job layer")
        where.append("j.layer=?")
        params.append(mode)
    for field in ("source", "title", "employer"):
        value = getattr(options, field)
        if value:
            where.append(f"instr(lower(j.{field}),lower(?))>0")
            params.append(value)
    if options.query:
        terms = re.findall(r"\w+", options.query)
        if not terms:
            raise ValueError("Enter searchable words")
        where.append("j.id IN (SELECT rowid FROM terms WHERE terms MATCH ?)")
        params.append(" AND ".join('"' + w + '"' for w in terms))
    if options.reviewed:
        # Start with the small review set. Probing every historical posting is expensive
        # for a profile without any saved assessments.
        where.append("""j.id IN (
              SELECT linked.id FROM jobs r INDEXED BY by_type
              CROSS JOIN jobs linked INDEXED BY by_job
              WHERE r.layer IN ('Assessment','BA review') AND r.person=?
                AND linked.person=r.person AND linked.posting=r.posting
              )""")
        params.append(profile)
    if options.nc:
        where.append("""(j.geography IN ('NC','North Carolina') OR
            j.location LIKE '%North Carolina%' OR
            (' '||replace(replace(replace(replace(j.location,',',' '),'/',' '),')',' '),'(',' ')||' ') LIKE '% NC %')""")
    dates = bool(options.since or options.until)

    def inside(d):
        return bool(
            d
            and (not options.since or d >= options.since)
            and (not options.until or d <= options.until)
        )

    seen = {}
    if dates:
        for job, checked in db.execute(
            "SELECT job,checked FROM sightings WHERE person=?", (profile,)
        ):
            d = day(checked)
            if inside(d):
                seen[job] = max(d, seen.get(job, ""))
    sql = f"SELECT j.* FROM {view} j WHERE " + " AND ".join(where) + " ORDER BY j.id DESC"
    emitted = 0
    for record in db.execute(sql, params):
        row = dict(record)
        checked = day(row["checked"])
        if dates and not inside(checked) and row["id"] not in seen:
            continue
        row["observation_day"] = max(
            checked if not dates or inside(checked) else "", seen.get(row["id"], "")
        )
        # detail validates payload digests and scopes saved assessments to this profile and posting.
        detail = lake_search.detail(db, row["id"])
        text = detail["body"] or ""
        if mode == "active" and (not public_url(row["url"]) or rules.closed.search(text)):
            continue
        analysis = rules.analyze(
            profile,
            row["title"],
            text,
            row["category"],
            profile == lake.PEOPLE[0],
            row["geography"],
        )
        if mode == "active" and not analysis["in_scope"]:
            continue
        if options.family and options.family.casefold() not in analysis["family"].casefold():
            continue
        reviews = [
            r["assessment"] for r in detail["linked"] if isinstance(r.get("assessment"), dict)
        ]
        if isinstance(detail["review"], dict):
            reviews.insert(0, detail["review"])
        if options.reviewed and not reviews:
            continue
        row.update(
            analysis=analysis, evidence=detail, platform_id=platform_id(row["url"]), reviews=reviews
        )
        yield row
        emitted += 1
        if options.limit and emitted >= options.limit:
            break


def cell(value):
    text = str(value or "")
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def summary(row):
    a = row["analysis"]
    review = next((r for r in row["reviews"] if r.get("reason") or r.get("pitch")), {})
    missing = row["evidence"]["record"].get("missing_fields")
    if not isinstance(missing, list):
        missing = []
    conditions = [f"{k} · {v}" for k, v in a["checks"].items()]
    if "priority" in a:
        conditions.insert(0, a["priority"]["note"])
    return dict(
        id=row["id"],
        profile=row["person"],
        title=row["title"],
        employer=row["employer"],
        location=row["location"],
        family=a["family"],
        source=row["source"],
        layer=row["layer"],
        kind=row["kind"],
        missing=", ".join(map(str, missing)),
        posted=row["posted"],
        observed=row["observation_day"],
        closes=row["closes"],
        url=row["url"],
        posting=row["posting"],
        review=review.get("reason", ""),
        highlight=review.get("pitch", ""),
        cautions=review.get("cautions", ""),
        skills=", ".join(a["skills"]),
        experience=", ".join(v["phrase"] for v in a["experience"]),
        check=" | ".join(conditions),
        signals=", ".join(a.get("priority", {}).get("signals", {})),
        observation=row.get("change", ""),
        qualification=a["excerpts"].get("qualification", ""),
        preference=a["excerpts"].get("preference", ""),
        alternative=a["excerpts"].get("alternative", ""),
        responsibility=a["excerpts"].get("responsibility", ""),
    )


def escape(value):
    return html.escape(str(value or ""), quote=True)


def card(row):
    values = summary(row)
    link = (
        '<a href="' + escape(row["url"]) + '" rel="noreferrer">Original posting</a>'
        if public_url(row["url"])
        else "No public HTTPS link"
    )
    info = "".join(
        f"<p><b>{k.capitalize()}</b> {escape(v)}</p>"
        for k, v in values.items()
        if v and k not in ("title", "employer", "location", "url", "posting", "id")
    )
    body = escape(row["evidence"]["body"])
    return (
        f"<article><h2>{escape(row['title'])}</h2><div>{escape(row['employer'])} · "
        f"{escape(row['location'])} · {link}</div>{info}<details><summary>Saved {escape(row['kind']).lower()}</summary>"
        f"<pre>{body}</pre></details></article>\n"
    )


HEADER = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>RoleQuarry research</title>
<style>body{margin:3rem auto;padding:0 1rem;max-width:52rem;font:16px/1.5 system-ui;color:#14324a}
h1,h2{line-height:1.2}h2{margin-bottom:.4rem}a,summary{color:#075e5a;font-weight:600}summary{cursor:pointer}
article{border-top:1px solid #aac6cf;padding:1rem 0 2rem;overflow-wrap:anywhere}
b{color:#246762}pre{white-space:pre-wrap;font:inherit}p{margin:.5rem 0}</style>
<h1>RoleQuarry research</h1><p>Saved captures. Verify availability, location and attendance.
Skills are mentions in the posting. Review notes come from saved assessments.</p>"""


def report(store, out, options):
    if options.limit < 0 or options.since and options.until and options.until < options.since:
        raise ValueError("Invalid limit or observation date range")
    profiles = lake.PEOPLE if options.profile == "both" else (options.profile,)
    history = (store / "history.sqlite").resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(history, uri=True, timeout=20)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only = ON")
        db.execute("BEGIN")
        return write_rows(out, {p: extract(db, p, options) for p in profiles}, options)


def write_rows(out, selections, options):
    counts = Counter()
    skills = {p: Counter() for p in selections}
    families = {p: Counter() for p in selections}
    pages = []
    with (
        (out / "results.jsonl").open("x", encoding="utf8") as records,
        (out / "index.html").open("x", encoding="utf8") as page,
        (out / "jobs.csv").open("x", encoding="utf-8-sig", newline="") as table,
    ):
        writer = csv.writer(table)
        page.write(HEADER)
        first = True
        for profile, rows in selections.items():
            counts[profile] = 0
            for row in rows:
                line(records, row)
                compact = summary(row)
                if first:
                    writer.writerow(compact.keys())
                first = False
                writer.writerow([cell(v) for v in compact.values()])
                page.write(card(row))
                if options.pdf:
                    pages.append(compact)
                counts[profile] += 1
                skills[profile].update(row["analysis"]["skills"].keys())
                families[profile][row["analysis"]["family"]] += 1
        if first:
            page.write("<p>No matching records.</p>")
        page.write("</html>\n")
    volumes = 0
    if pages:
        from research_pdf import volumes_for

        volumes = volumes_for(pages, out, options.pdf_bytes)
    return dict(
        layer=options.layer,
        profiles=dict(counts),
        families=families,
        skill_mentions=skills,
        since=options.since,
        until=options.until,
        limit_per_profile=options.limit,
        pdfs=volumes,
    )
