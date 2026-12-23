"""Private, byte-preserving source inventory. Historical scripts are never imported."""

from collections import Counter
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
import zipfile

# Reference names omit personal roots and run dates. All source bytes stay private.
CATALOG = {
    "boards/build_candidates.py": ("ATS selection", "catalog, research_screen, collect, crawl"),
    "boards/collect_feeds.py": ("ATS selection", "catalog, research_screen, collect, crawl"),
    "boards/select_boards.py": ("ATS selection", "catalog, research_screen, collect, crawl"),
    "boards/validate_output.py": ("ATS selection", "catalog, research_screen, collect, crawl"),
    "broad/scripts/collect_himalayas.py": ("Public feeds", "discovery, bulk, paced_http, recover"),
    "broad/scripts/collect_himalayas_recent.py": (
        "Public feeds",
        "discovery, bulk, paced_http, recover",
    ),
    "broad/scripts/collect_yubhub.py": ("Public feeds", "discovery, bulk, paced_http, recover"),
    "broad/scripts/continue_jobicy.py": ("Public feeds", "discovery, bulk, paced_http, recover"),
    "broad/scripts/correct_snapshot_check_times.py": (
        "Public feeds",
        "discovery, bulk, paced_http, recover",
    ),
    "broad/scripts/extract_misc.py": ("Public feeds", "discovery, bulk, paced_http, recover"),
    "broad/scripts/extract_remote.py": ("Public feeds", "discovery, bulk, paced_http, recover"),
    "broad/scripts/extract_stapply.py": ("Public feeds", "discovery, bulk, paced_http, recover"),
    "broad/scripts/probe_feeds.py": ("Public feeds", "discovery, bulk, paced_http, recover"),
    "broad/scripts/validate.py": ("Public feeds", "discovery, bulk, paced_http, recover"),
    "merge/extra.py": ("Public feeds", "discovery, bulk, paced_http, recover"),
    "merge/lookups.py": ("Public feeds", "discovery, bulk, paced_http, recover"),
    "tools/remote.py": ("Public feeds", "discovery, bulk, paced_http, recover"),
    "history/archive_sample.py": ("Historical evidence", "daily_research, recover, lake_index"),
    "history/build.py": ("Historical evidence", "daily_research, recover, lake_index"),
    "history/extract_visible.py": ("Historical evidence", "daily_research, recover, lake_index"),
    "history/reviewed_supplement.py": (
        "Historical evidence",
        "daily_research, recover, lake_index",
    ),
    "history/scan_raw_matches.py": ("Historical evidence", "daily_research, recover, lake_index"),
    "history/verify.py": ("Historical evidence", "daily_research, recover, lake_index"),
    "history/write_observations.py": ("Historical evidence", "daily_research, recover, lake_index"),
    "merge/related.py": ("Historical evidence", "daily_research, recover, lake_index"),
    "analysis/september.py": ("Historical evidence", "daily_research, recover, lake_index"),
    "analysis/september_report.py": ("Historical evidence", "daily_research, recover, lake_index"),
    "recover.py": ("Historical evidence", "daily_research, recover, lake_index"),
    "merge/analyze.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "merge/combine.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "merge/package.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "merge/report.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "merge/rules.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "merge/run.sh": ("Merge and exports", "batches, daily_research, storage, verify"),
    "merge/validate.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "tools/examine.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "tools/export.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "tools/filter.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "tools/other.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "tools/package.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "tools/parse.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "tools/pick.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "tools/rebuild.sh": ("Merge and exports", "batches, daily_research, storage, verify"),
    "tools/status.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "tools/verify.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "tools/wcheck.py": ("Merge and exports", "batches, daily_research, storage, verify"),
    "analysis/qualifications.py": ("Qualifications", "daily_research, research_rules, report"),
    "analysis/skills.py": ("Qualifications", "daily_research, research_rules, report"),
    "analysis/verify_analysis.py": ("Qualifications", "daily_research, research_rules, report"),
    "checks/extract-2.py": ("Qualifications", "daily_research, research_rules, report"),
    "assessment/read.py": ("Qualifications", "daily_research, research_rules, report"),
    "qualifications.py": ("Qualifications", "daily_research, research_rules, report"),
    "tools/boards.py": ("Direct employers", "catalog, browser_fallback, details, collect"),
    "tools/builtin.py": ("Direct employers", "catalog, browser_fallback, details, collect"),
    "tools/dice.py": ("Direct employers", "catalog, browser_fallback, details, collect"),
    "tools/direct.py": ("Direct employers", "catalog, browser_fallback, details, collect"),
    "tools/direct2.py": ("Direct employers", "catalog, browser_fallback, details, collect"),
    "tools/extra_boards.py": ("Direct employers", "catalog, browser_fallback, details, collect"),
    "tools/more.sh": ("Direct employers", "catalog, browser_fallback, details, collect"),
    "tools/workday.py": ("Direct employers", "catalog, browser_fallback, details, collect"),
    "merge/check.cjs": ("Browser verification", "browser_fallback, verify"),
    "tools/browser-check.cjs": ("Browser verification", "browser_fallback, verify"),
    "assessment/probe.cjs": ("Browser verification", "browser_fallback, verify"),
    "assessment/test.cjs": ("Browser verification", "browser_fallback, verify"),
    "assessment/verify.cjs": ("Browser verification", "browser_fallback, verify"),
    "assessment/brief.py": ("Reviewed shortlists", "daily_research, lake_search, report"),
    "assessment/make_page.py": ("Reviewed shortlists", "daily_research, lake_search, report"),
    "assessment/reviewed.py": ("Reviewed shortlists", "daily_research, lake_search, report"),
    "assessment/setup.py": ("Reviewed shortlists", "daily_research, lake_search, report"),
    "assessment/short.py": ("Reviewed shortlists", "daily_research, lake_search, report"),
    "evaluate_week.py": ("Reviewed shortlists", "daily_research, lake_search, report"),
    "picks.py": ("Reviewed shortlists", "daily_research, lake_search, report"),
    "review.py": ("Reviewed shortlists", "daily_research, lake_search, report"),
    "select_week.py": ("Reviewed shortlists", "daily_research, lake_search, report"),
    "audit.py": ("Product reports", "daily_research, report, verify"),
    "generate.sh": ("Product reports", "daily_research, report, verify"),
    "listings.py": ("Product reports", "daily_research, report, verify"),
    "polish.py": ("Product reports", "daily_research, report, verify"),
    "product_report.py": ("Product reports", "daily_research, report, verify"),
    "qa.sh": ("Product reports", "daily_research, report, verify"),
    "refine.py": ("Product reports", "daily_research, report, verify"),
    "client/adjust.py": ("Client reports", "daily_research, report, verify"),
    "client/assess.py": ("Client reports", "daily_research, report, verify"),
    "client/evaluate.py": ("Client reports", "daily_research, report, verify"),
    "client/layout.py": ("Client reports", "daily_research, report, verify"),
    "client/qa.py": ("Client reports", "daily_research, report, verify"),
    "client/select_jobs.py": ("Client reports", "daily_research, report, verify"),
    "client/supplement/select_recent.py": ("Recent listings", "daily_research, report"),
    "client/supplement/assess.py": ("Recent listings", "daily_research, research_rules"),
    "client/supplement/evaluate.py": ("Recent listings", "daily_research, research_rules"),
    "client/supplement/layout.py": ("Recent listings", "daily_research, research_pdf"),
    "client/supplement/adjust.py": ("Recent listings", "daily_research, research_pdf"),
    "client/supplement/qa.py": ("Recent listings", "daily_research, verify"),
}

