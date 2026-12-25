"""Publish an isolated PM run without replacing any scheduled day or receipt."""

import gzip
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import batches
import product
import role_scope
import storage

PERSON = "product"
PARTS = {"browser": 920000, "public": 940000, "extended": 960000}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def prepare(folder, day, channel, baseline):
    date.fromisoformat(day)
    if baseline["day"] != day:
        raise ValueError("baseline date")
    # The source and destination are both separate from /data on the worker.
    base = PARTS[channel]
    dest = folder / "delivery"
    if dest.exists():
        raise FileExistsError(dest)
    count = json.loads((folder / (day + ".ready")).read_text())
    if set(count) != {PERSON} or not 1 <= count[PERSON] < 10000:
        raise ValueError("expected a completed PM-only run")
    prior = set(baseline["existing"])
    seen = set()
    stats = Counter()
    outcome = {k: Counter(v) for k, v in baseline["outcomes"].items()}
    digests = {}
    work = folder / "preparing"
    work.mkdir(mode=0o700)
    for index in range(1, count[PERSON] + 1):
        source = folder / f"{day}-{PERSON}.{index:06}.gz"
        data = json.loads(gzip.decompress(source.read_bytes()))
        if (
            data["day"] != day
            or data["person"] != PERSON
            or data["run"] != f"{day}.{index:06}"
            or data.get("unchanged")
        ):
            raise ValueError("wrong source batch")
        if index == 1:
            for k, v in data["summary"].items():
                outcome.setdefault(k, Counter()).update(v)
        new = []
        for job in data["jobs"]:
            key = storage.key(job["posting_url"])
            if key in seen or not job["raw_record"] or not job["source_request"]:
                raise ValueError("missing evidence or duplicate")
            seen.add(key)
            review = product.assess(job["title"], job["full_description"], job["scope"])
            if (
                not review
                or review != job["product_review"]
                or sha(job["full_description"].encode()) != job["description_sha256"]
                or job["category"] not in ("Business analyst", "Client roles", product.CATEGORY)
                or not role_scope.included(
                    PERSON, job["title"], job["full_description"], job["category"]
                )
            ):
                raise ValueError("invalid PM record")
            if key in prior:
                stats["already observed"] += 1
                continue
            live = role_scope.active(
                job["published"],
                job["deadline_or_feed_expiry"],
                date.fromisoformat(day),
                job["full_description"],
            )
            if channel != "browser" and not live:
                raise ValueError("stale public record")
            stats["saved"] += 1
            if live:
                stats["active"] += 1
                stats["NC"] += int(job["scope"] == "North Carolina")
                stats[review["tier"]] += 1
            else:
                stats["archive"] += 1
            new.append(job)
        if not new:
            continue
        n = base + len(digests) + 1
        data.update(
            run=f"{day}.{n:06}",
            jobs=new,
            boards=[
                dict(p=k, status="ok" if v.get("ok") else "failed", **v)
                for k, v in outcome.items()
                if k not in ("spider", "bulk row")
            ],
            summary=outcome if not digests else {},
        )
        raw = storage.packed(data).encode()
        encoded = gzip.compress(raw, compresslevel=5, mtime=0)
        if len(encoded) > 10000000 or len(raw) > 24000000:
            raise ValueError("batch too large")
        name = f"{day}-{PERSON}.{n:06}.gz"
        batches.atomic(work / name, encoded)
        digests[name] = sha(encoded)
    batches.atomic(
        work / "manifest.json",
        storage.packed(
            dict(day=day, channel=channel, counts=stats, source_rows=len(seen), digests=digests)
        ).encode(),
    )
    work.rename(dest)
    return stats


def publish(folder, private):
    manifest = json.loads((folder / "manifest.json").read_text())
    for i, (name, digest) in enumerate(manifest["digests"].items(), 1):
        n = PARTS[manifest["channel"]] + i
        if (
            name != f"{manifest['day']}-{PERSON}.{n:06}.gz"
            or sha((folder / name).read_bytes()) != digest
        ):
            raise ValueError("changed delivery")
    for name, digest in manifest["digests"].items():
        f = folder / name
        receipt = f.with_suffix(".sent")
        if not receipt.exists():
            body = f.read_bytes()
            if sha(body) != digest:
                raise ValueError("digest changed")
            got = storage.request(private, PERSON, "POST", "/push", body).decode()
            if got != digest:
                raise ValueError("server digest")
            batches.atomic(receipt, got.encode())
        if receipt.read_text() != digest:
            raise ValueError("receipt conflict")
        print("Verified", name)
    print("Complete", manifest["counts"])


if __name__ == "__main__":
    os.umask(0o077)
    folder = Path(sys.argv[2])
    if sys.argv[1] == "prepare":
        prior = json.loads(Path(sys.argv[5]).read_text())
        print(prepare(folder, sys.argv[3], sys.argv[4], prior))
    elif sys.argv[1] == "publish":
        publish(folder / "delivery", Path("/private"))
    else:
        raise SystemExit("use prepare or publish")
