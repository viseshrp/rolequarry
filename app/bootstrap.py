"""Provision an empty, single-host Compose installation. Never refresh live keys."""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

import catalog
import quarry
import storage
from lake_index import PEOPLE


def certificate(directory, name, hosts):
    alt_names = ["IP:127.0.0.1", "DNS:localhost", *("DNS:" + host for host in hosts)]
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:3072",
            "-nodes",
            "-subj",
            "/CN=" + hosts[0],
            "-days",
            "365",
            "-keyout",
            str(directory / (name + ".key")),
            "-out",
            str(directory / (name + ".crt")),
            "-addext",
            "subjectAltName=" + ",".join(alt_names),
            "-addext",
            "basicConstraints=critical,CA:FALSE",
            "-addext",
            "keyUsage=critical,digitalSignature,keyEncipherment",
            "-addext",
            "extendedKeyUsage=serverAuth",
        ],
        check=True,
        stderr=subprocess.PIPE,
    )


def provision(root, config):
    if root.exists() or root.is_symlink():
        raise FileExistsError(f"{root} already exists. Choose an empty installation path.")
    sources = catalog.Sources().generate(config)
    with tempfile.TemporaryDirectory(dir=root.parent) as scratch:
        staging = Path(scratch)
        base = staging / "var"
        base.mkdir(mode=0o700)
        for part in ("reader", "writer", "outbox", "browser", "lake", "developer", "product"):
            (base / part).mkdir(mode=0o700)
        (base / "outbox/sources.json").write_text(json.dumps(sources, sort_keys=True))
        quarry.initialize(base / "archive")
        certificate(staging, "hub", PEOPLE)
        certificate(base / "lake", "lake", ["lake"])
        for folder in ("writer", "reader", "lake"):
            shutil.copyfile(staging / "hub.crt", base / folder / "hub.crt")
        for i, profile in enumerate(PEOPLE):
            private = base / profile / "private"
            private.mkdir(mode=0o700)
            data = base / profile / "data"
            data.mkdir(mode=0o700)
            storage.create_library(data / "jobs.sqlite3")
            for filename in ("hub.key", "hub.crt"):
                shutil.copyfile(staging / filename, private / filename)
            access = {scope: secrets.token_urlsafe(32) for scope in ("reader", "writer")}
            (private / "access.json").write_text(json.dumps(access))
            for scope, directory in [
                ("reader", "lake"),
                ("writer", "writer"),
                ("reader", "reader"),
            ]:
                local = directory == "reader"
                cfg = {
                    "host": "127.0.0.1" if local else profile,
                    "port": 8137 + i if local else 8443,
                    "token": access[scope],
                }
                (base / directory / (profile + ".json")).write_text(json.dumps(cfg))
        for p in base.rglob("*"):
            if p.is_file():
                p.chmod(0o600)
        (base / "compose.env").write_text(f"RQ_UID={os.getuid()}\nRQ_GID={os.getgid()}\n")
        base.rename(root)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--sources", type=Path, help="Optional board seed JSON")
    args = cli.parse_args()
    if os.getuid() == 0:
        cli.error("Run as your regular user")
    try:
        provision(Path("var"), json.loads(args.sources.read_text()) if args.sources else {})
    except FileExistsError as error:
        cli.error(str(error))
    except subprocess.CalledProcessError as error:
        cli.error(error.stderr.decode()[-400:])
    print("Ready. Use docker compose --env-file var/compose.env up --build -d")
