"""Deterministic, independent per-version fit assessments driven by private profile preferences.

Produces evidence-backed automated evaluations without external AI calls or modifying
human assessments. Distinguishes hands-on software development from operations, separates
H-1B transfer / affirmative sponsorship / transfer refusal / conditional / general /
ambiguous / refusal language, checks remote NC eligibility, and applies validated
profile-specific hard requirements and soft priorities independently for each profile.
"""

import hashlib
import json
import re
from pathlib import Path

import lake_index
import product
import research_rules as rules
import research_signals as signals
import role_scope

EVALUATOR_VERSION = "capture-assess-v2"

KNOWN_PREFERENCE_KEYS = {
    "region",
    "preferred_regions",
    "nc_preferred",
    "us_remote_ok",
    "remote_from_nc",
    "require_remote_includes_nc",
    "allowed_work_modes",
    "max_onsite_days",
    "max_travel_percent",
    "travel_limit_percent",
    "min_salary_usd",
    "salary_min_usd",
    "sponsorship_policy",
    "required_skills",
    "preferred_skills",
    "target_role_families",
    "target_roles",
    "excluded_role_families",
    "hard_disqualifiers",
    "seniority_targets",
    "max_years_required",
    "hard_requirements",
}

VALID_SPONSORSHIP_POLICIES = {
    "",
    "h1b_transfer_or_sponsorship",
    "sponsorship_required",
    "not_required",
    "citizenship_only",
}

VALID_HARD_REQUIREMENTS = {
    "location",
    "sponsorship",
    "work_mode",
    "min_salary",
    "max_onsite_days",
    "max_travel_percent",
    "required_skills",
}

DEV_PATTERNS = {
    "Python": (10, re.compile(r"\b(?:python(?:3)?|django|flask|fastapi)\b", re.I)),
    "Backend services": (
        8,
        re.compile(r"\b(?:back[ -]?end|server[ -]?side|microservices?|REST(?:ful)? APIs?|gRPC)\b", re.I),
    ),
    "Python frameworks": (6, re.compile(r"\b(?:django|flask|fastapi|sqlalchemy|pydantic)\b", re.I)),
    "Data & SQL": (
        5,
        re.compile(r"\b(?:postgres(?:ql)?|sql|redis|data (?:processing|pipelines?|intensive))\b", re.I),
    ),
    "Service design": (
        4,
        re.compile(r"\b(?:distributed systems|scalab\w+|event[- ]driven|message queues?|kafka)\b", re.I),
    ),
    "Testing": (3, re.compile(r"\b(?:pytest|unit tests?|automated testing|integration tests?)\b", re.I)),
    "APIs": (5, re.compile(r"\b(?:APIs?|endpoints?|web services?|graphql)\b", re.I)),
}

BUSINESS_PATTERNS = {
    "Requirements": (
        6,
        re.compile(
            r"\b(?:requirements? (?:gathering|analysis|elicitation)|business requirements?|user stories|acceptance criteria)\b",
            re.I,
        ),
    ),
    "Process & BA": (
        5,
        re.compile(r"\b(?:process (?:maps?|flows?|improvement)|workshops?|business analysis|UAT)\b", re.I),
    ),
    "Delivery & Scrum": (
        5,
        re.compile(r"\b(?:scrum|kanban|agile|sprint planning|backlog|user acceptance testing)\b", re.I),
    ),
    "Measurement": (
        4,
        re.compile(r"\b(?:SQL|power ?BI|tableau|product metrics|KPIs?|experimentation|funnel)\b", re.I),
    ),
}

# Sponsorship & authorization classification patterns (ordered for precision).
TRANSFER_REFUSAL_RE = re.compile(
    r"(?:(?:(?:will|do|does|can|are|is)\s+(?:not|never|unable to)|(?:unable|not\s+able)\s+to)\s+(?:provide|offer|support|consider|accept|sponsor)?\s*(?:an?\s+|existing\s+)?h-?1b\s+(?:visa\s+)?transfers?|"
    r"no\s+h-?1b\s+(?:visa\s+)?transfers?|"
    r"h-?1b\s+(?:visa\s+)?transfers?\s+(?:are\s+|will\s+)?not\s+(?:considered|supported|accepted|available|offered|eligible)|"
    r"cannot\s+transfer\s+(?:an?\s+)?h-?1b)",
    re.I,
)

NEW_PETITION_ONLY_REFUSAL_RE = re.compile(
    r"(?:(?:will|do|does|can|are)\s+(?:not|never|unable to)\s+(?:sponsor|file|support)\s+new\s+(?:h-?1b|visa)\s+(?:petitions?|sponsorships?|visas?)|"
    r"no\s+new\s+(?:h-?1b|visa)\s+(?:petitions?|sponsorships?))",
    re.I,
)

REFUSAL_RE = re.compile(
    r"(?:(?:(?:will|do|does|can|are|is)\s+(?:not|never|unable to)|(?:unable|not\s+able)\s+to)\s+(?:provide|offer|support|consider)?\s*(?:visa\s+|h-?1b\s+|work\s+)?sponsor\w*|"
    r"no\s+(?:visa\s+|h-?1b\s+|work\s+)?sponsorship|"
    r"sponsorship\s+(?:is\s+)?not\s+(?:available|offered|provided|supported)|"
    r"without\s+(?:the\s+need\s+for\s+)?(?:visa\s+|work\s+)?sponsorship(?:\s+(?:now|today|in the future|currently))*|"
    r"must\s+not\s+require\s+(?:visa\s+|work\s+)?sponsorship|"
    r"(?:u\.?s\.?\s+citizens?\s+(?:and\s+green\s+card\s+holders?\s+)?only|only\s+u\.?s\.?\s+citizens?|"
    r"citizenship\s+(?:is\s+)?required|green\s+card\s+holders?\s+only|"
    r"must\s+be\s+(?:a\s+)?(?:u\.?s\.?\s+citizen|permanent\s+resident)|"
    r"active\s+(?:security|secret|top\s+secret|ts/sci)\s+clearance))",
    re.I,
)

H1B_TRANSFER_RE = re.compile(
    r"(?:h-?1b\s+(?:visa\s+)?transfers?(?:\s+(?:are\s+|will\s+be\s+)?(?:considered|supported|accepted|welcome|available|eligible))?|"
    r"transfer(?:ring)?\s+(?:an?\s+)?(?:existing\s+)?h-?1b|"
    r"open\s+to\s+h-?1b\s+transfers?|"
    r"will\s+transfer\s+h-?1b)",
    re.I,
)

