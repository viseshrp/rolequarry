"""Local employer directories. Keep organizational names and locations, never contact lists."""

import runlog
import asyncio
import csv
import io
import json
import re
import zipfile
from collections import defaultdict
from datetime import date, timedelta
from urllib.parse import urlsplit, urlencode
from pathlib import Path

import regional

ROOTS = {
    "angier-chamber": "https://www.angierchamber.org/business-directory/?wpbdp_view=all_listings",
    "lincoln-eda": "https://lincolneda.org/industry-directory/",
    "monroe-economic-development": "https://www.developmonroe.com/existing-business",
    "triangle-east-industrial": "https://triangleeastbusinesspark.com/",
    "launch-chapel-hill": "https://www.launchchapelhill.com/alumni",
    "nc-hospitals": "https://www.ncha.org/about-us/ncha-members/",
    "unc-system": "https://www.northcarolina.edu/institutions/",
    "ipeds": "https://nces.ed.gov/ipeds/datacenter/data/HD2024.zip",
    "municipal": "https://raw.githubusercontent.com/cisagov/dotgov-data/main/current-full.csv",
    "research-triangle-park": "https://www.rtp.org/sitemap/",
    "innovation-quarter": "https://www.innovationquarter.com/tenant-directory/",
    "wilmington-chamber": "https://www.wilmingtonchamber.org/list/",
    "nc-gleif": "https://api.gleif.org/api/v1/lei-records",
    "colorado": "https://data.colorado.gov/resource/4ykn-tg5h.json",
    "oregon": "https://data.oregon.gov/resource/tckn-sxa6.json",
}
# Each category refresh is independent. Require enough records to reject login pages,
# a changed selector or a silently truncated list before replacing a working snapshot.
MINIMUM = {
    "angier-chamber": 75,
    "lincoln-eda": 20,
    "monroe-economic-development": 30,
    "triangle-east-industrial": 3,
    "launch-chapel-hill": 30,
    "nc-hospitals": 80,
    "unc-system": 15,
    "ipeds": 3000,
    "municipal": 5000,
    "research-triangle-park": 120,
    "innovation-quarter": 40,
    "nc-gleif": 500,
    "colorado": 500,
    "oregon": 200,
}
# The two state portals have separate public schemas. Only principal offices in NC.
STATE_QUERIES = {
    "colorado": (
        "entityname",
        "principalcity",
        "principalstate",
        "entityid",
        "entitystatus='Good Standing'",
    ),
    "oregon": (
        "business_name",
        "city",
        "state",
        "registry_number",
        "associated_name_type='PRINCIPAL PLACE OF BUSINESS'",
    ),
}
REGISTRIES = {*STATE_QUERIES, "nc-gleif", "nc-export"}
PROFILES = {
    "research-triangle-park": ("/company/", 2),
    "innovation-quarter": ("/tenant-directory/", 12),
    "wilmington-chamber": ("/list/member/", 16),
}


# The daily refresh never issues searches for synthesized domains.
def clean(value):
    return " ".join(str(value or "").split())


def endpoint(value):
    site = regional.homepage(value)
    if not site or "@" in value or "\\" in value:
        return ""
    host = urlsplit(site).hostname
    if regional.belongs(
        host,
        (
            "bit.ly",
            "tinyurl.com",
            "goo.gl",
            "t.co",
            "maps.apple.com",
            "linktr.ee",
            "yelp.com",
            "threads.net",
            "tiktok.com",
            "wordpress.com",
            "pinterest.com",
            "wixsite.com",
            "wordpress.org",
            "godaddy.com",
            "square.site",
            "eventbrite.com",
        ),
    ):
        return ""
    return site


def row(name, city="", state="NC", url="", profile=""):
    return clean(name)[:200], clean(city)[:75], clean(state).upper(), endpoint(url), profile


def content(node):
    return clean(" ".join(node.xpath(".//text()[not(parent::script or parent::style)]").getall()))


def document(body):
    from parsel import Selector

    return Selector(text=body.decode("utf-8", "replace"), type="html")


def nc_city(text):
    # Accept a separate address line or a comma-delimited city, never a street.
    m = re.search(r"(?:^|[,\n])\s*([a-zA-Z.' -]{2,48}?),?\s+(?:NC|North Carolina)\b", text, re.I)
    return clean(m[1]) if m else ""


def link(node, css):
    return node.css(css + "::attr(href)").get("")


