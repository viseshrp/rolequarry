"""Deterministic, independent per-version fit assessments for configured profiles.

Produces evidence-backed automated evaluations without external AI calls or modifying
human assessments. Distinguishes software development from operations, separates H-1B
transfer / affirmative sponsorship / general / ambiguous / refusal language, and evaluates
product, analysis, delivery and client-facing responsibilities independently.
"""

import json
import re
from pathlib import Path

import lake_index
import product
import research_rules as rules
import research_signals as signals
import role_scope

EVALUATOR_VERSION = "capture-assess-v1"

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
REFUSAL_RE = re.compile(
    r"(?:(?:will|do|does|can|are|is)\s+(?:not|never|unable to)\s+(?:provide|offer|support|consider)?\s*(?:visa\s+|h-?1b\s+|work\s+)?sponsor\w*|"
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

ONSITE_MANDATE_RE = re.compile(
    r"(?:\b(?:in[- ]office|on[- ]site|onsite)\s+(?:presence|requirement|required|mandatory|expected|\d\s+days?)|"
    r"\b\d\s+days?\s+(?:a|per)\s+week\s+(?:in[- ]office|on[- ]site|onsite|in\s+the\s+office)|"
    r"must\s+(?:work\s+)?(?:on[- ]site|in[- ]office|in\s+person)|"
    r"commuting\s+distance\s+to)",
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


def load_profiles(private_dir=None):
    """Resolve configured profiles from private config or default PEOPLE."""
    default_profiles = []
    for idx, name in enumerate(lake_index.PEOPLE):
        default_profiles.append(
            {
                "id": name,
                "label": name.title(),
                "track": "engineering" if idx == 0 else "product",
                "configured": True,
                "preferences": {},
            }
        )
    if not private_dir:
        return default_profiles
    cfg_path = Path(private_dir) / "profiles.json"
    if not cfg_path.is_file():
        return default_profiles
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    items = raw.get("profiles") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not items:
        return default_profiles
    resolved = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        resolved.append(
            {
                "id": str(item["id"]),
                "label": str(item.get("label") or item["id"]).strip(),
                "track": str(item.get("track") or ("engineering" if idx == 0 else "product")),
                "configured": bool(item.get("configured", True))
                and not bool(item.get("missing_inputs", False)),
                "preferences": item.get("preferences")
                if isinstance(item.get("preferences"), dict)
                else {},
            }
        )
    return resolved or default_profiles


def classify_sponsorship(job):
    """Classify H-1B transfer, affirmative sponsorship, general visa, ambiguous and refusal separately."""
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

    refusal = REFUSAL_RE.search(combined)
    transfer = H1B_TRANSFER_RE.search(combined)
    # Check affirmative only when not immediately preceded by a negation word.
    affirmative = None
    for m in AFFIRMATIVE_SPONSOR_RE.finditer(combined):
        prefix = combined[max(0, m.start() - 28) : m.start()].lower()
        if not re.search(r"\b(?:not|no|never|unable|without|cannot|can't|won't|doesn't|don't)\b\s*$", prefix):
            affirmative = m
            break

    # Negated transfer check ("cannot transfer H-1B" / "no H-1B transfers")
    if transfer:
        prefix = combined[max(0, transfer.start() - 28) : transfer.start()].lower()
        if re.search(r"\b(?:not|no|never|unable|without|cannot|can't|won't)\b", prefix):
            if not refusal:
                refusal = transfer
            transfer = None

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
    if affirmative:
        return {
            "category": "sponsorship_affirmative",
            "label": "Affirmative visa/H-1B sponsorship",
            "excerpt": _snippet(combined, affirmative),
            "note": "Affirmative sponsorship language found; kept in consideration even without explicit 'transfer' wording.",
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
    """Evaluate NC / US-remote eligibility and detect board-tag vs text contradictions."""
    locations = [str(v).strip() for v in (job.get("locations") or []) if str(v).strip()]
    loc_str = " | ".join(locations)
    work_mode = str(job.get("work_mode") or "").strip()
    attendance = str(job.get("attendance_days") or "").strip()
    geo_restrict = str(job.get("geographic_restrictions") or "").strip()
    full_text = str(job.get("full_text") or "")

    combined_loc = " ".join(part for part in (loc_str, geo_restrict, work_mode) if part)
    is_nc = bool(NC_RE.search(combined_loc)) or bool(
        re.search(r"\b(?:North Carolina|Raleigh|Durham|Charlotte|Cary|Chapel Hill)\b", full_text, re.I)
    )
    is_us_remote = bool(US_REMOTE_RE.search(combined_loc)) or (
        "remote" in work_mode.lower()
        and (
            bool(re.search(r"\b(?:us|u\.s\.|united states|usa|nc|north carolina)\b", combined_loc, re.I))
            or not combined_loc.lower().replace("remote", "").strip()
        )
    ) or bool(US_REMOTE_RE.search(full_text))

    if is_nc:
        region = "North Carolina"
    elif is_us_remote:
        region = "US remote"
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
    if attendance:
        cautions.append(f"Attendance noted: {attendance}")
    elif onsite_match:
        cautions.append(f"Attendance wording: {_snippet(full_text, onsite_match)}")
    if geo_restrict:
        cautions.append(f"Geographic note: {geo_restrict}")

    return {
        "region": region,
        "locations": locations,
        "work_mode": work_mode,
        "eligible_nc_or_us_remote": bool(is_nc or is_us_remote),
        "contradictions": contradictions,
        "cautions": cautions,
    }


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

    if is_infra_ops_title:
        constraints.append("Title indicates infrastructure/operations focus rather than hands-on software development.")
    elif not is_dev_scope:
        if not is_dev_title:
            gaps.append("Role title is outside primary software engineering/backend developer focus.")
        if not role_scope.CODE.search(text) or not role_scope.BUILD.search(text):
            gaps.append("Limited evidence of hands-on software/API development duties.")
    if infra_hits and not matched_signals.get("Python") and not matched_signals.get("Backend services"):
        cautions.append("Description emphasizes operations/infrastructure tooling over application engineering.")

    if sponsorship["category"] == "refusal":
        constraints.append(f"Sponsorship restriction: {sponsorship['label']}")
    elif sponsorship["category"] in ("ambiguous", "visa_general"):
        cautions.append(sponsorship["note"])

    if not location["eligible_nc_or_us_remote"]:
        cautions.append("Confirm North Carolina or US-remote eligibility.")

    # Scoring adjustments
    if sponsorship["category"] == "h1b_transfer_explicit":
        score += 6
    elif sponsorship["category"] == "sponsorship_affirmative":
        score += 5
    elif sponsorship["category"] == "refusal":
        score = max(0, score - 18)

    if location["eligible_nc_or_us_remote"]:
        score += 4

    if is_infra_ops_title:
        fit_label = "Out of scope"
        summary = "Operations/infrastructure-focused role; outside hands-on software development scope."
    elif sponsorship["category"] == "refusal":
        fit_label = "Weak fit" if is_dev_scope else "Out of scope"
        summary = "Technical signals evaluated, but explicit sponsorship/citizenship restriction blocks eligibility."
    elif is_dev_scope and matched_signals.get("Python") and (
        matched_signals.get("Backend services") or matched_signals.get("APIs") or matched_signals.get("Data & SQL")
    ) and score >= 24:
        fit_label = "Strong fit"
        summary = "Hands-on Python backend/API development aligns closely with engineering focus."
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

    return {
        "profile": profile["id"],
        "label": profile["label"],
        "track": "engineering",
        "status": "ready",
        "basis": "automated",
        "evaluator_version": EVALUATOR_VERSION,
        "fit_label": fit_label,
        "score": score,
        "summary": summary,
        "in_scope": bool(is_dev_scope and not is_infra_ops_title),
        "role_family": analysis.get("family") or ("Infrastructure/Operations" if is_infra_ops_title else "Other"),
        "matched_skills": sorted(set(list(matched_signals.keys()) + list(analysis.get("skills", {}).keys()))),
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

    for cname, pattern in signals.CAUTIONS.items():
        m = pattern.search(text)
        if m:
            entry = f"{cname}: {_snippet(text, m, 30, 55)}"
            if cname in ("Citizenship or residency rule", "Security clearance", "License or registration"):
                constraints.append(entry)
            else:
                cautions.append(entry)

    if sponsorship["category"] == "refusal" and not any("Citizenship" in c or "clearance" in c for c in constraints):
        cautions.append(f"Work authorization note: {sponsorship['label']}")

    is_senior_stretch = bool(rules.level.search(title) or product.SENIOR.search(title))
    if is_senior_stretch:
        cautions.append("Senior/leadership title — verify required level and experience.")
    if not location["eligible_nc_or_us_remote"]:
        cautions.append("Confirm North Carolina or US-remote eligibility.")

    is_eng_only = bool(role_scope.developer(title, text)) and not pm and not client_family and len(duties) < 2
    if is_eng_only:
        gaps.append("Role is primarily hands-on software engineering rather than product, analysis or client work.")

    # Never infer a strong fit from one keyword alone — require corroborating duties/signals.
    corroborated_duties = len(duties) + len(track_evidence)
    corroborated_signals = len(matched_signals)

    if is_eng_only or (not pm and not client_family and corroborated_signals < 2):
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

    return {
        "profile": profile["id"],
        "label": profile["label"],
        "track": "product",
        "status": "ready",
        "basis": "automated",
        "evaluator_version": EVALUATOR_VERSION,
        "fit_label": fit_label,
        "score": score,
        "summary": summary,
        "in_scope": bool(pm or client_family),
        "role_family": analysis.get("family") or client_family or "Other",
        "duties": duties,
        "themes": themes,
        "seniority": "Senior / leadership" if is_senior_stretch else (job.get("seniority") or ""),
        "matched_skills": sorted(set(list(matched_signals.keys()) + list(analysis.get("skills", {}).keys()))),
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
            "basis": "automated",
            "evaluator_version": EVALUATOR_VERSION,
            "fit_label": "Unavailable",
            "score": None,
            "summary": "Profile inputs are missing or disabled; automated assessment is unavailable.",
            "in_scope": False,
            "role_family": "",
            "matched_skills": [],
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
