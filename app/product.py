"""Screen product work using title, duties and domain evidence."""

import re

CATEGORY = "Product management"
# Query phrases guide keyword feeds and manual board links. Full feeds and
# employer pages also use the title variants, then require evidence in the job.
TRACKS = (
    (
        "Product operations and delivery",
        (
            "product operations",
            "product ops",
            "product delivery",
            "scrum master",
            "agile delivery",
            "agile analyst",
            "product rollout",
        ),
        r"product (?:ops|operations|delivery|rollout|release|change|programs?)|"
        r"(?:delivery|operations) (?:lead|manager|analyst) product|scrum ?master|agile (?:delivery|analyst|lead|coach)",
        r"backlogs?|user stories|sprint (?:planning|reviews?|retrospectives?)|scrum ceremonies|"
        r"release (?:planning|readiness|coordination)|(?:feature|product) rollouts?|product (?:launches|priorities)|UAT|acceptance criteria",
    ),
    (
        "Product strategy and competitive intelligence",
        (
            "product strategy",
            "product strategist",
            "competitive intelligence",
            "market intelligence",
        ),
        r"product (?:strategy|strategist|intelligence)|(?:market|competitive) intelligence|competitive (?:research|analyst)",
        r"competitor (?:analysis|research|benchmarking|landscape)|competitive (?:analysis|landscape|research|positioning|benchmarking)|"
        r"market (?:research|sizing|analysis|opportunit\w+)|win.loss analysis|product roadmaps?|product portfolio",
    ),
    (
        "Growth and experimentation",
        (
            "growth analyst",
            "product growth",
            "growth manager",
            "experimentation",
            "conversion rate optimization",
        ),
        r"growth (?:analyst|manager|lead|specialist|strategy|marketing|product)|product growth|"
        r"(?:manager|analyst|lead) growth|experimentation|conversion (?:rate )?optimi[sz]ation",
        r"A[/ -]B test\w*|split test\w*|multivariate test\w*|(?:run|design|launch|analyze|conduct)\w* (?:\w+ ){0,3}experiments?|"
        r"(?:conversion|activation|retention) funnels?|funnel analysis|conversion rate optimi[sz]ation",
    ),
    (
        "Payments and fintech products",
        (
            "payments analyst",
            "payments product",
            "fintech analyst",
            "digital payments",
            "payment operations",
        ),
        r"payments?|fintech|merchant services|transaction processing|(?:card|banking|checkout) products?",
        r"payment (?:flows?|gateways?|integrations?|APIs?|rails?|processing platform)|merchant onboarding|"
        r"checkout (?:flows?|experience|conversion)|transaction processing|settlement workflows?|digital wallets?|"
        r"product (?:requirements|roadmaps?)|user stories|acceptance criteria|(?:payment|product) features?",
    ),
    (
        "Product marketing and positioning",
        ("product marketing", "product positioning", "go to market"),
        r"product (?:market(?:ing|er)|positioning|messaging)|go to market|gtm (?:analyst|manager|specialist|strategy)",
        r"positioning|product messaging|messaging (?:strategy|frameworks?)|value propositions?|"
        r"go.to.market (?:plans?|strateg\w+)|launch (?:messaging|plans?|campaigns?)|sales enablement",
    ),
    (
        "Product enablement and adoption",
        (
            "product enablement",
            "product adoption",
            "product education",
            "digital adoption",
            "customer enablement",
        ),
        r"(?:product|digital|platform|software|customer|client) (?:adoption|enablement|education|training|onboarding)|"
        r"(?:enablement|adoption) (?:manager|specialist|lead|consultant)",
        r"(?:product|feature|platform|software) (?:adoption|demos?|demonstrations?|training|education|usage|documentation)|"
        r"training (?:materials?|content)|onboarding (?:journeys?|programs?|workflows?)|user guides?|in.app (?:guidance|tutorials?)",
    ),
    (
        "Digital experience and customer journey",
        ("digital experience", "customer journey", "user journey", "digital optimization"),
        r"(?:digital|web|online) (?:customer |user )?(?:experience|journey|optimi[sz]ation)|"
        r"(?:customer|user|client) journeys?|journey (?:owner|manager|analyst|strategist)",
        r"journey (?:maps?|mapping|analytics|refinements?|optimi[sz]ation)|funnel activation|usability test\w*|user research|"
        r"customer pain points?|conversion (?:analysis|rates?|funnels?)|A[/ -]B test\w*|digital touchpoints?",
    ),
    (
        "Product implementation and integration",
        (
            "product implementation",
            "product integration",
            "implementation consultant",
            "integration analyst",
            "API integration",
            "technical onboarding",
        ),
        r"(?:product|API|platform|software|technical|customer|enterprise|client|partner) (?:integrations?|implementation|onboarding)|"
        r"(?:integration|implementation|onboarding)s? (?:consultant|specialist|analyst|manager|lead|coordinator)",
        r"API (?:integrations?|configuration|documentation|testing)|integrat\w* (?:\w+ ){0,3}APIs?|"
        r"(?:customer|enterprise|client|merchant|partner) onboarding|requirements gathering|"
        r"data mapping|go.live|implementation plans?|user acceptance test\w*|UAT|solution configuration",
    ),
    (
        "Pricing and monetization",
        ("pricing analyst", "pricing strategy", "monetization", "pricing and packaging"),
        r"pricing|moneti[sz]ation|subscription (?:analyst|strategy|manager)",
        r"pricing (?:models?|tiers?|plans?|experiments?|strateg\w*|research|analysis|(?:and|&) packaging)|"
        r"subscription (?:tiers?|models?|plans?|pricing)|willingness to pay|price elasticity|usage.based pricing|"
        r"competit\w+ pricing|moneti[sz]ation strateg\w*",
    ),
    (
        "Product business analysis and UAT",
        ("product business analyst", "UAT analyst", "user acceptance testing", "product analyst"),
        r"product (?:business |systems? )?analyst|business (?:systems? |process )?analyst|"
        r"UAT|user acceptance test(?:er|ing)|(?:requirements|functional) analyst",
        r"acceptance criteria|user stories|product requirements|requirements? (?:workshops?|gathering|elicitation|lifecycle)|"
        r"user acceptance test\w*|UAT|test scenarios|business requirements documents?",
    ),
)
TRACK_RULES = tuple(
    (name, re.compile(r"\b(?:" + title + r")\b", re.I), re.compile(r"\b(?:" + duty + r")\b", re.I))
    for name, _, title, duty in TRACKS
)
QUERIES = (
    "product manager",
    "product owner",
    "associate product manager",
    "product lead",
    "technical product manager",
    "digital product manager",
    "growth product manager",
    "payments product manager",
    "SaaS product manager",
    "product manager integrations",
    "product manager fintech",
    "product specialist",
    *(term for _, terms, _, _ in TRACKS for term in terms),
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
    r"\b(?:project manager|program manager|marketing product|brand manager|"
    r"product design(?:er)?|product support|sales manager|manufacturing|hardware engineer|"
    r"product management intern|recruiter)\b",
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
SPECIALTY = re.compile(r"\b(?:product marketing|scrum ?master)\b", re.I)
UNRELATED = re.compile(
    r"\b(?:engineer|developer|architect|recruiter|account executive|sales (?:representative|consultant|associate|executive)|"
    r"intern(?:ship)?|warehouse|driver|merchandiser|insurance agent|collections agent|"
    r"medical billing|payment poster|accounts payable|construction|supply chain)\b",
    re.I,
)
CLOSED = re.compile(
    r"\b(?:no longer accepting applications|this (?:job|position|role|posting|opening) (?:has (?:expired|been (?:closed|filled))|is (?:now )?(?:closed|no longer (?:available|open)))|position has been filled|applications (?:have )?closed)\b",
    re.I,
)
REGIONS = ("North Carolina", "US remote")
PLATFORM = re.compile(
    r"\b(?:AI(?:.native)? (?:\w+ )?platforms?|cloud platforms?|B2B platforms?|"
    r"SaaS|web apps?|digital products?|enterprise applications?|subscription software|"
    r"software development|product engineering|web analytics|development teams?)\b",
    re.I,
)
GENERAL_ANALYST = re.compile(
    r"\b(?:business (?:systems? |process )?analyst|requirements analyst|functional analyst)\b", re.I
)
PRODUCT_WORK = re.compile(
    r"\b(?:products? (?:team|managers?|owners?|development|requirements|features?|roadmaps?)|"
    r"backlogs?|user stories|acceptance criteria|user acceptance test\w*|UAT|engineering team|"
    r"software development|SDLC|feature releases?)\b",
    re.I,
)


def _titles(title):
    clean = re.sub(r"[\W_]+", " ", title or "").strip()
    if not clean or BLOCK.search(clean):
        return False, False, []
    specialty = SPECIALTY.search(clean)
    core = not specialty and bool(CORE.search(clean))
    adjacent = not specialty and bool(ADJACENT.search(clean))
    tracks = (
        []
        if UNRELATED.search(clean)
        else [(name, duty) for name, pattern, duty in TRACK_RULES if pattern.search(clean)]
    )
    return core, adjacent, tracks


def candidate(title, scope=None):
    core, adjacent, tracks = _titles(title)
    return bool(core or adjacent or (tracks and (scope is None or scope in REGIONS)))


def assess(title, body, scope=None):
    core, adjacent, tracks = _titles(title)
    if not (core or adjacent or tracks) or not body or RESTRICTED.search(body):
        return
    digital = DIGITAL.search(title + " " + body)
    if not digital and not (tracks and PLATFORM.search(body)):
        return
    duties = [name for name, rule in DUTIES.items() if rule.search(body)]
    themes = [name for name, rule in THEMES.items() if rule.search(body)]
    if core and not duties and LIFECYCLE.search(body):
        duties.append("Product discovery or delivery")
    # Preserve existing reviews for replay. New pathways must independently
    # establish both a specialty and work in that specialty in the description.
    extra = {}
    if not (digital and ((core and duties) or (adjacent and len(duties) >= 2 and themes))):
        if scope is not None and scope not in REGIONS:
            return
        if not tracks or body.rstrip().endswith(("...", "…")) or CLOSED.search(body):
            return
        if (
            GENERAL_ANALYST.search(title)
            and not re.search(
                r"\b(?:product|UAT|payments?|fintech|transaction processing)\b", title, re.I
            )
            and not PRODUCT_WORK.search(body)
        ):
            return
        evidence = {name: m.group() for name, duty in tracks if (m := duty.search(body))}
        if not evidence:
            return
        extra = dict(track_evidence=evidence)
        if not duties:
            duties.append(next(iter(evidence)))
    stretch = bool(
        SENIOR.search(title) or (extra and re.search(r"\b(?:senior|sr|lead|iii|iv)\b", title, re.I))
    )
    strong = not extra and core and len(duties) >= 2 and len(themes) >= 2
    return dict(
        tier="Check seniority" if stretch else "Priority" if strong else "Related",
        duties=duties,
        themes=themes,
        core=core,
        **extra,
        check="Confirm level, industry requirements, work authorization, hiring state, commute and attendance.",
    )