CONDITIONAL_SPONSOR_RE = re.compile(
    r"(?:(?:visa|h-?1b)\s+sponsorship\s+(?:may|might|could)\s+be\s+(?:considered|available|offered)\s+(?:on\s+a\s+case[- ]by[- ]case|for\s+exceptional|depending)|"
    r"case[- ]by[- ]case\s+(?:visa\s+|h-?1b\s+)?sponsorship|"
    r"sponsorship\s+considered\s+for\s+exceptional)",
    re.I,
)

AFFIRMATIVE_SPONSOR_RE = re.compile(
    r"(?:(?:will|can|happy to|able to|open to|does|do)\s+(?:provide|offer|support|consider)?\s*(?:visa\s+|h-?1b\s+|work\s+)?sponsor\w*|"
    r"(?:visa|h-?1b)\s+sponsorship\s+(?:is\s+)?(?:available|offered|provided|supported|considered)|"
    r"sponsor(?:s|ing)?\s+(?:h-?1b|work\s+visas?|visas?)|"
    r"h-?1b\s+(?:visa\s+)?sponsorship\s+(?:available|offered|provided|considered))",
    re.I,
)

GENERAL_VISA_RE = re.compile(
    r"(?:work\s+authorization|authorized\s+to\s+work|eligible\s+to\s+work|"
    r"\bvisa\b|sponsorship|\bh-?1b\b|\bopt\b|\bcpt\b|immigration)",
    re.I,
)

NC_RE = re.compile(
    r"(?:\bNorth Carolina\b|\bNC\b|\bRaleigh\b|\bDurham\b|\bCharlotte\b|\bCary\b|\bChapel Hill\b|\bMorrisville\b|\bApex\b|\bRTP\b|\bResearch Triangle\b|\bGreensboro\b|\bWinston-Salem\b|\bWilmington\b)",
    re.I,
)

US_REMOTE_RE = re.compile(
    r"(?:remote\s*(?:[-–,/(]\s*)?(?:u\.?s\.?a?|united\s+states)|(?:u\.?s\.?a?|united\s+states)\s*(?:[-–,/(]\s*)?remote|\bfully\s+remote\b|\bwork\s+from\s+home\b)",
    re.I,
)

EXCLUDE_NC_REMOTE_RE = re.compile(
    r"(?:(?:excluding|except|not\s+available\s+in|not\s+hiring\s+in|cannot\s+hire\s+in)\s+[^.!?\n]{0,80}\b(?:NC|North Carolina)\b)",
    re.I,
)

RESTRICTED_STATES_RE = re.compile(
    r"(?:(?:must\s+(?:reside|live|be\s+located)\s+in|remote\s+(?:in|only\s+in)\s+the\s+following\s+states?:?|hiring\s+only\s+in)\s+([^.!?\n]{2,120}))",
    re.I,
)

ONSITE_MANDATE_RE = re.compile(
    r"(?:\b(?:in[- ]office|on[- ]site|onsite)\s+(?:presence|requirement|required|mandatory|expected|\d\s+days?)|"
    r"\b\d\s+days?\s+(?:a|per)\s+week\s+(?:in[- ]office|on[- ]site|onsite|in\s+the\s+office)|"
    r"must\s+(?:work\s+)?(?:on[- ]site|in[- ]office|in\s+person)|"
    r"commuting\s+distance\s+to)",
    re.I,
)

ONSITE_DAYS_NUM_RE = re.compile(
    r"\b([1-5])\s+days?\s+(?:a|per)\s+week\s+(?:in[- ]office|on[- ]site|onsite|in\s+the\s+office)\b|"
    r"\b(?:in[- ]office|on[- ]site|onsite)\s+([1-5])\s+days?\b",
    re.I,
)

TRAVEL_PCT_RE = re.compile(r"\btravel\s+(?:up\s+to\s+|approximately\s+|~)?(\d{1,3})\s*%", re.I)

YEARS_REQ_RE = re.compile(
    r"\b(?:at\s+least\s+|minimum\s+(?:of\s+)?)?(\d{1,2})\+?\s*(?:-\s*\d{1,2}\s*)?years?\s+(?:of\s+)?(?:relevant\s+|professional\s+|hands[- ]on\s+|direct\s+)?experience\b",
    re.I,
)

INFRA_OPS_TITLE_RE = role_scope.EXCLUDED
INFRA_OPS_BODY_RE = re.compile(
    r"\b(?:on[- ]call\s+rotation|pagerduty|incident\s+response|kubernetes\s+cluster\s+administration|"
    r"terraform\s+modules|network\s+operations|help\s+desk|tier[- ][12]\s+support|"
    r"windows\s+server\s+administration|datacenter\s+operations)\b",
    re.I,
)


def _snippet(text, match, before=50, after=90):
    if not match:
        return ""
    start = max(0, match.start() - before)
    end = min(len(text), match.end() + after)
    return " ".join(text[start:end].split())


def _string_list(val):
    if val is None:
        return []
    if isinstance(val, str):
        return [val.strip()] if val.strip() else []
    if isinstance(val, list):
        out = []
        for item in val:
            s = str(item or "").strip()
            if s and s not in out:
                out.append(s)
        return out
    return None


