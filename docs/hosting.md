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

## 4. Optional local copy

On the same machine, use a separate directory for a second searchable copy of the journals.

```sh
python app/quarry.py --store var/offline init
python app/quarry.py --store var/offline sync var/reader
python app/quarry.py --store var/offline serve
```

Run `sync` again to catch up. It reads the two working libraries and verifies each batch. Standalone JSONL and Parquet imports are separate from the journals. Back up the full archive to preserve those too.