def text(node, css):
    match = node.css(css)
    return content(match[0]) if match else ""


def parse_cards(key, body):
    doc = document(body)
    if key == "angier-chamber":
        for card in doc.css(".wpbdp-listing"):
            address = "\n".join(card.css(".address-info ::text").getall())
            if re.search(r"\b[A-Z]{2}\s+\d{5}", address) and not re.search(r"\bNC\b", address):
                continue
            yield row(
                text(card, ".listing-title"),
                nc_city(address),
                url=link(card, ".wpbdp-field-business_website_address a"),
            )
    elif key == "lincoln-eda":
        for card in doc.css(".e-loop-item"):
            city = nc_city(
                "\n".join(card.xpath(".//text()[not(parent::style or parent::script)]").getall())
            )
            yield row(
                text(card, ".elementor-heading-title"), city, url=link(card, "a.elementor-button")
            )
    elif key == "monroe-economic-development":
        for block in doc.css(".sqs-html-content"):
            href = block.xpath('.//p[contains(.,"Website")]/a/@href').get("")
            if href:
                yield row(
                    text(block, "strong"),
                    nc_city("\n".join(block.xpath(".//text()").getall())) or "Monroe",
                    url=href,
                )
    elif key == "triangle-east-industrial":
        for a in doc.css(".fancy-media-wrap a[href]"):
            logo = a.css("img::attr(data-src)").get("").rsplit("/", 1)[-1]
            if "-logo" in logo.lower():
                label = re.split("-logo", logo, flags=re.I)[0].replace("-", " ")
                yield row(
                    label.title() if label.islower() else label, "Zebulon", url=a.attrib["href"]
                )
    elif key == "launch-chapel-hill":
        for card in doc.css("li.list-item"):
            for a in card.css(".list-item-content__description a[href]"):
                if a.attrib["href"].startswith(("https://", "http://")) and endpoint(
                    a.attrib["href"]
                ):
                    yield row(
                        text(card, ".list-item-content__title"), "Chapel Hill", url=a.attrib["href"]
                    )
                    break
    elif key == "nc-hospitals":
        for card in doc.css("article.card-members"):
            address = "\n".join(card.css("address ::text").getall())
            if re.search(r",\s*NC\b", address, re.I):
                yield row(
                    text(card, "h3.card-title"), nc_city(address), url=link(card, "a.website")
                )
    elif key == "unc-system":
        for card in doc.css(".inst-card-inner"):
            yield row(
                text(card, "h3"),
                url=card.xpath('.//a[normalize-space()="Visit Website"]/@href').get(""),
            )
    else:
        raise ValueError("unknown source")


def parse_table(key, body):
    if key == "ipeds":
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            if z.getinfo("HD2024.csv").file_size > 12_000_000:
                raise ValueError("oversized directory")
            body = z.read("HD2024.csv")
    for entry in csv.DictReader(io.StringIO(body.decode("utf-8-sig", errors="replace"))):
        if key == "ipeds":
            if entry["STABBR"] in regional.STATES and entry["CYACTIVE"] == "1":
                yield row(entry["INSTNM"], entry["CITY"], entry["STABBR"], entry["WEBADDR"])
        elif key == "municipal":
            host = entry["Domain name"].strip().lower()
            if (
                entry["Domain type"] in ("City", "County")
                and host.endswith(".gov")
                and entry["State"] in regional.STATES
            ):
                yield row(entry["Organization name"], entry["City"], entry["State"], host)
        elif key == "nc-export":
            if (
                entry["status"].lower().strip() in ("active", "current-active", "good standing")
                and entry["state"].strip().upper() == "NC"
            ):
                yield row(entry["name"], entry["city"], url=entry.get("website", ""))
        else:
            raise ValueError("unknown table")


def registry_url(key, page):
    if key == "nc-gleif":
        params = {
            "filter[entity.jurisdiction]": "US-NC",
            "filter[entity.status]": "ACTIVE",
            "page[size]": 200,
            "page[number]": page,
        }
    else:
        name, city, state, order, condition = STATE_QUERIES[key]
        params = {
            "$select": f"{name},{city},{state}",
            "$where": f"{state}='NC' AND {condition}",
            "$order": order,
            "$limit": 10000,
            "$offset": (page - 1) * 10000,
        }
    return ROOTS[key] + "?" + urlencode(params)


