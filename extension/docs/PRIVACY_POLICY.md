# Privacy & Permissions Policy — RoleQuarry for Chrome

## Data collected and transmitted

- RoleQuarry for Chrome reads a web page **only** when you explicitly click the toolbar icon or choose **Save All** from the icon's context menu.
- Extracted job posting fields, full text, sanitized HTML, and safe URLs are transmitted **only** to the self-hosted RoleQuarry hub URL you configure in Options.
- No telemetry, analytics, crash reporting, ads, or third-party AI calls are ever made.
- Sensitive query parameters (such as tokens, signatures, session IDs, or embedded credentials) are stripped before transmission, and active markup (`<script>`, `<iframe>`, `<form>`, `<img>`, tracking pixels, event handlers) is stripped both in Chrome and independently on the server.

## Local storage

- The hub URL, save-only key and configuration timestamp are stored locally in `chrome.storage.local` with `TRUSTED_CONTEXTS` access. The form masks the key. Local storage contains its usable value.
- Optional JSON import reads one user-selected key file locally. Only the save-only key is used for authentication. The file is never uploaded. Delete the temporary file once paired.
- Settings are never synced to Chrome Sync and never exposed to web pages or injected scripts.
- Job postings, source HTML, screenshots, browser cookies, session exports, and retry queues are **never** stored persistently on disk.

## Permissions justification

| Permission | Scope & reason |
| --- | --- |
| `activeTab` | Grants temporary read access to the active tab strictly on a direct user click of the toolbar icon or context menu. |
| `scripting` | Injects the on-demand job extractor (`capture.js`) only when triggered by the user; no always-running content scripts exist. |
| `contextMenus` | Registers **Save All jobs on this page** on the extension toolbar icon's context menu. |
| `storage` | Persists the user's configured hub URL and save-only API key locally in trusted extension contexts only. |
| `optional_host_permissions` | Requests access at runtime only for the exact configured hub origin (and, through the extension's explicit permission page, an embedded job-board iframe or detail-tab origin when needed). Optional job-site grants are kept separate from the hub permission and can be removed at any time in Options. No `<all_urls>` access is granted at install. |
