# RoleQuarry

**A self-hosted job search archive that keeps the posting after the link goes dark.**

Search job descriptions, compare past captures and open the original posting from one place. RoleQuarry keeps the fields it received, the source URL and a record of when it saw the job. A partial capture stays labeled as a card.

The example setup has two profiles. Developer looks for backend and software roles. Product covers product management, business analysis and client-facing work. Both prioritize North Carolina and US remote openings.

## Try it locally

Use Python 3.12 with SQLite FTS5 on macOS or Linux. From a fresh checkout, run

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python app/quarry.py demo
```

Open [RoleQuarry](http://127.0.0.1:18139/) or [Datasette](http://127.0.0.1:18139/data/). The demo uses a temporary directory, four fictional job snapshots and one Parquet row. It makes no crawler requests.

1. Search for **Python** in **Active Jobs**. Open a job and expand **Original fields and provenance** to see the complete saved record.
2. Switch to **Job History**. The older engineering listing appears alongside the recent job. Filter by profile, title, company, location, source or posting dates.
3. Select **Archive**, choose **Raw provider feeds**, clear the search text and search for **Cary** to see the Parquet record.

**Assessments** lists imported reviews. A job with a saved review shows its fit, reasons and résumé highlights when available. Reviews follow the same profile and posting across captures. Reports, logs and other source documents stay in **Archive**, where you can also open Datasette.

Stop the demo with Ctrl+C. For a persistent archive, follow [Import your own data](docs/import.md).

## How it works

| Component | What it does |
| --- | --- |
| [Collector](app/collect.py) | Scrapy discovers employer pages, ATS feeds, sitemaps and regional listings. A separate Playwright process renders eligible JavaScript pages. |
| [Working libraries](app/hub.py) | Each profile keeps searchable snapshots and an ordered list of observations. The weekly cleanup applies here. |
| [Shared archive](app/lake_index.py) | SQLite and FTS5 index titles, descriptions, URLs and provenance. Replayed batches are checked by digest. |
| [Feed explorer](app/lake_web.py) | DuckDB queries imported Parquet files. The web app also serves Datasette at `/data/`. |

An active result means the latest saved description meets the date and link checks. A company can close a posting before the published deadline. Confirm availability, location and attendance requirements with the employer.

[Local employer directories](docs/directories.md) add chambers, state registrations, industrial and research parks, colleges, hospitals and municipal websites to the daily crawl. The same employer can supply postings for either profile.

## Run the services

The optional [Dossier integration](docs/dossier.md) saves a selected job as an unsent draft in the signed-in account. Reopen the job to see the current status or continue writing documents in Dossier.

See the [Compose guide](docs/hosting.md) to initialize empty libraries and opt into scheduled crawling. The default deployment binds the three web interfaces to loopback. **Anyone who can reach the interfaces can read both profiles.** Keep them private. Transfers between services use separate reader and writer tokens.

For LinkedIn, Glassdoor and Indeed, `python app/board_searches.py` generates a page of manual search links. It never signs into accounts or submits an application.

[Crawl diagnostics](docs/diagnostics.md) show which sources failed, which retries recovered and whether each profile received its batches.

[Daily research](docs/research.md#daily-research) adds evidence to every captured description, indexes the role family and skills, and builds a private brief for each profile. The same tools recover historical captures and verify portable reports.

## Development

```sh
python -m pip install -r requirements-worker.txt
python -m unittest discover -s tests
docker compose --profile crawl config --quiet
```

The tests use temporary databases and disposable local HTTPS servers. They require OpenSSL with `req -addext` support. No personal account, real posting or third-party crawl is needed.

## License

[MIT](LICENSE). The license covers this code. Imported job posts and provider datasets remain subject to their own terms.