async def registrations(key, get):
    rows = []
    expected = None
    for page in range(1, 51):
        data = json.loads(await get(registry_url(key, page)))
        if key == "nc-gleif":
            meta = data["meta"]["pagination"]
            if expected is None:
                expected = meta["total"]
            if (
                meta["currentPage"] != page
                or meta["total"] != expected
                or meta["from"] != (page - 1) * 200 + 1
                or meta["to"] - meta["from"] + 1 != len(data["data"])
            ):
                raise ValueError("registration pages changed")
            for entry in data["data"]:
                entity = entry["attributes"]["entity"]
                address = entity["headquartersAddress"]
                # A place of incorporation alone does not establish a local office.
                if (
                    entity["jurisdiction"] == "US-NC"
                    and entity["status"] == "ACTIVE"
                    and (entity.get("registeredAt") or {}).get("id") == "RA000621"
                    and address.get("region") == "US-NC"
                ):
                    rows.append(row(entity["legalName"]["name"], address.get("city")))
            if meta["to"] == expected:
                return rows
        else:
            name, city, state, _, _ = STATE_QUERIES[key]
            if not isinstance(data, list):
                raise ValueError("bad registry page")
            rows.extend(row(d[name], d.get(city)) for d in data if d.get(state) == "NC")
            if len(data) < 10000:
                return rows
    raise ValueError("registry page budget exceeded")


def links(doc, key):
    """Accept only the directory's own public detail routes, never arbitrary next URLs."""
    prefix, _ = PROFILES[key]
    for a in doc.css("a[href]"):
        href = a.attrib["href"]
        if not own_path(key, href, prefix):
            continue
        if key == "wilmington-chamber":
            cards = a.xpath(
                "ancestor::div[contains(concat(' ',@class,' '),' gz-results-card ')][1]"
            )
            if not cards or not a.xpath("parent::h5"):
                continue
            card = cards[0]
            state = card.css(".gz-address-city + span::text").get("").strip()
            if state and state != "NC":
                continue
            yield row(content(a), text(card, ".gz-address-city"), profile=href)
        elif key == "innovation-quarter":
            if a.css("h3"):
                yield row(text(a, "h3"), "Winston-Salem", profile=href)
        else:
            yield row(content(a), "Research Triangle Park", profile=href)


def own_path(key, url, prefix):
    root = urlsplit(ROOTS[key])
    return bool(re.fullmatch(re.escape("https://" + root.netloc + prefix) + r"[\w%-]+/?", url))


def parse_profile(key, body):
    doc = document(body)
    if key == "innovation-quarter":
        href = link(doc, ".wp-block-company-details a[href^='http']:not([href*='google.com'])")
    elif key == "wilmington-chamber":
        href = link(doc, "a[itemprop='url'][href]")
    else:
        href = doc.xpath('//main//a[normalize-space()="Visit Website"]/@href').get("")
    target = endpoint(href)
    if target and urlsplit(target).hostname != urlsplit(ROOTS[key]).hostname:
        return target
    if not doc.css("h1"):
        raise ValueError("missing organization")
    return ""


async def profile_lists(key, get, day):
    doc = document(await get(ROOTS[key]))
    if key == "wilmington-chamber":
        # Cycle through category pages, refreshing each independently. No search URLs.
        categories = sorted(
            {a for a in doc.css("a::attr(href)").getall() if own_path(key, a, "/list/ql/")}
        )
        if not 10 <= len(categories) <= 120:
            raise ValueError("chamber index changed")
        for offset in range(4):
            category = categories[(day.toordinal() * 4 + offset) % len(categories)]
            page = document(await get(category))
            entries = list(links(page, key))
            if entries:
                yield category, entries
        return
    rows = list(links(doc, key))
    if key == "innovation-quarter":
        pages = [
            int(m[1])
            for a in doc.css("a::attr(href)").getall()
            if (m := re.fullmatch(re.escape(ROOTS[key]) + r"page/(\d+)/", a))
        ]
        if not pages or max(pages) > 30:
            raise ValueError("unexpected park pagination")
        for n in range(2, max(pages) + 1):
            part = list(links(document(await get(ROOTS[key] + f"page/{n}/")), key))
            if not part:
                raise ValueError("empty tenant page")
            rows.extend(part)
    yield ROOTS[key], rows


