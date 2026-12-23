"""Local browser search links. No account access, saved searches or auto-open."""

import os
from html import escape
from pathlib import Path
from urllib.parse import urlencode

ROLES = {
    "Product · Product management": (
        "Product Manager",
        "Product Owner",
        "Payments Product Manager",
        "SaaS Product Manager",
        "Growth Product Manager",
        "Technical Product Manager",
        "Product Operations",
        "Product Analyst",
        "Scrum Master",
        "Agile Delivery Lead",
    ),
    "Product · Business analysis": (
        "Business Analyst",
        "Business Systems Analyst",
        "Requirements Analyst",
        "Implementation Analyst",
    ),
    "Product · Client roles": (
        "Customer Success Manager",
        "Client Success",
        "Implementation Consultant",
        "Customer Onboarding",
        "Partner Success",
        "Customer Enablement",
        "Technical Account Manager",
    ),
    "Developer · Software development": (
        "Python Developer",
        "Backend Developer",
        "Backend Software Engineer",
        "Python Django",
        "Python FastAPI",
        "Software Developer",
        "Full Stack Python",
        "API Developer",
        "Scientific Software Developer",
    ),
}


def searches(term, remote):
    location = "Remote" if remote else "North Carolina"
    linkedin = dict(keywords=term, geoId="103644278" if remote else "103255397")
    if remote:
        linkedin["f_WT"] = "2"
    slug = location.lower().replace(" ", "-")
    keyword = term.lower().replace(" ", "-")
    offset = len(slug) + 1
    region = "11047" if remote else "1282"
    glassdoor = (
        f"https://www.glassdoor.com/Job/{slug}-{keyword}-jobs-SRCH_IL.0,{len(slug)}"
        f"_IS{region}_KO{offset},{offset + len(keyword)}.htm"
    )
    return {
        "Indeed": "https://www.indeed.com/jobs?" + urlencode(dict(q=term, l=location)),
        "LinkedIn": "https://www.linkedin.com/jobs/search/?" + urlencode(linkedin),
        "Glassdoor": glassdoor,
    }


def render():
    parts = [
        """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>RoleQuarry · Board searches</title>
<style>body{font:16px/1.5 system-ui;margin:2rem auto;padding:0 1rem;max-width:65rem;color:#183044;background:#f8faf9}
h1,h2{line-height:1.22}h2{margin:2rem 0 .6rem;font-size:1.25rem}
table{border-collapse:collapse;background:white;width:100%}th,td{padding:.7rem;text-align:left;border-bottom:1px solid #dfebeb}
a{color:#00645e;margin-right:.9rem;display:inline-block}a:visited{color:#79518a}
thead{background:#deecea}p{max-width:64ch}section{overflow:auto}nav{margin:1rem 0}
@media(max-width:720px){td a{display:block}th,td{padding:.4rem}}</style>
<h1>Board searches</h1>
<p>Open a search in Chrome. Check the location filter, posting date, work arrangement and whether the employer hires in North Carolina. A search filter alone cannot establish a posting date.</p><nav>"""
    ]
    for i, role in enumerate(ROLES):
        parts.append(f'<a href="#r{i}">{escape(role.split(" · ")[1])}</a>')
    parts.append("</nav>")
    for i, (role, queries) in enumerate(ROLES.items()):
        parts.append(
            f'<section id="r{i}"><h2>{escape(role)}</h2><table><thead><tr><th>Role</th><th>North Carolina</th><th>US remote</th></tr></thead><tbody>'
        )
        for q in queries:
            parts.append(f'<tr><th scope="row">{escape(q)}</th>')
            for remote in (False, True):
                parts.append("<td>")
                for site, url in searches(q, remote).items():
                    parts.append(
                        f'<a target="_blank" rel="noopener noreferrer" href="{escape(url)}">{site}</a>'
                    )
                parts.append("</td>")
            parts.append("</tr>")
        parts.append("</tbody></table></section>")
    return "".join(parts) + "</html>"


if __name__ == "__main__":
    os.umask(0o077)
    file = Path("Board searches.html")
    tmp = file.with_suffix(".partial")
    tmp.write_text(render(), encoding="utf8")
    os.replace(tmp, file)
