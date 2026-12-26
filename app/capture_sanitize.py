"""Server-side HTML sanitization, safe URL normalization and content fingerprinting."""

import hashlib
import html
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ALLOWED_TAGS = {
    "p",
    "br",
    "hr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "ul",
    "ol",
    "li",
    "dl",
    "dt",
    "dd",
    "blockquote",
    "pre",
    "code",
    "strong",
    "b",
    "em",
    "i",
    "u",
    "s",
    "sub",
    "sup",
    "mark",
    "small",
    "span",
    "div",
    "section",
    "article",
    "header",
    "footer",
    "table",
    "thead",
    "tbody",
    "tfoot",
    "tr",
    "th",
    "td",
    "caption",
    "a",
}

ALLOWED_ATTRIBUTES = {
    "a": {"href", "title"},
    "th": {"colspan", "rowspan", "scope"},
    "td": {"colspan", "rowspan", "scope"},
    "ol": {"start"},
}

CLEAN_CONTENT_TAGS = {
    "script",
    "style",
    "iframe",
    "frame",
    "frameset",
    "object",
    "embed",
    "applet",
    "form",
    "input",
    "button",
    "select",
    "textarea",
    "option",
    "optgroup",
    "fieldset",
    "label",
    "noscript",
    "template",
    "svg",
    "math",
    "audio",
    "video",
    "source",
    "track",
    "canvas",
    "img",
    "picture",
    "map",
    "area",
    "meta",
    "link",
    "base",
    "head",
    "title",
}

TRACKING_PARAM_PREFIXES = ("utm_", "mc_", "hsa_", "icid", "ref_", "trk")
TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "dclid",
    "msclkid",
    "yclid",
    "twclid",
    "li_fat_id",
    "trk",
    "trkinfo",
    "refid",
    "trackingid",
    "ebp",
    "recommendedflavor",
    "gh_src",
    "lever-source",
    "lever-origin",
    "rx_campaign",
    "rx_group",
    "rx_job",
    "rx_medium",
    "rx_r",
    "rx_source",
    "rx_ts",
    "from",
    "tk",
    "vjs",
    "advn",
    "adid",
    "ccuid",
    "sc.keyword",
    "src",
    "source",
    "iis",
    "iisn",
    "rx_c",
    "rx_p",
    "rx_vp",
    "ref",
    "referrer",
}

SENSITIVE_PARAMS = {
    "token",
    "access_token",
    "id_token",
    "refresh_token",
    "auth",
    "authorization",
    "signature",
    "sig",
    "x-amz-signature",
    "x-amz-credential",
    "x-amz-security-token",
    "session",
    "sessionid",
    "jsessionid",
    "sid",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "key",
    "credential",
    "secret",
    "jwt",
    "nonce",
    "code",
    "state",
    "email",
    "user",
    "username",
    "cookie",
}

SENSITIVE_PARAM_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:token|auth|sig(?:nature)?|secret|password|passwd|api[_-]?key|credential|session|jwt|cookie)(?:$|[^a-z0-9])",
    re.I,
)

HREF_RE = re.compile(r'href="([^"]*)"', re.I)


def clean_url(raw, *, allow_http=False, record_warnings=None):
    """Validate and sanitize a URL, removing tracking and secret query parameters."""
    if not isinstance(raw, str):
        return ""
    value = raw.strip()
    if not value or any(ord(ch) < 32 or ch.isspace() for ch in value) or "\\" in value:
        return ""
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    allowed_schemes = ("https", "http") if allow_http else ("https",)
    scheme = parts.scheme.lower()
    if scheme not in allowed_schemes or not parts.hostname:
        return ""
    if parts.username is not None or parts.password is not None:
        if record_warnings is not None:
            record_warnings.append("Removed embedded credentials from URL")
        # Rebuild netloc without credentials.
        host = parts.hostname.lower()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = f"{host}:{parts.port}" if parts.port else host
    else:
        host = parts.hostname.lower()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        default_port = 443 if scheme == "https" else 80
        netloc = (
            f"{host}:{parts.port}"
            if parts.port and parts.port != default_port
            else host
        )
    if "." not in parts.hostname and parts.hostname not in ("localhost",) and not re.fullmatch(
        r"(?:\d{1,3}\.){3}\d{1,3}|::1", parts.hostname
    ):
        return ""

    kept = []
    removed_sensitive = False
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        kl = k.lower()
        if kl in SENSITIVE_PARAMS or SENSITIVE_PARAM_RE.search(kl):
            removed_sensitive = True
            continue
        if kl in TRACKING_PARAMS or any(kl.startswith(p) for p in TRACKING_PARAM_PREFIXES):
            continue
        kept.append((k, v))
    if removed_sensitive and record_warnings is not None:
        record_warnings.append("Removed sensitive query parameter from URL")

    path = parts.path or "/"
    fragment = parts.fragment
    if fragment and SENSITIVE_PARAM_RE.search(fragment):
        fragment = ""
        if record_warnings is not None:
            record_warnings.append("Removed sensitive URL fragment")
    query = urlencode(kept, doseq=True)
    return urlunsplit((scheme, netloc, path, query, fragment))


def _attribute_filter(tag, attr, value):
    if tag == "a" and attr == "href":
        stripped = value.strip()
        if stripped.lower().startswith("mailto:"):
            addr = stripped[7:].split("?", 1)[0].strip()
            if re.fullmatch(r"[^@\s<>\"']+@[^@\s<>\"']+\.[^@\s<>\"']+", addr):
                return "mailto:" + addr
            return None
        cleaned = clean_url(stripped, allow_http=True)
        return cleaned or None
    if tag in ("th", "td") and attr in ("colspan", "rowspan"):
        if re.fullmatch(r"[1-9]\d{0,2}", value.strip()):
            return value.strip()
        return None
    if tag in ("th", "td") and attr == "scope":
        if value.strip().lower() in ("col", "row", "colgroup", "rowgroup"):
            return value.strip().lower()
        return None
    if tag == "ol" and attr == "start":
        if re.fullmatch(r"\d{1,6}", value.strip()):
            return value.strip()
        return None
    if tag == "a" and attr == "title":
        return value.strip()[:240]
    return None


