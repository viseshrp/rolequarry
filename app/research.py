"""RoleQuarry offline research. Preserve source, recover evidence and review archived jobs."""

import argparse
import csv
from datetime import date
from html.parser import HTMLParser
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import lake_index as lake
import lake_search
import research_recovery as recovery
import research_sources as sources


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.urls.append(dict(attrs)["href"])


def files(root):
    result = {}
    for f in sorted(root.rglob("*")):
        if f.is_symlink():
            raise ValueError("Symlink inside output")
        if f.is_file() and f != root / "manifest.json":
            result[f.relative_to(root).as_posix()] = recovery.sha(f)
    return result


def verify(root):
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf8"))
    if manifest["files"] != files(root):
        raise ValueError("Changed or missing output")
    stats = manifest["summary"]
    if manifest["type"] == "report":
        html = Links()
        with (root / "index.html").open(encoding="utf8") as page:
            for line in page:
                html.feed(line)
        html.close()
        expected = []
        with (root / "results.jsonl").open(encoding="utf8") as data:
            for line in data:
                row = json.loads(line)
                url = row["url"]
                expected.append(url if recovery.public_url(url) else "")
        with (root / "jobs.csv").open(encoding="utf-8-sig", newline="") as f:
            csv.field_size_limit(50_000_000)
            csv_count = sum(1 for _ in csv.DictReader(f))
        if (
            csv_count != len(expected)
            or len(expected) != sum(stats["profiles"].values())
            or html.urls != [u for u in expected if u]
        ):
            raise ValueError("Report rows or links differ")
        if stats["pdfs"]:
            from research_pdf import links

            parts = sorted(root.glob("brief-*.pdf"))
            if (
                len(parts) != stats["pdfs"]
                or [u for p in parts for u in links(p.read_bytes())] != expected
            ):
                raise ValueError("PDF content differs")
    elif manifest["type"] == "recover":
        with (root / "records.jsonl").open(encoding="utf8") as records:
            n = 0
            for n, line in enumerate(records, 1):
                row = json.loads(line)
                ref = row["recovery"]
                if manifest["files"][ref["copy"]] != ref["sha256"]:
                    raise ValueError("Capture digest mismatch")
        if n != stats["cards"] + stats["descriptions"] or n + stats["unmatched"] != stats["rows"]:
            raise ValueError("Recovery counts differ")
    else:
        raise ValueError("Unknown report type")
    return stats


def produce(args):
    dest = args.output.absolute()
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(dest)
    with TemporaryDirectory(dir=dest.parent) as space:
        tmp = Path(space) / "ready"
        tmp.mkdir(mode=0o700)
        if args.action == "recover":
            stats = recovery.recover(args.inputs, tmp)
        else:
            from research_report import report

            stats = report(args.store, tmp, args)
        seal(tmp, args.action, stats)
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(dest)
        tmp.rename(dest)
    return stats


def seal(tmp, kind, stats):
    manifest = dict(type=kind, summary=stats, files=files(tmp))
    (tmp / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )
    verify(tmp)


def calendar(value):
    return date.fromisoformat(value).isoformat()


def configure(parser):
    sub = parser.add_subparsers(dest="action", required=True)
    save = sub.add_parser(
        "preserve", help="Verify and package an explicit list of historical scripts"
    )
    save.add_argument("root", type=Path)
    save.add_argument("list", type=Path, help="One root-relative script path per line")
    save.add_argument("output", type=Path)
    show = sub.add_parser("sources", help="Validate a bundle and search its private source text")
    show.add_argument("archive", type=Path)
    show.add_argument("--contains", default="")
    restore = sub.add_parser(
        "restore", help="Restore all source bytes to a fresh private directory"
    )
    restore.add_argument("archive", type=Path)
    restore.add_argument("output", type=Path)
    read = sub.add_parser("recover", help="Convert local captures into historical import records")
    read.add_argument("output", type=Path)
    read.add_argument("inputs", nargs="+", type=Path)
    report = sub.add_parser(
        "report", help="Generate an offline research report from history.sqlite"
    )
    report.add_argument("output", type=Path)
    report.add_argument("--profile", choices=(*lake.PEOPLE, "both"), default="both")
    report.add_argument(
        "--layer", choices=("active", "history", *lake_search.JOB_LAYERS), default="active"
    )
    report.add_argument("--since", type=calendar, help="First observation date in Eastern time")
    report.add_argument("--until", type=calendar, help="Last observation date in Eastern time")
    for option in ("query", "family", "source", "employer", "title"):
        report.add_argument("--" + option)
    report.add_argument("--nc", action="store_true")
    report.add_argument("--reviewed", action="store_true")
    report.add_argument(
        "--limit", type=int, default=100, help="Latest matches per profile, 0 for all"
    )
    report.add_argument("--pdf", action="store_true")
    report.add_argument("--pdf-bytes", type=int, default=3_000_000)
    check = sub.add_parser("verify", help="Recheck file integrity, counts and link targets")
    check.add_argument("output", type=Path)


def run(args):
    if args.action == "preserve":
        stats = sources.preserve(args.root, args.list, args.output)
    elif args.action == "sources":
        for item in sources.inventory(args.archive, args.contains):
            print(json.dumps(item))
        return
    elif args.action == "restore":
        stats = dict(restored=sources.restore(args.archive, args.output))
    elif args.action == "verify":
        stats = verify(args.output)
    else:
        stats = produce(args)
    print(
        json.dumps(
            {k: v for k, v in stats.items() if k not in {"families", "skill_mentions"}},
            sort_keys=True,
        )
    )


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=Path("/store"))
    configure(parser)
    run(parser.parse_args(argv))


if __name__ == "__main__":
    main()
