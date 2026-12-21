"""Screen product work using title, duties and domain evidence."""

import re

CATEGORY = "Product management"
QUERIES = (
    "product manager",
    "product owner",
    "associate product manager",
    "product lead",
    "technical product manager",
    "digital product manager",
    "product operations",
    "growth product manager",
    "product strategy",
    "payments product manager",
    "SaaS product manager",
    "product manager integrations",
    "product manager fintech",
)

CORE = re.compile(
    r"\b(?:product (?:manager|owner|lead|mgr|management|director)|"
    r"(?:manager|lead|head|director) (?:of )?(?:digital |technical |software )?product(?:s)?(?: management)?|"
    r"product (?:line |platform |growth |experience |strategy |development |operations )?(?:manager|owner|lead)|"
    r"(?:growth|payments|platform|technical) PM)\b",
    re.I,
)
ADJACENT = re.compile(
    r"\bproduct (?:operations|strategy|discovery|growth|analyst|specialist|solutions|monetization)\b",
    re.I,
)
BLOCK = re.compile(
    r"\b(?:project manager|program manager|product marketing|marketing product|brand manager|"
    r"product design(?:er)?|product support|sales manager|manufacturing|hardware engineer|"
    r"product management intern|recruiter|scrum master)\b",
    re.I,
)
SENIOR = re.compile(
    r"\b(?:chief|vp|vice president|director|head of|principal|staff|group product manager)\b", re.I
)
DUTIES = {
    "Roadmap and prioritization": r"\b(?:road\s?maps?|backlog|prioritiz\w*|prioritis\w*)\b",
    "Customer discovery": r"\b(?:product discovery|customer discovery|user research|usability test\w*|(?:user|customer|stakeholder) interviews?|customer pain points?)\b",
    "Delivery": r"\b(?:user stories|acceptance criteria|sprint planning|product requirements|product lifecycle|release planning|UAT)\b",
    "Strategy and growth": r"\b(?:product vision|product strateg\w*|go.to.market|product launch\w*|monetization|pricing strategy|product adoption)\b",
    "Measurement": r"\b(?:A/B test\w*|experimentation|product analytics|conversion (?:rate|funnel)|product metrics|funnel analysis)\b",
}
THEMES = {
    "Payments and finance": r"\b(?:payments?|fintech|reconciliation|billing|invoicing|payment gateways?|merchant acquiring|Stripe|receivables|checkout)\b",
    "Restaurant and retail": r"\b(?:restaurant\w*|retail|point.of.sale|POS|online ordering|reservations|e.commerce)\b",
    "SaaS": r"\b(?:SaaS|software as a service|B2B software|B2B platform)\b",
    "APIs and integrations": r"\b(?:APIs?|OAuth|developer platform|third.party integrations?|platform integrations?)\b",
    "Customer experience": r"\b(?:customer experience|customer journey|customer engagement|onboarding|customer retention|self.service)\b",
    "Analytics and prototypes": r"\b(?:SQL|Amplitude|Mixpanel|Tableau|Power BI|Figma|prototyp\w*|A/B test\w*)\b",
}
DUTIES = {k: re.compile(v, re.I) for k, v in DUTIES.items()}
THEMES = {k: re.compile(v, re.I) for k, v in THEMES.items()}
DIGITAL = re.compile(
    r"\b(?:software|digital|web applications?|cloud|mobile app\w*|online platform|technology platform|data platform|SaaS|fintech|payment\w*|APIs?|e.commerce|POS|"
    r"online marketplace|marketplace product|lending|credit cards?|consumer banking|financial (?:platform|products?|statements?|data)|"
    r"engineering and design|design and engineering|subscription platform|websites?|point.of.sale|AI.native product)\b",
    re.I,
)
LIFECYCLE = re.compile(
    r"\b(?:early discovery|discovery through launch|product initiatives|product portfolio|"
    r"product outcomes|product delivery|product requirements|customer feedback|"
    r"defin\w+ (?:the )?requirements|market research|product positioning|experiments?)\b",
    re.I,
)
RESTRICTED = re.compile(
    r"\b(?:must be (?:a )?(?:U\.?S\.? citizen|green card holder)|(?:green card|US citizenship) required|active (?:secret|top secret) clearance)\b",
    re.I,
)


def candidate(title):
    title = re.sub(r"[\W_]+", " ", title or "").strip()
    return bool((CORE.search(title) or ADJACENT.search(title)) and not BLOCK.search(title))


def assess(title, body):
    if not candidate(title) or not body or RESTRICTED.search(body):
        return
    duties = [name for name, rule in DUTIES.items() if rule.search(body)]
    themes = [name for name, rule in THEMES.items() if rule.search(body)]
    core = bool(CORE.search(re.sub(r"[\W_]+", " ", title)))
    if core and not duties and LIFECYCLE.search(body):
        duties.append("Product discovery or delivery")
    if not duties or not DIGITAL.search(title + " " + body):
        return
    if not core and (len(duties) < 2 or not themes):
        return
    stretch = bool(SENIOR.search(title))
    strong = core and len(duties) >= 2 and len(themes) >= 2
    return dict(
        tier="Check seniority" if stretch else "Priority" if strong else "Related",
        duties=duties,
        themes=themes,
        core=core,
        check="Confirm level, industry requirements, work authorization, hiring state, commute and attendance.",
    )
