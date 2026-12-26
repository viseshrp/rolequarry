# RoleQuarry Capture Wire Contract (v1)

This document defines the versioned HTTP contract shared between **RoleQuarry for Chrome** (`extension/`) and the **RoleQuarry Hub** (`app/lake_web.py` and `app/capture_*.py`).

## Endpoints

| Method | Path | Auth | Behavior |
| --- | --- | --- | --- |
| `HEAD` | `/api/v1/captures` | `Authorization: Bearer <save-only-key>` | Non-writing capability and authorization check. Verifies key validity, capture write readiness, and protocol version without inserting any job. |
| `POST` | `/api/v1/captures` | `Authorization: Bearer <save-only-key>` | Validates, sanitizes, deduplicates, commits, and queues dual-profile assessments for one complete job posting. |
| `GET` | `/jobs/<posting_id>` | Private LAN viewer | Opens the current stored version of the posting in the hub UI. |
| `GET` | `/jobs/<posting_id>/versions/<version>` | Private LAN viewer | Opens a specific historical or current version in the hub UI. |
| `GET` | `/api/capture?posting_id=<id>[&version=<n>]` | Private LAN viewer | Returns full posting details, sanitized HTML, plain text, versions, observations, aliases, and per-version profile assessments. |

## Authentication & Security Boundary

- Save endpoints require an explicit `Authorization: Bearer <installation-key>` header issued via `python app/capture_auth.py issue`.
- Save-only keys carry scope `capture:write` only. They never grant crawler (`/push`), journal reader (`/runs`, `/batch/...`), admin, export, profile-editing, or deletion access.
- Key hashes live outside SQLite (`<private>/extension-keys.json`, mode `0600`) and are never exposed to Datasette or browser responses.
- Save endpoints reject non-LAN peers, non-JSON `Content-Type`, payloads larger than 1,048,576 bytes (checked while streaming even when `Content-Length` is absent), redirects carrying credentials, and unauthenticated requests.
- The local read-only viewer (`quarry.py serve` / `quarry.py demo`) keeps write routes disabled by default.

## Capability Check (`HEAD /api/v1/captures`)

### Request
```http
HEAD /api/v1/captures HTTP/1.1
Authorization: Bearer rqk_<key-id>_<secret>
```

### Responses
- `204 No Content` with headers:
  - `X-RoleQuarry-Capture-Protocol: 1`
  - `X-RoleQuarry-Capture-Ready: true`
  - `X-RoleQuarry-Max-Payload-Bytes: 1048576`
- `401 Unauthorized` — missing, malformed, unknown, or revoked key (`X-RoleQuarry-Error-Code: auth_required | auth_invalid | auth_revoked`).
- `403 Forbidden` — request outside private network boundary.
- `405 Method Not Allowed` — unsupported HTTP method or read-only viewer mode.
- `503 Service Unavailable` — archive store unavailable or not writable.

## Capture Submission (`POST /api/v1/captures`)

### Required Headers
- `Content-Type: application/json` (charset optional)
- `Authorization: Bearer <installation-key>`
- `Idempotency-Key: <request_id>` (opaque UUID/token matching body `request_id`, 8–128 ASCII chars `[A-Za-z0-9._-]`)

### Request Body (`schema_version: 1`)

```json
{
  "schema_version": 1,
  "request_id": "316211cc-7a97-4c29-a32f-5f8c16f7d430",
  "captured_at": "2026-12-25T19:30:00Z",
  "source": {
    "site": "example-careers",
    "tenant": "example-works",
    "job_id": "481",
    "requisition_id": "ENG-481",
    "original_url": "https://jobs.example.org/openings/481",
    "canonical_url": "https://jobs.example.org/openings/481",
    "apply_url": "https://jobs.example.org/openings/481/apply",
    "alternate_urls": []
  },
  "job": {
    "title": "Senior Python Backend Engineer",
    "employer": "Example Works",
    "hiring_organization": "Example Works",
    "staffing_agency": "",
    "department": "Platform Engineering",
    "team": "Core APIs",
    "job_family": "Software Engineering",
    "seniority": "Senior",
    "employment_type": "Full-time",
    "contract_duration": "",
    "schedule": "Standard weekday",
    "locations": ["Raleigh, NC"],
    "work_mode": "Hybrid",
    "attendance_days": "2 days/week in office",
    "time_zones": "America/New_York",
    "geographic_restrictions": "North Carolina or US East",
    "relocation": "",
    "travel": "Up to 10%",
    "salary_text": "$145,000 to $176,000 per year",
    "salary_min": 145000,
    "salary_max": 176000,
    "currency": "USD",
    "pay_period": "year",
    "equity_text": "Annual RSU grant",
    "bonus_text": "10% target bonus",
    "benefits_text": "Health, dental, 401(k) match",
    "sponsorship_text": "H-1B transfers considered.",
    "authorization_text": "Must be authorized to work in the United States.",
    "clearance_text": "",
    "citizenship_text": "",
    "date_posted": "2026-12-22",
    "date_posted_raw": "Posted 3 days ago",
    "date_posted_basis": "structured",
    "date_posted_uncertain": false,
    "repost_text": "",
    "valid_through": null,
    "closed": false,
    "full_text": "Build Python APIs with FastAPI and PostgreSQL.\n\nWork in Raleigh twice a week. H-1B transfers considered.",
    "sanitized_html": "<p>Build Python APIs with FastAPI and PostgreSQL.</p><p>Work in Raleigh twice a week. H-1B transfers considered.</p>"
  },
  "extraction": {
    "adapter": "generic-jobposting",
    "adapter_version": "1",
    "method": "json-ld+dom",
    "complete": true,
    "confidence": "high",
    "warnings": [],
    "evidence": {
      "sponsorship": "H-1B transfers considered."
    },
    "timing_ms": {
      "selection": 12,
      "expansion": 40,
      "extraction": 18
    }
  }
}
```

