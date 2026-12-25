# Research tools

Run the commands from the RoleQuarry checkout. These commands work on demand. They never run an old script, start a network crawl, email a report or submit a job application. Keep exports, captures, original programs and assessment notes in private storage outside the web server. The examples use the Git-ignored `var/` directory.

## Daily research

The existing worker runs this automatically during packaging, including checkpoint recovery. The worker image includes the PDF dependencies. For source checkouts install `requirements-worker.txt`. The private ZIP is never mounted in the worker.

1. `research_screen.py` shares a title screen across DuckDB, board discovery, employer navigation and sitemaps. It combines catalog terms and extended searches once per normalized phrase. Additional client and adjacent product candidates need supporting duties. Location, closure, minimum text, source restrictions, rate limits and the developer code and product requirements still apply.
2. `batches.Results.finish` processes each profile's winning observations after the existing employer and NC preference. `daily_research.py` uses ordered batches of 48 and up to three separate analysis processes. Profile-specific evidence includes matched wording and offsets, qualifications, years mentioned, location conditions, caution excerpts, provenance IDs and the description digest. The original record and source dates remain intact. The first enriched delivery can produce a new snapshot for a previously seen posting. Later identical records use the regular receipt reference.
3. New library entries index family and skill names for full-text search. Open a record to see **Daily research**. Automated signals stay separate from saved assessments. The change leaves earlier immutable snapshots intact. Use the offline report below to analyze old records.
4. In the worker data volume, open `research/YYYY-MM-DD/engineering/` or `research/YYYY-MM-DD/business/`. Each verified directory contains an HTML view, CSV, JSON Lines, a summary manifest and clickable PDF volumes when there are selections and PDF dependencies. The manifest's `daily` section covers every queued observation. Its `profiles` field counts the shortlist only. PDFs split at 250 pages or 3 MB. Existing verified results survive retries.

Each brief selects up to 12 new or updated records per region, starting with NC, then US remote, then other US locations. Explicit provider IDs or matching employer, title and description digest limit repeat entries in a brief. The archive retains separate observations. Ranking favors fewer cautions, new observations, weighted evidence and posting date. The developer track weights Python and backend duties. The business track weights implementation, client adoption, analysis, product delivery and discovery. The scores describe wording in postings. They cannot determine personal eligibility or replace human review.

A failed rule keeps its source record and logs an error type. A failed export logs an exception and leaves the delivery path available. Check the daily manifest against queue totals, read the run diagnostics for partial coverage, and verify reports with `python app/research.py verify PATH`. A report can cover a partial crawl. It proves what was captured, without promising that an employer is still hiring.

### Product specialties

The worker searches for product operations and delivery, strategy and competitive intelligence, growth and experimentation, payments and fintech, marketing and positioning, enablement and adoption, digital experience and customer journeys, implementation and integration, pricing and monetization, and product business analysis and UAT. Marketing feeds from Remotive and YubHub supplement employer and keyword searches.

Edit `TRACKS` in `app/product.py` to change search phrases, title variants and the duties that qualify each specialty. The worker checks the description for digital product context and relevant work. For example, a pricing analyst comparing SaaS subscription tiers qualifies for review. A freight pricing title alone does not. New specialty matches require North Carolina or US remote geography. Check NC hiring and attendance before applying.

An existing client or analyst record can also appear in the product filter. The worker keeps the original category and stores the matching phrase in `product_review.track_evidence` for newly covered cases. Senior titles receive a level check. The daily brief has a presentation limit. Collection and search include all qualifying records.

Run `python app/board_searches.py` to refresh the manual LinkedIn, Indeed and Glassdoor search links from the same phrases.

## Review jobs

Use Python 3.12 and an [initialized archive](import.md). Install the reporting extras for clickable PDF briefs.

```sh
python -m pip install -r requirements-research.txt
python app/quarry.py research report var/nc --nc --pdf
python app/quarry.py research verify var/nc
python app/quarry.py research report var/backend --profile developer --query Python --title Developer
python app/quarry.py research report var/week --profile product --since 2026-12-14 --until 2026-12-20 --limit 0
```

Replace the dates and choose a new output directory each time. For another database put `--store PATH` before `research`. The default report covers up to 100 active matches per profile, newest archive IDs first. Use `--limit 0` for every match. Dates apply to capture times and repeat sightings in Eastern time. A posting can be older than the observation. `--nc` looks for a recorded NC geography or location. Confirm commute, work arrangement and eligibility for remote work separately.

Use `--family`, `--source`, `--employer`, `--title` and `--query` to narrow results. `--reviewed` selects records with stored reviews. `--layer history` includes historical descriptions and cards, including repeats. Select one layer such as `Browser` or `Recovery` to investigate that source. A report counts captures, so historical counts can exceed distinct jobs.

