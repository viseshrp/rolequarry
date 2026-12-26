# Platform Compatibility Matrix

Last updated: 2026-12-25.

Statuses distinguish verified evidence honestly:
- **Live verified** — tested in Chrome against real pages and the deployed hub.
- **Fixture tested** — verified via automated unit/Playwright fixtures simulating realistic DOM structures.
- **General fallback** — supported via structured `JobPosting` JSON-LD and/or general DOM heuristics.
- **Limited / Blocked / Untested** — known gaps documented plainly.

| Platform | Single Save | Save All | Verification Status | Known Notes & Gaps |
| --- | --- | --- | --- | --- |
| LinkedIn Jobs | Supported (detail, legacy & `componentkey` split panes) | Supported (incremental virtual-list scan) | Fixture tested (see release notes for live checks) | Preserves real numeric job ID when address bar holds search URL; supports `componentkey` cards and `"About the job"` scoping; verifies panel swap and skips recommendation sections. |
| Indeed | Supported (`viewjob` & split-pane) | Supported (current page finite cards) | Fixture tested | Uses `jk`/`vjk` identifiers; site bot verification checkpoints pause capture cleanly. |
| Glassdoor | Supported (detail & split-pane) | Supported (current page finite cards) | Fixture tested | Uses `jl`/`jobListingId` and preserves job-listing permalinks; login walls or bot challenges are reported honestly without bypass. |
| Workday | Supported | Supported (current page links) | Fixture tested | Captures tenant + requisition ID (`data-automation-id`); multi-step SPA renders waited with bounded checks. |
| Greenhouse & embedded (`?gh_jid=`) | Supported | Supported (current page links) | Fixture tested | Handles hosted boards, `?gh_jid=` embeds, and detects cross-origin embedded iframes with explicit permission prompt. |
| Lever | Supported | Supported | Fixture tested | Captures tenant + posting UUID and canonical URL. |
| Ashby | Supported | Supported | Fixture tested | Captures tenant + UUID and React-rendered description. |
| SmartRecruiters | Supported | Supported | Fixture tested | Captures tenant + job ID and structured JobPosting metadata. |
| iCIMS | Supported (direct; iframe prompt if embedded) | Supported (direct links) | Fixture tested | Cross-origin embedded iCIMS iframes prompt for origin access rather than silently escalating permissions. |
| Oracle Recruiting | Supported | Supported | Fixture tested | Captures site tenant and job ID from `/sites/<site>/job/<id>`. |
| Taleo | Supported | General fallback | Fixture tested | Handles query-based `job` / `requisitionNo` URLs. |
| SAP SuccessFactors | Supported | Supported | Fixture tested | Detects `itemprop` and `.jobDisplayShell` layouts. |
| Workable | Supported | Supported | Fixture tested | Captures account slug and shortcode `/j/<code/>`. |
| Jobvite | Supported | Supported | Fixture tested | Captures tenant and `/job/<id>`. |
| BambooHR, ADP, UKG, Dayforce, Recruitee, JazzHR, Teamtailor, GovernmentJobs, PeopleAdmin, Built In, Dice, Wellfound, Remote boards | Shared ATS adapter + JSON-LD | General link enumeration | Fixture tested / General fallback | Quality depends on visible rendered description; login-walled or challenge-gated pages pause cleanly. |
| Standalone employer, municipal, university & hospital career pages | General `JobPosting` JSON-LD + DOM fallback | General link enumeration | Fixture tested | Isolates main posting body, strips nav/ads/chat/account widgets, and rejects non-job articles or landing pages. |