An embedded job can include `extraction.parent_url` and `extraction.frame_url`. The receiver sanitizes both and keeps the enclosing page as source context. A shared parent, a results-page URL and an unscoped employer requisition number cannot identify an individual posting on a multi-employer board. Every saved posting retains its original link.

### Success Receipt (`201 Created` for `saved`, `200 OK` for `updated` / `already_saved`)

```json
{
  "schema_version": 1,
  "request_id": "316211cc-7a97-4c29-a32f-5f8c16f7d430",
  "correlation_id": "cap_9f4b2c1a0e3d",
  "result": "saved",
  "posting_id": "cap_...",
  "version": 1,
  "detail_path": "/jobs/cap_.../versions/1",
  "assessment_state": "pending",
  "active_eligible": true,
  "eligibility_reason": "",
  "received_at": "2026-12-25T19:30:01Z",
  "warnings": []
}
```

Valid `result` values:
- `saved` — new canonical posting created (version 1).
- `updated` — meaningful content or field change created a new version (`version >= 2`).
- `already_saved` — exact request replay, unchanged content (updates `last_seen_at` and provenance), or delayed older observation preserved without replacing the newer current version.

Valid `assessment_state` values:
- `pending`, `ready`, `partial`, `failed`, `unavailable`.

### Error Envelope

Every structured error returns JSON without echoing secrets or raw job text:

```json
{
  "schema_version": 1,
  "error": {
    "code": "incomplete_capture",
    "message": "Capture is incomplete: full job description is missing.",
    "recovery": "Open the full job posting, wait for the description to load, and click Save again.",
    "retryable": false
  },
  "correlation_id": "cap_..."
}
```

Standard error codes and HTTP statuses:

| HTTP | Code | Meaning |
| --- | --- | --- |
| `400` | `malformed_json` / `invalid_request` | Unparseable JSON, missing required fields, bad types, or invalid URLs/timestamps. |
| `401` | `auth_required` / `auth_invalid` / `auth_revoked` | Missing, invalid, or revoked save-only key. |
| `403` | `forbidden_network` | Peer outside allowed private network boundary. |
| `405` | `method_not_allowed` | Disallowed HTTP method or read-only viewer mode. |
| `409` | `idempotency_conflict` | Reused `request_id` with different payload content. |
| `413` | `payload_too_large` | Request exceeds 1,048,576 bytes (never silently truncated). |
| `415` | `unsupported_media_type` | `Content-Type` is not `application/json`. |
| `422` | `unsupported_schema_version` / `incomplete_capture` | Unknown `schema_version` or `extraction.complete !== true` / missing required posting details. |
| `429` | `rate_limited` | Client exceeded capture rate limit (`Retry-After` header included). |
| `503` | `storage_busy` / `storage_unavailable` | Transient SQLite lock/busy or storage error (retryable manually). |

## Profile Preferences (`<private>/profiles.json`)

The server evaluates every complete capture version independently against each configured profile in `<private>/profiles.json` (falling back to labeled track defaults when no explicit preferences are supplied). Supported validated preference keys:

- `preferred_regions` / `region`, `nc_preferred`, `us_remote_ok`, `require_remote_includes_nc`. Legacy `locations` and `remote_ok` map to `preferred_regions` and `us_remote_ok` when canonical settings are absent. A profile with `enabled: false` is unavailable.
- `allowed_work_modes`, `max_onsite_days`, `max_travel_percent`, `min_salary_usd`
- `sponsorship_policy` (`h1b_transfer_or_sponsorship`, `sponsorship_required`, `not_required`, `citizenship_only`)
- `required_skills`, `preferred_skills`, `target_role_families`, `excluded_role_families`, `hard_disqualifiers`, `seniority_targets`, `max_years_required`
- `hard_requirements` (`location`, `sponsorship`, `work_mode`, `min_salary`, `max_onsite_days`, `max_travel_percent`, `required_skills`)

Each stored assessment records `evaluator_version`, `profile_revision`, `basis` (`automated (profile preferences)` vs `automated (track defaults)`), `applied_preferences`, and any `preference_warnings`. Disabled or missing-input profiles record `status: "unavailable"`.

When both observations use `date_posted_basis: "relative_observed"`, a change in the estimated posting day alone does not create a new version. Explicit posting dates still count. Request hashes retain the original day and omit empty contract durations to keep v0.1.0 retries valid.
