"""Client workflow patterns and review cues. Only generic terms and weights are retained."""

import re

CLIENT = {
    "payment workflows": (
        5,
        re.compile(
            "\\b(?:merchant (?:services|processing|payments|acquiring)|payment (?:gateways?|services?|solutions?|operations|processing|acceptance|networks?|systems?|platforms?|facilitation|integrations?)|card processing|acquirers?|payment[s -]?tech|fintech|electronic payments|digital payments|payment processors?|payment[s ] industry|ACH payments)\\b",
            re.I,
        ),
    ),
    "billing and reconciliation": (
        4,
        re.compile(
            "\\b(?:reconciliation|accounts (?:receivable|payable)|invoicing|billings?|receivables|payments? processing)\\b",
            re.I,
        ),
    ),
    "restaurant software": (
        5,
        re.compile(
            "\\b(?:restaurant (?:technology|owners?|partners?|management|operators?)|point[- ]of[- ]sale|POS systems?|Square POS|restaurant software)\\b",
            re.I,
        ),
    ),
    "enterprise onboarding": (
        5,
        re.compile(
            "\\b(?:onboard\\w*.{0,44}(?:enterprise|strategic (?:clients|accounts))|enterprise (?:client|customer|account|partner)s?.{0,55}onboard\\w*)\\b",
            re.I,
        ),
    ),
    "client onboarding": (
        6,
        re.compile(
            "\\b(?:onboard(?:ed|ing)?|implement(?:ed|ing)?) (?:new |our |enterprise |strategic |your |the )?(?:customers?|partners?|suppliers?|merchants?|vendors?|clients?|accounts?)\\b|\\b(?:client|customer|merchant|user|vendor|partner)s?[- ](?:onboarding|implementation)\\b|\\b(?:lead|drive|own|deliver|execute|oversee|manage) (?:the |end.to.end |full |new |their )?(?:onboarding|implementation)\\b",
            re.I,
        ),
    ),
    "user training": (
        5,
        re.compile(
            "\\b(?:train(?:ing)? (?:end[- ]?users?|partners?|clients?|customers?|merchants?|users?)|(?:customer|user|product|client|virtual|hands.on) training|(?:deliver|run|lead|conduct|facilitate|coordinate|provide|host|design|create) [^.;]{0,40}(?:training sessions?|training workshops?|training materials|training programs?|webinars)|(?:customer|client|partner|user) enablement)\\b",
            re.I,
        ),
    ),
    "testing and launch": (
        5,
        re.compile(
            "\\b(?:UAT|user acceptance|go[- ]live|implementation milestones?|implementation plans?|project rollout|implementation lifecycle|rollouts?|post[- ]launch|implementation process)\\b",
            re.I,
        ),
    ),
    "requirements discovery": (
        4,
        re.compile(
            "\\b(?:requirements (?:gathering|analysis|elicitation|documentation)|business requirements|(?:gather|define|document|elicit|capture|translate|understand|collect)[^.;]{0,32}(?:requirements|business needs)|discovery (?:workshops?|sessions?|calls?|meetings?)|process mapping|workflow mapping|stakeholder interviews?)\\b",
            re.I,
        ),
    ),
    "integration needs": (
        3,
        re.compile(
            "\\b(?:APIs?|API[- ]based|integration requirements|third.party integrations?|system integrations?|integration projects?|payment gateway)\\b",
            re.I,
        ),
    ),
    "product adoption": (
        4,
        re.compile(
            "\\b(?:adoption|product (?:usage|utilization)|platform usage|solution usage|time.to.value|user engagement|product engagement|self.service|onboarding journey)\\b",
            re.I,
        ),
    ),
    "workflow setup": (
        3,
        re.compile(
            "\\b(?:configuration|configure (?:the |client |customer |system |and )|usability testing|testing workflows|workflow design)\\b",
            re.I,
        ),
    ),
    "customer documentation": (
        3,
        re.compile(
            "\\b(?:knowledge ?base|onboarding resources?|user guides?|support articles?|training materials?|customer documentation|training content|user documentation|help center|support documentation|FAQs?)\\b",
            re.I,
        ),
    ),
    "escalation handling": (
        3,
        re.compile(
            "\\b(?:escalations?|troubleshoot\\w*|issue resolution|resolve (?:client |customer |technical |product |complex |payment )?(?:issues|problems|concerns)|support tickets?|ticket resolution)\\b",
            re.I,
        ),
    ),
    "customer feedback": (
        3,
        re.compile(
            "\\b(?:(?:customer|client|user) feedback|voice of (?:the )?(?:client|customer)|customer pain points?|customer insights|customer satisfaction|CSAT)\\b",
            re.I,
        ),
    ),
    "retention": (
        3,
        re.compile(
            "\\b(?:(?:client|customer|account|logo) retention|churn(?: risk)?|retention strateg\\w+|reduce attrition|retain (?:clients|customers))\\b",
            re.I,
        ),
    ),
    "performance reporting": (
        3,
        re.compile(
            "\\b(?:KPIs?|key performance indicators?|business intelligence|dashboards?|Power BI|Tableau|reporting requirements|performance metrics|usage data|product analytics|health scores?)\\b",
            re.I,
        ),
    ),
    "customer relationships": (
        2,
        re.compile(
            "\\b(?:relationship management|(?:maintain|manage|develop|build|foster|nurture|establish) [^.;]{0,42}relationships?|primary (?:point of )?contact|customer relationships?|client relationships?|trusted advisor|check.ins?)\\b",
            re.I,
        ),
    ),
    "SaaS": (2, re.compile("\\b(?:B2B|SaaS|enterprise software|cloud software)\\b", re.I)),
    "Salesforce": (1, re.compile("\\b(?:salesforce|sales force\\.com|SFDC)\\b", re.I)),
    "project tools": (1, re.compile("\\b(?:Jira|Confluence|Excel)\\b", re.I)),
    "payments": (1, re.compile("\\bpayments?\\b", re.I)),
    "implementation": (2, re.compile("\\b(?:implementation|onboarding|implementations)\\b", re.I)),
    "customer service": (
        1,
        re.compile(
            "\\b(?:customer (?:success|support|experience|service)|client (?:services?|support|success|experience)|account management|technical support)\\b",
            re.I,
        ),
    ),
}
CAUTIONS = {
    "Citizenship or residency rule": re.compile(
        "\\b(?:only (?:u\\.?s\\.? citizens?|green card)|(?:must|shall|need to|required to)(?: currently)? (?:be|hold|have) (?:a |an )?(?:united states|u\\.?s\\.?a?) (?:citizen|citizenship|permanent resident|green card)|(?:u\\.?s\\.?a? |united states )citizenship (?:is )?required|(?:u\\.?s\\.?a? )?citizens? (?:and green card holders? )?only|green card holders? only|USC (?:or|and|/) GC only)\\b",
        re.I,
    ),
    "Security clearance": re.compile(
        "\\b(?:active (?:security |secret |top secret )?clearance|security clearance|secret clearance|public trust clearance|TS/SCI)\\b",
        re.I,
    ),
    "License or registration": re.compile(
        "\\b(?:FINRA|Series (?:6|7|63|65|66|24)(?!\\d)|registered (?:nurse|representative)|state licens(?:e|ure)|licensed (?:producer|clinician|nurse|insurance)|insurance licens\\w+|NMLS|licensed professional|CPA (?:preferred|required))\\b",
        re.I,
    ),
    "Language requirement": re.compile(
        "\\b(?:bilingual|(?:fluent|proficien\\w+|fluency) (?:in )?(?:both )?(?:Spanish|French|German|Mandarin|Japanese|Portuguese|Korean|Arabic|Italian)|(?:Spanish|French|German|Mandarin|Japanese|Portuguese|Korean|Arabic|Italian)(?:[- ]speaking| (?:required|language|fluency|proficiency)))\\b",
        re.I,
    ),
    "People leadership": re.compile(
        "\\b(?:direct reports?|people management|manage a team of|hiring and managing|lead a team of|coach (?:and mentor )?(?:a team of )?(?:CSMs?|account managers|customer success managers))\\b",
        re.I,
    ),
    "Sales quota": re.compile(
        "\\b(?:quota[- ]carrying|sales quotas?|sales targets?|meet (?:and |or )?exceed [^.;]{0,40}(?:quota|revenue goals)|(?:carry|own) (?:a |the |an )?[^.;]{0,26}quota|prospecting|cold[- ]calling|new logo acquisition|close new business|generate new business|pipeline generation|closing deals)\\b",
        re.I,
    ),
    "Renewal ownership": re.compile(
        "\\b(?:own|lead|manage|drive|negotiate|execute|close|accountable for|responsible for)[^.;]{0,54}(?:renewals?|net revenue retention|NRR|GRR|renewal contracts?)\\b",
        re.I,
    ),
    "Account growth": re.compile(
        "\\b(?:upsell\\w*|up.sell\\w*|cross.sell\\w*|account expansion|revenue expansion|expansion revenue|expansion targets?|renewals?|net retention)\\b",
        re.I,
    ),
    "Portfolio ownership": re.compile(
        "\\b(?:book of business|portfolio of (?:clients|accounts|customers)|manage [^.;]{0,14}portfolio|manage [0-9]+ (?:clients|customers|accounts))\\b",
        re.I,
    ),
    "Hands-on engineering": re.compile(
        "\\b(?:software development experience|code in|proficien\\w+ (?:in |with )?(?:Python|JavaScript|Java)|writing code|coding skills|Kubernetes|cloud infrastructure|troubleshoot(?:ing)? (?:code|network)|Linux administration|complex SQL|write SQL queries|technical debugging)\\b",
        re.I,
    ),
    "Specialist software": re.compile(
        "\\b(?:Workday HCM|Workday Financials|Epic certification|Epic implementation|SAP [SH]/?4|NetSuite (?:implementation|experience|certification)|ServiceNow (?:certified|implementation|experience)|Salesforce (?:administrator|developer)|Oracle Fusion|Cerner|SuccessFactors)\\b",
        re.I,
    ),
    "Clinical background": re.compile(
        "\\b(?:clinical experience|clinical workflows?|healthcare experience|healthcare (?:IT|industry|technology)|EHR systems?|medical billing|hospital experience|medical devices?)\\b",
        re.I,
    ),
    "Investment services": re.compile(
        "\\b(?:wealth management|asset management|securities industry|investment advisors?|brokerage experience|portfolio management|financial advisors?)\\b",
        re.I,
    ),
    "Specialist industry": re.compile(
        "\\b(?:construction management|cybersecurity|insurance industry|ad tech|digital advertising|freight forwarding|telecommunications industry|supply chain experience|HVAC|manufacturing experience)\\b",
        re.I,
    ),
    "Travel": re.compile(
        "\\b(?:travel (?:of |up to |approximately )?\\d+\\s*%|\\d+%\\s+travel|(?:ability|willingness|willing|required) to travel|frequent travel)",
        re.I,
    ),
    "On-site expectations": re.compile(
        "\\b(?:must (?:reside|be based|live)|commuting distance|in.office (?:days|presence)|hybrid work schedule|onsite presence|in the office [2-5]|reside in one of)\\b",
        re.I,
    ),
}
