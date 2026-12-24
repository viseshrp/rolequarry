# Run RoleQuarry on one host

Use Docker Compose v2 or newer, Python 3.12 and OpenSSL with the `-addext` option. Start in the repository root as a regular user with the Python environment from the [README](../README.md) active.

## 1. Create a private installation

```sh
cp sources.example.json sources.json
python app/bootstrap.py --sources sources.json
docker compose --env-file var/compose.env config --quiet
docker compose --env-file var/compose.env up --build -d
docker compose --env-file var/compose.env ps
```

The bootstrap command creates `var/` once. It generates two self-signed TLS certificates, separate reader and writer tokens, a private source catalog, two empty working libraries and the shared archive. Keep that directory out of Git and back it up securely. The default services start without a crawler. The libraries are empty until a batch arrives.

| Address | View | Certificate |
| --- | --- | --- |
| [127.0.0.1:8139](https://127.0.0.1:8139/) | Shared history and feeds | `var/lake/lake.crt` |
| [127.0.0.1:8137](https://127.0.0.1:8137/) | Developer library | `var/developer/private/hub.crt` |
| [127.0.0.1:8138](https://127.0.0.1:8138/) | Product, client and business analysis library | `var/product/private/hub.crt` |

Each listener serves Datasette under `/data/`. Compare the certificate fingerprint with the local file before trusting a browser exception. The generated certificates expire after one year. For example, check the shared viewer with these commands.

```sh
openssl x509 -in var/lake/lake.crt -noout -fingerprint -sha256 -enddate
curl --cacert var/lake/lake.crt https://127.0.0.1:8139/api/status
```

The bind addresses are loopback only. The web UI and read APIs have no login. Keep them off public networks. Use an SSH tunnel for remote access or put an authenticated gateway in front of the service. Keep the transfer tokens server-side. A browser never needs them.

## 2. Choose sources

Edit the local `sources.json`. The sample leaves employer lists empty.

- `boards` maps `greenhouse`, `lever` and `ashby` to lists of board slugs. Use the slug from an employer's public job board.
- `nc_boards` uses the same format for boards to prioritize in North Carolina.
- `urls` accepts individual public job pages and recognized ATS feed URLs.
- `sitemap_domains` takes plain public hostnames. `himalayas` takes job search terms.

These are starting points. The full crawler can also contact public employer directories, ATS indexes, job feeds and company sites discovered from those sources. Check provider terms and permissions before running it. The worker checks robots rules for Scrapy requests, limits concurrency per domain and backs off when a service signals a limit. The isolated Chromium process has no network interface. It receives documents through a local socket. It does not sign in or solve challenges.

If you change the source configuration after bootstrap, rebuild the catalog between runs. The generator refuses to overwrite a file.

```sh
python app/catalog.py sources.json var/outbox/sources.next
mv var/outbox/sources.next var/outbox/sources.json
```

## 3. Opt into daily collection

This command enables outbound requests and a recurring worker. Startup can immediately run the most recent missed crawl. Bulk discovery can transfer several gigabytes. The replaceable bulk cache has an 8 GiB limit. The archive, outbox, queues and backups grow separately.

```sh
docker compose --env-file var/compose.env --profile crawl up --build -d
docker compose --env-file var/compose.env --profile crawl logs -f crawler
```

The worker runs at 6 AM Eastern and retries pending deliveries on a 15-minute cycle. The receiving library checks the content and acknowledges its SHA-256. The shared archive replays completed journals on startup and receipt changes. Duplicate batches are safe to replay. Inspect `/api/status` and `/api/receipts` on the archive to check progress.

Every Sunday at 11 PM Eastern each working library archives and removes postings whose known publication dates are older than 90 days. A missed cleanup catches up on restart. The shared history remains available. Public feed downloads use a rolling cache. Use [import-feed](import.md#parquet) to retain a particular feed permanently.

Stop the optional services between runs with

```sh
docker compose --env-file var/compose.env --profile crawl stop crawler renderer
```

### Pacing and interrupted runs

The crawler owns request pacing. The same rules apply to both profiles. Scrapy uses one transfer slot per service across tenant subdomains, robots requests, ATS boards, individual listings, directories and Playwright resource requests. The final HTTPS handler checks the pause again when a queued request reaches the network. A separate sequential client checks each Stapply and Job Data Labs feed hop. Manual account searches and private journal transfers are separate.

- Requests start at least 1.2 seconds apart per service, with up to 15% extra randomized delay. Latency, applicable robots instructions and remaining quota can increase the interval. Very long waits defer work instead of occupying every slot.
- HTTP 429, an exhausted quota or `Retry-After` stops the service for this run. The initial pause is six hours. A 401, 403 or challenge stops that host for at least one day. Repeat pauses double up to a seven-day base, with positive jitter. A longer server deadline always wins. The next scheduled crawl checks the saved deadline. There is no extra timer or catch-up burst.
- Transient failures increase waits from 3 to 6 to 12 seconds plus jitter. A fourth consecutive failure stops that host for the run. A Scrapy GET can retry once, within one retry per service, three per source group and 60 per crawl. Each synchronous feed download can retry once. The worker does not retry access denials or submit a browser challenge.
- Keep `backoff.sqlite3` in the outbox across upgrades. It contains scopes, host or service names, times and strike counts. The initial import reads up to seven daily health logs. Check `backoff` events for the reason, scope and duration. A `cooldown` skip means the crawler made no request for that item.
- The scheduler watches the journal, queue, bulk download and batch files. After 25 idle minutes the worker logs outstanding async operations by function name. The scheduler requests a stack trace at 30 minutes. At 31, 32 and 33 minutes it asks the active Scrapy process for graceful shutdown, fast shutdown and a reactor stop so the collector can flush remaining records. The same sequence precedes the 18-hour deadline. If still stuck at 35 idle minutes or 18 hours total, it stops the child before reading the database. A failed run can publish committed rows only after validating the same-day queue, successful source evidence, SQLite integrity and absence of conflicting batch files. The daily view reports `partial` and the outbox retains a dated `.partial-run` marker. Partial results do not establish complete coverage. Missing, empty or ambiguous data requires inspection. Keep all parts and receipts.

Use the worker dependencies to run the backoff tests, which include an offline Scrapy transport simulation. Never launch a second full collection against a live queue.

### Repeating a delivered day

A browser render can time out while it owns a shared robots lookup. In that case the worker wakes pending requests and stops work for that host. A follower waiting five minutes for a robots result also stops without fetching the target page. Check the watchdog events for `robots owner cancelled` and `robots wait expired`. An abnormal spider exit leaves a partial marker even when the process exits successfully.

For an explicitly requested one-time repeat, confirm the first run is delivered and both receivers have the chosen sequence range free. With the renderer running, substitute the original Eastern run date and an unused multiple of 100,000 from 100,000 through 800,000. This example assigns sequences 100001 through 199999.

```sh
docker compose --env-file var/compose.env --profile crawl run --no-deps --rm -T crawler python -B -u retry_run.py YYYY-MM-DD 100000
```

The rerun writes under `/data/reruns/YYYY-MM-DD-100000/` inside the worker. It reads the catalog, employer history, cache and rate-limit database from the ordinary outbox. It uses separate job record IDs, queue, diagnostic files, reports and receipts. The normal scheduler rechecks its lease on its next tick if another collection is active. This command creates no recurring job.

Check the spider close reason, the per-profile ready counts, receipt digests and the `verified` file. Compare receiver and archive journals independently. An earlier partial marker belongs to the original run and stays in place. Preserve the whole outbox, including the rerun directories, because the next scheduled queue can reference their receipts. Never reuse an existing rerun directory. Inspect partial or failed deliveries before deciding how to resume.

The search status and receipt endpoints return the latest committed records while a journal import runs in the background. During a large transfer, check for the expected batch IDs and hashes after the state returns to `Current`. A status request can start a refresh, so its first result may predate the import.

## 4. Optional local copy

On the same machine, use a separate directory for a second searchable copy of the journals.

```sh
python app/quarry.py --store var/offline init
python app/quarry.py --store var/offline sync var/reader
python app/quarry.py --store var/offline serve
```

Run `sync` again to catch up. It reads the two working libraries and verifies each batch. Standalone JSONL and Parquet imports are separate from the journals. Back up the full archive to preserve those too.
