# Research tools

Run the commands from the RoleQuarry checkout. These commands work on demand. They never run an old script, start a network crawl, email a report or submit a job application. Keep exports, captures, original programs and assessment notes in private storage outside the web server. The examples use the Git-ignored `var/` directory.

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

The [source catalog](../app/research_sources.py) accounts for 71 Python scripts, five shell drivers, five browser checks and six related client-report helpers. The private archive keeps the original scripts, including personal review decisions, source-specific overrides and exploratory probes.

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

The maintained code uses the original client-title rules, product and adjacent-role classification, skill patterns, qualification excerpts and experience logic. The crawler still owns request limits, robots policy and rendering. Historical hardcoded searches, date-specific exceptions, manual rankings, online archive probes and personal notes remain accessible privately. None is automatically replayed or treated as a current hiring signal.
