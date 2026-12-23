"""Offline evidence extraction from the client, analyst and product research passes.

Patterns find mentions. Only saved reviews constitute a candidate assessment.
"""

import re
import html
import unicodedata
import collections
import role_scope
import product

# Client, implementation and business analysis titles
names = {
    "CS": "Customer and client success",
    "AM": "Account management",
    "BA": "Business analysis",
    "IM": "Implementation and onboarding",
    "SC": "Solutions and product consulting",
    "TA": "Technical account and success",
    "FC": "Functional and application consulting",
    "ED": "Engagement and delivery",
    "PS": "Partner success",
    "AE": "Adoption and enablement",
    "OP": "Customer and product operations",
    "CO": "Customer outcomes",
    "PR": "Product success",
}


def client_norm(s):
    return re.sub(
        "[^a-z0-9]+",
        " ",
        unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower(),
    ).strip()


def test(r, s):
    return bool(re.search(r, s, flags=re.I))


def assign(t):
    t = client_norm(t)
    if test(
        r"\b(talent (?:pool|network|pipeline|community)|future opportunit\w+|general application|career opportunities|express your interest|expression of interest|training (?:and )?placement|join our|open application|talent acquisition|customer success (?:recruiter|software engineer)|recruiter for|apprenticeship program)\b",
        t,
    ):
        return ""
    if test(
        r"\b(?:people|human resources|hr|employee|employees|driver|staffing|hiring|caregiver|patient|nurse|talent acquisition|contractor|recruiting|candidate|provider|new hire)(?: \w+){0,3} onboarding\b|\bonboarding (?:recruiter|nurse|caregiver|employees|drivers|new hires)\b|\b(?:community|philanthropy|event|student|member|donor|employee|people|patient|voter|advocacy|public|alumni|social media|workforce|volunteer|civic|employee relations|brand|creator|influencer|talent|audience|political)(?: \w+){0,2} engagement (?:manager|lead|director)\b|\b(?:partner account executive|technical account executive|general expressions|pool of candidates|talent network)\b",
        t,
    ):
        return ""
    # Specific account and success roles precede broader wording.
    for k, r in client_rules:
        if r.search(t):
            return k
    return ""


client_rules = [
    (k, re.compile(r"\b(?:" + p + r")\b"))
    for k, p in [
        (
            "OP",
            r"(?:client|customer|product) (?:success |experience |service |support )?(?:business )?(?:ops|operations?)|(?:ops|operations?) (?:manager |analyst )?(?:customer success|product operations)",
        ),
        (
            "PS",
            r"(?:channel |strategic )?partner (?:success|account|enablement|engagement|relationship|experience)|channel account (?:manager|management)|(?:account manager|success manager) (?:channel )?partners",
        ),
        (
            "TA",
            r"technical (?:customer |client |strategic )?(?:accounts? (?:manager|management|lead|executive|specialist|director)|(?:customer |client )?success)|(?:customer|client) success (?:technical|engineer|architect|solutions architect)|(?:customer|client) success manager technical|manager technical accounts?",
        ),
        ("PR", r"product success"),
        (
            "CO",
            r"(?:customer|client) (?:outcomes?|value(?: realization)?)|value (?:consultant|consulting|realization consultant)",
        ),
        (
            "AE",
            r"(?:customer|client|product|customer success|client success) (?:adoption|education|enablement|training|engagement manager)|(?:adoption|enablement) (?:consultant|manager|lead|specialist) (?:customer|client|product)",
        ),
        (
            "BA",
            r"business (?:(?:systems?|process(?:es)?|solutions?|requirements?|applications?(?: systems?)?|analysis|transformation|rules|technical|functional|sys|systems? (?:and )?(?:process|data|analytics|functional)|quality|operations systems) )?analysts?|analyst business (?:analysis|systems?|process)|business analysis",
        ),
        (
            "FC",
            r"(?:functional|applications?|business solutions?|managed services|techno functional|functional implementation) (?:consultant|consulting|consultants)|consultant (?:functional|applications?|managed services)",
        ),
        (
            "IM",
            r"(?:client|customer|merchant|vendor|partner|technical|software|product|platform|payments?|treasury|banking|saas) (?:implementation|onboarding|on boarding)|(?:implementation|onboarding|on boarding|provisioning) (?:project |program |services? |delivery |support |solutions? |success |account |team |and onboarding |onboarding |and training |training |operations |business |product |technical )?(?:consultants?|consulting|specialist|analyst|advisor|manager|coordinator|lead|director|partner|associate|representative|strategist|management|professional)|(?:director|manager|lead|consultant|specialist|head|coordinator|vp) (?:of |client |customer )?(?:implementations?|onboarding)|treasury fulfillment",
        ),
        (
            "SC",
            r"(?:(?:customer |client |product |technical |business )?solutions?|products?|professional services) (?:consultant|consulting|consultants|associate|advisor)|consultant (?:solutions?|professional services)|(?:client|customer) solutions? (?:consultant|manager|associate|specialist)",
        ),
        (
            "ED",
            r"(?:(?:client |customer |services? |strategic |professional services |technical )?engagement (?:manager|lead|director|management)|(?:customer|client|professional services) delivery (?:lead|manager|director))",
        ),
        (
            "CS",
            r"(?:client|customer) success|customer experience manager|client services associate|customer retention manager",
        ),
        (
            "AM",
            r"accounts? (?:manager|management|managers)|(?:manager|director|head) (?:of )?(?:strategic |enterprise |key |national |client |customer |commercial |major |named )?accounts|(?:client|customer) relationship manager",
        ),
    ]
]


