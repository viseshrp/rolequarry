# Crawl diagnostics

The crawler writes a private report for each run. From the Compose directory, read the most recently active run or select a scheduled date. Times in the report use UTC. The scheduled date follows Eastern time.

```sh
docker compose exec -T crawler python diagnose.py --list
docker compose exec -T crawler python diagnose.py
docker compose exec -T crawler python diagnose.py --run 2026-12-24 --compare previous
docker compose exec -T crawler python diagnose.py --run 2026-12-24 --source directory/nc-hospitals --tail 20
docker compose exec -T crawler python diagnose.py --run 2026-12-24 --host jobs.example.org --tail 10
```

Replace the date and host with values from the report. Use `--json` for automation. `--compare previous` compares the selected run to the previous run of the same type, with the same filters. Deltas are absolute counts. Check request volume before interpreting an increase. Use `--ref` with a fingerprint from the timeline or pipe the original URL on standard input with `--url-stdin`. This matches the exact URL, including query parameters, and requests linked to it as a parent.

| Evidence | What to check |
| --- | --- |
| `totals`, `delivery`, `failures` | Check the collector packaged both profiles, then confirm the scheduler marked the run delivered. A partial result came from interrupted collection. A bad receipt leaves that part pending for the next sync. |
| `transport`, `top`, `stops` | Match the source, host, stage and cause. Separate an actual 403 or 429 from follow-up requests stopped before transfer. Check the cooldown scope and deadline before revisiting a host. Respect robots exclusions and challenges. |
| `slowest`, `progress` | Compare DNS time, pacing wait and transfer duration in milliseconds. Inspect outstanding requests, renderer backlog and watchdog action near the last heartbeat. `until_ms` is a Unix timestamp in milliseconds. |
| `breakdown`, `browser_limits` | For successful downloads without a usable listing, check closed postings, missing fields, ambiguous records, parser exceptions and browser eligibility or capacity. |
| `screening`, `directories` | Separate location, eligibility, date and description filters from source failures. A failed directory may retain an older snapshot. Directory targets count employers. |

Counts describe events. One posting can generate multiple requests, attempts and screening decisions. Use the packaged profile totals for job counts. A successful HTTP retry only establishes that the transfer recovered. The `revisions` entry fingerprints the worker's Python files so you can distinguish builds.

The worker keeps separate compressed JSON Lines streams under `/data/diagnostics/<run>/`. Scheduled runs share the date across collector and scheduler. Trials and directory refreshes get unique IDs. The scheduler writes `summary.json` after delivery or a cycle failure. Standalone runs write it at completion. The command reads the streams directly, including during a run. A hard stop can leave a short buffered tail missing or an incomplete gzip block. Earlier complete blocks remain readable.

Detailed events have a soft limit of 64 MiB compressed per writer and run. Look for `detail cap reached`. Phase changes, watchdog events, errors, screening counts and delivery evidence continue. Logs stay local to the worker until removed by an operator. Monitor disk use with `du -sh /data/diagnostics` inside the worker. No cleanup schedule is added.

Diagnostic events retain public hostnames, a small set of route words, stable request fingerprints, error classes and code locations. They omit raw URLs, headers, exception messages and response bodies. Keep these files private. Existing health journals and job archives can contain full source details. Use `--legacy YYYY-MM-DD` to summarize an older health journal. It cannot recover causes that were never recorded.