EXTENSIONS = {".py", ".sh", ".cjs", ".mjs", ".js", ".sql"}
MAX_FILE = 8 * 1024 * 1024


def safe(name):
    p = PurePosixPath(name)
    if (
        p.is_absolute()
        or "\\" in name
        or p.as_posix() != name
        or any(
            t.startswith(".") or t in {"node_modules", "site-packages", "deps", "__pycache__"}
            for t in p.parts
        )
        or any(ord(c) < 32 for c in name)
        or p.suffix not in EXTENSIONS
    ):
        raise ValueError("Unsafe script path")
    return p


def describe(name):
    path = safe(name)
    if path.parts[0] == "drafts":
        key = "client/" + "/".join(path.parts[2:])
    else:
        key = "/".join(path.parts[2:]) if path.parts[0] == "research" else name
    group, target = CATALOG.get(key, ("Unmapped", "manual review"))
    return dict(key=key, group=group, target=target)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def preserve(root, manifest, output):
    """Use a reviewed allowlist. Never recurse through candidate folders or follow links."""
    root = root.resolve(strict=True)
    names = manifest.read_text(encoding="utf-8").splitlines()
    if not names or len(names) != len(set(names)):
        raise ValueError("Empty or duplicate inventory")
    with TemporaryDirectory(dir=output.parent) as space:
        partial = Path(space) / "sources.zip"
        entries = []
        with zipfile.ZipFile(partial, "x", compression=zipfile.ZIP_DEFLATED) as z:
            for i, name in enumerate(names, 1):
                path = root / safe(name)
                if (
                    path.resolve(strict=True) != path
                    or not path.is_file()
                    or path.stat().st_size > MAX_FILE
                ):
                    raise ValueError("Expected a local source file")
                data = path.read_bytes()
                item = dict(
                    number=i,
                    path=name,
                    bytes=len(data),
                    sha256=digest(data),
                    mode=path.stat().st_mode & 0o777,
                    mtime_ns=path.stat().st_mtime_ns,
                    **describe(name),
                )
                entries.append(item)
                z.writestr(f"text/{i:04}.txt", data)
            z.writestr("inventory.json", json.dumps(entries, sort_keys=True))
        partial.chmod(0o600)
        for row, data in read_sources(partial):
            if data != (root / row["path"]).read_bytes():
                raise ValueError("Original changed during preservation")
        os.link(partial, output)
    return dict(
        count=len(entries),
        bytes=sum(e["bytes"] for e in entries),
        groups=dict(Counter(e["group"] for e in entries)),
    )