# Product and adjacent job families
def trim(s):
    return " ".join(html.unescape(str(s or "")).replace("\u200b", "").strip().split())


def norm(s):
    return re.sub(r"[\W_]+", " ", trim(s).lower()).strip()


def rx(s):
    return re.compile(r"\b(?:" + s + r")\b", re.I)


def patterns(s):
    return [(f, rx(x)) for f, x in s]


families = patterns(
    [
        (
            "Scrum & Agile",
            r"scrum\w*|agile (?:coach|facilitator|delivery|lead|manager|project|program|team|specialist|practitioner|transformation|analyst)|release train (?:engineer|lead)|kanban (?:lead|coach)",
        ),
        (
            "Product owners",
            r"product (?:line |area |business |platform |domain |data |technical |experience |solution |digital |capability |service )?(?:owner\w*|ownership)|owner (?:of )?(?:digital )?products?|feature owner|backlog owner|digital (?:journey |experience )?owner|journey owner|platform owner|business product lead",
        ),
        (
            "Product analysis",
            r"product (?:\w+ ){0,3}(?:analysts?|analysis|analytics|insights?|data scien\w*|intelligence|metrics|experimentation)|(?:analyst|analytics|insights?|data scientist) (?:\w+ ){0,2}products?|analyst product|product (?:business|systems) analyst",
        ),
        (
            "Product operations",
            r"product (?:\w+ ){0,2}(?:ops|operations|program|project|delivery|portfolio|lifecycle|release|agility|enablement|implementation|governance)|(?:ops|operations|program manager|delivery manager) (?:\w+ ){0,2}product",
        ),
        (
            "Growth & strategy",
            r"product (?:\w+ ){0,1}(?:market\w*|strategy|strategist|growth|monetization|pricing|go to market|commercialization|adoption|positioning)|(?:pricing|marketing|strategy|growth|commercialization|gtm) (?:\w+ ){0,1}products?|growth product manager|product gtm",
        ),
        (
            "Research & design",
            r"product (?:ux |user |experience |content )?(?:design\w*|research\w*)|(?:design\w*|research\w*) (?:\w+ ){0,2}product|ux research\w*|user research\w*",
        ),
        (
            "Product management",
            r"products? (?:\w+ ){0,3}(?:mgr|manager\w*|management|lead|leader|head|executive|director|managment)|(?:manager|mgr|director|head|lead|vp|president|officer|associate|specialist|chief) (?:\w+ ){0,3}products?$|head of product|chief product officer|(?:growth|digital|payments|platform|technical) pm|associate product|group product|vp product",
        ),
        (
            "Product specialists",
            r"product (?:\w+ ){0,2}(?:specialist|consultant|solutions?|support|expert|coordinator|advisor|associate|trainer|architect|liaison|strategist|evangelist|technologist|integrations?|success|administrator|advocate|development|experience)|solutions? (?:consultant|specialist) product",
        ),
    ]
)
duty = [
    rx(t)
    for t in [
        r"product (?:owner|manager|management|vision|team|squad|development|roadmap|strategy|lifecycle|features?|requirements|discovery|backlog)",
        r"backlog|user stories|acceptance criteria",
        r"product analytics|conversion (?:metrics|funnels?)|a/b test\w*|experimentation|funnel analysis|product metrics|product adoption",
        r"product discovery|user research|customer interviews|usability test\w*|feature priorit\w*",
        r"scrum|sprint planning|retrospectives?|scrum ceremonies",
        r"product launch\w*|go.to.market|market research|product positioning|product pricing",
        r"roadmaps?|feature releases?|product delivery|product enhancements?",
    ]
]
dig = rx(
    r"digital|software|saas|agile|fintech|payments?|banking|mobile app\w*|e.commerce|b2b platform|POS|API[s]?|product analytics|product management|user experience|go.to.market|online|cloud|SaaS|dev teams?|ux|scrum|web|subscription|data platform|technology|A/B tests?|backlog"
)
omit = rx(
    r"production worker|retail sales|warehouse|brand ambassador|merchandis\w*|stock(?:er|ing)|cashier|manufacturing technician|machine operator|assembler|product demonstrator|product tester|product inspector|product photographer|sales associate|sales representative|product pack\w*|product handler|product sampler|beauty advisor|driver|assembler|quality inspector|parts counter|product ambassador|material handler|product cleaner|product promoter|field sales|product demonstrat\w*|product model|product reviewer|product evaluator|product audit\w*|product builder|product sorter|product mover|product picker|grocery|meat cutter|line cook|product finisher|product technician|product test technician|room attendant|warehouse|product specialist sales|sales product specialist"
)
hard = rx(
    r"devops|site reliability|software engineer|mechanical engineer|product security engineer|electrical engineer|product engineer|test engineer|product development engineer|manufacturing engineer|software developer|firmware|product safety|product quality (?:engineer|inspector)|general labor|product test engineer"
)
phys = rx(
    r"product liability|fresh food|apparel|footwear|industrial design|product compliance|product safety|product steward\w*|product quality|fashion design|product cost|product testing|beverage|pharma\w*|product inspection|product distribution|animal health|cosmetic\w*|machin\w* operator|retail store"
)


