"""Shared first pass for bulk feeds, employer links and searches. Titles alone never qualify a job."""

import re

import product
import research_rules as rules
import role_scope

# The same expression is used by DuckDB (RE2) and Python.
TITLE = (
    r"(?i)\b(engineer\w*|developers?|programmers?|architects?|sre|mlops|software|python|"
    r"django|fastapi|web application|server.side|applied ai|api|full.stack|back.end|backend|front.end|"
    r"technical lead|tech lead|scientific computing|simulation|visualization|"
    r"analysts?|analysis|requirements?|products?|pm|apm|business|systems?|"
    r"clients?|customers?|accounts?|partners?|onboarding|implementation\w*|"
    r"enablement|adoption|engagement|consult\w*|delivery (?:manager|lead|director)|uat|scrum\w*|agile|"
    r"release train|kanban|feature owner|backlog owner|platform owner|journey owner|solution owner|"
    r"growth|digital|payments?|treasury fulfillment|project manager|program manager|"
    r"monetization|experimentation|pricing strategy|go.to.market|ux research\w*|"
    + "|".join(title.replace(" ", r"[\W_]+") for _, _, title, _ in product.TRACKS)
    + r")\b"
)
ROLE = re.compile(TITLE)
QUERIES = (
    "python backend",
    "backend developer",
    "fastapi",
    "django developer",
    "api developer",
    "scientific software",
    "business systems analyst",
    "requirements analyst",
    "UAT analyst",
    "product analyst",
    "product owner",
    "scrum master",
    "agile delivery",
    "product operations",
    "product adoption",
    "product specialist",
    "technical account manager",
    "partner success",
    "customer enablement",
    "client implementation",
    "merchant onboarding",
    "solutions consultant",
    "functional consultant",
    "implementation",
    "customer success",
    "account manager",
    "business analyst",
    "application consultant",
    "customer education",
    "product success",
    "customer operations",
    "customer outcomes",
    "engagement manager",
)
CLIENT_WORK = re.compile(
    r"\b(?:SaaS|software|platform|enterprise|customer success|client onboarding|adoption|"
    r"implementations?|integrations?|payments?|workflows?|training|requirements|user stories|"
    r"customer retention|client relationships?|business processes|UAT)\b",
    re.I,
)
BA_WORK = re.compile(
    r"\b(?:requirements?|user stor(?:y|ies)|workshops?|acceptance (?:testing|criteria)|process (?:maps?|improvement|flows?)|UAT|business analysis)\b",
    re.I,
)
AGILE_WORK = re.compile(
    r"\b(?:sprints?|backlog|retrospectives?|user stories|scrum ceremonies|kanban|release planning)\b",
    re.I,
)
SALES = re.compile(
    r"\b(?:cold call\w*|door.to.door|hunter role|commission.only|prospecting for new business)\b",
    re.I,
)


def queries(catalog):
    seen = set()
    for term in (*product.QUERIES, *catalog.get("himalayas", ()), *QUERIES):
        normalized = " ".join(term.lower().split())
        if normalized and normalized not in seen and not role_scope.EXCLUDED.search(normalized):
            seen.add(normalized)
            yield term


def candidate(title):
    return ROLE.search(re.sub(r"[_/-]+", " ", title or ""))


def additional(title, body, scope=None):
    """Extend the business track only after the existing screens have had first choice."""
    if (
        not candidate(title)
        or not body
        or len(body) < 500
        or len(body.split()) < 78
        or body.rstrip().endswith(("...", "…"))
        or role_scope.EXCLUDED.search(title)
        or product.RESTRICTED.search(body)
        or rules.closed.search(body)
    ):
        return
    client = rules.assign(title)
    if client == "BA":
        if BA_WORK.search(body):
            return "Business analyst"
        return
    if (
        client
        and CLIENT_WORK.search(body)
        and not SALES.search(body)
        and not rules.hard.search(title)
    ):
        return "Client roles"
    # A generic product mention cannot bypass the specialty's duty and domain test.
    if product.candidate(title):
        if product.assess(title, body, scope):
            return product.CATEGORY
        return
    family = rules.classify(dict(title=title, description=body, category=""))
    if not family or family == "Product management" or rules.phys.search(title):
        return
    if family == "Business analysis":
        if BA_WORK.search(body):
            return "Business analyst"
        return
    if family == "Scrum & Agile":
        if AGILE_WORK.search(body) and rules.dig.search(body):
            return product.CATEGORY
        return
    if product.DIGITAL.search(title + " " + body) and any(
        p.search(body) for p in product.DUTIES.values()
    ):
        return product.CATEGORY