def identity(company):
    name = re.sub(r"[^a-z0-9]+", " ", company.lower().replace("&", " and ")).strip()
    return re.sub(
        r" (?:incorporated|inc|corp(?:oration)?|company|co|llc|l l c|pllc|ltd|limited|llp|lp)$",
        "",
        name,
    )


class DirectoryStore:
    """Stage complete snapshots separately from the runnable sites index."""

    def __init__(self, index):
        self.db = index.db
        self.day = date.fromisoformat(index.day)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS directory_rows(
           source TEXT, part TEXT, name TEXT, city TEXT, state TEXT, target TEXT, profile TEXT,
           PRIMARY KEY(source,part,name,city,state,target,profile)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS directory_profiles(
           profile TEXT PRIMARY KEY, target TEXT, checked TEXT) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS directory_updates(
           source TEXT, part TEXT, updated TEXT, records INTEGER, PRIMARY KEY(source,part)) WITHOUT ROWID;
        """)

    def replace(self, key, part, rows):
        values = {
            (name, city, state, site, profile)
            for name, city, state, site, profile in rows
            if name
            and "@" not in name
            and state in regional.STATES
            and (site or profile or key in REGISTRIES)
        }
        previous = self.db.execute(
            "SELECT records FROM directory_updates WHERE source=? AND part=?", (key, part)
        ).fetchone()
        minimum = max(MINIMUM.get(key, 1), previous[0] // 2 if previous else 0)
        if len(values) < minimum:
            runlog.event(
                "directory",
                "below minimum",
                source="directory/" + key,
                available=len(values),
                minimum=minimum,
                decision="retain snapshot" if previous else "no snapshot",
            )
            raise ValueError("incomplete directory")
        with self.db:
            self.db.execute("DELETE FROM directory_rows WHERE source=? AND part=?", (key, part))
            self.db.executemany(
                "INSERT INTO directory_rows VALUES(?,?,?,?,?,?,?)",
                ((key, part, *v) for v in values),
            )
            self.db.execute(
                "INSERT OR REPLACE INTO directory_updates VALUES(?,?,?,?)",
                (key, part, self.day.isoformat(), len(values)),
            )

    async def resolve_profiles(self, key, get):
        _, budget = PROFILES[key]
        cutoff = (self.day - timedelta(days=30)).isoformat()
        outstanding = self.db.execute(
            """
            SELECT DISTINCT r.profile,coalesce(p.checked,'') AS last FROM directory_rows r
            LEFT JOIN directory_profiles p ON p.profile=r.profile WHERE r.source=? AND r.profile!=''
            AND (p.checked IS NULL OR p.checked<=?) ORDER BY last,r.profile LIMIT ?
        """,
            (key, cutoff, budget),
        ).fetchall()
        for url, _ in outstanding:
            if not own_path(key, url, PROFILES[key][0]):
                raise ValueError("unexpected profile link")
            try:
                target = parse_profile(key, await get(url))
            except FetchError as exc:
                if str(exc) not in ("404", "410"):
                    raise
                target = ""
            with self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO directory_profiles VALUES(?,?,?)",
                    (url, target, self.day.isoformat()),
                )

    def publish(self):
        # Only names without URLs need reconciliation. Reject conflicting known
        # domains rather than allowing one short brand to route to another firm.
        rows = list(
            self.db.execute("""
          SELECT r.source,r.name,r.city,r.state,coalesce(nullif(r.target,''),p.target,'')
          FROM directory_rows r LEFT JOIN directory_profiles p ON r.profile=p.profile
        """)
        )
        unresolved = {identity(name) for _, name, _, _, site in rows if not site}
        known = defaultdict(lambda: defaultdict(set))

        def note(name, city, state, site):
            k = identity(name)
            if k in unresolved and len(k.replace(" ", "")) >= 5 and site.startswith("https://"):
                host = urlsplit(site).hostname.removeprefix("www.")
                known[k][host].add((city.casefold(), state, site))

        for _, name, city, state, site in rows:
            if site:
                note(name, city, state, site)
        # Never resolve a registration from its own stale snapshot.
        for name, city, state, site in self.db.execute(
            "SELECT employer,city,state,target FROM sites WHERE source NOT LIKE 'local/%' AND target LIKE 'https://%'"
        ):
            note(name, city, state, site)
        targets = defaultdict(set)
        counts = defaultdict(int)
        unique = set()
        for key, name, city, state, site in rows:
            if (key, name, city, state) in unique and not site:
                continue
            unique.add((key, name, city, state))
            counts[key] += 1
            if not site:
                k = identity(name)
                hosts = known.get(k, {})
                if len(hosts) != 1:
                    continue
                host, records = next(iter(hosts.items()))
                # Outside the state, also require a distinctive exact domain label.
                exact_brand = len(k.replace(" ", "")) >= 8 and host.split(".")[0].replace(
                    "-", ""
                ) == k.replace(" ", "")
                choices = [
                    url
                    for c, s, url in records
                    if exact_brand
                    or (s == state and (not city or not c or city.casefold() == c or len(k) >= 10))
                ]
                if not choices:
                    continue
                site = min(choices)
            targets[key].add((name, city, state, site))
        stats = {}
        with self.db:
            for key, n in counts.items():
                source = "local/" + key
                values = targets[key]
                self.db.execute("DELETE FROM sites WHERE source=?", (source,))
                self.db.executemany(
                    "INSERT INTO sites VALUES(?,?,?,?,?)", ((source, *v) for v in values)
                )
                stats[key] = dict(
                    organizations=n,
                    locations=len(values),
                    targets=len({s for _, _, _, s in values}),
                    nc_targets=len({s for _, _, st, s in values if st == "NC"}),
                )
        return stats


async def refresh(index, engine, report, private=Path("/private"), only=None):
    """Use the worker's public-only DNS, robots, concurrency and backoff gates."""
    from scrapy import Request

    store = DirectoryStore(index)
    gate = asyncio.Semaphore(5)
    outcomes = {}

    async def one(key):
        started = runlog.time.monotonic()
        last = ROOTS[key]
        step = "fetch"
        page = 0
        updated = 0

        async def get(url):
            nonlocal page, last, step
            page += 1
            last = url
            step = "fetch"
            async with gate:
                response = await engine.download_async(
                    Request(
                        url,
                        meta={"download_maxsize": 12_000_000, "diag_source": "directory/" + key},
                    )
                )
            if response.status != 200:
                raise FetchError(str(response.status))
            step = "parse"
            return response.body

        try:
            async with asyncio.timeout(330):
                if key in PROFILES:
                    refreshed = False
                    async for part, rows in profile_lists(key, get, store.day):
                        store.replace(key, part, rows)
                        refreshed = True
                        updated += 1
                    if not refreshed:
                        raise ValueError("empty directory")
                    await store.resolve_profiles(key, get)
                else:
                    if key in REGISTRIES:
                        rows = await registrations(key, get)
                    else:
                        parser = parse_table if key in ("municipal", "ipeds") else parse_cards
                        rows = parser(key, await get(ROOTS[key]))
                    store.replace(key, ROOTS[key], rows)
                    updated += 1
            outcomes[key] = "ok"
        except Exception as exc:
            outcomes[key] = str(exc) if isinstance(exc, FetchError) else type(exc).__name__
            previous = store.db.execute(
                "SELECT max(updated) FROM directory_updates WHERE source=?", (key,)
            ).fetchone()[0]
            runlog.event(
                "directory",
                "refresh failed",
                source="directory/" + key,
                url=last,
                step=step,
                exc=exc,
                http=int(str(exc)) if isinstance(exc, FetchError) else None,
                decision="partial update"
                if updated
                else "retain snapshot"
                if previous
                else "no snapshot",
                retained=previous,
            )
        finally:
            runlog.event(
                "directory",
                outcomes.get(key, "interrupted"),
                source="directory/" + key,
                pages=page,
                kept=updated,
                elapsed_ms=runlog.elapsed(started),
            )

    await asyncio.gather(*(one(k) for k in ROOTS if only is None or k in only))
    export = private / "nc-registrations.csv"
    if export.is_file() and (only is None or "nc-export" in only):
        try:
            if export.stat().st_size > 64_000_000:
                raise ValueError("oversized export")
            store.replace("nc-export", "private", parse_table("nc-export", export.read_bytes()))
            outcomes["nc-export"] = "ok"
        except Exception as exc:
            runlog.event("directory", "export failed", source="directory/nc-export", exc=exc)
            outcomes["nc-export"] = type(exc).__name__
    stats = store.publish()
    for key, status in sorted(outcomes.items()):
        report(
            dict(p="directory/" + key, url=ROOTS.get(key, ""), status=status, **stats.get(key, {}))
        )
    return stats


class FetchError(Exception):
    """Only a numeric HTTP status may be included in the coverage log."""