def classify(x):
    t = norm(x["title"])
    b = x["description"]
    if not t or len(b) < 500 or len(b.split()) < 78 or b.endswith(("...", "…")):
        return ""
    if (
        omit.search(t)
        or hard.search(t)
        and not rx("scrum master|product owner|product manager|product analyst").search(t)
    ):
        return ""
    if re.search(
        r"\b(?:scrum|agile|product|products|release train|feature owner|journey owner|platform owner|digital owner|backlog owner|ux research|user research)\w*\b",
        t,
    ):
        for f, r in families:
            if r.search(t):
                if f in ["Scrum & Agile", "Product owners", "Product analysis"]:
                    return f
                if phys.search(t) and not rx("software|digital|online|SaaS|e commerce").search(t):
                    return ""
                if f == "Research & design" and not rx(
                    "ux|ui|software|digital|design system|usability|figma|user research|interface|product discovery|user experience"
                ).search(t + " " + b):
                    return ""
                if f == "Product specialists" and not dig.search(t + " " + b):
                    return ""
                return f
    if x["category"] == "Product management" and "product" in t:
        return "Product management"
    if not rx(
        r"products?|analyst|business analysis|digital|delivery|project manager|program manager|monetization|experience owner|platform|growth|go to market|experimentation|agile|pricing strategy|(?:a|d)?pm|solution owner"
    ).search(t):
        return ""
    hits = [bool(r.search(b)) for r in duty]
    n = sum(hits)
    if not dig.search(t + " " + b):
        return ""
    if "product" in t and n >= 2:
        if rx(
            "engineer|architect|developer|counsel|attorney|legal|recruiter|sales|account executive|finance manager"
        ).search(t):
            return ""
        return "Product specialists"
    if (hits[0] and n >= 3 or hits[1] and hits[4] and hits[6]) and rx(
        "analyst|business analysis|systems analysis|product consultant|functional consultant"
    ).search(t):
        return "Business analysis"
    if (hits[0] and n >= 2 or n >= 3) and rx(
        "delivery|program manager|agile|release manager|project manager|platform manager|solution owner"
    ).search(t):
        return "Product operations"
    if (
        n >= 2
        and (hits[2] or hits[5])
        and rx(
            "growth|monetization|experimentation|pricing|go to market|digital analyst|insights"
        ).search(t)
    ):
        return "Growth & strategy"
    if n >= 3 and hits[0] and rx("apm|pm|digital manager|digital strategist|pdm").search(t):
        return "Product management"
    return ""


# Education, certifications and experience
qualifications = []


def rule(group, topic, definition, regex):
    qualifications.append((group, topic, definition, re.compile(regex, re.I)))


bachelor = r"\b(?:bachelor(?:['’]?s)?|baccalaureate|four[- ]year (?:college|university)|4[- ]year (?:college|university)|undergraduate degree|BS/(?:BA|MS)|BA or BS|B\.S\. in)\b"
master = r"(?<!scrum )\b(?:master(?:['’]?s)(?:\s+degree|\s+preferred|\s+a plus|\s+in\b|\s*\)|\s*,)|master degree|master of (?:science|arts)|MBA|M\.B\.A\b|BS/MS)"
rule(
    "Education",
    "Bachelor’s level",
    "Explicit bachelor, baccalaureate, four-year college or university, undergraduate degree, or specific B.S. language. Standalone BA is ambiguous and excluded.",
    bachelor,
)
rule(
    "Education",
    "Master’s level or MBA",
    "Explicit master’s, masters degree, MBA, or BS/MS. Excludes Scrum Master and master data.",
    master,
)
rule(
    "Education",
    "Equivalent experience language",
    "Explicit reference to experience as an equivalent, replacement, or alternative. The substitution may concern degrees, training or another qualification.",
    r"\b(?:equivalent (?:combination of (?:education|training) and )?(?:(?:professional|practical|relevant|work|industry|related|additional|hands.on|direct|job|technical) ){0,3}experience|experience (?:in lieu of|may (?:be substituted for|substitute for)|as a substitute for)|in lieu of (?:an? |the )?(?:degree|bachelor|education)|education (?:and|or) experience (?:may be )?(?:substitut\w*|considered))\b",
)
certs = {
    "CBAP": r"CBAP|Certified Business Analysis Professional",
    "PMI-PBA": r"PMI[–—‑‐\s-]*PBA|PMI Professional in Business Analysis",
    "CCBA": r"CCBA|Certification of Capability in Business Analysis",
    "ECBA": r"ECBA|Entry Certificate in Business Analysis",
    "IIBA": r"IIBA|International Institute of Business Analysis",
}
certall = r"\b(?:" + "|".join(certs.values()) + r")\b"
rule(
    "Certification",
    "CBAP, PMI-PBA, CCBA, ECBA or IIBA",
    "Any named term in this group, including expanded names. IIBA is an institute. A posting with several terms counts once.",
    certall,
)
for name, p in certs.items():
    rule(
        "Certification",
        name,
        "Mentions the name or abbreviation. "
        + (
            "IIBA is an institute, not a credential."
            if name == "IIBA"
            else "May be preferred, mandatory, an example or an alternative."
        ),
        r"\b(?:" + p + r")\b",
    )
