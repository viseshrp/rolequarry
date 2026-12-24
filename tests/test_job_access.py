"""Run the HTTP access checks without network access or private inputs."""

import os
import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
try:
    import lake_bridge
    import storage
finally:
    sys.path.pop(0)


async def status(app, path, method="GET", auth=b"", client="127.0.0.1"):
    send = AsyncMock()
    await app(
        {
            "type": "http",
            "path": path,
            "method": method,
            "client": (client, 1234),
            "query_string": b"",
            "headers": [(b"authorization", auth)] if auth else [],
        },
        AsyncMock(),
        send,
    )
    start = send.await_args_list[0].args[0]
    assert b"www-authenticate" not in dict(start.get("headers", []))
    return start["status"]


class JobAccessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def explore(scope, receive, send):
            await send({"type": "http.response.start", "status": 200})

        datasette = MagicMock()
        datasette.Datasette.return_value.app.return_value = explore
        modules = {"datasette.app": datasette, "duckdb": MagicMock(), "uvicorn": MagicMock()}
        # Stub only startup I/O. The check must work with just transfer keys.
        with (
            patch.dict(sys.modules, modules),
            patch.dict(os.environ, PERSON="developer"),
            patch.object(sys, "path", [str(APP)] + sys.path),
            patch.object(storage, "setup"),
            patch.object(storage, "connect"),
            patch.object(Path, "read_bytes", return_value=b"index"),
            patch.object(Path, "read_text", return_value='{"reader":"r","writer":"w"}'),
        ):
            self.hub = runpy.run_path(str(APP / "hub.py"))["app"]
            self.lake = runpy.run_path(str(APP / "lake_web.py"))["application"]()

    def test_status_and_receipts_do_not_wait_for_import(self):
        import sqlite3
        import threading

        with (
            patch.object(sys, "path", [str(APP)] + sys.path),
            patch.dict(
                sys.modules,
                {"datasette.app": MagicMock(), "duckdb": MagicMock(), "uvicorn": MagicMock()},
            ),
        ):
            api = runpy.run_path(str(APP / "lake_web.py"))["api"]
        scope = api.__globals__
        started, release = threading.Event(), threading.Event()

        def slow(*args):
            started.set()
            release.wait(5)
            return 0

        def connect():
            db = sqlite3.connect(":memory:")
            db.execute("CREATE TABLE runs(person,run,sha)")
            db.execute("INSERT INTO runs VALUES('sample','old','committed')")
            return db

        scope["connect"] = connect
        scope["info"] = lambda db: scope["state"]
        scope["last"] = -1000
        with patch.object(scope["idx"], "refresh", side_effect=slow) as load:
            try:
                api("/api/status", {})
                self.assertTrue(started.wait(2))
                self.assertEqual(api("/api/status", {}), "Syncing")
                data = api("/api/receipts", {})
                self.assertEqual(data["state"], "Syncing")
                self.assertEqual(data["runs"], [("sample", "old", "committed")])
                self.assertEqual(load.call_count, 1)
            finally:
                release.set()
                if scope.get("background"):
                    scope["background"].join(2)
            self.assertEqual(api("/api/status", {}), "Current")
            self.assertEqual(load.call_count, 1)
            scope["refresh"](True)
            self.assertEqual(load.call_count, 2)

    async def test_lan_viewers(self):
        for app in (self.hub, self.lake):
            for path in ("/", "/data/"):
                self.assertEqual(await status(app, path), 200)
                self.assertEqual(await status(app, path, auth=b"Basic stale"), 200)
                self.assertEqual(await status(app, path, "POST"), 405)
                self.assertEqual(await status(app, path, client="192.0.2.8"), 403)

    async def test_transfer_credentials_are_scoped(self):
        for path in ("/push", "/progress"):
            for token in (b"", b"Bearer r"):
                self.assertEqual(await status(self.hub, path, "POST", token), 403)
            self.assertEqual(await status(self.hub, path, "DELETE", b"Bearer w"), 405)
        for path in ("/runs", "/retention", "/batch/" + "0" * 64):
            for token in (b"", b"Bearer w"):
                self.assertEqual(await status(self.hub, path, auth=token), 403)
            self.assertEqual(await status(self.hub, path, "DELETE", b"Bearer r"), 405)

    async def test_relay_rejects_non_lan_before_connect(self):
        for peer in (None, ("203.0.113.1", 42), ("invalid", 42)):
            reply = MagicMock()
            reply.get_extra_info.return_value = peer
            with patch.object(lake_bridge.asyncio, "open_connection") as upstream:
                await lake_bridge.forward(None, reply)
                upstream.assert_not_called()
            reply.close.assert_called_once()
        self.assertTrue(lake_bridge.lan_peer(("127.0.0.1", 42)))