def _normalize_preferences(raw_prefs, track, raw_profile=None):
    """Validate and normalize profile preferences, returning (prefs, has_explicit, warnings)."""
    warnings = []
    if raw_prefs is None:
        raw_prefs = {}
    if not isinstance(raw_prefs, dict):
        return _default_preferences(track), False, ["Preferences field must be an object; fell back to track defaults."]

    merged = dict(raw_prefs)
    # Accept vocabulary used by deployed profiles. Explicit canonical settings win,
    # including False. Do not conflate remote eligibility with a State exclusion.
    locations = merged.pop("locations", None)
    if locations is not None and not {"preferred_regions", "region"}.intersection(merged):
        merged["preferred_regions"] = locations
    remote_ok = merged.pop("remote_ok", None)
    if remote_ok is not None and not {"us_remote_ok", "remote_from_nc"}.intersection(merged):
        merged["us_remote_ok"] = remote_ok
    # Migrate compatible top-level candidate profile fields when present.
    if isinstance(raw_profile, dict):
        if raw_profile.get("target_roles") and "target_role_families" not in merged and "target_roles" not in merged:
            merged["target_roles"] = raw_profile["target_roles"]
        work_auth = raw_profile.get("work_authorization")
        if isinstance(work_auth, dict) and "sponsorship_policy" not in merged:
            if work_auth.get("needs_sponsorship") is True:
                merged["sponsorship_policy"] = "h1b_transfer_or_sponsorship"
            elif work_auth.get("needs_sponsorship") is False:
                merged["sponsorship_policy"] = "not_required"

    for key in sorted(merged.keys()):
        if key not in KNOWN_PREFERENCE_KEYS:
            warnings.append(f"Ignored unknown preference key: {key}")

    defaults = _default_preferences(track)
    explicit_keys = [k for k in merged.keys() if k in KNOWN_PREFERENCE_KEYS and merged[k] is not None]
    has_explicit = bool(explicit_keys)

    prefs = dict(defaults)

    # Region & remote settings
    if "preferred_regions" in merged and merged["preferred_regions"] is not None:
        regions = _string_list(merged["preferred_regions"])
        if regions is None:
            warnings.append("Invalid preferred_regions; expected list of strings.")
        else:
            prefs["preferred_regions"] = regions
    elif "region" in merged and merged["region"]:
        reg = str(merged["region"]).strip()
        parts = [p.strip() for p in re.split(r"[/,;]+", reg) if p.strip()]
        prefs["preferred_regions"] = parts or defaults["preferred_regions"]

    for bool_key, legacy_key in (
        ("nc_preferred", None),
        ("us_remote_ok", "remote_from_nc"),
        ("require_remote_includes_nc", "remote_from_nc"),
    ):
        val = merged.get(bool_key)
        if val is None and legacy_key and legacy_key in merged:
            val = merged.get(legacy_key)
        if val is not None:
            if isinstance(val, bool):
                prefs[bool_key] = val
            else:
                warnings.append(f"Invalid boolean preference for {bool_key}.")

    if "allowed_work_modes" in merged and merged["allowed_work_modes"] is not None:
        modes = _string_list(merged["allowed_work_modes"])
        if modes is None:
            warnings.append("Invalid allowed_work_modes; expected list of strings.")
        else:
            prefs["allowed_work_modes"] = [m.lower() for m in modes]

    for num_key, legacy_key in (
        ("max_onsite_days", None),
        ("max_travel_percent", "travel_limit_percent"),
        ("min_salary_usd", "salary_min_usd"),
        ("max_years_required", None),
    ):
        val = merged.get(num_key)
        if val is None and legacy_key and legacy_key in merged:
            val = merged.get(legacy_key)
        if val is not None:
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
                prefs[num_key] = int(val)
            else:
                warnings.append(f"Invalid numeric preference for {num_key}.")

    if "sponsorship_policy" in merged and merged["sponsorship_policy"] is not None:
        pol = str(merged["sponsorship_policy"]).strip().lower()
        if pol in VALID_SPONSORSHIP_POLICIES:
            prefs["sponsorship_policy"] = pol
        else:
            warnings.append(f"Invalid sponsorship_policy {pol!r}; ignored.")

    for list_key, legacy_key in (
        ("required_skills", None),
        ("preferred_skills", None),
        ("target_role_families", "target_roles"),
        ("excluded_role_families", None),
        ("hard_disqualifiers", None),
        ("seniority_targets", None),
    ):
        val = merged.get(list_key)
        if val is None and legacy_key and legacy_key in merged:
            val = merged.get(legacy_key)
        if val is not None:
            lst = _string_list(val)
            if lst is None:
                warnings.append(f"Invalid list preference for {list_key}.")
            else:
                prefs[list_key] = lst

    if "hard_requirements" in merged and merged["hard_requirements"] is not None:
        hr = _string_list(merged["hard_requirements"])
        if hr is None:
            warnings.append("Invalid hard_requirements; expected list of strings.")
        else:
            valid_hr = []
            for item in hr:
                low = item.lower()
                if low in VALID_HARD_REQUIREMENTS:
                    valid_hr.append(low)
                else:
                    warnings.append(f"Ignored unknown hard_requirement: {item}")
            prefs["hard_requirements"] = valid_hr

    return prefs, has_explicit, warnings


def _default_preferences(track):
    if track == "engineering":
        return {
            "preferred_regions": ["North Carolina", "US remote"],
            "nc_preferred": True,
            "us_remote_ok": True,
            "require_remote_includes_nc": True,
            "allowed_work_modes": [],
            "max_onsite_days": None,
            "max_travel_percent": None,
            "min_salary_usd": None,
            "sponsorship_policy": "h1b_transfer_or_sponsorship",
            "required_skills": [],
            "preferred_skills": [],
            "target_role_families": [],
            "excluded_role_families": [],
            "hard_disqualifiers": [],
            "seniority_targets": [],
            "max_years_required": None,
            "hard_requirements": ["sponsorship"],
        }
    return {
        "preferred_regions": ["North Carolina", "US remote"],
        "nc_preferred": True,
        "us_remote_ok": True,
        "require_remote_includes_nc": True,
        "allowed_work_modes": [],
        "max_onsite_days": None,
        "max_travel_percent": None,
        "min_salary_usd": None,
        "sponsorship_policy": "not_required",
        "required_skills": [],
        "preferred_skills": [],
        "target_role_families": [],
        "excluded_role_families": [],
        "hard_disqualifiers": [],
        "seniority_targets": [],
        "max_years_required": None,
        "hard_requirements": [],
    }