rule(
    "Certification",
    "PMP",
    "Mentions PMP or Project Management Professional.",
    r"\b(?:PMP|Project Management Professional)\b",
)
csm = r"\b(?:Certified Scrum ?Master|CSM)\b"
cspo = r"\b(?:Certified Scrum Product Owner|CSPO)\b"
rule(
    "Certification",
    "CSM or CSPO",
    "Certified ScrumMaster or Certified Scrum Product Owner, including acronyms. Excludes three ServiceNow CSM references checked in context.",
    csm + "|" + cspo,
)
rule(
    "Certification",
    "CSM",
    "Certified ScrumMaster or CSM in a certification context. Excludes three ServiceNow CSM references.",
    csm,
)
rule("Certification", "CSPO", "Certified Scrum Product Owner or CSPO.", cspo)

words = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
num = r"(?:[0-9]{1,2}|" + "|".join(words) + r")"
tok = r"(?:" + num + r"(?:\s*\(\d{1,2}\))?)"
exp_pattern = (
    r"(?<![A-Za-z0-9])(?:o(?=\d))?(?P<qty>"
    + tok
    + r")(?:\s*[-–—‑‐]\s*"
    + tok
    + r"|\s+to\s+"
    + tok
    + r")?(?:\s*(?:\+|plus\b|or more\b|or(?=\s+years? of experience)))?\s*(?:years?|yrs?)\b"
)
exp_re = re.compile(exp_pattern, re.I)


def experience(s):
    for m in exp_re.finditer(s):
        before = s[max(0, m.start() - 32) : m.start()].lower()
        after = s[m.end() : m.end() + 125].lower()
        if re.match(
            r"\s*(?:in a row|term|college|university|plan\b|of (?:us residency|service\b|business operations history)|thereafter|of age|ago\b|we have earned|,?\s*we.ve built)",
            after,
        ):
            continue
        qty = m.group("qty").lower().split("(")[0].strip()
        years = int(qty) if qty.isdigit() else words.index(qty)
        if re.search(
            r"(?:average,?|growth partner with|place to work for|the (?:last|past)|substitutes for)\s*$",
            before,
        ):
            continue
        if re.match(r"\s*over the past", after):
            continue
        if (
            years > 20
            or re.search(r"(?:for over|over|more than)\s*$", before)
            and re.match(r"[,;.]", after)
        ):
            continue
        if not (
            re.search(
                r"experience|working|leading|supporting|performing|managing|responsibility|serving|consulting|implementation|delivery",
                after[:105],
            )
            or re.search(
                r"^\s*(?:as (?:an? |the )?|in (?:an? |the )?|of )(?:[a-z ]{0,12})?(?:bsa|qa automation|business|hr technology|account management|workforce|salesforce|data/business|oracle|servicenow|software|technical|sap)",
                after,
            )
            or re.search(r"experience\b[\s:•-]{0,12}$|experience\s+required:\s*$", before)
        ):
            continue
        yield m, years


# Skill mentions
intake = r"(?:gather(?:s|ing|ed)?|elicit(?:s|ing|ed|ation)?|collect(?:s|ing|ed|ion)?|captur(?:e|es|ing|ed))"
gather = rf"(?:{intake}|defin(?:e|es|ing|ed)|document(?:s|ing|ed)?|analy[sz](?:e|es|ed|ing)|validat(?:e|es|ed|ing)|clarif(?:y|ies|ied|ying)|translat(?:e|es|ed|ing)|manag(?:e|es|ed|ing)|prioriti[sz](?:e|es|ed|ing)|review(?:s|ing|ed)?)"
nouns = r"(?:analysis|analyses|management|validation|translation|documentation|definition|clarification|prioritization)"


def req(p):
    pair = rf"(?:{p}\b[^.!?\n;:]{{0,54}}\brequirements?|requirements?\s+{p})"
    if p == gather:
        return rf"(?:{pair}|requirements?\s+{nouns}|{nouns}\s+of\s+(?:the\s+)?(?:[\w-]+\s+){{0,3}}requirements?)"
    return pair


