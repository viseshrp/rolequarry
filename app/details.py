"""Read public detail responses. No fetches, script evaluation or card fallback."""

import html
import json
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlsplit


def request_url(url, source):
    """Use a documented public posting object where the original scrape used one."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    path = parts.path.rstrip("/")
    if parts.scheme != "https" or not host or parts.username or parts.password:
        raise ValueError("Expected a public HTTPS posting")
    if host.endswith(".oraclecloud.com"):
        m = re.search(r"/sites/([\w-]+)/(?:requisitions/)?job/([\w-]+)(?:/.*)?$", path)
        if m:
            return (
                f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
                f"?finder=ById;Id={m[2]},siteNumber={m[1]}&onlyData=true"
            )
    if host == "apply.workable.com":
        m = re.fullmatch(r"/([\w-]+)/j/([A-Za-z0-9]+)", path)
        if m:
            return f"https://apply.workable.com/api/v2/accounts/{m[1]}/jobs/{m[2]}"
    if host.endswith(".bamboohr.com") and re.fullmatch(r"/careers/\d+", path):
        return f"https://{host}{path}/detail"
    return url


def _many(value):
    return value if isinstance(value, list) else [value] if value else []


def _name(value):
    if isinstance(value, dict):
        value = value.get("name") or value.get("Name") or value.get("value")
    return str(value or "").strip()


def _join(values, separator=" | "):
    return separator.join(dict.fromkeys(_name(v) for v in values if _name(v)))


def _address(place):
    if not isinstance(place, dict):
        return _name(place)
    address = place.get("address") or place.get("Address") or place
    if not isinstance(address, dict):
        return _name(address)
    return _join(
        (
            address.get(k)
            for k in (
                "addressLocality",
                "addressRegion",
                "addressCountry",
                "city",
                "region",
                "state",
                "country",
                "City",
                "State",
                "Country",
            )
        ),
        ", ",
    ) or _name(place.get("fullLocation") or place.get("formattedAddress") or place)


def _date(value):
    s = str(value or "").strip()
    if not s or re.match(r"^\d{4}-\d\d-\d\d", s):
        return s
    try:
        return parsedate_to_datetime(s).isoformat()
    except (ValueError, TypeError, OverflowError):
        return ""


def _plain(value):
    text = str(value or "")
    if re.search(r"&lt;/?(?:p|div|span|li|br|h\d)\b", text, re.I):
        text = html.unescape(text)
    text = re.sub(r"<(?:br|/?(?:div|p|tr|li|h\d))\b[^>]*>", "\n", text, flags=re.I)
    text = html.unescape(re.sub(r"</?[A-Za-z][^>]{0,1000}>", "", text))
    return "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())


def _parts(job, fields):
    return "\n\n".join(job[k] for k in fields if isinstance(job.get(k), str))


def _api(url, data):
    parts = urlsplit(url)
    host = parts.hostname
    path = parts.path.rstrip("/")
    if host.endswith(".oraclecloud.com"):
        ref = re.search(r"/job/([\w-]+)", path)[1]
        matches = [v for v in data.get("items", [data]) if str(v.get("Id")) == ref]
        if len(matches) != 1:
            return
        job = matches[0]
        body = _parts(job, [k for k in job if k.endswith("Str") and not k.startswith("Internal")])
        return (
            job,
            job["Title"],
            _name(job.get("LegalEmployer")),
            job.get("PrimaryLocation"),
            body,
            job.get("ExternalPostedStartDate"),
            job.get("ExternalPostedEndDate"),
            "remote" in str(job.get("WorkplaceType")).lower(),
        )
    if host == "apply.workable.com":
        job = data
        if (
            job.get("shortcode") != path.split("/")[-1]
            or job.get("state") != "published"
            or job.get("isInternal")
        ):
            return
        loc = _join(_address(v) for v in job.get("locations") or [job.get("location")])
        return (
            job,
            job["title"],
            _name(job.get("company")),
            loc,
            _parts(job, ("description", "requirements", "benefits")),
            job.get("published"),
            job.get("expiresAt"),
            job.get("remote") or job.get("workplace") == "remote",
        )
    if host.endswith(".bamboohr.com"):
        job = data.get("result", data)
        job = job.get("jobOpening", job)
        if (
            job.get("jobOpeningStatus") != "Open"
            or urlsplit(job["jobOpeningShareUrl"]).path.rstrip("/") != path
        ):
            return
        return (
            job,
            job["jobOpeningName"],
            _name(data.get("companyName")),
            _address(job.get("location")),
            job["description"],
            job.get("datePosted"),
            job.get("validThrough"),
            job.get("locationType") == "remote",
        )


def _schema_nodes(obj):
    for node in _many(obj):
        if not isinstance(node, dict):
            continue
        if "JobPosting" in _many(node.get("@type")):
            yield node
        for key in ("@graph", "mainEntity"):
            if key in node:
                yield from _schema_nodes(node[key])


def _posting(response, url, source, issues):
    text = response.text
    parts = urlsplit(url)
    host = parts.hostname
    path = parts.path.rstrip("/")
    if host.endswith(".ultipro.com"):
        m = re.search(r"new\s+US\.Opportunity\.CandidateOpportunityDetail\(\s*", text)
        if m:
            job, _ = json.JSONDecoder().raw_decode(text, m.end())
            ref = parse_qs(parts.query).get("opportunityId", [""])[0]
            if (
                not ref
                or job.get("Id") != ref
                or job.get("OpportunityIsClosed")
                or str(job.get("PublishingStatus")) != "1"
                or not any(
                    v.get("PublishedExternal") and v.get("JobBoardId") in path
                    for v in job.get("JobBoardMemberships", [])
                )
            ):
                return
            return (
                job,
                job["Title"],
                "",
                _join(map(_address, job["Locations"])),
                _parts(
                    job,
                    (
                        "Description",
                        "EqualOpportunityEmployerDescription",
                        "PayTransparencyPolicyStatement",
                    ),
                ),
                job.get("PostedDate"),
                "",
                False,
            )
    body = re.sub(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>", " ", text, flags=re.I | re.S)
    if re.search(
        r"this (?:posting|job|position|opening) (?:is (?:closed|no longer|not available)|"
        r"has (?:expired|been (?:filled|closed)))|no longer accepting applications",
        " ".join(re.sub(r"<[^>]+>", " ", body).split()),
        re.I,
    ):
        issues.append("posting marked closed")
        return
    special = _provider(response, source)
    if special:
        return special
    postings = []
    for payload in re.findall(r"<script\b[^>]*>(.*?)</script\s*>", text, re.S | re.I):
        if "JobPosting" not in payload and "jobPostingId" not in payload:
            continue
        try:
            obj = json.loads(payload.strip().rstrip(";"))
        except ValueError:
            continue
        if isinstance(obj, dict) and (
            host.endswith(".dayforcehcm.com") or source.lower() == "dayforce"
        ):
            job = obj.get("props", {}).get("pageProps", {}).get("jobData")
            if job:
                if (
                    job.get("isEvergreen")
                    or job.get("isInternal")
                    or job.get("postingStatus") != 1
                    or str(job.get("jobPostingId")) != path.split("/")[-1]
                ):
                    return
                content = job["jobPostingContent"]
                return (
                    job,
                    job["jobTitle"],
                    "",
                    _join(map(_address, job["postingLocations"])),
                    _parts(content, content),
                    job.get("postingStartTimestampUTC"),
                    job.get("postingExpiryTimestampUTC"),
                    job.get("hasVirtualLocation"),
                )
        for item in _schema_nodes(obj):
            if item not in postings:
                postings.append(item)
    if len(postings) > 1:
        postings = [p for p in postings if p.get("url") == url]
        if len(postings) != 1:
            issues.append("ambiguous postings")
            return
    if postings:
        job = postings[0]
        # Cornerstone emits PascalCase and camelCase within the same object.
        fields = {k[:1].lower() + k[1:]: v for k, v in job.items()}
        org = _join(_many(fields.get("hiringOrganization")))
        loc = _join(
            map(
                _address,
                _many(fields.get("jobLocation"))
                + _many(fields.get("applicantLocationRequirements")),
            )
        )
        ref = job.get("identifier")
        if "bankofamerica.com" in host and isinstance(ref, dict) and ref.get("value"):
            if str(ref["value"]) not in path:
                return
        return (
            job,
            fields["title"],
            org,
            loc,
            fields["description"],
            fields.get("datePosted"),
            fields.get("validThrough"),
            "TELECOMMUTE" in _many(fields.get("jobLocationType")),
        )
    if "itemprop" in text and hasattr(response, "xpath"):
        return _microdata(response)


def _provider(response, source):
    """Read embedded public posting objects and narrowly scoped text sections only."""
    host = urlsplit(response.url).hostname or ""
    path = urlsplit(response.url).path
    text = response.text
    if source == "zoho_recruit":
        match = re.search(r"var\s+jobs\s*=\s*JSON\.parse\('([^\n]+?)'\);", text)
        if match:
            # Parse string escapes only. Never run publisher scripts.
            literal = re.sub(
                r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|.)",
                lambda m: chr(int(m[1][1:], 16)) if len(m[1]) > 1 else m[1],
                match[1],
            )
            rows = [r for r in json.loads(literal) if str(r.get("id")) in path.split("/")]
            if len(rows) != 1 or rows[0].get("Publish") is not True:
                return
            r = rows[0]
            return (
                r,
                r["Posting_Title"],
                "",
                _join((r.get("City"), r.get("State"), r.get("Country")), ", "),
                _parts(r, ("Job_Description", "Requirements", "Benefits")),
                r.get("Date_Opened"),
                r.get("Job_Closing_Date"),
                r.get("Remote_Job") is True,
            )
    if host == "jobs.apple.com" and "/details/" in path:
        m = re.search(r"window\.__staticRouterHydrationData\s*=\s*JSON\.parse\(\s*", text)
        if m:
            value, _ = json.JSONDecoder().raw_decode(text, m.end())
            r = json.loads(value)["loaderData"]["jobDetails"]["jobsData"]
            if str(r["jobNumber"]) != path.split("/details/")[1].split("/")[0].split("-")[0]:
                return
            loc = _join(
                _join((l.get("city"), l.get("stateProvince"), l.get("countryName")), ", ")
                for l in r["locations"]
            )
            return (
                r,
                r["postingTitle"],
                "Apple",
                loc,
                _parts(
                    r,
                    (
                        "jobSummary",
                        "description",
                        "minimumQualifications",
                        "preferredQualifications",
                        "educationAndExperience",
                        "additionalRequirements",
                        "payAndBenefits",
                    ),
                ),
                r.get("longPostingDate"),
                r.get("validThrough"),
                False,
            )
    if not hasattr(response, "css"):
        return

    def content(selector):
        return _join(_plain(node.get()) for node in response.css(selector))

    if source == "getonbrd" and host.endswith(".getonbrd.com"):
        title = content('[itemprop="title"]')
        org = content('[itemprop="hiringOrganization"] [itemprop="name"]')
        locations = response.css(
            '[itemprop="applicantLocationRequirements"] [itemprop="name"]::attr(content)'
        ).getall()
        description = response.css('#job-body[itemprop="description"]').get()
        pub = response.css('[itemprop="datePosted"]::attr(datetime)').get()
        if title and description:
            r = dict(
                title=title,
                company=org,
                locations=locations,
                description=description,
                datePosted=pub,
            )
            return (
                r,
                title,
                org,
                _join(locations),
                description,
                pub,
                None,
                bool(response.css('[itemprop="jobLocationType"][content="TELECOMMUTE"]')),
            )
    layouts = {
        "careerplug": ("h1.headline", ".job-description-container", ".job-location"),
        "catsone": (".job-header h1", ".job-description", ".job-header .job-tags li:first-child"),
        "keka": ("h1.kch-text-heading", ".job-description-container", ".ki-location + span"),
        "recruiterbox": (".js-job-title", ".jobdesciption", '[class*="meta-job-location-"]'),
        "talentsoft": (
            "#fldjobdescription_jobtitle",
            '[id^="fldjobdescription_description"]',
            "#fldlocation_joblocation, #fldlocation_customcodetablevalue1",
        ),
    }
    if source in layouts:
        t, b, l = layouts[source]
        title = content(t)
        sections = response.css(b).getall()
        if not title or not sections or re.search(r"\bfuture opening\b", title, re.I):
            return
        loc = content(l)
        pub = response.css(
            '[itemprop="datePosted"]::attr(content), [itemprop="datePosted"]::attr(datetime)'
        ).get()
        if source == "catsone":
            m = re.search(r'"datePosted",\["D",(\d{13})\]', text.replace('\\"', '"'))
            if m:
                pub = datetime.fromtimestamp(int(m[1]) / 1000, timezone.utc).isoformat()
        if source == "talentsoft":
            m = re.search(
                r"Date\s*:\s*(\d\d/\d\d/\d{4})",
                response.css(
                    'meta[name="Description"]::attr(content),meta[name="description"]::attr(content)'
                ).get(""),
                re.I,
            )
            if m:
                pub = datetime.strptime(m[1], "%d/%m/%Y").date().isoformat()
        expiry = response.css('[itemprop="validThrough"]::attr(content)').get()
        r = dict(
            title=title, description=sections, location=loc, datePosted=pub, validThrough=expiry
        )
        return (r, title, "", loc, "\n".join(sections), pub, expiry, False)


def _microdata(response):
    """SmartRecruiters and SuccessFactors publish schema.org microdata."""
    title = (
        response.xpath('string(//h1[@itemprop="title"])').get()
        or response.xpath("string(//h1[normalize-space()])").get()
    )
    body = response.xpath('//*[@itemprop="description"]').get()
    links = [
        a.attrib["href"]
        for a in response.xpath("//a[@href]")
        if a.attrib.get("data-sr-track") == "apply"
        or ("apply" in a.attrib["href"].lower() and "apply" in a.xpath("string(.)").get().lower())
    ]
    # SmartRecruiters exposes a JS application control without a static href.
    controls = response.xpath('//*[contains(@itemtype, "/JobPosting")]//*[@data-sr-track="apply"]')
    if not (title and body and (links or controls)):
        return

    def metadata(nodes):
        return {e.attrib["itemprop"]: e.attrib.get("content", "") for e in nodes}

    fields = metadata(response.xpath("//meta[@itemprop]"))
    addresses = [
        metadata(e.xpath(".//meta[@itemprop]")) for e in response.xpath('//*[@itemprop="address"]')
    ]
    org = response.xpath('//*[@itemprop="hiringOrganization"]//*[@itemprop="name"]/@content').get()
    org = org or fields.get("hiringOrganization")
    job = dict(
        title=title,
        metadata=fields,
        addresses=addresses,
        description=body,
        employer=org,
        apply_links=list(dict.fromkeys(links)),
    )
    if controls:
        job["apply_control"] = controls.get()
    return (
        job,
        title,
        org,
        _join(map(_address, addresses or [fields])),
        body,
        fields.get("datePosted"),
        fields.get("validThrough"),
        False,
    )


def parse(response, url, source, company="", observe=None):
    """Return one public job with its unmodified posting fields or no employer evidence."""
    issues = []

    def rejected(reason, exc=None):
        if observe:
            observe("parse", reason, url=response.url, source=source, http=response.status, exc=exc)

    if response.status != 200:
        return rejected("non-success response")
    try:
        api = request_url(url, source) != url
        if api:
            result = _api(url, json.loads(response.text))
        else:
            result = _posting(response, url, source, issues)
        if not result:
            if issues:
                return rejected(issues[0])
            if api:
                return rejected("no matching API record")
            return rejected(
                "unusable job schema" if "JobPosting" in response.text else "no recognized posting"
            )
        raw, title, org, place, body, published, expiry, remote = result
        description = _plain(body)
        if not _name(title) or not description:
            return rejected("missing title" if not _name(title) else "missing description")
        return dict(
            source=source,
            company=org or company or urlsplit(url).hostname,
            title=html.unescape(_name(title)),
            location=place or "",
            description=description,
            url=url,
            raw=raw,
            published=_date(published),
            expiry=_date(expiry),
            request=response.url,
            remote=bool(remote),
        )
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        RecursionError,
        OverflowError,
        OSError,
    ) as exc:
        return rejected("parser exception", exc)
