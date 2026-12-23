"""Offline integration of scripts, archived evidence, assessments and portable reports."""

import contextlib
import gzip
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from importlib.util import find_spec
from unittest.mock import patch
import zipfile

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
try:
    import lake_index as lake
    import research
    import research_recovery as recovery
    import research_rules as rules
    import research_sources as sources
    from role_scope import today
finally:
    sys.path.pop(0)


class Research(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.enterContext(patch.object(sys, "path", [str(APP), *sys.path]))
        self.addCleanup(os.umask, os.umask(0o077))
        self.out = self.root / "results"
        self.db = self.root / "history.sqlite"

    def run_cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as result:
            research.main(["--store", str(self.root), *map(str, args)])
        return json.loads(result.getvalue())

    def archive(self):
        with contextlib.closing(lake.database(self.db)) as db, db:
            db.executescript(lake.SCHEMA)
            for i, person in enumerate(lake.PEOPLE):
                title = ["Python Backend Developer", "Product Owner"][i]
                obj = {
                    "title": title,
                    "company": "=Example",
                    "url": "https://jobs.example.org/position/12",
                    "location": "Durham, NC",
                    "description": "Build Python backend APIs and implement Django software. Five years of experience with SQL and Jira. Define a roadmap and product backlog for a digital payments platform. <script>unsafe()</script> "
                    * 4,
                    "published": str(today()),
                    "checked": "2026-12-12T04:00:00Z",
                    "posting": "abc",
                }
                ref = lake.add(db, person, "Library", obj, "data", i)
                db.execute(
                    "INSERT INTO sightings VALUES(?,?,?,?,?)",
                    (person, "daily", "abc", ref, "2026-12-19T04:00:00Z"),
                )
                lake.add(
                    db,
                    person,
                    "Assessment",
                    {**obj, "assessment": {"reason": f"review {i}", "pitch": "mention delivery"}},
                    "reviews",
                    i,
                )
            lake.add(db, person, "Source text", dict(obj, title="README"), "docs", 1)
            lake.add(
                db, person, "Browser", dict(obj, title="History only", kind="Card"), "browser", 1
            )

    def test_preserve_verify_search_and_restore(self):
        self.assertEqual(len(sources.CATALOG), 93)
        for key in sources.CATALOG:
            name = ("drafts/day/" + key[7:]) if key.startswith("client/") else "research/day/" + key
            self.assertEqual(sources.describe(name)["key"], key)
        f = self.root / "x.py"
        f.write_bytes(b'raise RuntimeError("this must not execute")\r\n')
        names = self.root / "scripts.txt"
        names.write_text("x.py\n")
        f.chmod(0o755)
        z = self.root / "sources.zip"
        self.assertEqual(self.run_cli("preserve", self.root, names, z)["count"], 1)
        self.assertEqual(self.run_cli("sources", z, "--contains", "RUNTIMEERROR")["path"], "x.py")
        self.run_cli("restore", z, self.out)
        self.assertEqual(f.read_bytes(), (self.out / f.name).read_bytes())
        self.assertEqual((self.out / f.name).stat().st_mode & 0o777, 0o700)
        self.assertEqual(0o600, z.stat().st_mode & 0o777)
        self.assertRaises(FileExistsError, self.run_cli, "restore", z, self.out)
        with zipfile.ZipFile(z) as orig, zipfile.ZipFile(self.root / "bad.zip", "w") as bad:
            bad.writestr("inventory.json", orig.read("inventory.json"))
            bad.writestr("text/0001.txt", b"changed")
        self.assertRaises(ValueError, list, sources.inventory(self.root / "bad.zip"))

    def test_no_path_escape_or_dependency_capture(self):
        for name in [
            "../x.py",
            "/tmp/x.sh",
            ".deps/x.py",
            "deps/x.py",
            "x.txt",
            "nested/../../x.py",
            "a\\b.cjs",
        ]:
            self.assertRaises(ValueError, sources.safe, name)
        f = self.root / "x.py"
        f.write_bytes(b"local")
        (self.root / "alias.py").symlink_to(f)
        names = self.root / "allowed"
        names.write_text("alias.py\n")
        self.assertRaises(ValueError, self.run_cli, "preserve", self.root, names, self.out)
        self.assertFalse(self.out.exists())

    def test_recovery_keeps_evidence_and_platform_variants(self):
        z = self.root / "rows.jsonl.gz"
        url = "https://www.linkedin.com/jobs/view/"
        obj = dict(
            title="Card",
            url=url + "something-1234567890",
            kind="Card",
            description="A snippet",
            opaque={"details": [1, 2]},
        )
        with gzip.open(z, "wt") as file:
            for row in [obj, {**obj, "url": url + "1234567890?trk=test"}, {"title": "no URL"}]:
                print(json.dumps(row), file=file)
        page = self.root / "page.html"
        markup = {
            "@graph": [
                {
                    "@type": "JobPosting",
                    "title": "Analyst",
                    "description": "<p>Build dashboards.</p>",
                    "hiringOrganization": {"name": "Example"},
                }
            ]
        }
        page.write_text(
            '<link rel="canonical" href="https://jobs.example.org/abc"><script type="application/ld+json">'
            + json.dumps(markup)
            + "</script>"
        )
        counts = self.run_cli("recover", self.out, z, page)
        self.assertEqual(
            (counts["repeated"], counts["unmatched"], counts["descriptions"], counts["cards"]),
            (1, 1, 1, 2),
        )
        rows = list(map(json.loads, (self.out / "records.jsonl").read_text().splitlines()))
        self.assertEqual(rows[0]["raw_record"], obj)
        self.assertNotIn("full_description", rows[0])
        self.assertEqual(rows[2]["company"], "Example")
        self.assertEqual(rows[2]["full_description"], "Build dashboards.")
        self.assertEqual(z.read_bytes(), (self.out / "inputs/00001.bin").read_bytes())
        self.assertEqual(counts, self.run_cli("verify", self.out))
        self.assertRaises(FileExistsError, self.run_cli, "recover", self.out, z)
        (self.out / "records.jsonl").write_bytes(b"")
        self.assertRaises(ValueError, self.run_cli, "verify", self.out)

    def test_workday_csv_and_bad_link(self):
        f = self.root / "job.json"
        job = dict(
            title="Developer",
            externalUrl="https://demo.wd1.myworkdayjobs.com/jobs/1",
            jobDescription="Build Python APIs",
        )
        f.write_text(json.dumps(dict(jobPostingInfo=job)))
        table = self.root / "jobs.csv"
        table.write_text(
            "title,url,description\nAnalyst,https://jobs.example.org/analyst,Analyze\nInvalid,https://user@jobs.example.org/api,Invalid link\n"
        )
        result = self.run_cli("recover", self.out, f, table)
        self.assertEqual(result["descriptions"], 2)
        self.assertEqual(result["unmatched"], 1)
        self.assertFalse(recovery.public_url("javascript:alert(1)"))
        self.assertFalse(recovery.platform_id("https://notlinkedin.com/jobs/view/1234567890"))

    def test_corrupt_input_never_publishes(self):
        f = self.root / "bad.json"
        f.write_text(
            json.dumps(
                dict(
                    title="Job",
                    url="https://example.org/job",
                    full_description="wrong",
                    description_sha256="bad",
                )
            )
        )
        self.assertRaises(ValueError, self.run_cli, "recover", self.out, f)
        self.assertFalse(self.out.exists())
        f.write_text("{")
        self.assertRaises(ValueError, self.run_cli, "recover", self.out, f)
        self.assertFalse(self.out.exists())

    def test_skills_passages_and_experience(self):
        body = "Gather requirements using Jira and SQL. SQL skills required. Five years of experience with payments. Preferred certification CBAP."
        row = rules.analyze(lake.PEOPLE[1], "Business Analyst", body, "", False)
        self.assertEqual(row["client_family"], "Business analysis")
        self.assertEqual(row["experience"][0]["years"], 5)
        self.assertIn("CBAP", row["skills"])
        self.assertIn("preference", row["excerpts"])
        for v in row["skills"].values():
            self.assertEqual(body[v["start"] : v["end"]], v["text"])
        self.assertEqual(
            rules.classify(dict(title="Scrum Master", category="", description=body * 10)),
            "Scrum & Agile",
        )
        self.assertEqual(
            rules.classify(dict(title="Product Analyst", category="", description=body * 10)),
            "Product analysis",
        )

    def test_private_reports_and_date_boundary(self):
        self.archive()
        before = recovery.sha(self.db)
        result = self.run_cli(
            "report",
            self.out,
            "--nc",
            "--reviewed",
            "--since",
            "2026-12-18",
            "--until",
            "2026-12-18",
            "--query",
            "Python",
        )
        self.assertEqual(result["profiles"], dict.fromkeys(lake.PEOPLE, 1))
        self.assertEqual(before, recovery.sha(self.db))
        rows = list(map(json.loads, (self.out / "results.jsonl").read_text().splitlines()))
        self.assertEqual([r["reviews"][0]["reason"] for r in rows], ["review 0", "review 1"])
        self.assertEqual(rows[0]["observation_day"], "2026-12-18")
        self.assertNotIn("<script>", (self.out / "index.html").read_text())
        self.assertIn("'=Example", (self.out / "jobs.csv").read_text())
        self.assertEqual(self.run_cli("verify", self.out), result)
        self.assertEqual(
            json.loads((self.out / "manifest.json").read_text())["summary"]["skill_mentions"][
                lake.PEOPLE[0]
            ]["SQL"],
            1,
        )
        past = self.run_cli(
            "report", self.root / "history", "--profile", lake.PEOPLE[1], "--layer", "history"
        )
        self.assertEqual(past["profiles"][lake.PEOPLE[1]], 2)

    def test_corrupt_database_fails_closed(self):
        self.archive()
        with contextlib.closing(lake.database(self.db)) as db, db:
            db.execute("UPDATE jobs SET digest='broken' WHERE id=1")
        self.assertRaises(ValueError, self.run_cli, "report", self.out)
        self.assertFalse(self.out.exists())

    @unittest.skipUnless(find_spec("reportlab") and find_spec("pypdf"), "requires reporting extras")
    def test_split_and_clickable_links(self):
        import research_pdf

        self.archive()
        result = self.run_cli("report", self.out, "--pdf")
        self.assertEqual(result["pdfs"], 1)
        path = self.out / "brief-00001.pdf"
        self.assertEqual(
            research_pdf.links(path.read_bytes()), ["https://jobs.example.org/position/12"] * 2
        )
        split = self.root / "split"
        result = self.run_cli("report", split, "--pdf", "--pdf-bytes", path.stat().st_size - 1)
        self.assertEqual(result["pdfs"], 2)
        self.assertEqual(self.run_cli("verify", split), result)
        self.assertRaises(
            ValueError, self.run_cli, "report", self.root / "tiny", "--pdf", "--pdf-bytes", "100"
        )

    @unittest.skipUnless(find_spec("duckdb"), "requires DuckDB")
    def test_parquet(self):
        import duckdb

        p = self.root / "feed.parquet"
        with duckdb.connect() as db:
            db.sql(
                "SELECT 'Analyst' AS title, 'https://example.org/job' AS url, 'Support billing' AS description"
            ).write_parquet(str(p))
        self.assertEqual(self.run_cli("recover", self.out, p)["descriptions"], 1)