topics = {
    "Work": [
        ("Stakeholders", r"stake[- ]?holders?", "Stakeholder or stakeholders"),
        (
            "Business requirements",
            r"business\s+(?:and\s+(?:functional|technical)\s+)?requirements?",
            "Business requirement(s), including business and functional or technical requirements",
        ),
        (
            "Requirements activities",
            req(gather),
            "Gathering, eliciting, collecting, capturing, defining, documenting, analyzing, validating, clarifying, translating, managing, prioritizing or reviewing requirements within a short clause",
        ),
        (
            "Requirements gathering",
            req(intake),
            "Gathering, eliciting, collecting or capturing requirements within a short clause",
        ),
        (
            "Process mapping or modeling",
            r"(?:(?:process(?:es)?|work[- ]?flows?)\s+(?:flow(?:s|charts?)?|maps?|mapping|models?|model[l]?ing|diagrams?|chart(?:s|ing)?)|(?:map|mapping|mapped|model|model[l]?ing|diagram|diagramming)\s+(?:(?:current|future)(?:[- ]state)?\s+|existing\s+|business\s+|operational\s+|end-to-end\s+){0,3}(?:process(?:es)?|work[- ]?flows?)|BPMN|swim[- ]?lanes?)",
            "Process or workflow maps, flows, diagrams, modeling, swimlanes or BPMN",
        ),
        (
            "Process improvement",
            r"(?:process(?:es)?\s+(?:improvements?|optimization|redesign|re[- ]?engineering)|(?:improv\w*|optimi[sz]\w*|redesign\w*|streamlin\w*)\s+(?:(?:business|existing|current|operational|internal|core)\s+){0,3}(?:process(?:es)?|workflows?))",
            "Explicit process improvement, optimization, redesign or related workflow improvement phrasing",
        ),
        (
            "Current and future states",
            r"(?:(?:current[- ]state|as[- ]is)\b[^.!?\n]{0,110}\b(?:future[- ]state|target[- ]state|to[- ]be(?!\s+(?:able|successful|required)))|current\s*(?:/|and|&|to)\s*(?:future|target)[- ]state)",
            "Paired current and future state terms, including as-is and to-be",
        ),
        ("Gap analysis", r"(?:fit[- /])?gap[- ]analys(?:is|es)", "Gap analysis or analyses"),
        (
            "Data analysis",
            r"data analys(?:is|es)|analy[sz](?:e|ing|ed)\s+(?:\w+\s+){0,3}data",
            "Data analysis or analyzing data",
        ),
        (
            "Data validation",
            r"data validation|validat(?:e|ing|ed)\s+(?:\w+\s+){0,3}data",
            "Data validation or validating data",
        ),
        (
            "User acceptance testing",
            r"u\.?a\.?t|user[- ]acceptance[- ]test(?:ing|s)?",
            "UAT or user acceptance test(s) or testing",
        ),
        (
            "Reconciliation",
            r"reconcil(?:e|ing|ed|iation|iations)",
            "Reconcile or reconciliation, any context",
        ),
    ],
    "Deliverable": [
        (
            "Functional requirements or specifications",
            r"functional\s+(?:requirements?|spec(?:ification)?s?)|functional\s+(?:and|&|/)\s+(?:non[- ]?functional|technical)\s+(?:requirements?|spec(?:ification)?s?)",
            "Functional requirements, functional specs or functional specifications",
        ),
        ("User stories", r"user[- ]stor(?:y|ies)", "User story or user stories"),
        ("Acceptance criteria", r"acceptance\s+criteria", "Acceptance criteria"),
        ("Use cases", r"use[- ]cases?", "Use case or use cases"),
        (
            "Test plans, cases, scenarios or scripts",
            r"(?:test|testing|UAT)\s+(?:plans?|cases?|scenarios?|scripts?)",
            "Explicit test plans, cases, scenarios or scripts including UAT variants",
        ),
        ("Business rules", r"business\s+rules?", "Business rule or rules"),
        (
            "Business requirements documents",
            r"BRDs?|business\s+requirements?\s+documents?",
            "BRD, BRDs or business requirements document(s)",
        ),
        (
            "Functional requirements documents",
            r"FRDs?|functional\s+requirements?\s+documents?",
            "FRD, FRDs or functional requirements document(s)",
        ),
        (
            "Traceability matrix",
            r"RTMs?|traceability\s+matri(?:x|ces)",
            "RTM, RTMs or traceability matrix or matrices",
        ),
        ("Dashboards", r"dashboards?", "Dashboard or dashboards"),
        ("KPIs", r"KPIs?|key performance indicators?", "KPI or key performance indicator(s)"),
    ],
    "Method": [
        (
            "Agile",
            r"agile(?!\s+(?:thinker|employee|and reliable talent)|,\s+outcome-focused)",
            "Agile excluding generic uses such as agile thinker or agile employee",
        ),
        ("Scrum", r"scrum(?:masters?)?", "Scrum or ScrumMaster"),
        ("Waterfall", r"waterfall", "Waterfall"),
        ("Kanban", r"kanban", "Kanban"),
        (
            "SDLC",
            r"SDLC|(?:software|systems?) development life[- ]?cycle",
            "SDLC, software or systems development life cycle",
        ),
        ("Backlog", r"backlogs?", "Backlog or backlogs"),
        ("Sprint planning", r"sprint planning", "Sprint planning"),
    ],
    "Tools and technologies": [
        (
            "SQL",
            r"SQL|structured query language",
            "SQL including SQL Server or Structured Query Language",
        ),
        ("Excel", r"(?-i:Excel|EXCEL)(?!\s+(?:in|at)\b)", "Excel or EXCEL excluding verbal uses"),
        ("Power BI", r"power[- ]?bi", "Power BI, PowerBI or Power-BI"),
        ("Tableau", r"tableau", "Tableau"),
        ("Jira", r"jira", "Jira"),
        ("Confluence", r"confluence", "Confluence"),
        ("Visio", r"visio", "Visio"),
        ("Lucidchart", r"lucid[- ]?chart", "Lucidchart"),
        ("Salesforce", r"salesforce", "Salesforce"),
        ("Azure DevOps", r"azure\s+devops", "Azure DevOps"),
        ("Python", r"python", "Python"),
        (
            "APIs",
            r"APIs?|application programming interfaces?",
            "API or application programming interface(s)",
        ),
        ("PowerPoint", r"power[- ]?point", "PowerPoint"),
        ("BPMN", r"BPMN", "Business Process Model and Notation acronym"),
        ("Figma", r"figma", "Figma"),
        ("Miro", r"miro", "Miro"),
        ("Looker Studio", r"looker studio", "Looker Studio"),
    ],
}

