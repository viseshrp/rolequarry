"""Append an isolated regional run and/or a set of Mac details once per URL and person."""

import gzip
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import batches
import role_scope
import storage

PEOPLE = ("product", "developer")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def build(folder, prior, manual=None, regional=None):
    import crawl

    day = prior["day"]
    on = date.fromisoformat(day)
    base = prior["start"]
    if not (970000 <= base < 999900):
        raise ValueError("invalid addendum range")
    if folder.exists():
        raise FileExistsError(folder)
    folder.mkdir(mode=0o700)
    known = {p: set(prior[p]["existing"]) for p in PEOPLE}
    stats = {p: Counter() for p in PEOPLE}
    scratch = folder / "input"
    scratch.mkdir(mode=0o700)
    dest = batches.Results(scratch, day)
    channels = Counter()

    def add(person, row):
        if (
            person not in PEOPLE
            or not row["raw_record"]
            or not row["source_request"]
            or sha(row["full_description"].encode()) != row["description_sha256"]
            or (person == "developer") != (row["category"] == "Engineering")
            or not role_scope.included(
                person, row["title"], row["full_description"], row["category"]
            )
        ):
            raise ValueError("invalid result")
        key = storage.key(row["posting_url"])
        if key in known[person]:
            stats[person]["observed"] += 1
            return
        shown = role_scope.active(
            row["published"], row["deadline_or_feed_expiry"], on, row["full_description"]
        )
        if row["verification"] == "Employer" and not shown:
            raise ValueError("archived public job")
        known[person].add(key)
        stats[person]["active" if shown else "archive"] += 1
        stats[person]["NC active"] += int(shown and row["scope"] == "North Carolina")
        stats[person][row["source"] + (" active" if shown else " archive")] += 1
        stats[person][row["category"]] += 1
        dest.put(person, row)

    if manual:
        with manual.open() as f:
            for line in f:
                row = json.loads(line)
                if row["verification"] != "Job board" or row["source"] not in (
                    "Indeed",
                    "Glassdoor",
                    "LinkedIn",
                ):
                    raise ValueError("unrecognized manual input")
                channels[row["source"]] += 1
                for person, role in crawl.eligible(
                    row["title"], row["full_description"], row["scope"]
                ):
                    add(person, row | dict(category=role))
    count = json.loads((regional / (day + ".ready")).read_text()) if regional else {}
    manifest = {}
    for person in PEOPLE:
        outcome = {k: Counter(v) for k, v in prior[person]["outcomes"].items()}
        for name, n in channels.items():
            outcome.setdefault(name, Counter())["ok"] += n
        if regional:
            for i in range(1, count[person] + 1):
                orig = json.load(gzip.open(regional / f"{day}-{person}.{i:06}.gz"))
                if orig["person"] != person or orig["day"] != day or orig.get("unchanged"):
                    raise ValueError("not a standalone regional run")
                for k, v in orig["summary"].items():
                    outcome.setdefault(k, Counter()).update(v)
                for row in orig["jobs"]:
                    add(person, row)
        n = dest.finish(person, outcome)
        if base + n > 999999:
            raise ValueError("run number overflow")
        for i in range(1, n + 1):
            before = scratch / f"{day}-{person}.{i:06}.gz"
            data = json.load(gzip.open(before))
            data["run"] = f"{day}.{base + i:06}"
            blob = gzip.compress(storage.packed(data).encode(), compresslevel=5, mtime=0)
            name = f"{day}-{person}.{base + i:06}.gz"
            batches.atomic(folder / name, blob)
            manifest[name] = dict(sha=sha(blob), person=person, rows=len(data["jobs"]))
    dest.db.close()
    batches.atomic(
        folder / "manifest.json", storage.packed(dict(files=manifest, stats=stats)).encode()
    )
    print(storage.packed(stats))


def publish(folder):
    manifest = json.loads((folder / "manifest.json").read_text())
    for name, item in manifest["files"].items():
        person = item["person"]
        if person not in PEOPLE or Path(name).name != name:
            raise ValueError("invalid manifest")
        blob = (folder / name).read_bytes()
        if sha(blob) != item["sha"]:
            raise ValueError("changed file")
        data = json.loads(gzip.decompress(blob))
        if (
            data["person"] != person
            or name != data["day"] + "-" + person + "." + data["run"].split(".")[1] + ".gz"
        ):
            raise ValueError("wrong destination")
    for name, item in manifest["files"].items():
        blob = (folder / name).read_bytes()
        if sha(blob) != item["sha"]:
            raise ValueError("changed file")
        receipt = (folder / name).with_suffix(".sent")
        if not receipt.exists():
            got = storage.request(Path("/private"), item["person"], "POST", "/push", blob)
            if got.decode() != item["sha"]:
                raise ValueError("receipt mismatch")
            batches.atomic(receipt, got)
        if receipt.read_text() != item["sha"]:
            raise ValueError("stored receipt mismatch")
        print("Verified", name, item["rows"])


if __name__ == "__main__":
    os.umask(0o077)
    mode, output, *args = sys.argv[1:]
    if mode == "build":
        prior, mac, public = args
        build(
            Path(output),
            json.loads(Path(prior).read_text()),
            None if mac == "-" else Path(mac),
            None if public == "-" else Path(public),
        )
    elif mode == "publish":
        publish(Path(output))
    else:
        raise SystemExit("use build or publish")
