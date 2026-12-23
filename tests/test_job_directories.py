"""Offline tests for directory snapshots and the handoff to regular employer discovery."""

import asyncio
from importlib.util import find_spec
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
try:
    import local_directories as d
    import regional
    import pacing
finally:
    sys.path.pop(0)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.index = regional.Index(self.root, "2026-12-23")
        self.addCleanup(self.index.db.close)
        self.store = d.DirectoryStore(self.index)

    def test_fail_closed_preserves_last_good_source(self):
        self.store.replace(
            "nc-export", "private", [d.row("Test College", "Cary", url="college.edu")]
        )
        self.store.publish()
        for values in ([], [d.row("", url="bad.org")]):
            with self.assertRaises(ValueError):
                self.store.replace("nc-export", "private", values)
        self.store.publish()
        self.assertEqual(self.index.plan()[0][0], "https://college.edu/")
        self.assertTrue(self.index.plan()[0][1]["nc"])

    def test_registry_no_speculative_sites_unique_match_only(self):
        self.index.refresh(
            "feed",
            [
                ("Lighthouse Analytics, Inc.", "Cary", "NC", "https://lighthouse.com/"),
                ("Red Forest", "Cary", "NC", "https://red.org/"),
                ("Red Forest", "Cary", "NC", "https://forest.org/"),
                ("Triangle Business", "Denver", "CO", "https://wrong.org/"),
                ("National Software", "Austin", "TX", "https://nationalsoftware.com/"),
            ],
        )
        self.store.replace(
            "nc-export",
            "private",
            [
                d.row(n, "Cary")
                for n in [
                    "Lighthouse Analytics LLC",
                    "Red Forest",
                    "Triangle Business",
                    "National Software",
                    "Missing",
                ]
            ],
        )
        stats = self.store.publish()
        self.assertEqual(stats["nc-export"]["targets"], 2)
        plan = dict(self.index.plan(limit=0))
        self.assertIn("https://nationalsoftware.com/", plan)
        self.assertTrue(plan["https://nationalsoftware.com/"]["nc"])
        self.assertNotIn("https://wrong.org/", plan)
        self.assertEqual(len(self.index.plan()), 5)
        self.store.publish()
        self.assertEqual(len(self.index.plan()), 5)
        self.index.refresh("feed", [])
        self.assertEqual(self.store.publish()["nc-export"]["targets"], 0)

    @unittest.skipUnless(find_spec("scrapy"), "worker HTTP dependencies")
    def test_profile_handoff_from_directory_to_posting(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        from scrapy.http import HtmlResponse
        from contextlib import ExitStack

        with patch.object(sys, "path", [str(APP), *sys.path]):
            import collect
        self.store.replace(
            "nc-export", "private", [d.row("Demo Regional", "Durham", url="demo.org")]
        )
        self.store.publish()
        root, seed = self.index.plan()[0]
        seed["root"] = root
        outputs = []
        saved = SimpleNamespace(put=lambda person, record: outputs.append((person, record)))
        spider = collect.PublicSearch()
        events = []

        def respond(req, body):
            response = HtmlResponse(url=req.url, body=body.encode(), encoding="utf8", request=req)
            return req.callback(response, **req.cb_kwargs)

        today = datetime.now(ZoneInfo("America/New_York")).date()
        with ExitStack() as stack:
            for name, val in dict(
                attempted=set(), report=events.append, results=saved, stopped=set()
            ).items():
                stack.enter_context(patch.object(collect, name, val, create=True))
            start = spider.landing(root, seed, 0)
            (careers,) = list(respond(start, '<a href="/careers">Employment</a>'))
            titles = ["Python Backend Developer", "Business Analyst"]
            pages = list(
                respond(
                    careers, "".join(f'<a href="/jobs/{i}">{t}</a>' for i, t in enumerate(titles))
                )
            )
            self.assertEqual(len(pages), 2)
            for req, title in zip(pages, titles):
                obj = {
                    "@context": "https://schema.org",
                    "@type": "JobPosting",
                    "title": title,
                    "url": req.url,
                    "datePosted": today.isoformat(),
                    "validThrough": (today + timedelta(days=10)).isoformat(),
                    "hiringOrganization": {"@type": "Organization", "name": "Demo Regional"},
                    "jobLocation": {
                        "@type": "Place",
                        "address": {
                            "@type": "PostalAddress",
                            "addressLocality": "Raleigh",
                            "addressRegion": "NC",
                            "addressCountry": "US",
                        },
                    },
                    "description": (
                        "Job responsibilities include Python backend development and REST APIs using Django and SQL. Gather business requirements, test user stories and coordinate acceptance testing with stakeholders. "
                        * 11
                    ).strip(),
                }
                respond(req, '<script type="application/ld+json">' + json.dumps(obj) + "</script>")
            self.assertEqual({e["title"] for _, e in outputs}, set(titles), events)
            self.assertEqual(len({person for person, _ in outputs}), 2)
            for _, obj in outputs:
                self.assertEqual(obj["scope"], "North Carolina")
                self.assertIn("Raleigh", obj["location"])
                self.assertEqual(obj["employer_discovery"]["city"], "Durham")
                self.assertEqual(obj["employer_discovery"]["directory"], "local/nc-export")
                self.assertGreater(len(obj["full_description"]), 1100)
            outputs.clear()
            obj = {
                "@type": "JobPosting",
                "title": titles[0],
                "hiringOrganization": {"name": "Demo Regional"},
                "datePosted": today.isoformat(),
                "description": "Build REST APIs using Python and Django. " * 40,
            }
            respond(pages[0], '<script type="application/ld+json">' + json.dumps(obj) + "</script>")
            self.assertFalse(outputs)

    def test_public_urls_only(self):
        for url in (
            "https://127.0.0.1",
            "file:///etc/passwd",
            "https://x.local",
            "https://a@fake.org",
            "https://www.linkedin.com/company/x",
            "https://school.org:8080/",
            "mailto:admin@site.org",
        ):
            self.assertFalse(d.endpoint(url))
        self.assertFalse(
            d.own_path("research-triangle-park", "https://other.org/company/test/", "/company/")
        )
        self.assertFalse(
            d.own_path(
                "research-triangle-park",
                "https://www.rtp.org/company/test/?redirect=a",
                "/company/",
            )
        )

    def test_municipal_and_education_records(self):
        content = b"Domain name,Domain type,Organization name,City,State,Security contact email\nexample.gov,City,Town,Durham,NC,ignored\nother.gov,Federal,Federal,DC,DC,x\nfake.com,City,Fake,Cary,NC,x"
        self.assertEqual(
            list(d.parse_table("municipal", content)), [d.row("Town", "Durham", url="example.gov")]
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr(
                "HD2024.csv",
                "STABBR,CYACTIVE,INSTNM,CITY,WEBADDR\nNC,1,Demo,Cary,demo.edu\nNY,0,Closed,Hudson,closed.edu",
            )
        self.assertEqual(
            list(d.parse_table("ipeds", buf.getvalue())), [d.row("Demo", "Cary", url="demo.edu")]
        )
        export = b"status,state,name,city,website\nCurrent-Active,NC,Local,Cary,local.org\nDissolved,NC,Old,Cary,old.org\nActive,CA,Else,SF,else.org"
        self.assertEqual(
            list(d.parse_table("nc-export", export)), [d.row("Local", "Cary", url="local.org")]
        )

    def test_registration_paging_and_authority(self):
        entity = dict(
            legalName=dict(name="Sample"),
            status="ACTIVE",
            jurisdiction="US-NC",
            registeredAt=dict(id="RA000621"),
            headquartersAddress=dict(region="US-NC", city="Creedmoor"),
        )
        rows = [
            entity,
            entity | dict(registeredAt=dict(id="unrelated")),
            entity | dict(headquartersAddress=dict(region="US-CA")),
        ]
        meta = {"currentPage": 1, "from": 1, "total": 3, "to": 3}

        async def fetch(url):
            self.assertIn("US-NC", url)
            return json.dumps(
                dict(
                    meta=dict(pagination=meta), data=[dict(attributes=dict(entity=e)) for e in rows]
                )
            )

        self.assertEqual(
            asyncio.run(d.registrations("nc-gleif", fetch)), [d.row("Sample", "Creedmoor")]
        )
        meta.update(total=4)
        with self.assertRaises(ValueError):
            asyncio.run(d.registrations("nc-gleif", fetch))
        for key in ("oregon", "colorado"):
            self.assertNotIn("agent", d.registry_url(key, 1))
            self.assertIn("NC", d.registry_url(key, 1))

    def test_career_navigation_excludes_non_postings(self):
        links = [
            ("/products/", "Products"),
            ("/product-category/bearing-repair/", "Product repair"),
            ("/divisions/eipd/client-assistance-program", "Client assistance"),
            ("/programs/technical-engineer", "Engineering"),
            ("/vacancy/product-owner", "Product owner"),
            ("/vacancy/client-success", "Client success"),
        ]
        base = "https://company.org/careers"
        self.assertEqual(
            list(regional.follow(base, links)),
            [
                ("detail", "https://company.org/vacancy/product-owner"),
                ("detail", "https://company.org/vacancy/client-success"),
            ],
        )

    def test_portal_links_and_robot_spacing(self):
        page = "https://city.gov/"
        listing = "https://www.governmentjobs.com/careers/democity"
        job = listing + "/jobs/1234/product-analyst"
        self.assertEqual(
            list(regional.follow(page, [(listing, "Employment")])), [("page", listing)]
        )
        self.assertEqual(
            list(regional.follow(listing, [(job, "Product analyst")])), [("detail", job)]
        )
        self.assertFalse(regional.safe_link(page, "https://www.governmentjobs.com/account"))
        self.assertEqual(
            regional.safe_link("https://school.edu", "https://school.peopleadmin.com/"),
            "https://school.peopleadmin.com/",
        )
        self.assertEqual(
            list(regional.follow(page, [("/hr", "Employment")])), [("page", "https://city.gov/hr")]
        )
        policy = pacing.Policy(self.root, lambda _: None, clock=lambda: 1)
        self.addCleanup(policy.db.close)
        policy.robots_delay("www.rtp.org", b"User-agent: *\nCrawl-delay: 60\n", "q")
        self.assertEqual(policy.wait("www.rtp.org"), 60)
        self.assertEqual(policy.wait("another.org"), 0)

    @unittest.skipUnless(find_spec("parsel"), "worker HTML dependencies")
    def test_card_selectors_and_locations(self):
        for key, body, expected in [
            (
                "angier-chamber",
                '<div class="wpbdp-listing"><div class="listing-title">Acme</div><div class="address-info">123 Test Ave, Cary NC</div><div class="wpbdp-field-business_website_address"><a href="https://acme.org"></a></div></div>',
                "Cary",
            ),
            (
                "nc-hospitals",
                '<article class="card-members"><h3 class="card-title">Acme</h3><address>123 Test Ave<br>Durham, NC 27701</address><a class="website" href="https://acme.org">Web</a></article>',
                "Durham",
            ),
            (
                "lincoln-eda",
                '<div class="e-loop-item"><p class="elementor-heading-title">Acme</p><p>Denver North Carolina 28037</p><a class="elementor-button" href="https://acme.org">Visit</a></div>',
                "Denver",
            ),
            (
                "monroe-economic-development",
                '<div class="sqs-html-content"><strong>Acme</strong><p>Website: <a href="https://acme.org">web</a></p></div>',
                "Monroe",
            ),
            (
                "triangle-east-industrial",
                '<div class="fancy-media-wrap"><a href="https://acme.org"><img data-src="acme-logo.jpg"></a></div>',
                "Zebulon",
            ),
            (
                "unc-system",
                '<div class="inst-card-inner"><h3>Acme</h3><a href="https://acme.org">Visit Website</a></div>',
                "",
            ),
            (
                "launch-chapel-hill",
                '<li class="list-item"><h2 class="list-item-content__title">Acme</h2><div class="list-item-content__description"><a href="mailto:x@example.org">Mail</a><a href="https://acme.org">Website</a></div></li>',
                "Chapel Hill",
            ),
        ]:
            with self.subTest(key=key):
                self.assertEqual(
                    list(d.parse_cards(key, body.encode())),
                    [d.row("Acme", expected, url="acme.org")],
                )

    @unittest.skipUnless(find_spec("parsel"), "worker HTML dependencies")
    def test_profile_rotation_and_provenance(self):
        key = "research-triangle-park"

        async def get(url):
            return b'<main><h1>Demo</h1><a href="https://demo.org">Visit Website</a></main>'

        with patch.dict(d.MINIMUM, {key: 1}):
            rows = list(
                d.links(
                    d.document(
                        b'<a href="https://www.rtp.org/company/demo/">Demo</a><a href="https://other.org/company/demo">No</a>'
                    ),
                    key,
                )
            )
            self.assertEqual(len(rows), 1)
            self.store.replace(key, "all", rows)
            asyncio.run(self.store.resolve_profiles(key, get))
            self.assertEqual(self.store.publish()[key]["targets"], 1)

            async def no_repeat(url):
                self.fail("profile refreshed twice")

            asyncio.run(self.store.resolve_profiles(key, no_repeat))
            self.assertEqual(self.index.plan()[0][1]["directory"], "local/research-triangle-park")

    @unittest.skipUnless(find_spec("scrapy"), "worker HTTP dependencies")
    def test_failed_source_does_not_cancel_other_sources(self):
        class Engine:
            async def download_async(self, req):
                if req.url == d.ROOTS["ipeds"]:
                    return SimpleNamespace(status=429)
                return SimpleNamespace(
                    status=200,
                    body=b"Domain name,Domain type,Organization name,City,State\ncity.gov,City,Town,Cary,NC",
                )

        events = []
        with patch.dict(d.MINIMUM, {"municipal": 1}):
            asyncio.run(
                d.refresh(
                    self.index, Engine(), events.append, self.root, only=["ipeds", "municipal"]
                )
            )
        self.assertEqual([e["status"] for e in events], ["429", "ok"])
        self.assertEqual(self.index.plan()[0][0], "https://city.gov/")


if __name__ == "__main__":
    unittest.main()