# Source passages for review
headP = r"(?:Additional [Pp]referred|[Pp]referred|[Nn]ice[ -]to[ -][Hh]ave[s]?|[Dd]esired|[Bb]onus [Pp]oints|[Ww]hat [Ss]ets [Yy]ou [Aa]part|[Ii]t [Ww]ould [Bb]e [Gg]reat)"
headQ = r"(?:Minimum|Basic|Required|Mandatory|Education and|Necessary|Key|Professional|Other|Technical|Job|Essential|Primary|Core|Your)? ?(?:[Qq]ualifications|[Rr]equirements|[Rr]esponsibilities|[Dd]uties|[Ss]kills|[Ee]xperience [Rr]equired|[Ee]ducation [Aa]nd [Ee]xperience)|Must [Hh]ave|What [Yy]ou|What [Ww]e|Who [Yy]ou|About [Yy]ou|About [Tt]he [Rr]ole"
verbs = r"(?:(?:Lead|Support|Gather|Develop|Analyze|Participate|Serve|Conduct|Deliver|Partner|Work|Perform|Manage|Translate|Identify|Collaborate|Research|Mentor|Elicit|Define|Prepare|Document|Ensure|Write|Understand|Create|Evaluate|Build|Implement|Drive|Design|Provide|Facilitate|Maintain|Assist|Act|Review|Present|Oversee|Own|Coordinate|Monitor|Report|Validate|Interface|Recommend|Help|Collect|Resolve|Track|Test|Communicate|Liaise|Engage|Capture|Guide|Execute|Assess|Analyze|Contribute|Plan|Gather)(?:s|ing)?\b)"
qword = r"(?:(?:Strong|Prior|Proven|Hands.on|Solid|Working|Practical|Technical|Extensive|Demonstrated|Preferred|Relevant|Professional|Advanced|Proficient|Bachelor[’\'s]*|Master[’\'s]*|Experience|Ability|Understanding|Knowledge|Expertise|Familiarity|Proficiency|Excellent|Background|Minimum|Required|Deep|Must|Certification|Certified|Exceptional|Previous|Skilled|At least|High degree|[1-9]\d?(?:\+|[-–]\d+)? (?:years?|yrs?))\b)"
pref = r"prefer(?:ably|red|ence|able)|\bideally\b|\bdesired\b(?! (?:outcomes?|state|results?|end|functionality|effect|goals?))|\bnice[ -]to[ -]haves?|\bbonus points?|\ba (?:\w+ )?plus\b|is a bonus|is an? (?:advantage|asset)|highly valued|would be (?:a|beneficial|great)|\boptional\b|\bnot (?:a )?(?:hard )?required?\b|desirable|added advantage|good to have|extra credit"
flex = r"(?:or (?:an? )?(?:equivalent|similar (?:tools?|systems?|platforms?)|comparable)|in lieu|will (?:also )?consider|may (?:be )?substitut|no (?:prior )?experience|not (?:a )?(?:prerequisite|requirement)|can (?:be )?substitut)"
junk = r"compensation|\b401[k(]|\bEEO\b|equal (?:employment|opportunity)|reasonable accommodation|race,|salary|pay range|benefits package|paid time|discrimination|health (?:and|&) wellness|\bbonus plan|fraud|protected veteran|application process|retirement|privacy|employment (?:opportunity|decisions)|background check|recruitment|job alerts?|\.com\b|on the basis|click here|is committed to|\$[1-9]|\bEOE\b|an inclusive|applying (?:to|for)|compensated"
exp = r"\b(?:experienc\w*|required|knowledge|skills?|ability|proficien\w+|familiarity|certif\w*|qualifications|background|strong|understanding|must|expert\w*|fluency|exposure|demonstrated|hands.on|proven)\b"
known = r"\b(?:[A-Z]{2,9}[\w\-/.]*|Salesforce|health\w*|medical|software|analytics|workday|insurance|Power ?BI|Tableau|Excel|Oracle|claims|Medicare|banking|financial|pharma\w*|bank|Agile|data|technical|system\w*|integration|security|testing|user stor\w*|vendor\w*|procurement|business (?:process\w*|requirements)|Jira|Azure|market\w*|compliance|product\w*|ServiceNow|supply chain|cyber\w*|analysis|Scrum|billing|contract\w*|customer|project management|Microsoft|cloud|process\w*)\b"
splitter = re.compile(
    r"(?<=[.!?])\s+(?=[A-Z0-9•●*✓▪■-])|\s+(?=[•●✓▪■◆➢–]|[-*] )|(?<=[a-z)0-9])\s+(?=(?:"
    + headP
    + r"|"
    + headQ
    + r"|"
    + verbs
    + r"|"
    + qword
    + r")\b)|(?<=:)\s+(?=(?:"
    + verbs
    + r"|"
    + qword
    + r"))"
)


def parts(t):
    bounds = [0]
    for m in splitter.finditer(t):
        if re.search(
            r"\b(?:U\.S|D\.C|i\.e|e\.g|Sr|Jr|etc|Inc|No|vs|Dr|Mr|Ms|Co)\.$",
            t[max(0, m.start() - 6) : m.start()],
        ):
            continue
        bounds.append(m.end())
    bounds.append(len(t))
    return [t[a:b].strip() for a, b in zip(bounds, bounds[1:])]