def _profile_revision(profile_id, track, prefs, has_explicit):
    payload = json.dumps(
        {"id": profile_id, "track": track, "explicit": has_explicit, "preferences": prefs},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    prefix = "pref" if has_explicit else "default"
    return f"{prefix}:{hashlib.sha256(payload).hexdigest()[:12]}"


def load_profiles(private_dir=None):
    """Resolve configured profiles from private profiles.json or default PEOPLE."""
    default_profiles = []
    for idx, name in enumerate(lake_index.PEOPLE):
        track = "engineering" if idx == 0 else "product"
        prefs = _default_preferences(track)
        default_profiles.append(
            {
                "id": name,
                "label": name.title(),
                "track": track,
                "configured": True,
                "has_explicit_preferences": False,
                "preferences": prefs,
                "preference_warnings": [],
                "profile_revision": _profile_revision(name, track, prefs, False),
            }
        )
    if not private_dir:
        return default_profiles
    cfg_path = Path(private_dir) / "profiles.json"
    if not cfg_path.is_file():
        return default_profiles
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [
            {
                **p,
                "configured": False,
                "preference_warnings": ["Private profiles.json could not be parsed."],
            }
            for p in default_profiles
        ]
    items = raw.get("profiles") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not items:
        return default_profiles
    resolved = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        pid = str(item["id"]).strip()
        track = str(item.get("track") or ("engineering" if idx == 0 else "product")).strip().lower()
        if track not in ("engineering", "product"):
            track = "engineering" if idx == 0 else "product"
        configured = (
            bool(item.get("configured", True))
            and item.get("enabled", True) is not False
            and not bool(item.get("disabled", False))
            and not bool(item.get("missing_inputs", False))
        )
        prefs, has_explicit, warnings = _normalize_preferences(
            item.get("preferences"), track, raw_profile=item
        )
        explicit_rev = str(item.get("revision") or "").strip()
        revision = explicit_rev or _profile_revision(pid, track, prefs, has_explicit)
        resolved.append(
            {
                "id": pid,
                "label": str(item.get("label") or pid).strip(),
                "track": track,
                "configured": configured,
                "has_explicit_preferences": has_explicit,
                "preferences": prefs,
                "preference_warnings": warnings,
                "profile_revision": revision,
            }
        )
    return resolved or default_profiles


def classify_sponsorship(job):
    """Classify H-1B transfer, affirmative sponsorship, transfer refusal, conditional, general, ambiguous and refusal."""
    combined = "\n".join(
        str(job.get(k) or "")
        for k in ("sponsorship_text", "authorization_text", "citizenship_text", "clearance_text", "full_text")
        if job.get(k)
    )
    if not combined.strip():
        return {
            "category": "ambiguous",
            "label": "Not stated (ambiguous)",
            "excerpt": "",
            "note": "No visa or sponsorship terms were found in the posting; silence does not imply sponsorship.",
        }

    # Ignore bare application screening questions when judging sponsorship commitments.
    transfer_refusal = TRANSFER_REFUSAL_RE.search(combined)
    new_petition_refusal = NEW_PETITION_ONLY_REFUSAL_RE.search(combined)

    # Find positive H-1B transfer mentions not negated right before them.
    transfer = None
    for m in H1B_TRANSFER_RE.finditer(combined):
        prefix = combined[max(0, m.start() - 32) : m.start()].lower()
        suffix = combined[m.end() : min(len(combined), m.end() + 28)].lower()
        if not re.search(r"\b(?:not|no|never|unable|without|cannot|can't|won't)\b", prefix) and not re.search(
            r"^\s*(?:are\s+|will\s+)?not\b", suffix
        ):
            transfer = m
            break

    conditional = CONDITIONAL_SPONSOR_RE.search(combined)

    # Find general refusal that isn't solely a new-petition refusal paired with explicit transfer acceptance.
    refusal = None
    refusal_spans = []
    for m in REFUSAL_RE.finditer(combined):
        span_text = combined[max(0, m.start() - 10) : min(len(combined), m.end() + 40)]
        if new_petition_refusal and transfer and re.search(r"\bnew\s+(?:h-?1b|visa)\b", span_text, re.I):
            continue
        refusal_spans.append((m.start(), m.end()))
        if refusal is None:
            refusal = m

    affirmative = None
    for m in AFFIRMATIVE_SPONSOR_RE.finditer(combined):
        if any(rs <= m.start() < re_ or rs < m.end() <= re_ for rs, re_ in refusal_spans):
            continue
        prefix = combined[max(0, m.start() - 36) : m.start()].lower()
        if not re.search(
            r"\b(?:not|no|never|unable|without|cannot|can't|won't|doesn't|don't)\b(?:\s+(?:able\s+)?to)?\s*$",
            prefix,
        ):
            affirmative = m
            break

    if transfer_refusal:
        return {
            "category": "transfer_refused",
            "label": "Explicit refusal of H-1B transfers",
            "excerpt": _snippet(combined, transfer_refusal),
            "note": "Posting explicitly states H-1B transfers are not supported.",
        }

    if transfer and new_petition_refusal and not refusal:
        return {
            "category": "h1b_transfer_explicit",
            "label": "H-1B transfer supported (no new petitions)",
            "excerpt": _snippet(combined, transfer),
            "note": "Posting refuses new visa petitions but explicitly accepts H-1B transfers.",
        }

    if refusal and (transfer or affirmative):
        return {
            "category": "ambiguous",
            "label": "Conflicting sponsorship language",
            "excerpt": f"Refusal: {_snippet(combined, refusal)} | Positive: {_snippet(combined, transfer or affirmative)}",
            "note": "Posting contains both affirmative and exclusionary authorization statements; confirm directly.",
        }
    if refusal:
        return {
            "category": "refusal",
            "label": "Explicit refusal or citizenship/clearance restriction",
            "excerpt": _snippet(combined, refusal),
            "note": "Posting states no visa sponsorship or restricts eligibility to citizens/residents/clearance holders.",
        }
    if transfer:
        return {
            "category": "h1b_transfer_explicit",
            "label": "H-1B transfer explicitly mentioned",
            "excerpt": _snippet(combined, transfer),
            "note": "Explicit H-1B transfer support noted in the posting text.",
        }
    if conditional:
        return {
            "category": "conditional",
            "label": "Conditional / case-by-case sponsorship",
            "excerpt": _snippet(combined, conditional),
            "note": "Sponsorship is described as conditional or case-by-case; confirm directly.",
        }
    if affirmative:
        return {
            "category": "sponsorship_affirmative",
            "label": "Affirmative visa/H-1B sponsorship",
            "excerpt": _snippet(combined, affirmative),
            "note": "Affirmative sponsorship language found; given equal search priority to transfer offers.",
        }
    general = GENERAL_VISA_RE.search(combined)
    if general:
        return {
            "category": "visa_general",
            "label": "General work-authorization wording",
            "excerpt": _snippet(combined, general),
            "note": "General authorization/visa mention without an explicit sponsorship commitment or refusal; confirm with employer.",
        }
    return {
        "category": "ambiguous",
        "label": "Not stated (ambiguous)",
        "excerpt": "",
        "note": "No sponsorship statement in the posting; never assume sponsorship from silence or screening questions.",
    }


def classify_location(job):
    """Evaluate NC / US-remote eligibility, remote NC exclusions, attendance days and contradictions."""
    locations = [str(v).strip() for v in (job.get("locations") or []) if str(v).strip()]
    loc_str = " | ".join(locations)
    work_mode = str(job.get("work_mode") or "").strip()
    attendance = str(job.get("attendance_days") or "").strip()
    geo_restrict = str(job.get("geographic_restrictions") or "").strip()
    travel_text = str(job.get("travel") or "").strip()
    full_text = str(job.get("full_text") or "")

    combined_loc = " ".join(part for part in (loc_str, geo_restrict, work_mode) if part)
    is_nc = bool(NC_RE.search(combined_loc)) or bool(
        re.search(r"\b(?:North Carolina|Raleigh|Durham|Charlotte|Cary|Chapel Hill)\b", full_text, re.I)
    )
    is_us_remote = (
        bool(US_REMOTE_RE.search(combined_loc))
        or (
            "remote" in work_mode.lower()
            and (
                bool(re.search(r"\b(?:us|u\.s\.|united states|usa|nc|north carolina)\b", combined_loc, re.I))
                or not combined_loc.lower().replace("remote", "").strip()
            )
        )
        or bool(US_REMOTE_RE.search(full_text))
    )

    # Detect remote postings that explicitly exclude NC or restrict to a closed list of other states.
    remote_includes_nc = True
    remote_nc_exclusion_note = ""
    geo_and_text = f"{geo_restrict}\n{full_text}"
    excl_match = EXCLUDE_NC_REMOTE_RE.search(geo_and_text)
    if excl_match:
        remote_includes_nc = False
        remote_nc_exclusion_note = _snippet(geo_and_text, excl_match, 20, 60)
    elif is_us_remote and not is_nc:
        restr_match = RESTRICTED_STATES_RE.search(geo_and_text)
        if restr_match:
            state_clause = restr_match.group(1)
            if not NC_RE.search(state_clause) and not re.search(
                r"\b(?:all\s+50|united\s+states|u\.?s\.?a?|nationwide)\b", state_clause, re.I
            ):
                remote_includes_nc = False
                remote_nc_exclusion_note = _snippet(geo_and_text, restr_match, 10, 60)

    if is_nc and remote_includes_nc:
        region = "North Carolina"
    elif is_us_remote and remote_includes_nc:
        region = "US remote"
    elif is_us_remote and not remote_includes_nc:
        region = "US remote (NC excluded)"
    elif loc_str:
        region = "Other listed location"
    else:
        region = "Unspecified"

    contradictions = []
    cautions = []
    onsite_match = ONSITE_MANDATE_RE.search(full_text)
    if "remote" in work_mode.lower() and (onsite_match or (attendance and "0" not in attendance)):
        detail = attendance or _snippet(full_text, onsite_match)
        contradictions.append(
            f"Tagged as {work_mode}, but posting wording mentions on-site attendance: {detail}"
        )
    if remote_nc_exclusion_note:
        cautions.append(f"Remote state restriction may exclude NC: {remote_nc_exclusion_note}")
    if attendance:
        cautions.append(f"Attendance noted: {attendance}")
    elif onsite_match:
        cautions.append(f"Attendance wording: {_snippet(full_text, onsite_match)}")
    if geo_restrict:
        cautions.append(f"Geographic note: {geo_restrict}")

    onsite_days = None
    days_m = ONSITE_DAYS_NUM_RE.search(f"{attendance} {full_text}")
    if days_m:
        onsite_days = int(days_m.group(1) or days_m.group(2))
    elif work_mode.lower() in ("on-site", "onsite") and onsite_days is None:
        onsite_days = 5

    travel_percent = None
    tr_m = TRAVEL_PCT_RE.search(f"{travel_text} {full_text}")
    if tr_m:
        travel_percent = int(tr_m.group(1))

    return {
        "region": region,
        "locations": locations,
        "work_mode": work_mode,
        "is_nc": bool(is_nc and remote_includes_nc),
        "is_us_remote": bool(is_us_remote),
        "remote_includes_nc": remote_includes_nc,
        "remote_nc_exclusion_note": remote_nc_exclusion_note,
        "onsite_days": onsite_days,
        "travel_percent": travel_percent,
        "eligible_nc_or_us_remote": bool((is_nc or is_us_remote) and remote_includes_nc),
        "contradictions": contradictions,
        "cautions": cautions,
    }


def _annualized_salary_usd(job):
    """Return (min_annual_usd, max_annual_usd) if explicitly stated in USD, else (None, None)."""
    currency = str(job.get("currency") or "").strip().upper()
    salary_text = str(job.get("salary_text") or "").strip()
    if currency and currency != "USD":
        return None, None
    if not currency and "$" not in salary_text and "usd" not in salary_text.lower():
        return None, None

    period = str(job.get("pay_period") or "").strip().lower()
    if not period:
        if re.search(r"\b(?:hr|hour|hourly)\b|/hr\b", salary_text, re.I):
            period = "hour"
        elif re.search(r"\b(?:mo|month|monthly)\b|/mo\b", salary_text, re.I):
            period = "month"
        else:
            period = "year"

    smin = job.get("salary_min")
    smax = job.get("salary_max")
    if smin is None and smax is None and salary_text:
        nums = []
        for m in re.finditer(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s*([kK])?", salary_text):
            val = float(m.group(1).replace(",", ""))
            if m.group(2):
                val *= 1000.0
            nums.append(val)
        if nums:
            smin = nums[0]
            smax = nums[1] if len(nums) > 1 else nums[0]

    mult = 2080.0 if period == "hour" else (12.0 if period == "month" else 1.0)
    out_min = int(round(smin * mult)) if isinstance(smin, (int, float)) else None
    out_max = int(round(smax * mult)) if isinstance(smax, (int, float)) else out_min
    return out_min, out_max


def _apply_common_preferences(profile, job, sponsorship, location, title, text, role_family, score, constraints, gaps, cautions, matched_skills):
    """Apply validated hard requirements & soft priorities from profile['preferences']."""
    prefs = profile["preferences"]
    hard = set(prefs.get("hard_requirements") or [])
    applied = []
    hard_blocked = False

    # 1. Hard disqualifier phrases
    combined = f"{title}\n{text}"
    for term in prefs.get("hard_disqualifiers") or []:
        pat = re.compile(r"\b" + re.escape(term) + r"\b", re.I)
        m = pat.search(combined)
        if m:
            hard_blocked = True
            constraints.append(f"Preference hard disqualifier matched ({term}): {_snippet(combined, m, 25, 50)}")
            applied.append(f"hard_disqualifier:{term}")
            score = max(0, score - 20)

    # 2. Excluded role families
    for excl in prefs.get("excluded_role_families") or []:
        if excl.lower() in (role_family or "").lower() or re.search(r"\b" + re.escape(excl) + r"\b", title, re.I):
            hard_blocked = True
            constraints.append(f"Role family '{excl}' is excluded by profile preferences.")
            applied.append(f"excluded_role_family:{excl}")
            score = max(0, score - 18)

    # 3. Target role families (soft priority boost)
    for target in prefs.get("target_role_families") or []:
        if target.lower() in (role_family or "").lower() or re.search(r"\b" + re.escape(target) + r"\b", combined, re.I):
            score += 6
            applied.append(f"target_role_family:{target}")

    # 4. Required & preferred skills
    missing_req = []
    for skill in prefs.get("required_skills") or []:
        if re.search(r"\b" + re.escape(skill) + r"\b", combined, re.I):
            matched_skills.add(skill)
            score += 4
            applied.append(f"required_skill_matched:{skill}")
        else:
            missing_req.append(skill)
    if missing_req:
        msg = f"Missing profile-required skills: {', '.join(missing_req)}."
        if "required_skills" in hard:
            hard_blocked = True
            constraints.append(msg)
        else:
            gaps.append(msg)
        score = max(0, score - 4 * len(missing_req))
        applied.append(f"required_skills_missing:{','.join(missing_req)}")

    for skill in prefs.get("preferred_skills") or []:
        if re.search(r"\b" + re.escape(skill) + r"\b", combined, re.I):
            matched_skills.add(skill)
            score += 3
            applied.append(f"preferred_skill:{skill}")

    # 5. Location & NC/remote preference
    pref_regions = [r.lower() for r in (prefs.get("preferred_regions") or [])]
    loc_text_all = " ".join(location["locations"] + [location["region"], str(job.get("geographic_restrictions") or "")]).lower()
    region_matched = False
    if location["is_nc"] and (prefs.get("nc_preferred") or any("north carolina" in r or r == "nc" for r in pref_regions)):
        region_matched = True
        score += 5
        applied.append("location_match:North Carolina")
    elif location["is_us_remote"] and prefs.get("us_remote_ok", True):
        if prefs.get("require_remote_includes_nc", True) and not location["remote_includes_nc"]:
            msg = f"Remote listing excludes North Carolina ({location['remote_nc_exclusion_note'] or 'state restriction'})."
            if "location" in hard:
                hard_blocked = True
                constraints.append(msg)
            else:
                cautions.append(msg)
            score = max(0, score - 8)
            applied.append("location_mismatch:remote_excludes_nc")
        else:
            region_matched = True
            score += 4
            applied.append("location_match:US remote")
    elif pref_regions and any(r in loc_text_all for r in pref_regions if r not in ("nc", "north carolina", "us remote", "us-remote")):
        region_matched = True
        score += 4
        applied.append("location_match:preferred_region")

    if not region_matched and (pref_regions or prefs.get("nc_preferred")):
        expected_loc = ", ".join(prefs.get("preferred_regions") or ["North Carolina / US remote"])
        msg = f"Location '{location['region']}' does not match preferred regions ({expected_loc})."
        if "location" in hard:
            hard_blocked = True
            constraints.append(msg)
            score = max(0, score - 12)
        else:
            cautions.append(msg)
            score = max(0, score - 4)
        applied.append("location_mismatch")

    # 6. Work mode & max onsite days
    allowed_modes = prefs.get("allowed_work_modes") or []
    job_mode = location["work_mode"].lower()
    if allowed_modes and job_mode:
        if not any(m in job_mode for m in allowed_modes):
            msg = f"Work mode '{location['work_mode']}' is outside preferred modes ({', '.join(allowed_modes)})."
            if "work_mode" in hard:
                hard_blocked = True
                constraints.append(msg)
                score = max(0, score - 10)
            else:
                cautions.append(msg)
                score = max(0, score - 3)
            applied.append(f"work_mode_mismatch:{location['work_mode']}")
        else:
            score += 2
            applied.append(f"work_mode_match:{location['work_mode']}")

    max_onsite = prefs.get("max_onsite_days")
    if max_onsite is not None and location["onsite_days"] is not None:
        if location["onsite_days"] > max_onsite:
            msg = f"Requires {location['onsite_days']} on-site days/week (profile max: {max_onsite})."
            if "max_onsite_days" in hard:
                hard_blocked = True
                constraints.append(msg)
                score = max(0, score - 10)
            else:
                cautions.append(msg)
                score = max(0, score - 4)
            applied.append(f"onsite_days_exceeded:{location['onsite_days']}>{max_onsite}")

    # 7. Travel limit
    max_travel = prefs.get("max_travel_percent")
    if max_travel is not None and location["travel_percent"] is not None:
        if location["travel_percent"] > max_travel:
            msg = f"Posting requires up to {location['travel_percent']}% travel (profile max: {max_travel}%)."
            if "max_travel_percent" in hard:
                hard_blocked = True
                constraints.append(msg)
            else:
                cautions.append(msg)
            score = max(0, score - 5)
            applied.append(f"travel_exceeded:{location['travel_percent']}%>{max_travel}%")

    # 8. Minimum salary
    min_sal = prefs.get("min_salary_usd")
    if min_sal is not None:
        sal_min, sal_max = _annualized_salary_usd(job)
        if sal_max is not None and sal_max < min_sal:
            msg = f"Posted top annualized pay (~${sal_max:,}) is below profile minimum (${min_sal:,})."
            if "min_salary" in hard:
                hard_blocked = True
                constraints.append(msg)
                score = max(0, score - 12)
            else:
                cautions.append(msg)
                score = max(0, score - 5)
            applied.append(f"salary_below_min:{sal_max}<{min_sal}")
        elif sal_min is not None and sal_min >= min_sal:
            score += 3
            applied.append(f"salary_meets_min:>={min_sal}")

    # 9. Experience years ceiling
    max_yrs = prefs.get("max_years_required")
    if max_yrs is not None:
        found_years = [int(m.group(1)) for m in YEARS_REQ_RE.finditer(text)]
        if found_years and min(found_years) > max_yrs:
            gaps.append(
                f"Posting requests {min(found_years)}+ years experience (profile experience ceiling: {max_yrs} years)."
            )
            score = max(0, score - 5)
            applied.append(f"experience_stretch:{min(found_years)}>{max_yrs}")

    # 10. Sponsorship policy (applied ONLY according to THIS profile's policy!)
    sp_policy = prefs.get("sponsorship_policy") or ""
    sp_cat = sponsorship["category"]
    if sp_policy in ("h1b_transfer_or_sponsorship", "sponsorship_required"):
        if sp_cat in ("refusal", "transfer_refused"):
            if "sponsorship" in hard or sp_policy in ("h1b_transfer_or_sponsorship", "sponsorship_required"):
                hard_blocked = True
                constraints.append(f"Sponsorship restriction: {sponsorship['label']}")
                score = max(0, score - 18)
                applied.append(f"sponsorship_blocked:{sp_cat}")
        elif sp_cat in ("h1b_transfer_explicit", "sponsorship_affirmative"):
            # Affirmative sponsorship gets EQUAL search priority (+6) to explicit transfer support!
            score += 6
            applied.append(f"sponsorship_positive:{sp_cat}")
        elif sp_cat == "conditional":
            score += 2
            cautions.append(sponsorship["note"])
            applied.append("sponsorship_conditional")
        elif sp_cat in ("ambiguous", "visa_general"):
            cautions.append(sponsorship["note"])
            applied.append(f"sponsorship_uncertain:{sp_cat}")
    elif sp_policy == "not_required":
        # Do NOT apply visa transfer/sponsorship constraints to this profile.
        applied.append("sponsorship_not_required")
    elif sp_policy == "citizenship_only":
        if sp_cat == "refusal" and re.search(r"citizen|clearance", sponsorship["excerpt"], re.I):
            applied.append("citizenship_eligible")

    return score, hard_blocked, applied


def _evaluate_engineering(profile, job, sponsorship, location):
    title = str(job.get("title") or "").strip()
    text = str(job.get("full_text") or "")
    category = str(job.get("job_family") or "")
    analysis = rules.analyze(profile["id"], title, text, category, True, location["region"])

    is_infra_ops_title = bool(INFRA_OPS_TITLE_RE.search(title))
    is_dev_title = bool(role_scope.DEVELOPER.search(title)) and not bool(
        role_scope.OFF_TARGET.search(title)
    )
    is_dev_scope = role_scope.developer(title, text)
    infra_hits = INFRA_OPS_BODY_RE.findall(text)

    matched_signals = {}
    score = 0
    for name, (weight, pattern) in DEV_PATTERNS.items():
        m = pattern.search(text)
        if m:
            matched_signals[name] = {
                "text": m.group(),
                "excerpt": _snippet(text, m, 35, 65),
                "weight": weight,
            }
            score += weight

    constraints = []
    gaps = []
    cautions = list(location["cautions"]) + list(location["contradictions"])
    matched_skills = set(list(matched_signals.keys()) + list(analysis.get("skills", {}).keys()))

    if is_infra_ops_title:
        constraints.append("Title indicates infrastructure/operations focus rather than hands-on software development.")
    elif not is_dev_scope:
        if not is_dev_title:
            gaps.append("Role title is outside primary software engineering/backend developer focus.")
        if not role_scope.CODE.search(text) or not role_scope.BUILD.search(text):
            gaps.append("Limited evidence of hands-on software/API development duties.")
    if infra_hits and not matched_signals.get("Python") and not matched_signals.get("Backend services"):
        cautions.append("Description emphasizes operations/infrastructure tooling over application engineering.")

    role_family = analysis.get("family") or ("Infrastructure/Operations" if is_infra_ops_title else "Other")
    score, hard_blocked, applied = _apply_common_preferences(
        profile, job, sponsorship, location, title, text, role_family, score, constraints, gaps, cautions, matched_skills
    )

    if is_infra_ops_title:
        fit_label = "Out of scope"
        summary = "Operations/infrastructure-focused role; outside hands-on software development scope."
    elif hard_blocked:
        fit_label = "Weak fit" if is_dev_scope else "Out of scope"
        summary = f"Technical signals evaluated, but profile constraint blocks eligibility ({constraints[0]})."
    elif (
        is_dev_scope
        and matched_signals.get("Python")
        and (
            matched_signals.get("Backend services")
            or matched_signals.get("APIs")
            or matched_signals.get("Data & SQL")
        )
        and score >= 24
    ):
        fit_label = "Strong fit"
        summary = "Hands-on Python backend/API development aligns closely with configured engineering preferences."
    elif is_dev_scope and score >= 14:
        fit_label = "Good fit"
        summary = "Hands-on software development role with relevant backend or engineering signals."
    elif is_dev_scope or (is_dev_title and score >= 10):
        fit_label = "Potential fit"
        summary = "Software development overlap found; review stack, location and authorization details."
    else:
        fit_label = "Weak fit"
        summary = "Limited alignment with hands-on Python backend and software development focus."

    supporting = [v["excerpt"] for v in matched_signals.values() if v.get("excerpt")][:5]
    for key in ("responsibility", "qualification"):
        val = analysis.get("excerpts", {}).get(key)
        if val and val not in supporting:
            supporting.append(val)

    basis = (
        "automated (profile preferences)"
        if profile.get("has_explicit_preferences")
        else "automated (track defaults)"
    )

    return {
        "profile": profile["id"],
        "label": profile["label"],
        "track": "engineering",
        "status": "ready",
        "basis": basis,
        "profile_revision": profile["profile_revision"],
        "evaluator_version": EVALUATOR_VERSION,
        "fit_label": fit_label,
        "score": score,
        "summary": summary,
        "in_scope": bool(is_dev_scope and not is_infra_ops_title and not hard_blocked),
        "role_family": role_family,
        "matched_skills": sorted(matched_skills),
        "applied_preferences": applied,
        "preference_warnings": list(profile.get("preference_warnings") or []),
        "sponsorship": sponsorship,
        "location": location,
        "experience": analysis.get("experience", [])[:5],
        "supporting_excerpts": supporting[:6],
        "constraints": constraints,
        "gaps": gaps,
        "cautions": cautions,
    }


def _evaluate_product(profile, job, sponsorship, location):
    title = str(job.get("title") or "").strip()
    text = str(job.get("full_text") or "")
    category = str(job.get("job_family") or "")
    analysis = rules.analyze(profile["id"], title, text, category, False, location["region"])
    pm = product.assess(title, text, location["region"]) or {}
    client_family = analysis.get("client_family") or ""

    matched_signals = {}
    score = 0
    for name, (weight, pattern) in {**signals.CLIENT, **BUSINESS_PATTERNS}.items():
        m = pattern.search(text)
        if m:
            matched_signals[name] = {
                "text": m.group(),
                "excerpt": _snippet(text, m, 35, 65),
                "weight": weight,
            }
            score += weight

    duties = list(pm.get("duties") or [])
    themes = list(pm.get("themes") or [])
    track_evidence = pm.get("track_evidence") or {}
    score += 5 * len(duties) + 3 * len(themes)
    if client_family:
        score += 6

    constraints = []
    gaps = []
    cautions = list(location["cautions"]) + list(location["contradictions"])
    matched_skills = set(list(matched_signals.keys()) + list(analysis.get("skills", {}).keys()))

    for cname, pattern in signals.CAUTIONS.items():
        m = pattern.search(text)
        if m:
            entry = f"{cname}: {_snippet(text, m, 30, 55)}"
            if cname in ("Citizenship or residency rule", "Security clearance", "License or registration"):
                constraints.append(entry)
            else:
                cautions.append(entry)

    prefs = profile["preferences"]
    seniority_targets = [s.lower() for s in (prefs.get("seniority_targets") or [])]
    is_senior_title = bool(rules.level.search(title) or product.SENIOR.search(title))
    senior_targeted = bool(
        seniority_targets
        and any(t in ("senior", "staff", "lead", "principal", "director", "manager") for t in seniority_targets)
    )
    is_senior_stretch = is_senior_title and not senior_targeted
    if is_senior_stretch:
        cautions.append("Senior/leadership title — verify required level and experience.")

    role_family = analysis.get("family") or client_family or "Other"
    score, hard_blocked, applied = _apply_common_preferences(
        profile, job, sponsorship, location, title, text, role_family, score, constraints, gaps, cautions, matched_skills
    )

    is_eng_only = bool(role_scope.developer(title, text)) and not pm and not client_family and len(duties) < 2
    if is_eng_only:
        gaps.append("Role is primarily hands-on software engineering rather than product, analysis or client work.")

    # Never infer a strong fit from one keyword alone — require corroborating duties/signals.
    corroborated_duties = len(duties) + len(track_evidence)
    corroborated_signals = len(matched_signals)

    if hard_blocked:
        fit_label = "Weak fit"
        summary = f"Product/client signals evaluated, but profile constraint blocks fit ({constraints[0]})."
    elif is_eng_only or (not pm and not client_family and corroborated_signals < 2):
        fit_label = "Weak fit"
        summary = "Limited product, business analysis or client-facing responsibility evidence."
        if not gaps:
            gaps.append("No core product, delivery, analysis or client-facing duties identified.")
    elif pm.get("tier") == "Priority" and corroborated_duties >= 2 and corroborated_signals >= 2 and not constraints:
        fit_label = "Strong fit"
        summary = f"Strong product fit across {', '.join(duties[:3])} and {', '.join(themes[:2])}."
    elif (pm or client_family) and (corroborated_duties >= 2 or corroborated_signals >= 3):
        fit_label = "Good fit" if not is_senior_stretch else "Potential fit"
        role_desc = analysis.get("family") or client_family or "product/client"
        summary = (
            f"Relevant {role_desc} responsibilities supported by posting evidence"
            + (" (check seniority level)." if is_senior_stretch else ".")
        )
    elif pm or client_family or corroborated_signals >= 2:
        fit_label = "Potential fit"
        summary = "Some adjacent product, analysis or client-facing signals; verify core responsibilities."
        gaps.append("Fewer corroborating responsibilities than top-priority matches.")
    else:
        fit_label = "Weak fit"
        summary = "Insufficient responsibility evidence for product, analysis or client-facing fit."

    supporting = [v["excerpt"] for v in matched_signals.values() if v.get("excerpt")][:5]
    for key in ("responsibility", "qualification", "preference"):
        val = analysis.get("excerpts", {}).get(key)
        if val and val not in supporting:
            supporting.append(val)

    basis = (
        "automated (profile preferences)"
        if profile.get("has_explicit_preferences")
        else "automated (track defaults)"
    )

    return {
        "profile": profile["id"],
        "label": profile["label"],
        "track": "product",
        "status": "ready",
        "basis": basis,
        "profile_revision": profile["profile_revision"],
        "evaluator_version": EVALUATOR_VERSION,
        "fit_label": fit_label,
        "score": score,
        "summary": summary,
        "in_scope": bool((pm or client_family) and not hard_blocked),
        "role_family": role_family,
        "duties": duties,
        "themes": themes,
        "seniority": "Senior / leadership" if is_senior_title else (job.get("seniority") or ""),
        "matched_skills": sorted(matched_skills),
        "applied_preferences": applied,
        "preference_warnings": list(profile.get("preference_warnings") or []),
        "sponsorship": sponsorship,
        "location": location,
        "experience": analysis.get("experience", [])[:5],
        "supporting_excerpts": supporting[:6],
        "constraints": constraints,
        "gaps": gaps,
        "cautions": cautions,
    }


def evaluate_profile(profile, job):
    """Evaluate a complete job capture for one configured profile."""
    if not profile.get("configured", True):
        return {
            "profile": profile["id"],
            "label": profile.get("label") or profile["id"],
            "track": profile.get("track") or "custom",
            "status": "unavailable",
            "basis": "automated (profile unavailable)",
            "profile_revision": profile.get("profile_revision") or "unavailable",
            "evaluator_version": EVALUATOR_VERSION,
            "fit_label": "Unavailable",
            "score": None,
            "summary": "Profile inputs are missing or disabled; automated assessment is unavailable.",
            "in_scope": False,
            "role_family": "",
            "matched_skills": [],
            "applied_preferences": [],
            "preference_warnings": list(profile.get("preference_warnings") or []),
            "supporting_excerpts": [],
            "constraints": [],
            "gaps": ["Profile configuration is unavailable."],
            "cautions": [],
        }

    sponsorship = classify_sponsorship(job)
    location = classify_location(job)
    if profile.get("track") == "engineering":
        return _evaluate_engineering(profile, job, sponsorship, location)
    return _evaluate_product(profile, job, sponsorship, location)


def evaluate_all(job, private_dir=None):
    """Evaluate a complete job posting independently for every configured profile."""
    results = {}
    for profile in load_profiles(private_dir):
        results[profile["id"]] = evaluate_profile(profile, job)
    return results