def read_sources(path):
    """Validate the complete inventory and every byte before returning results."""
    with zipfile.ZipFile(path) as z:
        if z.getinfo("inventory.json").file_size > MAX_FILE:
            raise ValueError("Oversized inventory")
        entries = json.loads(z.read("inventory.json"))
        if not isinstance(entries, list) or not entries or len(z.namelist()) != len(entries) + 1:
            raise ValueError("Invalid inventory")
        names = set()
        for i, row in enumerate(entries, 1):
            name = row["path"]
            safe(name)
            info = z.getinfo(f"text/{i:04}.txt")
            if (
                name in names
                or row["number"] != i
                or info.file_size > MAX_FILE
                or info.file_size != row["bytes"]
                or digest(z.read(info)) != row["sha256"]
            ):
                raise ValueError("Invalid source inventory or digest")
            names.add(name)
        for row in entries:
            yield row, z.read(f"text/{row['number']:04}.txt")


def inventory(path, query=""):
    for item, data in read_sources(path):
        if (
            query.casefold()
            in (
                item["path"]
                + " "
                + item["group"]
                + " "
                + item["target"]
                + "\n"
                + data.decode("utf-8", "replace")
            ).casefold()
        ):
            yield item


def restore(path, target):
    """Restore original relative paths to a new location, without executing anything."""
    destination = target.absolute()
    with TemporaryDirectory(dir=destination.parent) as space:
        folder = Path(space) / "restored"
        folder.mkdir(mode=0o700)
        n = 0
        for item, data in read_sources(path):
            file = folder / safe(item["path"])
            file.parent.mkdir(parents=True, exist_ok=True)
            with file.open("xb") as f:
                f.write(data)
            file.chmod(0o600 | (item.get("mode", 0) & 0o100))
            if "mtime_ns" in item:
                os.utime(file, ns=(file.stat().st_atime_ns, item["mtime_ns"]))
            if digest(file.read_bytes()) != item["sha256"]:
                raise ValueError("Restore verification failed")
            n += 1
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)
        folder.rename(destination)
    return n