def excerpts(title, text):
    if not text:
        return {}
    t = text
    chunks = parts(t)
    title = {
        w.lower()
        for w in re.findall(r"\w{3,}", title)
        if w.lower()
        not in "business analyst senior systems system remote usa technical lead manager and the for".split()
    }
    vals = collections.defaultdict(dict)
    pos = 0
    per = False
    for j, s in enumerate(chunks):
        ord = pos / len(t)
        pos += len(s) + 1
        if re.search(
            r"(?:[Rr]equired|[Mm]inimum|[Bb]asic) [QqSsRr]|[Rr]esponsibilities|[Ww]hat [Yy]ou|[Bb]enefits",
            s,
        ):
            per = False
        if re.match(r"(?:\W+)?(?:" + headP + r")\b", s) and re.search(pref, s, re.I):
            per = True
        if re.search(junk, s, re.I):
            continue
        p = re.search(pref, s, re.I)
        if p:
            vals["p"][j] = 1
        if re.search(flex, s, re.I):
            vals["f"][j] = 1
        if len(s) < 29:
            continue
        words = {w.lower() for w in re.findall(r"\w{3,}", s)}
        spec = min(3, len(title & words)) * 2 + min(4, len(set(re.findall(known, s)))) * 0.9
        if re.search(
            r"\b(?:employer|company|success|growth|opportunity|skills,? and abilities|salary|customers? and partners|opportunities|team of|communication skills|strong interpersonal|strong analytical|time management|equal|citizenship|employment|candidate will be selected|drug|sponsorship|per year)\b",
            s,
            re.I,
        ):
            spec -= 4
        if re.search(
            r"\b(?:mission|our (?:people|client|culture|team)|we(?: are|.re) (?:a |an |one of)|inclusion|environment|multitask|fast.paced|responsible for other|interpersonal|detail.oriented|sexual|founded|offices)\b",
            s,
            re.I,
        ):
            spec -= 3
        if re.search(
            r"(?:[A-Z]{2,}|Salesforce|Workday|Oracle|ServiceNow|Dynamics|Microsoft|Tableau|Power ?BI)",
            s,
        ):
            spec += 1.6
        if re.search(
            r"\b(?:U\.S\.|citizen|clearance|work permit|authorized|travel|work authorization|visa)\b",
            s,
            re.I,
        ):
            spec -= 3
        if len(s) > 300:
            spec -= 2
        if len(s) < 55:
            spec -= 1.4
        vb = bool(re.match(r"(?:\W+)?" + verbs, s))
        if p:
            continue
        q = bool(re.search(exp, s, re.I))
        if not per:
            vals["q"][j] = (
                spec
                + 4 * q
                + 4 * bool(re.match(r"(?:\W+)?" + qword, s))
                + 2
                * bool(re.search("(?i)required|must|hands.on|proven|certification|expertise", s))
                + 2 * bool(re.search(r"\d\+? years", s, re.I))
                - 2 * vb
                - (ord > 0.76) * 3
            )
            vals["c"][j] = (
                spec
                - ord * 7
                + 4 * vb
                - 4 * bool(re.match(r"(?:\W+)?" + qword, s))
                + 3
                * bool(
                    re.search(
                        "(?i)business (?:systems )?analyst|will be responsible|you will|responsible for|this (?:role|position) (?:will|is)|you.ll|we.re (?:looking|seeking)|we are (?:looking|seeking)",
                        s,
                    )
                )
                - q * 1.6
                - 3 * bool(re.search(r"years?|degree", s, re.I))
            )

    selected = {
        k: chunks[max(vals[key], key=vals[key].get)]
        for key, k in [
            ("q", "qualification"),
            ("c", "responsibility"),
            ("p", "preference"),
            ("f", "alternative"),
        ]
        if vals[key]
    }
    # The same short sentence can win both rankings. Never present a duty as a requirement.
    qualification = selected.get("qualification", "")
    if not re.search(exp, qualification, re.I) and not re.search(
        r"\b(?:years?|yrs?)\b", qualification, re.I
    ):
        selected.pop("qualification", None)
    elif qualification == selected.get("responsibility"):
        selected.pop("responsibility")
    return selected


