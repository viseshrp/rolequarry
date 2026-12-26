"""Comprehensive tests for browser capture ingest, auth, sanitization, migration, search and assessments."""

import concurrent.futures
import copy
import gzip
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
FIXTURES = json.loads((ROOT / "docs" / "capture-contract-fixtures.json").read_text(encoding="utf-8"))

with patch.object(sys, "path", [str(APP), *sys.path]):
    import capture_assess
    import capture_auth
    import capture_sanitize
    import capture_store
    import dossier
    import lake_index
    import lake_search
    import lake_web
    import quarry
    import research_report

FIXED_NOW = datetime(2026, 12, 25, 19, 30, 0, tzinfo=timezone.utc)


def fixed_clock():
    return FIXED_NOW


def make_capture(**overrides):
    data = copy.deepcopy(FIXTURES["valid_engineering_capture"])
    for key, val in overrides.items():
        if key in ("source", "job", "extraction") and isinstance(val, dict):
            data[key].update(val)
        else:
            data[key] = val
    return data


async def asgi_call(app, method, path, *, body=b"", headers=None, client=("127.0.0.1", 5555), query=b""):
    sent = []
    chunks = [body] if body else []

    async def receive():
        if chunks:
            return {"type": "http.request", "body": chunks.pop(0), "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    raw_headers = [(k.lower().encode("ascii"), v.encode("latin1")) for k, v in (headers or {}).items()]
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query,
        "headers": raw_headers,
        "client": client,
        "scheme": "https",
    }
    await app(scope, receive, send)
    start = sent[0]
    resp_headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in start.get("headers", [])}
    resp_body = b"".join(m.get("body", b"") for m in sent[1:])
    return start["status"], resp_headers, resp_body


class CaptureBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = self.root / "store"
        self.private = self.root / "private"
        self.private.mkdir(mode=0o700)
        quarry.initialize(self.store)
        self.db_path = self.store / quarry.DB

    def test_auth_key_issue_verify_rotate_revoke_and_isolation(self):
        issued = capture_auth.issue_key(self.private, label="Mac Chrome")
        token = issued["key"]
        key_id = issued["id"]
        self.assertTrue(token.startswith("rqk_"))
        self.assertEqual(
            (self.private / capture_auth.KEY_FILE).stat().st_mode & 0o777, 0o600
        )
        raw_file = (self.private / capture_auth.KEY_FILE).read_text(encoding="utf-8")
        self.assertNotIn(token, raw_file)

        listed = capture_auth.list_keys(self.private)
        self.assertEqual(len(listed), 1)
        self.assertTrue(listed[0]["active"])
        self.assertNotIn("digest_hex", listed[0])
        self.assertNotIn("salt_hex", listed[0])

        verified_id, err = capture_auth.verify_authorization(self.private, f"Bearer {token}")
        self.assertEqual((verified_id, err), (key_id, None))
        self.assertEqual(capture_auth.verify_authorization(self.private, ""), (None, "auth_required"))
        self.assertEqual(
            capture_auth.verify_authorization(self.private, "Bearer rqk_0000000000000000_" + "a" * 40),
            (None, "auth_invalid"),
        )

        rotated = capture_auth.rotate_key(self.private, label="New Chrome", revoke_id=key_id)
        self.assertEqual(
            capture_auth.verify_authorization(self.private, f"Bearer {token}"),
            (None, "auth_revoked"),
        )
        self.assertEqual(
            capture_auth.verify_authorization(self.private, f"Bearer {rotated['key']}"),
            (rotated["id"], None),
        )

        # Verify no key material exists anywhere in SQLite
        with closing(lake_index.database(self.db_path)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("extension_keys", tables)

    def test_html_sanitization_and_url_cleaning(self):
        payload = copy.deepcopy(FIXTURES["unsafe_html_capture"])
        res = capture_store.ingest_capture(
            self.db_path,
            payload,
            idempotency_key=payload["request_id"],
            store_dir=self.store,
            private_dir=self.private,
            run_assessments="sync",
            clock=fixed_clock,
        )
        self.assertEqual(res["result"], "saved")
        with closing(lake_index.database(self.db_path)) as db:
            detail = capture_store.get_capture_detail(db, res["posting_id"], 1)
        html_out = detail["sanitized_html"]
        for forbidden in ("<script", "onclick", "onerror", "<img", "<iframe", "<form", "<input", "javascript:", "evil.example", "tracker.example"):
            self.assertNotIn(forbidden, html_out.lower())
        self.assertIn("Build resilient Python REST APIs and SQL pipelines.", html_out)
        self.assertIn('href="https://careers.harbor-tech.example.org/benefits"', html_out)
        self.assertIn("Bad Link", html_out)
        # Sensitive token removed and warning recorded without retaining secret
        self.assertNotIn("secret123", json.dumps(detail))
        self.assertTrue(any("sensitive" in w.lower() for w in res["warnings"]))
        self.assertEqual(detail["record"]["apply_url"], "")

    def test_idempotency_conflict_and_concurrent_saves(self):
        payload = make_capture()
        first = capture_store.ingest_capture(
            self.db_path, payload, idempotency_key=payload["request_id"], store_dir=self.store, run_assessments="sync", clock=fixed_clock
        )
        second = capture_store.ingest_capture(
            self.db_path, payload, idempotency_key=payload["request_id"], store_dir=self.store, run_assessments="sync", clock=fixed_clock
        )
        self.assertEqual(first["posting_id"], second["posting_id"])
        self.assertEqual(first["version"], second["version"])
        self.assertTrue(second.get("replayed"))

        # Conflicting payload with same request_id
        conflict_payload = make_capture(job={"salary_text": "$190,000 - $210,000"})
        with self.assertRaises(capture_store.CaptureError) as ctx:
            capture_store.ingest_capture(
                self.db_path, conflict_payload, idempotency_key=payload["request_id"], run_assessments="sync", clock=fixed_clock
            )
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "idempotency_conflict")

        # Concurrent saves of a new posting from two installations
        p1 = make_capture(
            request_id="concurrent-req-install-a-001",
            source={
                "job_id": "conc-500",
                "requisition_id": "ENG-500",
                "original_url": "https://jobs.example.org/openings/500",
                "canonical_url": "https://jobs.example.org/openings/500",
                "apply_url": "",
            },
        )
        p2 = make_capture(
            request_id="concurrent-req-install-b-002",
            source={
                "job_id": "conc-500",
                "requisition_id": "ENG-500",
                "original_url": "https://jobs.example.org/openings/500",
                "canonical_url": "https://jobs.example.org/openings/500",
                "apply_url": "",
            },
        )
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(
                capture_store.ingest_capture,
                self.db_path, p1, idempotency_key=p1["request_id"], run_assessments="sync", clock=fixed_clock
            )
            f2 = pool.submit(
                capture_store.ingest_capture,
                self.db_path, p2, idempotency_key=p2["request_id"], run_assessments="sync", clock=fixed_clock
            )
            r1, r2 = f1.result(), f2.result()
        self.assertEqual(r1["posting_id"], r2["posting_id"])
        self.assertEqual({r1["result"], r2["result"]}, {"saved", "already_saved"})
        with closing(lake_index.database(self.db_path)) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM capture_versions WHERE posting_id=?", (r1["posting_id"],)).fetchone()[0],
                1,
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM capture_assessments WHERE posting_id=?", (r1["posting_id"],)).fetchone()[0],
                2,
            )

    def test_versioning_salary_visa_revert_unchanged_and_delayed_observation(self):
        # v1: original posting
        p1 = make_capture(request_id="ver-req-0001", captured_at="2026-12-25T10:00:00Z")
        r1 = capture_store.ingest_capture(self.db_path, p1, idempotency_key=p1["request_id"], run_assessments="sync", clock=fixed_clock)
        self.assertEqual((r1["result"], r1["version"]), ("saved", 1))

        # Unchanged rerun with different tracking URL, whitespace & relative age drift -> already_saved
        p_same = make_capture(
            request_id="ver-req-0002",
            captured_at="2026-12-25T11:00:00Z",
            source={"original_url": "https://jobs.example.org/openings/481?utm_campaign=fall&trk=xyz"},
            job={
                "date_posted_raw": "Posted 4 days ago",
                "full_text": "Build  Python APIs with FastAPI and PostgreSQL for high-throughput services.\n\n\nDesign distributed backend systems, write automated pytest suites, and mentor teammates. Work in Raleigh twice a week. H-1B transfers considered.\n\nFinal paragraph sentinel: quartz-backend-anchor-481.",
            },
        )
        r_same = capture_store.ingest_capture(self.db_path, p_same, idempotency_key=p_same["request_id"], run_assessments="sync", clock=fixed_clock)
        self.assertEqual((r_same["result"], r_same["version"]), ("already_saved", 1))

        # v2: salary-only change
        p2 = make_capture(
            request_id="ver-req-0003",
            captured_at="2026-12-25T12:00:00Z",
            job={"salary_text": "$160,000 to $195,000 per year", "salary_min": 160000, "salary_max": 195000},
        )
        r2 = capture_store.ingest_capture(self.db_path, p2, idempotency_key=p2["request_id"], run_assessments="sync", clock=fixed_clock)
        self.assertEqual((r2["result"], r2["version"]), ("updated", 2))

        # v3: visa-only change (explicit refusal) -> updates developer assessment on v3 without altering v1/v2!
        p3 = make_capture(
            request_id="ver-req-0004",
            captured_at="2026-12-25T13:00:00Z",
            job={
                "salary_text": "$160,000 to $195,000 per year",
                "salary_min": 160000,
                "salary_max": 195000,
                "sponsorship_text": "We will not sponsor work visas now or in the future.",
                "full_text": p1["job"]["full_text"].replace("H-1B transfers considered.", "We will not sponsor work visas now or in the future."),
                "sanitized_html": p1["job"]["sanitized_html"].replace("H-1B transfers considered.", "We will not sponsor work visas now or in the future."),
            },
        )
        r3 = capture_store.ingest_capture(self.db_path, p3, idempotency_key=p3["request_id"], run_assessments="sync", clock=fixed_clock)
        self.assertEqual((r3["result"], r3["version"]), ("updated", 3))

        # Delayed earlier observation (captured at 09:00 before v3) must NOT replace v3
        p_delayed = make_capture(
            request_id="ver-req-0005",
            captured_at="2026-12-25T09:00:00Z",
            job={"salary_text": "$130,000 to $150,000 per year"},
        )
        r_del = capture_store.ingest_capture(self.db_path, p_delayed, idempotency_key=p_delayed["request_id"], run_assessments="sync", clock=fixed_clock)
        self.assertEqual((r_del["result"], r_del["version"]), ("already_saved", 3))

        # v4: revert back to v1 content (A -> B -> C -> A)
        p4 = make_capture(request_id="ver-req-0006", captured_at="2026-12-25T14:00:00Z")
        r4 = capture_store.ingest_capture(self.db_path, p4, idempotency_key=p4["request_id"], run_assessments="sync", clock=fixed_clock)
        self.assertEqual((r4["result"], r4["version"]), ("updated", 4))

        with closing(lake_index.database(self.db_path)) as db:
            d1 = capture_store.get_capture_detail(db, r1["posting_id"], 1)
            d3 = capture_store.get_capture_detail(db, r1["posting_id"], 3)
            d4 = capture_store.get_capture_detail(db, r1["posting_id"], 4)
            self.assertEqual([v["version"] for v in d4["versions"]], [4, 3, 2, 1])
            # Storage shared between v1 and v4 (same underlying job_id)
            self.assertEqual(d1["id"], d4["id"])
            # v1 keeps H-1B transfer Strong fit; v3 has refusal Weak fit; v4 restored to Strong fit
            a1 = {a["profile"]: a for a in d1["capture_assessments"]}
            a3 = {a["profile"]: a for a in d3["capture_assessments"]}
            a4 = {a["profile"]: a for a in d4["capture_assessments"]}
            self.assertEqual(a1["developer"]["details"]["sponsorship"]["category"], "h1b_transfer_explicit")
            self.assertEqual(a1["developer"]["fit_label"], "Strong fit")
            self.assertEqual(a3["developer"]["details"]["sponsorship"]["category"], "refusal")
            self.assertEqual(a3["developer"]["fit_label"], "Weak fit")
            self.assertEqual(a4["developer"]["fit_label"], "Strong fit")

            # Now close the posting in v5 -> must NOT leave v4 looking active!
            p5 = make_capture(
                request_id="ver-req-0007",
                captured_at="2026-12-25T15:00:00Z",
                job={"closed": True},
            )
        r5 = capture_store.ingest_capture(self.db_path, p5, idempotency_key=p5["request_id"], run_assessments="sync", clock=fixed_clock)
        self.assertEqual((r5["result"], r5["version"], r5["active_eligible"]), ("updated", 5, False))
        with closing(lake_index.database(self.db_path)) as db:
            self.assertEqual(lake_search.search_jobs(db, {"mode": "active"}, 30), [])
            self.assertTrue(len(lake_search.search_jobs(db, {"mode": "history"}, 30)) >= 1)

    def test_identity_aliases_and_no_false_merges(self):
        # Same title & reused requisition ID at two different employers -> must stay distinct!
        emp_a = make_capture(
            request_id="id-emp-a-0001",
            source={
                "site": "workday",
                "tenant": "alpha-corp",
                "job_id": "REQ-100",
                "requisition_id": "ENG-481",
                "canonical_url": "https://alpha.wd5.myworkdayjobs.com/en-US/jobs/job/Raleigh/Backend_REQ-100",
                "original_url": "https://alpha.wd5.myworkdayjobs.com/en-US/jobs/job/Raleigh/Backend_REQ-100",
                "apply_url": "",
            },
            job={"employer": "Alpha Corp"},
        )
        emp_b = make_capture(
            request_id="id-emp-b-0002",
            source={
                "site": "workday",
                "tenant": "beta-corp",
                "job_id": "REQ-100",
                "requisition_id": "ENG-481",
                "canonical_url": "https://beta.wd5.myworkdayjobs.com/en-US/jobs/job/Raleigh/Backend_REQ-100",
                "original_url": "https://beta.wd5.myworkdayjobs.com/en-US/jobs/job/Raleigh/Backend_REQ-100",
                "apply_url": "",
            },
            job={"employer": "Beta Corp"},
        )
        ra = capture_store.ingest_capture(self.db_path, emp_a, idempotency_key=emp_a["request_id"], run_assessments="sync", clock=fixed_clock)
        rb = capture_store.ingest_capture(self.db_path, emp_b, idempotency_key=emp_b["request_id"], run_assessments="sync", clock=fixed_clock)
        self.assertNotEqual(ra["posting_id"], rb["posting_id"])

        # Same search URL, different selected LinkedIn job IDs -> separate postings
        li_a = make_capture(
            request_id="id-li-a-0003",
            source={
                "site": "linkedin",
                "tenant": "",
                "job_id": "4001112221",
                "requisition_id": "",
                "original_url": "https://www.linkedin.com/jobs/search/?keywords=python&currentJobId=4001112221",
                "canonical_url": "https://www.linkedin.com/jobs/view/4001112221",
                "apply_url": "",
            },
        )
        li_b = make_capture(
            request_id="id-li-b-0004",
            source={
                "site": "linkedin",
                "tenant": "",
                "job_id": "4001112222",
                "requisition_id": "",
                "original_url": "https://www.linkedin.com/jobs/search/?keywords=python&currentJobId=4001112222",
                "canonical_url": "https://www.linkedin.com/jobs/view/4001112222",
                "apply_url": "",
            },
        )
        rla = capture_store.ingest_capture(self.db_path, li_a, idempotency_key=li_a["request_id"], run_assessments="sync", clock=fixed_clock)
        rlb = capture_store.ingest_capture(self.db_path, li_b, idempotency_key=li_b["request_id"], run_assessments="sync", clock=fixed_clock)
        self.assertNotEqual(rla["posting_id"], rlb["posting_id"])

        # Verified alias: board capture links via apply_url to employer Greenhouse posting -> one canonical posting, both links preserved!
        gh = copy.deepcopy(FIXTURES["valid_product_capture"])
        r_gh = capture_store.ingest_capture(self.db_path, gh, idempotency_key=gh["request_id"], run_assessments="sync", clock=fixed_clock)
        board_alias = copy.deepcopy(FIXTURES["valid_product_capture"])
        board_alias["request_id"] = "alias-board-save-0005"
        board_alias["source"] = {
            "site": "linkedin",
            "tenant": "",
            "job_id": "4099887766",
            "original_url": "https://www.linkedin.com/jobs/view/4099887766?trk=public_jobs",
            "canonical_url": "https://www.linkedin.com/jobs/view/4099887766",
            "apply_url": "https://job-boards.greenhouse.io/copper-finch/jobs/7702",
        }
        r_alias = capture_store.ingest_capture(
            self.db_path, board_alias, idempotency_key=board_alias["request_id"], run_assessments="sync", clock=fixed_clock
        )
        self.assertEqual(r_gh["posting_id"], r_alias["posting_id"])
        with closing(lake_index.database(self.db_path)) as db:
            det = capture_store.get_capture_detail(db, r_gh["posting_id"])
            urls = {a["source_url"] for a in det["aliases"]}
            self.assertIn("https://job-boards.greenhouse.io/copper-finch/jobs/7702", urls)
            self.assertIn("https://www.linkedin.com/jobs/view/4099887766", urls)
            # Searchable by EITHER URL
            by_gh = lake_search.search_jobs(db, {"mode": "active", "q": "https://job-boards.greenhouse.io/copper-finch/jobs/7702"}, 30)
            by_li = lake_search.search_jobs(db, {"mode": "active", "q": "https://www.linkedin.com/jobs/view/4099887766"}, 30)
            self.assertEqual([r["id"] for r in by_gh], [r["id"] for r in by_li])

    def test_independent_dual_profile_assessments_and_recovery(self):
        # 1. Dev-only (H-1B transfer)
        dev_res = capture_store.ingest_capture(
            self.db_path, make_capture(request_id="fit-dev-0001"), idempotency_key="fit-dev-0001", run_assessments="sync", clock=fixed_clock
        )
        # 2. Product-only
        prod_cap = copy.deepcopy(FIXTURES["valid_product_capture"])
        prod_cap["request_id"] = "fit-prod-0002"
        prod_res = capture_store.ingest_capture(
            self.db_path, prod_cap, idempotency_key="fit-prod-0002", run_assessments="sync", clock=fixed_clock
        )
        # 3. Infra/Ops title -> Out of scope for developer
        ops_cap = make_capture(
            request_id="fit-ops-0003",
            source={"job_id": "ops-1", "requisition_id": "OPS-1", "original_url": "https://jobs.example.org/openings/ops-1", "canonical_url": "https://jobs.example.org/openings/ops-1", "apply_url": ""},
            job={
                "title": "Senior DevOps Infrastructure Engineer",
                "sponsorship_text": "Visa sponsorship is available for qualified candidates.",
                "full_text": "Manage Kubernetes clusters, Terraform modules, on-call rotation, and PagerDuty incidents. Visa sponsorship is available for qualified candidates.",
            },
        )
        ops_res = capture_store.ingest_capture(
            self.db_path, ops_cap, idempotency_key="fit-ops-0003", run_assessments="sync", clock=fixed_clock
        )
        # 4. Affirmative H-1B sponsorship without "transfer" + remote contradiction
        aff_cap = make_capture(
            request_id="fit-aff-0004",
            source={"job_id": "aff-1", "requisition_id": "AFF-1", "original_url": "https://jobs.example.org/openings/aff-1", "canonical_url": "https://jobs.example.org/openings/aff-1", "apply_url": ""},
            job={
                "title": "Python Backend Developer",
                "work_mode": "Remote",
                "locations": ["Remote, US"],
                "sponsorship_text": "We will sponsor H-1B work visas for qualified engineers.",
                "full_text": "Build Python backend services and FastAPI REST APIs with PostgreSQL. We will sponsor H-1B work visas for qualified engineers. Note: 3 days per week in the office in Raleigh is required.",
            },
        )
        aff_res = capture_store.ingest_capture(
            self.db_path, aff_cap, idempotency_key="fit-aff-0004", run_assessments="sync", clock=fixed_clock
        )
        # 5. Neither fit (hospitality role, silent sponsorship)
        neither_cap = make_capture(
            request_id="fit-none-0005",
            source={"job_id": "none-1", "requisition_id": "NONE-1", "original_url": "https://jobs.example.org/openings/none-1", "canonical_url": "https://jobs.example.org/openings/none-1", "apply_url": ""},
            job={
                "title": "Banquet Coordinator",
                "sponsorship_text": "",
                "full_text": "Coordinate dining room setup, event catering logistics, and guest schedules for evening banquets. Agile team spirit.",
            },
        )
        neither_res = capture_store.ingest_capture(
            self.db_path, neither_cap, idempotency_key="fit-none-0005", run_assessments="sync", clock=fixed_clock
        )

        with closing(lake_index.database(self.db_path)) as db:
            d_dev = {a["profile"]: a for a in capture_store.get_capture_detail(db, dev_res["posting_id"])["capture_assessments"]}
            self.assertEqual(d_dev["developer"]["fit_label"], "Strong fit")
            self.assertEqual(d_dev["product"]["fit_label"], "Weak fit")

            d_prod = {a["profile"]: a for a in capture_store.get_capture_detail(db, prod_res["posting_id"])["capture_assessments"]}
            self.assertEqual(d_prod["product"]["fit_label"], "Strong fit")
            self.assertEqual(d_prod["developer"]["fit_label"], "Weak fit")

            d_ops = {a["profile"]: a for a in capture_store.get_capture_detail(db, ops_res["posting_id"])["capture_assessments"]}
            self.assertEqual(d_ops["developer"]["fit_label"], "Out of scope")
            self.assertEqual(d_ops["developer"]["details"]["sponsorship"]["category"], "sponsorship_affirmative")

            d_aff = {a["profile"]: a for a in capture_store.get_capture_detail(db, aff_res["posting_id"])["capture_assessments"]}
            self.assertEqual(d_aff["developer"]["fit_label"], "Strong fit")
            self.assertEqual(d_aff["developer"]["details"]["sponsorship"]["category"], "sponsorship_affirmative")
            self.assertTrue(d_aff["developer"]["details"]["location"]["contradictions"])

            d_none = {a["profile"]: a for a in capture_store.get_capture_detail(db, neither_res["posting_id"])["capture_assessments"]}
            self.assertEqual(d_none["developer"]["fit_label"], "Weak fit")
            self.assertEqual(d_none["product"]["fit_label"], "Weak fit")
            self.assertEqual(d_none["developer"]["details"]["sponsorship"]["category"], "ambiguous")

        # Missing profile inputs -> honest unavailable state
        (self.private / "profiles.json").write_text(
            json.dumps({"profiles": [{"id": "developer", "track": "engineering", "configured": False}, {"id": "product", "track": "product", "configured": True}]}),
            encoding="utf-8",
        )
        unavail = capture_store.ingest_capture(
            self.db_path,
            make_capture(request_id="fit-unavail-0006", source={"job_id": "unavail-1", "requisition_id": "UNAV-1", "original_url": "https://jobs.example.org/openings/unavail-1", "canonical_url": "https://jobs.example.org/openings/unavail-1", "apply_url": ""}),
            idempotency_key="fit-unavail-0006",
            private_dir=self.private,
            run_assessments="sync",
            clock=fixed_clock,
        )
        with closing(lake_index.database(self.db_path)) as db:
            d_un = {a["profile"]: a for a in capture_store.get_capture_detail(db, unavail["posting_id"])["capture_assessments"]}
            self.assertEqual(d_un["developer"]["status"], "unavailable")
            self.assertEqual(d_un["product"]["status"], "ready")
        (self.private / "profiles.json").unlink()

        # Assessment failure does NOT roll back capture, and recover_assessments fixes it
        with patch.object(capture_assess, "evaluate_profile", side_effect=RuntimeError("boom")):
            fail_res = capture_store.ingest_capture(
                self.db_path,
                make_capture(request_id="fit-fail-0007", source={"job_id": "fail-1", "requisition_id": "FAIL-1", "original_url": "https://jobs.example.org/openings/fail-1", "canonical_url": "https://jobs.example.org/openings/fail-1", "apply_url": ""}),
                idempotency_key="fit-fail-0007",
                run_assessments="sync",
                clock=fixed_clock,
            )
        self.assertEqual(fail_res["result"], "saved")
        self.assertEqual(fail_res["assessment_state"], "failed")
        recovered = capture_store.recover_assessments(self.db_path, clock=fixed_clock)
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["state"], "ready")

    def test_date_boundary_rules_and_search_visibility(self):
        today = FIXED_NOW.astimezone(capture_store.role_scope.EASTERN).date()
        cases = [
            ("missing", "", None, False, "missing_date"),
            ("day89", str(today - timedelta(days=89)), None, True, ""),
            ("day90", str(today - timedelta(days=90)), None, True, ""),
            ("day91", str(today - timedelta(days=91)), None, False, "older_than_90_days"),
            ("future", str(today + timedelta(days=2)), None, False, "future_date"),
            ("closes-today", str(today - timedelta(days=5)), str(today), False, "closed_or_expired"),
            ("closes-tomorrow", str(today - timedelta(days=5)), str(today + timedelta(days=1)), True, ""),
        ]
        # Note: SQLite active view uses current system localtime; test eligibility using system local date too!
        with closing(lake_index.database(self.db_path)) as db:
            sql_today = datetime.fromisoformat(db.execute("SELECT date('now','localtime')").fetchone()[0]).date()
        now_for_sql = datetime(sql_today.year, sql_today.month, sql_today.day, 15, 0, tzinfo=timezone.utc)
        for name, posted, closes, expected_active, expected_reason in cases:
            # Recompute dates relative to sql_today so SQLite active view matches controlled clock
            if name == "day89":
                posted = str(sql_today - timedelta(days=89))
            elif name == "day90":
                posted = str(sql_today - timedelta(days=90))
            elif name == "day91":
                posted = str(sql_today - timedelta(days=91))
            elif name == "future":
                posted = str(sql_today + timedelta(days=2))
            elif name == "closes-today":
                posted = str(sql_today - timedelta(days=5))
                closes = str(sql_today)
            elif name == "closes-tomorrow":
                posted = str(sql_today - timedelta(days=5))
                closes = str(sql_today + timedelta(days=1))
            cap = make_capture(
                request_id=f"date-case-{name}-001",
                source={
                    "job_id": f"d-{name}",
                    "requisition_id": f"REQ-{name}",
                    "original_url": f"https://jobs.example.org/openings/{name}",
                    "canonical_url": f"https://jobs.example.org/openings/{name}",
                    "apply_url": "",
                },
                job={
                    "date_posted": posted,
                    "date_posted_raw": "" if not posted else posted,
                    "date_posted_basis": "structured" if posted else "missing",
                    "valid_through": closes,
                    "title": f"Python Role {name}",
                },
            )
            res = capture_store.ingest_capture(
                self.db_path, cap, idempotency_key=cap["request_id"], run_assessments="sync", clock=lambda: now_for_sql
            )
            self.assertEqual(res["active_eligible"], expected_active, name)
            self.assertEqual(res["eligibility_reason"], expected_reason, name)

        with closing(lake_index.database(self.db_path)) as db:
            active_titles = {r["title"] for r in lake_search.search_jobs(db, {"mode": "active"}, 30)}
            self.assertEqual(active_titles, {"Python Role day89", "Python Role day90", "Python Role closes-tomorrow"})
            # Single shared row visible in combined view AND both profile filters!
            combined = lake_search.search_jobs(db, {"mode": "active", "q": "quartz-backend-anchor-481"}, 30)
            dev_only = lake_search.search_jobs(db, {"mode": "active", "person": "developer", "q": "quartz-backend-anchor-481"}, 30)
            prod_only = lake_search.search_jobs(db, {"mode": "active", "person": "product", "q": "quartz-backend-anchor-481"}, 30)
            self.assertEqual(len(combined), 3)
            self.assertEqual([r["id"] for r in dev_only], [r["id"] for r in combined])
            self.assertEqual([r["id"] for r in prod_only], [r["id"] for r in combined])
            # All 7 exist in history
            self.assertEqual(len(lake_search.search_jobs(db, {"mode": "history"}, 30)), 7)

    def test_populated_archive_migration_replay_and_restore(self):
        # Build a pre-migration legacy schema archive with Library + Assessment + journal runs
        legacy_db = self.root / "legacy" / "history.sqlite"
        legacy_db.parent.mkdir(mode=0o700)
        legacy_schema = """
        CREATE TABLE jobs(
         id INTEGER PRIMARY KEY, person TEXT, layer TEXT, kind TEXT, category TEXT, title TEXT,
         employer TEXT, location TEXT, geography TEXT, source TEXT, url TEXT, posted TEXT,
         closes TEXT, checked TEXT, posting TEXT, record TEXT, label TEXT, has_body INTEGER,
         digest TEXT UNIQUE, payload BLOB NOT NULL);
        CREATE INDEX by_profile ON jobs(person,layer,id);
        CREATE INDEX by_type ON jobs(layer,id);
        CREATE INDEX by_job ON jobs(person,posting,layer,checked DESC,id DESC);
        CREATE INDEX by_record ON jobs(person,posting,record);
        CREATE INDEX by_url ON jobs(url);
        CREATE VIRTUAL TABLE terms USING fts5(words,content='',detail=none);
        CREATE TABLE provenance(origin TEXT, position TEXT, job INTEGER REFERENCES jobs(id), PRIMARY KEY(origin,position)) WITHOUT ROWID;
        CREATE TABLE runs(person TEXT,run TEXT,sha TEXT,observed INTEGER,PRIMARY KEY(person,run));
        CREATE TABLE sightings(person TEXT,run TEXT,posting TEXT,job INTEGER REFERENCES jobs(id),checked TEXT, PRIMARY KEY(person,run,posting)) WITHOUT ROWID;
        CREATE TABLE coverage(person TEXT,run TEXT,summary TEXT,PRIMARY KEY(person,run));
        CREATE TABLE evidence(person TEXT,source_id INTEGER,job INTEGER REFERENCES jobs(id), sha TEXT,compressed BLOB,PRIMARY KEY(person,source_id));
        CREATE TABLE attachments(person TEXT,path TEXT,sha TEXT,bytes INTEGER,content BLOB,PRIMARY KEY(person,path,sha));
        CREATE TABLE sources(path TEXT PRIMARY KEY,sha TEXT,bytes INTEGER,rows INTEGER,notes TEXT);
        CREATE TABLE feeds(path TEXT PRIMARY KEY,sha TEXT,bytes INTEGER,rows INTEGER);
        CREATE TABLE assessments(number INTEGER PRIMARY KEY,grade TEXT,rank TEXT,title TEXT,employer TEXT, location TEXT,category TEXT,reason TEXT,pitch TEXT,cautions TEXT,status TEXT,url TEXT,original TEXT);
        CREATE TABLE reviewed(number INTEGER REFERENCES assessments(number),job INTEGER REFERENCES jobs(id), PRIMARY KEY(number,job));
        CREATE VIEW history AS SELECT id,person,layer,kind,category,title,employer,location,geography, source,url,posted,closes,checked,posting,record,label,has_body,digest FROM jobs;
        CREATE VIEW active AS SELECT * FROM history j WHERE layer='Library' AND kind='Description' AND has_body=1 AND url LIKE 'https://%' AND posted BETWEEN date('now','localtime','-90 days') AND date('now','localtime') AND (closes='' OR closes>date('now','localtime')) AND j.id=(SELECT id FROM jobs k WHERE k.person=j.person AND k.posting=j.posting AND k.layer='Library' ORDER BY checked DESC,id DESC LIMIT 1);
        """
        with closing(lake_index.database(legacy_db)) as db, db:
            db.executescript(legacy_schema)
            today_str = db.execute("SELECT date('now','localtime')").fetchone()[0]
            lib_id = lake_index.add(
                db,
                "developer",
                "Library",
                {
                    "title": "Existing Library Role",
                    "company": "Old Co",
                    "location": "Raleigh, NC",
                    "url": "https://old.example.org/jobs/1",
                    "description": "Legacy Python role",
                    "published": today_str,
                    "checked": today_str,
                },
                "journal/old",
                1,
            )
            rev_id = lake_index.add(
                db,
                "developer",
                "Assessment",
                {"title": "Existing Library Role", "url": "https://old.example.org/jobs/1", "assessment": {"grade": "Strong", "reason": "Human review"}},
                "reviews/old",
                1,
            )
            db.execute("INSERT INTO assessments(number,grade,original) VALUES(1,'Strong',?)", (json.dumps({"grade": "Strong", "reason": "Human review"}),))
            db.execute("INSERT INTO reviewed VALUES(1,?)", (rev_id,))

        # Run migration twice (idempotent!)
        capture_store.ensure_migrated(legacy_db)
        capture_store.ensure_migrated(legacy_db)

        # Ingest a browser capture onto the migrated archive
        with closing(lake_index.database(legacy_db)) as db:
            today_str = db.execute("SELECT date('now','localtime')").fetchone()[0]
        cap = make_capture(request_id="mig-cap-0001", job={"date_posted": today_str})
        res = capture_store.ingest_capture(
            legacy_db, cap, idempotency_key=cap["request_id"], store_dir=legacy_db.parent, run_assessments="sync"
        )
        # Ingest a new crawler batch -> must NOT drop browser saves!
        crawler_job = {
            "title": "New Crawler Role",
            "full_description": "Crawled backend work",
            "description_sha256": lake_index.sha(b"Crawled backend work"),
            "record": "crawl-1",
            "posting_url": "https://crawler.example.org/jobs/2",
            "checked_utc": today_str,
            "published": today_str,
        }
        batch = gzip.compress(json.dumps({"person": "developer", "day": today_str, "jobs": [crawler_job], "unchanged": []}).encode())
        with closing(lake_index.database(legacy_db)) as db, db:
            lake_index.ingest(db, "developer", today_str, lake_index.sha(batch), batch)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            # Legacy digest & human review intact
            lib_det = lake_search.detail(db, lib_id)
            self.assertEqual(lib_det["linked"][0]["assessment"]["reason"], "Human review")
            # Active includes both Library jobs AND the Browser capture!
            active = lake_search.search_jobs(db, {"mode": "active"}, 30)
            self.assertEqual(len(active), 3)

        # Test recovery replay from captures.jsonl into a clean DB
        rebuilt = self.root / "rebuilt" / "history.sqlite"
        quarry.initialize(rebuilt.parent)
        replayed = capture_store.replay_recovery_journal(rebuilt, legacy_db.parent)
        self.assertEqual(replayed["saved"], 1)
        with closing(lake_index.database(rebuilt)) as db:
            self.assertIsNotNone(capture_store.get_capture_detail(db, res["posting_id"], 1))

    def test_dossier_and_research_report_compatibility(self):
        with closing(lake_index.database(self.db_path)) as db:
            today_str = db.execute("SELECT date('now','localtime')").fetchone()[0]
        cap = make_capture(request_id="compat-cap-0001", job={"date_posted": today_str})
        res = capture_store.ingest_capture(
            self.db_path, cap, idempotency_key=cap["request_id"], store_dir=self.store, run_assessments="sync"
        )
        with closing(lake_index.database(self.db_path)) as db:
            det = capture_store.get_capture_detail(db, res["posting_id"], 1)
            # Dossier job_record works for BOTH profiles on a shared Browser capture!
            for person in lake_index.PEOPLE:
                rec = dossier.job_record(db, person, {"id": str(det["id"])}, lambda *a: None)
                fields = dossier.tracking_fields(rec)
                self.assertEqual(fields["role"], "Senior Python Backend Engineer")
                self.assertIn("quartz-backend-anchor-481", fields["posting_text"])
        # Research report runs cleanly on Browser layer without errors
        from types import SimpleNamespace
        out = self.root / "browser-report"
        out.mkdir()
        opts = SimpleNamespace(
            profile="both",
            layer="Browser",
            source="",
            title="",
            employer="",
            query="",
            reviewed=False,
            nc=False,
            since="",
            until="",
            limit=50,
            family="",
            pdf=False,
            pdf_bytes=3000000,
        )
        stats = research_report.report(self.store, out, opts)
        self.assertIsInstance(stats, dict)
        self.assertTrue((out / "index.html").is_file())


    def test_v010_retry_identity_and_relative_dates(self):
        # Recorded from v0.1.0 with the unchanged synthetic engineering fixture.
        old_content = "173fe144e383920432804ebbaec7c7634c892f3a0be529b184a5592e01c56e3e"
        old_request = "dffb1fec33aac7fabaf101c515e55f4e0ec856794ea93e2f2aad255ad0addec1"
        for basis in ("structured", "relative_observed"):
            cap = make_capture(job={"date_posted_basis": basis})
            normalized = capture_store._validate_and_normalize_payload(cap, cap["request_id"], fixed_clock)
            self.assertEqual(normalized["content_sha"], old_content)
            self.assertEqual(normalized["payload_sha"], old_request)

        def save(data):
            return capture_store.ingest_capture(
                self.db_path, data, idempotency_key=data["request_id"], store_dir=self.store,
                run_assessments="sync", clock=fixed_clock,
            )

        cap = make_capture(job={"date_posted_basis": "relative_observed"})
        original = save(cap)
        self.assertEqual(save(cap)["posting_id"], original["posting_id"])
        cap["request_id"] = "relative-drift-002"
        cap["job"]["date_posted"] = "2026-12-21"
        self.assertEqual(save(cap)["result"], "already_saved")
        cap["request_id"] = "explicit-change-003"
        cap["job"]["date_posted_basis"] = "explicit_text"
        self.assertEqual(save(cap)["version"], 2)
        cap["request_id"] = "explicit-to-relative-004"
        cap["job"].update(date_posted_basis="relative_observed", date_posted="2026-12-20")
        self.assertEqual(save(cap)["version"], 3)

    def test_shared_board_and_frame_parents_do_not_merge_unrelated_postings(self):
        board = "https://www.glassdoor.com/Job/example-software-jobs.htm"
        parent = "https://employer.example.org/teams/open-roles"
        saved = set()
        for number in ("111000111", "222000222"):
            for embedded in (False, True):
                source = "greenhouse" if embedded else "glassdoor"
                detail = ("https://job-boards.greenhouse.io/sample/jobs/" if embedded else
                          "https://www.glassdoor.com/job-listing/example.htm?jl=") + number
                rid = f"{source}-direct-{number}"
                data = make_capture(
                    request_id=rid,
                    source=dict(site=source, tenant="sample" if embedded else "", job_id=number,
                                requisition_id="" if embedded else "R-100",
                                canonical_url=detail, original_url=detail if embedded else board,
                                alternate_urls=[parent] if embedded else [], apply_url=""),
                    extraction=dict(parent_url=parent + "?utm_source=tracking", frame_url=detail) if embedded else {},
                )
                receipt = capture_store.ingest_capture(self.db_path, data, idempotency_key=rid,
                                                       run_assessments="sync", clock=fixed_clock)
                self.assertNotIn(receipt["posting_id"], saved)
                saved.add(receipt["posting_id"])
        with closing(lake_index.database(self.db_path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM capture_assessments").fetchone()[0], 8)
            for pid in saved:
                record = capture_store.get_capture_detail(db, pid)["record"]
                if record["source"] == "greenhouse":
                    self.assertEqual(record["extraction"]["parent_url"], parent)
                    self.assertEqual(record["extraction"]["frame_url"], record["posting_url"])
                    self.assertIn(parent, record["links"])
                else:
                    self.assertEqual(record["original_url"], board)

    def test_profile_location_aliases_preserve_explicit_false_and_canonical_overrides(self):
        prefs = {"locations": ["Charlotte, NC"], "remote_ok": False}
        data = {"profiles": [{"id": "developer", "track": "engineering", "preferences": prefs}]}

        def read_profile():
            (self.private / "profiles.json").write_text(json.dumps(data), encoding="utf-8")
            return capture_assess.load_profiles(self.private)[0]

        loaded = read_profile()
        self.assertEqual(loaded["preference_warnings"], [])
        self.assertEqual(loaded["preferences"]["preferred_regions"], ["Charlotte, NC"])
        self.assertFalse(loaded["preferences"]["us_remote_ok"])
        prefs.update(preferred_regions=["Durham, NC"], us_remote_ok=True)
        overridden = read_profile()
        self.assertTrue(overridden["preferences"]["us_remote_ok"])
        self.assertEqual(overridden["preferences"]["preferred_regions"], ["Durham, NC"])
        data["profiles"][0]["enabled"] = False
        self.assertEqual(capture_assess.evaluate_profile(read_profile(), {})["status"], "unavailable")

    def test_structured_fields_and_relative_observations_round_trip(self):
        body = "Build Python FastAPI microservices on the Payments Ledger Team.\n\nFinal sentinel: fix5-end-token-9901."
        fields = dict(
            title="Staff Python Platform Engineer", employer="Acme Cloud", hiring_organization="Acme Cloud",
            staffing_agency="Beacon Technical Recruiting", department="Core Engineering", team="Payments Ledger Team",
            seniority="Staff", employment_type="Contract-to-hire", contract_duration="12 months",
            schedule="Monday to Friday, 9am–5pm ET", locations=["Raleigh, NC", "Durham, NC"], work_mode="Hybrid",
            attendance_days="2 days per week in-office", time_zones="US Eastern (ET)",
            geographic_restrictions="Must reside in North Carolina", relocation="Relocation assistance available",
            travel="Travel up to 10%", salary_text="$155,000 to $185,000 per year",
            salary_min=155000, salary_max=185000, currency="USD", pay_period="year",
            bonus_text="15% annual performance bonus", equity_text="0.15% RSU equity grant over 4 years",
            benefits_text="Medical, dental, vision, 401(k) with 5% match",
            sponsorship_text="H-1B transfers considered.", authorization_text="Must be authorized to work in the United States.",
            citizenship_text="No citizenship restriction.", clearance_text="", date_posted_raw="Posted yesterday",
            date_posted_basis="relative_observed", date_posted_uncertain=False,
        )
        url = "https://jobs.example.org/openings/9901"
        cap = make_capture(
            request_id="fix5-full-0001",
            source=dict(site="example-careers", tenant="acme", job_id="9901", requisition_id="REQ-9901",
                        original_url=url, canonical_url=url, apply_url=url + "/apply"),
            job=dict(fields, job_family="Software Engineering", date_posted="2026-12-24", full_text=body,
                     sanitized_html="".join(f"<p>{p}</p>" for p in body.split("\n\n"))),
        )

        def save(data):
            return capture_store.ingest_capture(self.db_path, data, idempotency_key=data["request_id"],
                                                store_dir=self.store, run_assessments="sync", clock=fixed_clock)

        first = save(cap)
        self.assertEqual((first["result"], first["version"]), ("saved", 1))
        cap["request_id"] = "fix5-full-0002"
        cap["captured_at"] = "2026-12-26T19:30:00Z"
        cap["job"].update(date_posted="2026-12-23", date_posted_raw="Posted 2 days ago")
        second = save(cap)
        self.assertEqual((second["result"], second["version"]), ("already_saved", 1))
        with closing(lake_index.database(self.db_path)) as db:
            detail = capture_store.get_capture_detail(db, first["posting_id"])
            for key, expected in fields.items():
                self.assertEqual(detail["record"][key], expected, key)
            self.assertEqual(detail["record"]["category"], "Software Engineering")
            self.assertEqual(detail["body"], body)
            self.assertEqual(len(detail["capture_assessments"]), 2)
            for term in ("Beacon", "Payments Ledger", "fix5-end-token-9901"):
                hits = lake_search.search_jobs(db, {"mode": "history", "q": term}, 10)
                self.assertEqual(len(hits), 1, term)
        cap["request_id"] = "fix5-full-0003"
        cap["job"]["contract_duration"] = "18 months"
        self.assertEqual(save(cap)["version"], 2)

    def test_differential_preferences_and_sponsorship_nuances(self):
        job = dict(title="Senior Python Backend Engineer", employer="Example Works", locations=["Raleigh, NC"],
                   work_mode="Hybrid", attendance_days="3 days per week in-office", salary_min=140000,
                   salary_max=160000, currency="USD", pay_period="year", salary_text="$140,000 to $160,000 per year",
                   sponsorship_text="H-1B transfers considered.",
                   full_text="Build Python FastAPI APIs and PostgreSQL microservices in Raleigh, NC. "
                             "Work 3 days per week in-office. Qualifications: 5+ years Python experience.")
        profiles = [
            dict(id="developer", label="Developer", track="engineering",
                 preferences=dict(min_salary_usd=130000, max_onsite_days=3, hard_requirements=["sponsorship"],
                                  sponsorship_policy="h1b_transfer_or_sponsorship", hard_disqualifiers=["door-to-door"],
                                  unknown_key_example=123)),
            dict(id="product", label="Product", track="product",
                 preferences=dict(sponsorship_policy="not_required", target_role_families=["Implementation", "Customer Success"],
                                  seniority_targets=["mid", "senior"])),
            dict(id="disabled_profile", label="Disabled", track="product", missing_inputs=True),
        ]

        def evaluate(data=job):
            (self.private / "profiles.json").write_text(json.dumps({"profiles": profiles}), encoding="utf-8")
            return capture_assess.evaluate_all(data, private_dir=self.private)

        soft = evaluate()
        dev = soft["developer"]
        self.assertEqual(dev["basis"], "automated (profile preferences)")
        self.assertIn("Ignored unknown preference key: unknown_key_example", dev["preference_warnings"])
        self.assertEqual(dev["fit_label"], "Strong fit")
        self.assertEqual(soft["disabled_profile"]["status"], "unavailable")
        self.assertEqual(soft["disabled_profile"]["fit_label"], "Unavailable")
        prefs = profiles[0]["preferences"]
        baseline = copy.deepcopy(prefs)
        prefs.update(min_salary_usd=180000, max_onsite_days=1,
                     hard_requirements=["sponsorship", "min_salary", "max_onsite_days"])
        strict = evaluate()
        self.assertEqual(soft["product"], strict["product"])
        self.assertNotEqual(dev["profile_revision"], strict["developer"]["profile_revision"])
        self.assertGreater(dev["score"], strict["developer"]["score"])
        for phrase in ("180,000", "3 on-site days"):
            self.assertTrue(any(phrase in c for c in strict["developer"]["constraints"]))
        prefs.update(baseline)
        refused = dict(job, sponsorship_text="Unable to provide visa sponsorship now or in the future.")
        needs = evaluate(refused)["developer"]
        self.assertEqual(needs["fit_label"], "Weak fit")
        prefs["sponsorship_policy"] = "not_required"
        self.assertGreater(evaluate(refused)["developer"]["score"], needs["score"])
        prefs.update(baseline)
        for phrase, category in (
            ("H-1B transfers considered.", "h1b_transfer_explicit"),
            ("Visa sponsorship is available for qualified candidates.", "sponsorship_affirmative"),
            ("We cannot transfer H-1B visas for this role.", "transfer_refused"),
            ("We do not sponsor new H-1B petitions, but H-1B transfers are accepted.", "h1b_transfer_explicit"),
        ):
            outcome = evaluate(dict(job, sponsorship_text=phrase))["developer"]
            self.assertEqual(outcome["sponsorship"]["category"], category, phrase)
            if category in ("h1b_transfer_explicit", "sponsorship_affirmative"):
                self.assertEqual(outcome["score"], dev["score"])
        prefs.update(require_remote_includes_nc=True, hard_requirements=["location"])
        excluded = evaluate(dict(job, locations=["Remote (US)"], work_mode="Remote", attendance_days="",
                                 geographic_restrictions="Remote (excluding North Carolina and New York)",
                                 full_text="Build Python FastAPI APIs. Remote (excluding North Carolina and New York)."))["developer"]
        self.assertFalse(excluded["location"]["remote_includes_nc"])
        self.assertTrue(any("excludes North Carolina" in c for c in excluded["constraints"]))
        pm = evaluate(dict(title="Senior Customer Implementation Manager", employer="SaaS Corp", locations=["Raleigh, NC"],
                           work_mode="Hybrid", sponsorship_text="Unable to provide visa sponsorship.",
                           full_text="Lead SaaS enterprise client onboarding, implementation, product adoption, "
                                     "business requirements workshops, user stories, acceptance criteria, and UAT in Raleigh, NC."))["product"]
        self.assertIn(pm["fit_label"], ("Good fit", "Strong fit"))
        self.assertFalse(any("Sponsorship restriction" in c for c in pm["constraints"]))

class CaptureHttpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = self.root / "store"
        self.private = self.root / "private"
        self.private.mkdir(mode=0o700)
        quarry.initialize(self.store)
        self.issued = capture_auth.issue_key(self.private, label="Test Browser")
        self.token = self.issued["key"]

        for attr, val in {
            "store": self.store,
            "private": self.private,
            "path": self.store / quarry.DB,
            "local": False,
            "captures_enabled": True,
            "rate_limiter": capture_auth.RateLimiter(capacity=100, refill_per_second=10),
        }.items():
            p = patch.object(lake_web, attr, val)
            p.start()
            self.addCleanup(p.stop)

        self.app = lake_web.application()
        # The HTTP handler returns its receipt before assessment commits to SQLite.
        # Let workers started here finish before deleting this fixture's store.
        existing = set(threading.enumerate())

        def wait_for_assessments():
            for worker in threading.enumerate():
                if worker not in existing and worker.name.startswith("assess-"):
                    worker.join(timeout=10)
                    self.assertFalse(worker.is_alive(), "Assessment worker did not finish")

        self.addCleanup(wait_for_assessments)

    async def test_head_and_post_capture_http_contract_and_deep_link(self):
        # Unauthenticated HEAD -> 401
        st, hdrs, _ = await asgi_call(self.app, "HEAD", "/api/v1/captures")
        self.assertEqual(st, 401)
        self.assertEqual(hdrs["x-rolequarry-error-code"], "auth_required")

        # Valid HEAD -> 204, zero writes
        st, hdrs, body = await asgi_call(
            self.app, "HEAD", "/api/v1/captures", headers={"Authorization": f"Bearer {self.token}"}
        )
        self.assertEqual((st, body), (204, b""))
        self.assertEqual(hdrs["x-rolequarry-capture-protocol"], "1")
        self.assertEqual(hdrs["x-rolequarry-capture-ready"], "true")
        with closing(lake_index.database(self.store / quarry.DB)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

        # Wrong Content-Type -> 415
        st, _, raw = await asgi_call(
            self.app,
            "POST",
            "/api/v1/captures",
            body=b"{}",
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "text/plain"},
        )
        self.assertEqual(st, 415)
        self.assertEqual(json.loads(raw)["error"]["code"], "unsupported_media_type")

        # Oversized body without Content-Length -> 413
        big = b"{" + b"a" * (capture_store.MAX_PAYLOAD_BYTES + 10) + b"}"
        st, _, raw = await asgi_call(
            self.app,
            "POST",
            "/api/v1/captures",
            body=big,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        self.assertEqual(st, 413)
        self.assertEqual(json.loads(raw)["error"]["code"], "payload_too_large")

        # Incomplete capture -> 422
        inc = FIXTURES["incomplete_capture"]
        st, _, raw = await asgi_call(
            self.app,
            "POST",
            "/api/v1/captures",
            body=json.dumps(inc).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "Idempotency-Key": inc["request_id"],
            },
        )
        self.assertEqual(st, 422)
        self.assertEqual(json.loads(raw)["error"]["code"], "incomplete_capture")

        # Valid POST -> 201 + receipt + deep link works with strict CSP
        valid = make_capture(request_id="http-valid-cap-001")
        st, _, raw = await asgi_call(
            self.app,
            "POST",
            "/api/v1/captures",
            body=json.dumps(valid).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "Idempotency-Key": valid["request_id"],
            },
        )
        self.assertEqual(st, 201)
        receipt = json.loads(raw)
        self.assertEqual(receipt["result"], "saved")
        self.assertEqual(receipt["version"], 1)
        self.assertTrue(receipt["detail_path"].startswith("/jobs/"))

        # Deep link HTML returns 200 with strict CSP blocking remote images/frames
        st, hdrs, html_body = await asgi_call(self.app, "GET", receipt["detail_path"])
        self.assertEqual(st, 200)
        self.assertIn("img-src 'none'", hdrs["content-security-policy"])
        self.assertIn(b"RoleQuarry", html_body)

        # GET /api/capture returns full record, sanitized HTML and assessments
        st, _, cap_raw = await asgi_call(
            self.app,
            "GET",
            "/api/capture",
            query=f"posting_id={receipt['posting_id']}&version=1".encode("ascii"),
        )
        self.assertEqual(st, 200)
        detail = json.loads(cap_raw)
        self.assertIn("quartz-backend-anchor-481", detail["body"])
        self.assertIn("quartz-backend-anchor-481", detail["sanitized_html"])

        # Non-LAN client rejected 403
        st, _, _ = await asgi_call(
            self.app,
            "HEAD",
            "/api/v1/captures",
            headers={"Authorization": f"Bearer {self.token}"},
            client=("203.0.113.10", 443),
        )
        self.assertEqual(st, 403)

        # Revoked key rejected 401 auth_revoked
        capture_auth.revoke_key(self.private, self.issued["id"])
        st, hdrs, _ = await asgi_call(
            self.app, "HEAD", "/api/v1/captures", headers={"Authorization": f"Bearer {self.token}"}
        )
        self.assertEqual(st, 401)
        self.assertEqual(hdrs["x-rolequarry-error-code"], "auth_revoked")

    async def test_read_only_local_viewer_rejects_captures(self):
        with patch.object(lake_web, "local", True), patch.object(lake_web, "captures_enabled", False):
            ro_app = lake_web.application()
            st, _, raw = await asgi_call(
                ro_app,
                "POST",
                "/api/v1/captures",
                body=b"{}",
                headers={"Host": "127.0.0.1:18139", "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            )
            self.assertEqual(st, 405)
            self.assertEqual(json.loads(raw)["error"]["code"], "method_not_allowed")

    async def test_rate_limiting_returns_429(self):
        with patch.object(lake_web, "rate_limiter", capture_auth.RateLimiter(capacity=1.0, refill_per_second=0.01)):
            valid = make_capture(request_id="rate-limit-cap-001")
            hdrs = {
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "Idempotency-Key": valid["request_id"],
            }
            st1, _, _ = await asgi_call(self.app, "POST", "/api/v1/captures", body=json.dumps(valid).encode(), headers=hdrs)
            st2, rh2, raw2 = await asgi_call(self.app, "POST", "/api/v1/captures", body=json.dumps(valid).encode(), headers=hdrs)
            self.assertEqual(st1, 201)
            self.assertEqual(st2, 429)
            self.assertIn("retry-after", rh2)
            self.assertEqual(json.loads(raw2)["error"]["code"], "rate_limited")
