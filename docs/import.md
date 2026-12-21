# Import your own data

Create a persistent archive in `var/archive` from the project root. If you plan to use Compose, run [bootstrap](hosting.md) first and skip `init`. Each initializer refuses to replace an existing installation.

```sh
python app/quarry.py init
```

## JSON Lines

Save one JSON object per line. This example uses the date of the import for a fictional job.

```sh
python - <<'PY'
import datetime, json
from pathlib import Path
record = {
    "title": "Python Developer",
    "company": "Juniper Relay",
    "location": "Raleigh, NC",
    "url": "https://example.org/jobs/1",
    "description": "Build APIs in Python and maintain PostgreSQL.",
    "published": datetime.date.today().isoformat(),
    "checked": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "source": "Local example"
}
with Path("var/example.jsonl").open("x") as out:
    print(json.dumps(record), file=out)
PY
python app/quarry.py import-jsonl developer var/example.jsonl
python app/quarry.py serve
```

Visit [the search page](http://127.0.0.1:18139/). Use `product` instead of `developer` for the second library profile. For a separate archive, put `--store PATH` before the command.

Every line needs a job title. Include the full description, source URL, publication date, observation time and any known closing date. Use ISO dates and consistent UTC timestamps. Extra fields are saved in the original record. Missing text remains missing. A malformed row rolls back the file. Reimporting the same bytes for the same profile and layer adds nothing.

The default layer is `Library`. Use `--layer Browser` for a browser capture or `--layer Assessment` for a review. Reviews can include an `assessment` object with `grade`, `reason`, `pitch`, `cautions` and `status`. See `python app/quarry.py import-jsonl --help` for all layers. Put reports and other documents in `--layer "Source text"`. Those records are searchable only in **Archive** and Datasette. Choose **Job History** to browse prior captures, including expired and partial jobs.

Use the same posting URL or explicit `posting` identifier for an assessment and its job within a profile. The search joins on profile and posting ID, so a review never follows a matching title into another profile. Posting dates are inclusive. Setting either date excludes undated snapshots.

## Parquet

```sh
python app/quarry.py import-feed /path/to/postings.parquet
```

The feed needs these columns. Use text for searchable fields and ISO date strings for dates.

```text
title  company  location  url  posted_at  application_deadline  ats_type  description
```

The importer stores a copy under `raw/` and records its SHA-256, relative path, size and row count. DuckDB reads the snapshots directly. Additional fields remain in the file. The feed view can contain multiple copies of a posting and closed positions. It is separate from active results.

## Preserve your archive

Keep the entire archive directory together. To make a consistent backup, stop its writers first, then copy the database, raw files and journal together. For live installations, also retain each working library with its sibling retention directory, the private transfer keys, crawler outbox and source configuration. Store backups outside the checkout with restricted access.

Use only records you are allowed to retain. Anyone who can access the viewer can read original fields, including any personal information in them. Remove cookies, tokens, private contact information and session exports before importing.
