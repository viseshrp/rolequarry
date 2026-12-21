"""Pipe into the worker image with only the local browser socket mounted."""

import asyncio
import json

import browser_fallback as web
import collect
import details
import regional
from scrapy.http import HtmlResponse, Response


class Spider:
    settings = {"USER_AGENT": "RoleQuarry"}


url = "https://work.employer.com/careers"
joburl = url + "/python-developer-27427"
obj = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Python Developer",
    "description": "Backend development using Python, Django and REST APIs. " * 55,
    "datePosted": "2026-12-20",
    "hiringOrganization": {"name": "Example Software"},
    "jobLocation": {"address": {"addressLocality": "Cary", "addressRegion": "NC"}},
}


async def main():
    pool = web.Pool(Spider(), print, lambda url: False, None)

    async def fetch(base, url, kind, query=None, stats=None):
        if url == "https://work.employer.com/public.js":
            return (
                {"content-type": "application/javascript"},
                b'document.getElementById("jobs").innerHTML = "<a href=\\"/careers/python-developer-27427\\">Python Developer</a>";',
            )
        if url == "https://work.employer.com/public.json":
            return {"content-type": "application/json"}, json.dumps(obj).encode()
        raise ValueError("Unexpected asset")

    pool.fetch = fetch
    h = {"content-type": "text/html; charset=utf-8"}
    html = b'<!DOCTYPE html><html><div id="jobs"></div><script src="/public.js"></script></html>'
    resp = collect.html_response(
        Response(url, headers={"Content-Type": "application/octet-stream"}, body=html)
    )
    assert isinstance(resp, HtmlResponse)
    pdf = Response(url, headers={"Content-Type": "application/pdf"}, body=b"%PDF-1.6")
    assert collect.html_response(pdf) is pdf
    page = await pool.document(url, html, h, {})
    r = HtmlResponse(url, body=page, encoding="utf-8")
    links = [(e.attrib["href"], e.xpath("string(.)").get()) for e in r.css("a")]
    assert list(regional.follow(url, links)) == [("detail", joburl)], links
    shell = b"""<html><body><script>fetch('/public.json').then(r=>r.json()).then(data=>{
  const tag=document.createElement('script');tag.type='application/ld+json';tag.textContent=JSON.stringify(data);document.head.appendChild(tag);
 });</script></body></html>"""
    assert not details.parse(
        HtmlResponse(joburl, body=shell, encoding="utf-8"), joburl, "career_site"
    )
    doc = await pool.document(joburl, shell, h, {})
    result = details.parse(HtmlResponse(joburl, body=doc, encoding="utf-8"), joburl, "career_site")
    assert result and result["raw"] == obj and result["location"] == "Cary, NC"
    assert result["description"] == obj["description"].strip() and result["url"] == joburl
    danger = (
        b'<html><body><script>fetch("/submit",{method:"POST",body:"foo"});</script></body></html>'
    )
    event = {}
    assert await pool.document(url, danger, h, event) and event["assets"] == 0
    print(
        "Passed dynamic link, fetch, raw details, NC, original URL, binary, and blocked submission checks"
    )


if __name__ == "__main__":
    asyncio.run(main())
