"""Isolated second collection. Preserve the daily files, schedule and rate state."""

import fcntl
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path


class CollectionBusy(BlockingIOError):
    """Another collection holds the shared outbox lock."""


def in_progress(root):
    try:
        with (root / "collection.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


@contextmanager
def exclusive(root):
    with (root / "collection.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise CollectionBusy("Another collection is active") from exc
        yield


def offset(folder):
    f = folder / "retry-base"
    if not f.exists():
        return 0
    value = int(f.read_text())
    if value not in range(100000, 900000, 100000):
        raise ValueError("Invalid retry range")
    return value


def receipt(root, name):
    f = root / name
    if not f.is_file() or f.suffix != ".sent" or not f.resolve().is_relative_to(root.resolve()):
        raise ValueError("Missing or unsafe receipt")
    if hashlib.sha256(f.with_suffix(".gz").read_bytes()).hexdigest() != f.read_text():
        raise ValueError("Batch digest mismatch")


def prepare(root, day, base):
    from batches import Results

    if date.fromisoformat(day).isoformat() != day or base not in range(100000, 900000, 100000):
        raise ValueError("Invalid day or sequence")
    if not (root / (day + ".delivered")).is_file():
        raise ValueError("Finish the daily delivery first")
    folder = root / "reruns" / f"{day}-{base}"
    folder.mkdir(parents=True, mode=0o700)
    (folder / "retry-base").write_text(str(base))
    for name in ("sources.json", "cache", "employers.sqlite3", "backoff.sqlite3"):
        (folder / name).symlink_to(Path("../..") / name)
    # Copy references only, after checking that receiver acknowledgements match.
    q = Results(folder, day)
    q.db.close()
    with closing(sqlite3.connect(folder / "queue.sqlite3", uri=True)) as db, db:
        db.execute(
            "ATTACH DATABASE ? AS prior",
            ((root / "queue.sqlite3").resolve().as_uri() + "?mode=ro",),
        )
        for (name,) in db.execute("select distinct receipt from prior.pending"):
            receipt(root, name)
        db.execute("INSERT INTO active SELECT * FROM prior.active")
        db.execute(
            "INSERT OR REPLACE INTO active SELECT person,posting,digest,record FROM prior.pending"
        )
    return folder


def confirm(root, folder, day, people):
    if (folder / (day + ".partial-run")).exists() or not (folder / (day + ".delivered")).exists():
        raise RuntimeError("Full retry not delivered")
    parts = json.loads((folder / (day + ".ready")).read_text())
    if set(parts) != set(people) or min(parts.values()) < 1:
        raise ValueError("Incomplete profile coverage")
    for person, n in parts.items():
        for idx in range(1, n + 1):
            receipt(folder, f"{day}-{person}.{offset(folder) + idx:06}.sent")
    # Let the next normal run resolve new references via its usual receipt check.
    with (
        closing(
            sqlite3.connect((root / "queue.sqlite3").resolve().as_uri() + "?mode=rw", uri=True)
        ) as db,
        db,
    ):
        db.execute("ATTACH DATABASE ? AS extra", (str(folder / "queue.sqlite3"),))
        db.execute(
            """INSERT OR REPLACE INTO main.pending
                      SELECT person,posting,digest,record,? || receipt FROM extra.pending""",
            (folder.relative_to(root).as_posix() + "/",),
        )
    (folder / "verified").touch()


def main(day, base):
    import schedule

    root = schedule.folder
    with exclusive(root):
        folder = prepare(root, day, base)
        schedule.folder = folder
        schedule.process_day(day)
        confirm(root, folder, day, schedule.people)


if __name__ == "__main__":
    os.umask(0o077)
    main(sys.argv[1], int(sys.argv[2]))