- Open `index.html` to read the results offline. Each entry includes its recorded text and a link when the URL passes validation.
- `jobs.csv` contains excerpts and saved review notes. The writer neutralizes spreadsheet formulas. `results.jsonl` keeps the original record, provenance, linked assessments and extracted evidence. Its fields can include private information.
- `manifest.json` records hashes and per-profile counts. Skills count once per capture. A skill mention or an experience phrase can describe a preference or alternative. Check the original wording. Automated evidence never creates a human assessment.
- `--pdf` adds brief volumes of up to 250 pages and 3,000,000 bytes each. Set `--pdf-bytes` to lower the size limit. The brief abbreviates long fields and substitutes unsupported characters. The HTML and JSON preserve Unicode. Verification checks file hashes, row counts, HTML link order and each PDF page's original URL, without contacting employers.

Reports open SQLite read-only and validate each payload digest. They never mutate jobs, review grades or dates. Saving to an existing output directory fails. A successful export is only published after verification.

## Recover archived captures

```sh
python app/quarry.py research recover var/recovered saved.jsonl.gz board.json page.html
python app/quarry.py research verify var/recovered
python app/quarry.py import-jsonl product var/recovered/records.jsonl --layer Recovery
```

The first two commands are offline. The last explicitly imports the reviewed results into the selected profile. Choose the correct profile and inspect the files before importing into a shared archive. Raw records can contain private paths or sensitive application links. Use a private test archive first. Never feed historical scripts to the posting importer.

Pass local JSON, JSON Lines, gzip, CSV, Parquet or captured HTML with JobPosting structured data. Recovery keeps every input byte in `inputs/`, the original object on each accepted record, and a file digest and position in `register.jsonl`. A rejected record remains recoverable from the input copy. Empty pages and missing fields are reported. Search cards remain cards. Repeated provider IDs are counted without discarding observations. The register recognizes LinkedIn, Glassdoor and Indeed identifiers. It never promotes archived evidence to active results. Missing dates stay missing. The regular JSONL importer makes identical replays idempotent.

## Preserve and search historical programs

```sh
python app/quarry.py research preserve /path/to/private-root var/approved-paths.txt var/originals.zip
python app/quarry.py research sources var/originals.zip --contains Workday
python app/quarry.py research restore var/originals.zip var/restored
```

Prepare a UTF-8 list with one relative source path per line. Only listed files are read. Symlinks, parent traversal and dependency directories are rejected. Each original becomes an inert numbered text entry with its relative path, SHA-256, length, group and maintained counterpart. The archive is private but unencrypted. Keep it out of Git, Docker build inputs and unauthenticated routes. Search verifies all entries before displaying matching inventory rows. Restore recreates the exact bytes with owner-only permissions under a fresh directory. Treat restored code as untrusted. Historical functions can depend on retired APIs, old directory layouts or private files.

## Migration coverage

The [source catalog](../app/research_sources.py) accounts for 93 paths across 83 Python helpers, five shell drivers and five browser checks. It preserves both copies of helpers reused by the supplement. Entries include a group and maintained destination. New archives also retain source modes and modification times. Restore limits permissions to the owner and preserves the owner's execute bit.

| Earlier work | Files | Maintained destination |
| --- | ---: | --- |
| Board selection and validation | 4 | `catalog.py`, `collect.py`, `crawl.py`, verified reports |
| Public feeds and cursor-based collection | 13 | `bulk.py`, `discovery.py`, `paced_http.py`, offline recovery |
| Platform ID reconciliation and historical checks | 11 | Recovery register, `lake_index.py`, `lake_search.py` |
| Deduplication, provenance, exports and status checks | 18 | `storage.py`, recovery, reports, diagnostics and verification |
| Skills, qualifications and business analysis | 6 | `research_rules.py` and per-profile evidence summaries |
| Direct employer collection | 8 | Existing source catalog, guarded crawler and detail parsers |
| Browser and link QA | 5 | Existing renderer and offline report verification |
| Selection, review and saved shortlists | 9 | Profile-specific assessment joins, role families and review filters |
| Product and client report generation | 13 | HTML, JSON Lines, CSV and audited PDF volumes |
| Recent listing supplement | 6 | Change detection against receipts, separate profile rankings, link validation, layout and PDF checks |

These programs supply reusable rules and workflows. One-time database repairs, private notes, hand-picked rankings, date overrides and exploratory requests remain historical. Recovery and manual imports stay explicit. LinkedIn, Glassdoor and Indeed account searches remain manual. `board_searches.py` prepares NC and US remote links, while provider IDs in captured records support repeat detection. Public employer requests continue through the guarded crawler and renderer. No personal account, automated application or outbound email is involved.
