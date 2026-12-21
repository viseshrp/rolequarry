"""Two disposable HTTPS libraries, real journal clients and no third-party traffic."""

import gzip
import hashlib
import http.client
import json
import os
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
with patch.object(sys, "path", [str(APP), *sys.path]):
    import bootstrap
    import lake_index
    import storage


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.var = Path(tmp.name) / "var"
        bootstrap.provision(self.var, {"boards": {"lever": ["example"]}})
        with self.assertRaises(FileExistsError):
            bootstrap.provision(self.var, {})

    def start(self, who):
        private = self.var / who / "private"
        ctx = ssl.create_default_context(cafile=str(private / "hub.crt"))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            env = dict(
                os.environ,
                PERSON=who,
                RQ_DATA=str(self.var / who / "data"),
                RQ_PRIVATE=str(private),
            )
            service = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "uvicorn",
                    "hub:app",
                    "--fd",
                    str(sock.fileno()),
                    "--no-proxy-headers",
                    "--no-access-log",
                    "--log-level",
                    "error",
                    "--lifespan",
                    "off",
                    "--ssl-keyfile",
                    str(private / "hub.key"),
                    "--ssl-certfile",
                    str(private / "hub.crt"),
                ],
                cwd=APP,
                env=env,
                pass_fds=(sock.fileno(),),
            )
            self.addCleanup(service.wait, 10)
            self.addCleanup(service.terminate)
        for purpose in ("reader", "writer"):
            f = self.var / purpose / (who + ".json")
            cfg = json.loads(f.read_text())
            cfg.update(host="127.0.0.1", port=port)
            f.write_text(json.dumps(cfg))
        for _ in range(150):
            if service.poll() is not None:
                self.fail("Library stopped during startup")
            try:
                with closing(
                    http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=3)
                ) as c:
                    c.request("GET", "/info")
                    self.assertEqual(c.getresponse().status, 200)
                return
            except (ConnectionRefusedError, ConnectionResetError):
                time.sleep(0.1)
        self.fail("Library startup timed out")

    def test_both_journals(self):
        for who in lake_index.PEOPLE:
            self.start(who)
            body = "Example job for " + who
            record = dict(
                title="Backend Developer" if who == "developer" else "Product Owner",
                category="Engineering" if who == "developer" else "Product management",
                full_description=body,
                description_sha256=hashlib.sha256(body.encode()).hexdigest(),
                raw_record={"title": who},
                company="Example",
                source="fixture",
                record=who,
                scope="North Carolina",
                location="Cary, NC",
                posting_url="https://example.org/" + who,
                published="2026-01-01",
                checked_utc="2026-01-02",
                deadline_or_feed_expiry="",
            )
            batch = gzip.compress(
                json.dumps(
                    dict(person=who, day="2026-01-02", jobs=[record], boards=[{"status": "ok"}])
                ).encode()
            )
            with self.assertRaisesRegex(RuntimeError, "403"):
                storage.request(self.var / "reader", who, "POST", "/push", batch)
            receipt = storage.request(self.var / "writer", who, "POST", "/push", batch)
            self.assertEqual(receipt.decode(), hashlib.sha256(batch).hexdigest())
        self.assertEqual(lake_index.refresh(self.var / "archive", self.var / "reader"), 2)
        self.assertEqual(lake_index.refresh(self.var / "archive", self.var / "reader"), 0)
        with closing(sqlite3.connect(self.var / "archive/history.sqlite")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 2)
