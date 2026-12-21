"""Validate journal replay and schedule with no network access."""

import gzip
import hashlib
import importlib.util
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
try:
    import batches
    import pm_parts
    import product
    import role_scope
    import routes
    import schedule
    import storage
    from dates import deadline
finally:
    sys.path.pop(0)


class HubTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder / "jobs.sqlite3"
        db = sqlite3.connect(self.path)
        db.executescript("""
          CREATE TABLE snapshots(id INTEGER PRIMARY KEY,collection,record,posting,kind,evidence,employer,title,
             location,category,geography,source,url,checked,published,expiry,description,origin,line,raw_json);
          CREATE VIRTUAL TABLE search USING fts5(title, employer, location, category, description);
        """)
        db.close()
        storage.setup(self.path)
        self.item = dict(
            record="one",
            raw_record={"id": 123456789123456789},
            full_description="SQL forecast",
            description_sha256=hashlib.sha256(b"SQL forecast").hexdigest(),
            posting_url="https://example.org/jobs/1",
            company="company",
            title="Analyst",
            location="NC",
            category="Business analyst",
            scope="North Carolina",
            source="lever",
            checked_utc="2026-01-03",
            published="",
            deadline_or_feed_expiry="",
        )

    def blob(self, *items):
        return gzip.compress(
            json.dumps(
                dict(person="product", day="2026-01-03", boards=[dict(status="ok")], jobs=items)
            ).encode()
        )

    def test_role_filters_preserve_archived_jobs_and_match_only_titles(self):
        titles = [
            "Software Engineer",
            "Azure DevOps Engineer",
            "Dev-Sec-Ops lead",
            "Business Analyst",
            "Dev Ops Specialist",
            "DevSecOps Architect",
        ]
        db = storage.connect(self.path, True)
        self.addCleanup(db.close)
        with db:
            for i, title in enumerate(titles, 1):
                db.execute(
                    "INSERT INTO snapshots(id,title,description,published) VALUES(?,?,?,?)",
                    (i, title, "DevOps tools", role_scope.today().isoformat()),
                )
                db.execute(
                    "INSERT INTO search(rowid,title,description) VALUES(?,?,?)",
                    (i, title, "DevOps tools"),
                )
                db.execute(
                    "INSERT INTO observations VALUES(?,?,?,?)",
                    ("2026-12-19.000001", str(i), i, "today"),
                )
        expected = ["Software Engineer", "Business Analyst"]
        self.assertEqual([t for t in titles if not role_scope.EXCLUDED.search(t)], expected)
        archive = role_scope.Archive("product")
        self.assertEqual(archive.visible_count(db, "2026-12-19"), 2)
        self.assertEqual(db.execute("SELECT count(*) FROM snapshots").fetchone()[0], len(titles))

    def test_developer_duties(self):
        example = "Design and build REST APIs for engineering data in Python. Own CI/CD and DevOps practices."
        for title in ("Senior Backend Developer", "Lead Software Engineer", "Python Developer"):
            self.assertTrue(role_scope.developer(title, example))
        for title in (
            "DevOps Developer",
            "Site Reliability Engineer",
            "Senior Cloud Engineer",
            "SRE",
            "MLOps Engineer",
        ):
            self.assertFalse(role_scope.developer(title, example))
        self.assertFalse(
            role_scope.developer(
                "Software Engineer", "Support Kubernetes deployments, Terraform and Python scripts."
            )
        )
        self.assertTrue(
            role_scope.developer("R&D Engineer", "Build Qt applications for simulation data.")
        )
        self.assertFalse(
            role_scope.included(
                "developer", "Software Engineer", example, "DevOps, SRE and observability"
            )
        )
        self.assertTrue(
            role_scope.included(
                "developer", "Software Engineer", example, "Python backend and APIs"
            )
        )

    def test_freshness_and_midnight_rollover(self):
        day = datetime.fromisoformat("2026-12-20").date()
        for published, expiry, expected in [
            ("2026-09-21", "", True),
            ("2026-09-20", "", False),
            ("2016-12-20", None, False),
            ("", None, False),
            ("unknown", "rolling", False),
            ("", "2026-12-21", True),
            ("2017-03-04", "2027-01-01", True),
            ("2026-12-19", "2026-12-20", False),
            ("2026-12-18", "2026-12-19", False),
            ("Fri, 18 Dec 2026 17:17:18 GMT", "", True),
        ]:
            self.assertEqual(
                role_scope.active(published, expiry, day), expected, (published, expiry)
            )
        db = storage.connect(self.path, True)
        self.addCleanup(db.close)
        db.execute(
            "insert into snapshots(id,title,published) values(1,'Business Analyst','2026-09-21')"
        )
        cache = role_scope.Archive("product")
        with patch.object(role_scope, "today", return_value=day):
            self.assertEqual(cache.exclusions(db), "[]")
        with patch.object(role_scope, "today", return_value=day.replace(day=21)):
            self.assertEqual(cache.exclusions(db), "[1]")
        self.assertEqual(db.execute("select count(*) from snapshots").fetchone()[0], 1)

    def test_safe_redirects(self):
        u = "https://example.org/jobs/123456"
        self.assertEqual(routes.detail_target(u, "/jobs/123456/apps/new"), u + "/apps/new")
        self.assertEqual(
            routes.detail_target(
                "https://www.amazon.jobs/en/jobs/123456/engineer",
                "https://atoz.amazon/en-us/jobs/job/123456#origurl=orig",
            ),
            "https://atoz.amazon/en-us/jobs/job/123456",
        )
        for target in (
            "/jobs",
            "/login/123456",
            "https://login.example.org/123456",
            "http://example.org/123456",
            "/456789",
            "//example.org:4433/jobs/123456",
            "https://guest@example.org/123456",
            "/jobs/123456#apply",
        ):
            self.assertIsNone(routes.detail_target(u, target))

    def test_transient_retry_budget(self):
        b = routes.TransientBudget()
        for status in ("403", "429", "robots", "IgnoreRequest", "404"):
            self.assertFalse(b.allow("one", "a", status))
        self.assertTrue(b.allow("one", "a", "504"))
        self.assertFalse(b.allow("one", "a", "502"))
        self.assertTrue(b.allow("two", "a", "DownloadTimeoutError"))
        self.assertTrue(b.allow("three", "a", "503"))
        self.assertFalse(b.allow("four", "a", "504"))

    def test_board_reporting_separation(self):
        plan = dict(
            original_ats_boards={},
            nc_ats_boards={},
            detail_pages=1,
            nc_detail_pages=1,
            sitemap_domains=0,
            himalayas_queries=0,
        )
        (self.folder / "sources.json").write_text(json.dumps(dict(summary=plan)))
        data = [
            dict(p="detail/jibe", status="504"),
            dict(
                p="detail/jibe",
                status="board candidates",
                board_candidates=dict(developer=2, product=1),
            ),
        ]
        (self.folder / "2026-12-20.health.jsonl").write_text(
            "".join(json.dumps(x) + "\n" for x in data)
        )
        with (
            patch.object(schedule, "folder", self.folder),
            patch.object(schedule, "request") as req,
        ):
            schedule.progress("2026-12-20", "complete")
        for call in req.call_args_list:
            p = call.args[1]
            body = json.loads(call.args[4])
            self.assertEqual(body["outcomes"]["detail/jibe"], {"504": 1})
            self.assertEqual(body["board_candidates"]["detail/jibe"], 2 if p == "developer" else 1)

    def test_embedded_deadline_remains_effective_in_history(self):
        on = datetime.fromisoformat("2026-12-20").date()
        self.assertEqual(deadline("Posting End Date:**  \n20 Dec 2026"), "2026-12-20")
        self.assertEqual(deadline("Application Deadline: 31 December 2026"), "2026-12-31")
        self.assertFalse(
            role_scope.active(
                "2026-12-15", "2027-01-31", on, "**APPLICATION DEADLINE:**\nDecember 19, 2026"
            )
        )
        self.assertFalse(role_scope.active("2026-12-10", "", on, "Posting End Date: 20 Dec 2026"))
        self.assertTrue(role_scope.active("", "", on, "Application Deadline:** 22 Dec 2026"))
        self.assertFalse(role_scope.active("", "", on, "Team started 31 December 2025"))

    def test_product_evidence_and_replay(self):
        body = "Prioritize roadmaps, user stories, A/B testing and customer discovery for SaaS billing and checkout APIs."
        self.assertEqual(product.assess("Product Manager, Payments", body)["tier"], "Priority")
        self.assertEqual(
            product.assess("Director of Product Management", body)["tier"], "Check seniority"
        )
        self.assertTrue(product.assess("Technical Product Owner", body))
        self.assertTrue(
            product.assess(
                "Product Manager",
                "Lead discovery through launch for a marketplace product with design and engineering.",
            )
        )
        self.assertTrue(
            product.assess(
                "Product Manager",
                "Deliver customer onboarding APIs, from early discovery through shipping.",
            )
        )
        self.assertTrue(
            product.assess(
                "Senior Product Owner", "Manage a financial data backlog and write user stories."
            )
        )
        self.assertIsNone(
            product.assess("Product Manager", "Own the apparel roadmap for retail clothing.")
        )
        for title in (
            "Program Manager",
            "Project Manager",
            "Product Marketing Manager",
            "Product Designer",
            "Product Management Intern",
            "Customer Success Manager",
        ):
            self.assertIsNone(product.assess(title, body))
        self.assertIsNone(product.assess("Product Manager", "Retail clothing and warehousing"))
        self.assertIsNone(product.assess("Product Manager", body + " Green card required"))
        day = role_scope.today().isoformat()
        row = dict(
            self.item,
            title="Product Manager",
            full_description=body,
            category=product.CATEGORY,
            published=day,
            description_sha256=hashlib.sha256(body.encode()).hexdigest(),
            verification="Employer",
        )
        results = batches.Results(self.folder, day, pm_only=True)
        self.addCleanup(results.db.close)
        results.put("product", self.item | dict(posting_url="https://example.org/jobs/3"))
        results.put("developer", row)
        results.put("product", row)
        results.put(
            "product",
            row
            | dict(
                category="Business analyst",
                title="Product Owner",
                posting_url="https://example.org/jobs/2",
            ),
        )
        self.assertEqual(results.count, 2)
        self.assertEqual(results.finish("product", {"board": {"ok": 1}}), 1)
        payload = (self.folder / (day + "-product.000001.gz")).read_bytes()
        storage.apply(self.path, "product", payload)
        db = storage.connect(self.path)
        self.addCleanup(db.close)
        archive = role_scope.Archive("product")
        self.assertEqual(len(json.loads(archive.product_ids(db, "Priority"))), 2)
        self.assertEqual(json.loads(archive.product_ids(db, "Related")), [])
        self.assertEqual(json.loads(role_scope.Archive("developer").product_ids(db, "all")), [])
        self.assertEqual(
            db.execute(
                "SELECT count(*) FROM snapshots WHERE collection LIKE '%-daily-product-management'"
            ).fetchone()[0],
            1,
        )

    def test_supplement_excludes_previously_observed_and_requires_receipts(self):
        day = "2026-12-20"
        body = "Build a SaaS payments product roadmap and manage the product backlog."
        pm = dict(
            self.item,
            title="Product Manager",
            full_description=body,
            category=product.CATEGORY,
            verification="Employer",
            published=day,
            description_sha256=hashlib.sha256(body.encode()).hexdigest(),
            source_request="https://example.org/board",
        )
        res = batches.Results(self.folder, day, pm_only=True)
        self.addCleanup(res.db.close)
        res.put("product", pm)
        res.put("product", pm | dict(posting_url="https://example.org/jobs/2"))
        self.assertEqual(res.finish("product", {"employer": {"ok": 2}}), 1)
        baseline = dict(
            day=day, existing=[storage.key(pm["posting_url"])], outcomes={"board": {"ok": 1}}
        )
        with self.assertRaises(FileNotFoundError):
            pm_parts.prepare(self.folder, day, "public", baseline)
        (self.folder / (day + ".ready")).write_text('{"product":1}')
        stats = pm_parts.prepare(self.folder, day, "public", baseline)
        self.assertEqual((stats["saved"], stats["already observed"]), (1, 1))
        with patch.object(storage, "request", return_value=b"bad"):
            with self.assertRaises(ValueError):
                pm_parts.publish(self.folder / "delivery", self.folder)
        with patch.object(
            storage,
            "request",
            side_effect=lambda *args: hashlib.sha256(args[-1]).hexdigest().encode(),
        ) as req:
            for _ in range(2):
                pm_parts.publish(self.folder / "delivery", self.folder)
            req.assert_called_once()
        self.assertTrue((self.folder / "delivery" / (day + "-product.940001.sent")).exists())

    def test_browser_label_and_embedded_line_separators(self):
        spec = importlib.util.spec_from_file_location("pm_browser", APP / "pm_browser.py")
        browser = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(browser)
        row = dict(
            title="Product Manager",
            location="Charlotte, NC",
            company="Test",
            source="LinkedIn",
            url="https://www.linkedin.com/jobs/view/123456/",
            published="Reposted 1 week ago",
            checked_utc="2026-12-20T17:36:00Z",
            raw={"header": "", "searchUrl": "https://www.linkedin.com/jobs/?trackingId=test"},
            description="Own user stories\u2028and roadmaps\u2029for a SaaS payments platform. "
            * 40,
        )
        (self.folder / "linkedin.jsonl").write_text(json.dumps(row, ensure_ascii=False) + "\n")
        counts, rows = browser.scan(self.folder)
        self.assertEqual(sum(counts.values()), 1)
        saved = next(iter(rows.values()))
        self.assertEqual(saved["full_description"], row["description"].strip())
        self.assertNotIn("trackingId", saved["source_request"])
        self.assertTrue(saved["published"].startswith("2026-12-13 (estimated"))
        self.assertEqual(browser.date_label("Last week", row["checked_utc"]), "")
        self.assertEqual(browser.date_label("30d+", row["checked_utc"]), "")
        for metro in (
            "Austin, Texas Metropolitan Area",
            "San Francisco Bay Area",
            "New York City Metropolitan Area",
            "Greater Seattle Area",
            "Dallas-Fort Worth Metroplex",
            "Greater Tampa Bay Area",
            "Greater Chicago Area",
            "Kansas City Metropolitan Area",
            "Greater Houston",
        ):
            self.assertEqual(
                browser.prepare(row | dict(location=metro + " (Remote)"))[1]["scope"], "US remote"
            )
        self.assertEqual(
            browser.prepare(row | dict(location="New Bern-Morehead City Area (Hybrid)"))[1][
                "scope"
            ],
            "North Carolina",
        )
        remote = row | dict(
            location="Remote",
            source="Glassdoor",
            published="Last week",
            url="https://www.glassdoor.com/job-listing/test.htm?jl=123456",
            raw={"searchUrl": "https://www.glassdoor.com/Job/remote-us-product-manager.htm"},
        )
        status, job = browser.prepare(remote)
        self.assertEqual((status, job["scope"], job["published"]), ("archive", "US remote", ""))
        self.assertEqual(browser.prepare(remote | dict(raw={}))[0], "verify geography")

    def test_embedded_greenhouse_id(self):
        url = "https://careers.example.org/"
        first = storage.key(url + "?gh_jid=123456789")
        self.assertEqual(storage.key(url + "?utm_source=ads&gh_jid=123456789"), first)
        self.assertNotEqual(storage.key(url + "?gh_jid=123456788"), first)
        for q in (
            "",
            "?gh_jid=x",
            "?gh_jid=123456&gh_jid=123457",
            "?go=123456",
            "?gh_jid=123456#ref",
        ):
            with self.assertRaises(ValueError):
                storage.key(url + q)

    def test_diagnostics_do_not_count_as_feeds(self):
        day = "2026-12-20"
        res = batches.Results(self.folder, day)
        self.addCleanup(res.db.close)
        summary = {"stapply": {"ok": 1}, "bulk row": {"invalid": 6}, "spider": {"exceptions": 1}}
        self.assertEqual(res.finish("developer", summary), 1)
        body = json.loads(
            gzip.decompress((self.folder / (day + "-developer.000001.gz")).read_bytes())
        )
        self.assertEqual([b["p"] for b in body["boards"]], ["stapply"])
        self.assertEqual(body["summary"], summary)

    def test_idempotent_history(self):
        b = self.blob(self.item)
        for i in range(2):
            self.assertEqual(storage.apply(self.path, "product", b), hashlib.sha256(b).hexdigest())
        with self.assertRaises(ValueError):
            storage.apply(self.path, "product", self.blob())
        db = storage.connect(self.path)
        self.addCleanup(db.close)
        self.assertEqual(len(storage.runs(db)), 1)
        self.assertEqual(db.execute("SELECT payload FROM hub_runs").fetchone()[0], b)
        self.assertEqual(
            db.execute("SELECT count(*) FROM search WHERE search MATCH 'SQL'").fetchone()[0], 1
        )
        row = db.execute("SELECT collection,raw_json FROM snapshots").fetchone()
        self.assertEqual(json.loads(row[1]), self.item)
        self.assertTrue(row[0].endswith("-business-analyst"))

    def test_rollback_and_person(self):
        with self.assertRaises(ValueError):
            storage.apply(self.path, "developer", self.blob(self.item))
        for attr in [
            dict(full_description="edited"),
            dict(category="Engineering"),
            dict(posting_url="file:///x"),
        ]:
            with self.assertRaises(ValueError):
                storage.apply(self.path, "product", self.blob(self.item, self.item | attr))
        db = storage.connect(self.path)
        self.addCleanup(db.close)
        for table in ["snapshots", "search", "hub_runs"]:
            self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def test_split_delivery_then_unchanged(self):
        for day in ["2026-01-03", "2026-01-04"]:
            res = batches.Results(self.folder, day)
            for i in range(351):
                obj = dict(
                    self.item,
                    posting_url=f"https://example.org/jobs/{i}",
                    checked_utc=day,
                    verification="Job board",
                    source="Stapply/workday",
                    source_fields={"fetched_at": day, "job_id": i},
                    raw_record={"id": i, "fetched_at": day},
                )
                res.put("product", obj)
                if i == 0:
                    res.put("product", dict(obj, verification="Employer"))
            self.assertEqual(res.finish("product", {"workday": {"ok": 1}}), 2)
            res.db.close()
            for path in sorted(self.folder.glob(day + "-*.gz")):
                data = path.read_bytes()
                sha = storage.apply(self.path, "product", data)
                self.assertEqual(storage.apply(self.path, "product", data), sha)
                path.with_suffix(".sent").write_text(sha)
        db = storage.connect(self.path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT count(*) FROM snapshots").fetchone()[0], 351)
        self.assertEqual(
            db.execute("SELECT count(*) FROM snapshots WHERE evidence='Job board'").fetchone()[0],
            350,
        )
        self.assertEqual(db.execute("SELECT count(*) FROM observations").fetchone()[0], 702)
        self.assertEqual(len(storage.runs(db)), 4)
        data = db.execute("SELECT payload FROM hub_runs ORDER BY day DESC LIMIT 1").fetchone()[0]
        ref = json.loads(gzip.decompress(data))["unchanged"][0]
        self.assertEqual((ref["source_check"], ref["parser_check"]), ("2026-01-04", "2026-01-04"))

    def test_unfinished_day_is_not_sent(self):
        (self.folder / "2026-01-03-developer.000001.gz").write_bytes(b"partial day")
        with (
            patch.object(schedule, "folder", self.folder),
            patch.object(schedule, "request") as req,
        ):
            schedule.send()
            req.assert_not_called()

    def test_time_and_deadlines(self):
        for date in ["2026-03-08", "2026-11-01"]:
            self.assertEqual(
                schedule.due(datetime.fromisoformat(date + "T06:00").replace(tzinfo=schedule.tz)),
                date,
            )
            self.assertNotEqual(
                schedule.due(datetime.fromisoformat(date + "T05:59").replace(tzinfo=schedule.tz)),
                date,
            )
        for spec in [
            "Apply by Oct. 1st, 2026",
            "Application deadline is 2026-10-01",
            "Posting end date: 10/01/26",
        ]:
            self.assertEqual(deadline(spec), "2026-10-01")
        self.assertEqual(deadline("Founded in 2012. Rolling applications."), "")

    def test_outbox_isolation_and_retry(self):
        for p in schedule.people:
            (self.folder / ("2026-01-01-" + p + ".gz")).write_bytes(b"batch")
        digest = hashlib.sha256(b"batch").hexdigest().encode()
        with (
            patch.object(schedule, "folder", self.folder),
            patch.object(schedule, "request", side_effect=[OSError(), digest, digest]) as req,
        ):
            with self.assertRaises(RuntimeError):
                schedule.send()
            schedule.send()
            schedule.send()
            self.assertEqual(req.call_count, 3)
            self.assertEqual(len(list(self.folder.glob("*.sent"))), 2)