def sanitize_html(raw_html):
    """Sanitize untrusted posting HTML with a strict allowlist and zero network loads."""
    if not isinstance(raw_html, str) or not raw_html.strip():
        return ""
    import nh3

    cleaned = nh3.clean(
        raw_html,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        clean_content_tags=CLEAN_CONTENT_TAGS,
        url_schemes={"https", "http", "mailto"},
        link_rel="noopener noreferrer",
        strip_comments=True,
        attribute_filter=_attribute_filter,
    )
    # Unwrap any anchor whose href was dropped by the filter while keeping its label text.
    cleaned = re.sub(
        r'<a(?:\s+title="[^"]*")?\s+rel="noopener noreferrer"\s*>(.*?)</a>',
        r"\1",
        cleaned,
        flags=re.S,
    )
    return cleaned.strip()


def html_from_text(full_text):
    """Build safe semantic paragraph HTML when sanitized_html is empty."""
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", normalize_text(full_text)) if p.strip()]
    if not paragraphs:
        return ""
    parts = []
    for para in paragraphs:
        lines = "<br>".join(html.escape(line, quote=True) for line in para.splitlines())
        parts.append(f"<p>{lines}</p>")
    return "".join(parts)


def normalize_text(text):
    """Normalize line endings and whitespace while preserving paragraphs, lists and Unicode."""
    if not isinstance(text, str):
        return ""
    s = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u200b", "").replace("\ufeff", "")
    lines = [" ".join(line.split()) for line in s.split("\n")]
    out = []
    blank = False
    for line in lines:
        if not line:
            if out and not blank:
                out.append("")
                blank = True
        else:
            out.append(line)
            blank = False
    while out and not out[-1]:
        out.pop()
    return "\n".join(out)


def _canonical_html(value):
    if not value:
        return ""
    collapsed = re.sub(r">\s+<", "><", value.strip())
    return re.sub(r"[ \t\r\n]+", " ", collapsed)


def _canonical_text(value):
    norm = normalize_text(value)
    return "\n".join(line.strip() for line in norm.split("\n") if line.strip())


def content_fingerprint(job, sanitized_html_value, apply_url=""):
    """Deterministic SHA-256 over meaningful post-sanitization posting content.

    Ignores observation timestamps, tracking noise, whitespace-only drift and relative age text.
    Reflects substantive edits to title, employer, salary, visa/sponsorship, remote/attendance,
    deadlines, links, full text or meaningful sanitized HTML structure.
    """
    locations = []
    for loc in job.get("locations") or []:
        cleaned = " ".join(str(loc).split())
        if cleaned and cleaned not in locations:
            locations.append(cleaned)

    canonical = {
        "title": " ".join(str(job.get("title") or "").split()),
        "employer": " ".join(str(job.get("employer") or "").split()),
        "hiring_organization": " ".join(str(job.get("hiring_organization") or "").split()),
        "staffing_agency": " ".join(str(job.get("staffing_agency") or "").split()),
        "department": " ".join(str(job.get("department") or "").split()),
        "team": " ".join(str(job.get("team") or "").split()),
        "job_family": " ".join(str(job.get("job_family") or "").split()),
        "seniority": " ".join(str(job.get("seniority") or "").split()),
        "employment_type": " ".join(str(job.get("employment_type") or "").split()),
        "schedule": " ".join(str(job.get("schedule") or "").split()),
        "locations": locations,
        "work_mode": " ".join(str(job.get("work_mode") or "").split()),
        "attendance_days": " ".join(str(job.get("attendance_days") or "").split()),
        "time_zones": " ".join(str(job.get("time_zones") or "").split()),
        "geographic_restrictions": " ".join(str(job.get("geographic_restrictions") or "").split()),
        "relocation": " ".join(str(job.get("relocation") or "").split()),
        "travel": " ".join(str(job.get("travel") or "").split()),
        "salary_text": " ".join(str(job.get("salary_text") or "").split()),
        "salary_min": job.get("salary_min"),
        "salary_max": job.get("salary_max"),
        "currency": " ".join(str(job.get("currency") or "").split()).upper(),
        "pay_period": " ".join(str(job.get("pay_period") or "").split()).lower(),
        "equity_text": " ".join(str(job.get("equity_text") or "").split()),
        "bonus_text": " ".join(str(job.get("bonus_text") or "").split()),
        "benefits_text": " ".join(str(job.get("benefits_text") or "").split()),
        "sponsorship_text": " ".join(str(job.get("sponsorship_text") or "").split()),
        "authorization_text": " ".join(str(job.get("authorization_text") or "").split()),
        "clearance_text": " ".join(str(job.get("clearance_text") or "").split()),
        "citizenship_text": " ".join(str(job.get("citizenship_text") or "").split()),
        "date_posted": str(job.get("date_posted") or "").strip(),
        "valid_through": str(job.get("valid_through") or "").strip(),
        "closed": bool(job.get("closed")),
        "apply_url": apply_url,
        "full_text": _canonical_text(job.get("full_text") or ""),
        "sanitized_html": _canonical_html(sanitized_html_value),
    }
    # An absent optional field must keep the stored v0.1.0 request identity.
    duration = " ".join(str(job.get("contract_duration") or "").split())
    if duration:
        canonical["contract_duration"] = duration
    encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()