# Conditions requiring a manual check
checks = {
    "authorization": rx(
        r"must be (?:an? )?(?:u\.?s\.? citizen|citizen of|permanent resident|green card holder)|citizenship (?:is )?required|u\.?s\.? citizens only|us person required|eligible to work in the united states|authorized to work"
    ),
    "sponsorship": rx("sponsor(?:ship|ed|ing)?|h.?1.?b|visa support"),
    "language": rx(
        "bilingual|fluency in|fluent in|proficiency in (?:spanish|french|german|mandarin)|spanish required"
    ),
    "clearance": rx(
        "(?:security|secret|government|ts/sci|public trust|active) clearance|public trust|secret clearance|ts/sci"
    ),
    "license": rx(
        r"certification (?:is )?required|license (?:is )?required|must hold|must be certified|required certification|active (?:license|certification)|series (?:7|63|65|66)"
    ),
    "location": rx(
        r"hybrid|on.site|in.office|days (?:per|a) week|remote (?:within|in|from)|must (?:live|reside|be based)|relocat\w*|in person"
    ),
    "NC": rx(
        r"north carolina|remote.{0,12}\bNC\b|resident of|remote (?:only|within|in the following)|approved states|eligible states|states (?:where|only)|must reside"
    ),
}
level = rx(
    r"vp|svp|avp|evp|vice president|principal|group product manager|director|head|chief|executive director|staff|fellow|partner product lead|general manager|leadership program"
)
senior = rx(r"sr|senior|lead|iii|iv|manager of|expert|strategic lead")
closed = re.compile(
    r"\b(?:no longer accepting applications|this (?:job|position|role|posting|opening) (?:has (?:expired|been (?:closed|filled))|is (?:now )?(?:closed|no longer (?:available|open)))|position has been filled|applications (?:have )?closed)\b",
    re.I,
)
specific = patterns(
    [
        ("Clearance or public trust", "ts/sci|public trust|(?:active|security|secret) clearance"),
        (
            "Citizenship condition",
            "citizenship required|must be (?:a )?u.s. citizen|us citizen only|u.s. citizens only|must be (?:a )?us citizen",
        ),
        (
            "Language requirement",
            "bilingual|fluent in (?:spanish|german|french|mandarin)|spanish required",
        ),
        (
            "Student eligibility",
            "internship program|current(?:ly)? enrolled|pursuing a (?:bachelor|master)|must be a student",
        ),
        (
            "Portfolio expected",
            "portfolio (?:is )?required|submit (?:your |a )?portfolio|strong portfolio|design portfolio",
        ),
        (
            "People management",
            "manage a team of|manage and develop a team|direct reports|people management experience|lead a team of product managers",
        ),
        ("Licensing terms", "series (?:7|63|65|66)|active license|licensed (?:nurse|agent)"),
    ]
)
niche = patterns(
    [
        (
            "Clinical expertise",
            "clinical trials?|clinical workflow|clinical experience|medical devices?|registered nurse|clinical research|medical affairs",
        ),
        ("Public sector experience", "department of defense|dod|federal contract|federal agency"),
        (
            "Hardware background",
            "mechanical engineering|manufacturing processes|physical product|semiconductor|manufacturing experience|supply chain management|embedded systems",
        ),
        (
            "Cloud or security depth",
            "cloud infrastructure|cybersecurity|network security|security operations|kubernetes|distributed systems|infrastructure as code",
        ),
        (
            "Advanced modeling",
            "machine learning models?|statistical modeling|predictive modeling|causal inference|advanced statistics|statistical methods",
        ),
        (
            "Enterprise systems",
            "servicenow|SAP S/4HANA|SAP ERP|salesforce administrator|workday implementation",
        ),
        (
            "Insurance expertise",
            "property and casualty|underwriting experience|actuarial|insurance industry",
        ),
        (
            "Investment expertise",
            "capital markets|trading systems|wealth management|asset management|securities trading",
        ),
        (
            "Healthcare systems",
            "healthcare industry|medicaid|medicare|electronic health records?|health insurance",
        ),
        ("Mortgage experience", "mortgage|loan origination"),
        (
            "AI deployment depth",
            "machine learning infrastructure|LLM evaluation|production AI|fine.tuning|ML pipelines|model deployment",
        ),
    ]
)

for group, group_rules in topics.items():
    for topic, query, definition in group_rules:
        rule(group, topic, definition, r"\b(?:" + query + r")\b")

for topic, query in {
    "Django": r"django",
    "FastAPI": r"fastapi",
    "Flask": r"flask",
    "Backend": r"back[ -]?end|server[ -]?side",
    "PostgreSQL": r"postgres(?:ql)?",
    "Microservices": r"microservices?",
    "REST": r"restful|REST APIs?",
    "GraphQL": r"graphql",
    "Testing": r"pytest|unit testing",
}.items():
    rule("Engineering", topic, "Technology mentioned", r"\b(?:" + query + r")\b")


def mentions(text):
    found = {}
    for group, topic, _, regex in qualifications:
        for m in regex.finditer(text):
            if topic.startswith("Requirements") and re.search(
                r"(?i)(?:legal|regulatory|physical|eligibility|accessibility|vaccination|citizenship|travel|education|certification|compliance|clearance|security|job|degree|position|licensing|residency|visa|experience|employment|pay|contractual|contract|immigration)\s+requirements?",
                m.group(),
            ):
                continue
            found[topic] = dict(group=group, start=m.start(), end=m.end(), text=m.group())
            break
    return found


def analyze(person, title, text, category, engineering):
    """Keep rule matches separate from human judgment. Offsets refer to the original text."""
    title = title or ""
    scope = role_scope.included(person, title, text, category)
    family = classify(dict(title=title, description=text, category=category))
    client = names.get(assign(title))
    if engineering:
        family = "Software development" if scope else ""
        client = None
    elif not family:
        family = client or ""
    signals = mentions(text)
    flags = {}
    for flag, pattern in [*checks.items(), *specific, *niche]:
        m = pattern.search(text)
        if m:
            flags[flag] = text[max(0, m.start() - 48) : m.end() + 65].strip()
    if level.search(title) or senior.search(title):
        flags["seniority"] = title
    return dict(
        family=family or category or "Other",
        client_family=client or "",
        in_scope=bool(scope),
        skills=signals,
        experience=[
            {"phrase": m.group(), "years": y, "start": m.start()} for m, y in experience(text)
        ],
        excerpts=excerpts(title, text),
        checks=flags,
        product_signals=product.assess(title, text) if not engineering else None,
    )
