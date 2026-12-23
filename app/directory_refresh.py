"""Refresh directory data once, without running a second jobs crawl or sending batches."""

import runlog
import argparse
import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from scrapy import Spider
from scrapy.crawler import CrawlerProcess

import collect
import local_directories
import pacing
import regional


class DirectoryRefresh(Spider):
    name = "directory_refresh"

    async def start(self):
        self.results = await local_directories.refresh(
            self.index, self.crawler.engine, self.record, only=self.selected
        )
        self.complete.append(True)
        return
        yield  # Scrapy consumes an async iterator, including for inline downloads.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--source", action="append", choices=sorted(local_directories.ROOTS))
    args = parser.parse_args()
    os.umask(0o077)
    folder = args.folder
    day = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    if (folder / (day + ".expanded.attempt")).exists() and not (
        folder / (day + ".delivered")
    ).exists():
        parser.error("wait for today's crawl to finish")
    runlog.begin(folder, day, "directories", "refresh")
    runlog.guard_process()
    index = regional.Index(folder, day)
    complete = []
    statuses = {}

    def record(data):
        runlog.outcome(data)
        if data["p"].startswith("directory/"):
            statuses[data["p"][10:]] = data["status"]
            print(json.dumps(data), flush=True)

    collect.stopped = set()
    pacing.configure(folder, record)
    proc = CrawlerProcess(
        settings={
            "ROBOTSTXT_OBEY": True,
            "RETRY_ENABLED": False,
            "REDIRECT_ENABLED": False,
            "DOWNLOADER_MIDDLEWARES": {runlog.Observe: 40, collect.PublicOnly: 50},
            "DOWNLOADER": "paced_http.SharedSlots",
            "DOWNLOAD_HANDLERS": {"https": "paced_http.PacedHTTPS"},
            "METAREFRESH_ENABLED": False,
            "COOKIES_ENABLED": False,
            "CONCURRENT_REQUESTS": 5,
            "CONCURRENT_REQUESTS_PER_DOMAIN": 1,
            "DOWNLOAD_DELAY": 0,
            "RANDOMIZE_DOWNLOAD_DELAY": False,
            "DOWNLOAD_TIMEOUT": 22,
            "LOG_LEVEL": "ERROR",
            "USER_AGENT": "RoleQuarry/1.0 (public employer directories)",
        }
    )
    try:
        proc.crawl(
            DirectoryRefresh, index=index, selected=args.source, record=record, complete=complete
        )
        proc.start()
        if not complete or not statuses or any(v != "ok" for v in statuses.values()):
            runlog.event("run", "incomplete", failures=sum(v != "ok" for v in statuses.values()))
            raise SystemExit("incomplete refresh, see per-source results")
        runlog.event("run", "complete", total=len(statuses))
    finally:
        index.db.close()
        runlog.snapshot()
        runlog.finish()


if __name__ == "__main__":
    main()
