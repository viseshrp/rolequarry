# Troubleshooting

## Connection failed during setup

- **Hub unreachable / network error:** Verify you are on the private LAN or VPN that can reach your RoleQuarry hub, and open the hub URL directly in Chrome to confirm its TLS certificate is trusted.
- **Invalid or revoked key:** Issue a new save-only key on the hub (`python app/capture_auth.py --private /path/to/private issue`) and update it via **Replace Key** in Options.
- **Wrong endpoint / HTTP 200 HTML:** Ensure the Hub URL is the root URL (for example `https://hub.example.org:8139`) rather than `/api/v1/captures` or a login proxy that redirects requests.
- **Read-only mode (HTTP 405):** `quarry.py serve` and `quarry.py demo` are read-only by default. Connect to the writable hub service.

## Unconfirmed save

If the network drops or times out while uploading, Chrome reports **Unconfirmed** (`UNC`). Because the server may have committed the record before the receipt returned, RoleQuarry for Chrome never auto-replays the request on reconnect or restart. Open RoleQuarry to verify or click Save again manually; idempotent content matching prevents duplicate versions.

## Incomplete or No job found

- **Split-pane search pages:** Click a specific job card first and wait for its right-hand description panel to finish rendering, or right-click the toolbar icon and choose **Save All**.
- **Cross-origin embedded ATS frames (e.g. Greenhouse / iCIMS iframes):** RoleQuarry opens a dedicated extension-owned permission page explaining the exact frame host. Click **Grant access and continue** to finish capturing the frame directly, or click **Open direct job link ↗** to open and save the posting on its own tab.
- **Save All needing a separate detail-tab host:** When Save All encounters detail links on an ungranted host, RoleQuarry pauses on its permission page where you can **Grant access and continue**, **Skip this host**, or **Cancel**. Optional job-site permissions can be removed at any time from **Settings → Optional job-site permissions**.
- **Sign-in walls / bot checks:** RoleQuarry never bypasses logins or challenges. Complete the browser prompt yourself if authorized, then click Save again.
