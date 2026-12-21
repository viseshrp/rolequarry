"""Dossier boundaries, saved job fidelity and idempotency. No network or accounts needed."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

APP = Path(__file__).resolve().parents[1] / "app"
with patch.object(sys, "path", [str(APP), *sys.path]):
    import dossier
    import lake_index


class ConnectorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.people = lake_index.PEOPLE
        self.person, self.other = self.people
        self.origin = "https://jobs.example.org"
        self.cfg = dict(
            origins=[self.origin],
            accounts={
                self.person: "https://one.example.org",
                self.other: "https://two.example.org",
            },
        )
        self.service = dossier.Dossier(self.cfg, self.root, self.db, None)
        self.item = dict(
            title="Analyst",
            company="Example",
            description="Full text ⟡",
            url="https://example.org/j/1?utm_source=a",
            expiry="2030-10-12",
        )
        with self.db() as db:
            db.executescript(lake_index.SCHEMA)
            for i, (who, layer) in enumerate(
                (
                    (self.person, "Library"),
                    (self.other, "Library"),
                    (self.person, "Source text"),
                    ("shared", "Weekly"),
                )
            ):
                lake_index.add(db, who, layer, self.item, "sample", i)
        db.close()
        self.key = self.service.remember(
            dict(
                person=self.person,
                origin=self.origin,
                base=self.cfg["accounts"][self.person],
                access_token="test",
                expires=float("inf"),
            ),
            100,
        )

    def db(self):
        return lake_index.database(self.root / "demo.sqlite")

    def request(self, action, number=1, person=None):
        return self.service.dispatch(
            action, person or self.person, self.origin, self.key, {"id": str(number)}
        )

    def test_optional_and_private(self):
        self.assertIsNone(dossier.load(self.root, self.root, None, None))
        with self.assertRaises(ValueError):
            dossier.validate_origin("http://example.org", True)
        with self.assertRaises(ValueError):
            dossier.validate_origin("https://guest@example.org")
        with self.assertRaises(ValueError):
            dossier.validate_origin("https://example.org/next?return=elsewhere")
        with self.assertRaises(ValueError):
            dossier.Dossier(
                dict(origins=[self.origin], accounts=dict.fromkeys(self.people, self.origin)),
                self.root,
                self.db,
                None,
            )
        self.assertEqual(self.request("save", 2, self.other)[0], 401)
        with self.assertRaises(dossier.Problem):
            self.request("save", 2)
        with self.assertRaises(dossier.Problem):
            self.request("save", 3)
        self.assertEqual(self.request("disconnect")[0], 200)
        self.assertEqual(self.request("save")[0], 401)

    async def test_write_requires_https_origin_and_explicit_post(self):
        path = dossier.PREFIX + "save/" + self.person
        scope = dict(path=path, scheme="https", method="POST", query_string=b"id=1")
        headers = {
            b"host": b"jobs.example.org",
            b"origin": self.origin.encode(),
            b"x-rolequarry": b"1",
        }
        for changes, extra in [
            ({"method": "GET"}, {}),
            ({"scheme": "http"}, {}),
            ({}, {b"origin": b"https://other.example.org"}),
            ({}, {b"x-rolequarry": b""}),
            ({}, {b"host": b"other.example.org"}),
        ]:
            reply = AsyncMock()
            await self.service.handle(scope | changes, headers | extra, reply)
            self.assertEqual(reply.await_args.args[0], 403)

    def test_oauth_callback_bound_to_origin_profile_and_cookie(self):
        with patch.object(dossier, "post", return_value={"client_id": "app"}):
            url, cookie = self.service.begin(self.origin, self.person)
        self.assertIn("code_challenge_method=S256", url)
        self.assertIsNone(self.service.session(cookie, self.other, self.origin))
        self.assertIsNone(self.service.session(cookie, self.person, "https://other.example.org"))
        pending = self.service.session(cookie, self.person, self.origin)
        self.assertNotIn(pending["verifier"], url)
        with self.assertRaises(dossier.Problem):
            self.service.complete(pending, cookie, dict(state="wrong", code="demo"))
        q = dict(state=pending["state"], code="demo")
        grant = dict(access_token="test", refresh_token="again", expires_in=3600)
        with patch.object(dossier, "post", return_value=grant) as post:
            key = self.service.complete(pending, cookie, q)
        self.assertNotEqual(key, cookie)
        self.assertIn("code_verifier", post.call_args.args[2])
        self.assertIsNone(self.service.session(cookie, self.person, self.origin))
        with self.assertRaises(dossier.Problem):
            self.service.complete(None, cookie, q)

    def test_same_posting_draft_and_status(self):
        existing = dict(id="a", status="Interview", posting_url="https://example.org/j/1")
        with patch.object(
            dossier, "tool", side_effect=[[], dict(application_id="a", status="Draft"), existing]
        ) as tool:
            draft = self.request("save")[1]["application"]
            self.assertEqual(draft["status"], "Draft")
            tracked = tool.call_args_list[1]
            self.assertEqual(tracked.args[1], "track_application")
            self.assertEqual(tracked.kwargs["stands"], "not_sent")
            self.assertEqual(tracked.kwargs["posting_text"], self.item["description"])
            self.assertEqual(tracked.kwargs["posting_url"], self.item["url"])
            self.assertEqual(tracked.kwargs["apply_by"], self.item["expiry"])
            self.assertEqual(self.request("save", 4)[1]["application"]["status"], "Interview")
            self.assertEqual(tool.call_count, 3)
        self.assertFalse(b"Full text" in self.service.path.read_bytes())

    def test_reconcile_lost_reply_without_duplicate(self):
        existing = dict(id="a", status="Draft", posting="https://example.org/j/1?utm_source=b")
        with patch.object(
            dossier, "tool", side_effect=[[], TimeoutError(), [], [existing]]
        ) as tool:
            with self.assertRaises(TimeoutError):
                self.request("save")
            with self.assertRaises(dossier.Problem):
                self.request("save")
            self.assertEqual(self.request("save")[1]["application"]["status"], "Draft")
            self.assertEqual(sum(c.args[1] == "track_application" for c in tool.call_args_list), 1)

    def test_existing_dossier_url_and_limits(self):
        with patch.object(
            dossier, "tool", return_value=[dict(id="a", status="Sent", posting=self.item["url"])]
        ) as tool:
            self.assertEqual(self.request("save")[1]["application"]["status"], "Sent")
            self.assertEqual(tool.call_count, 1)
        with self.assertRaises(dossier.Problem):
            dossier.tracking_fields(
                dict(
                    title="Role",
                    url=self.item["url"],
                    employer="Example",
                    body="X" * 100001,
                    closes="",
                )
            )
