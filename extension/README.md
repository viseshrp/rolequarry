# RoleQuarry for Chrome

Save complete job postings directly from your signed-in Chrome tab to your self-hosted [RoleQuarry](../README.md) hub in one click — or capture every distinct posting on the current search results page via **Save All**.

## Features

- **One-click single save:** Click the pinned toolbar icon once on any supported job posting or split-pane results view (no popup form, copy/paste, or profile picker).
- **Save All from toolbar context menu:** Right-click the toolbar icon and choose **Save All jobs on this page** to capture each distinct posting on the current results page sequentially with live progress and a Cancel button.
- **Archive durability:** Preserves searchable fields, full plain text, sanitized HTML, original links, version history, and independent dual-profile assessments on the hub even after the employer takes the posting down.
- **Live-only & minimal access:** No offline job cache, no background retry queue, no install-time `<all_urls>` permission, and no third-party AI calls.

## Install from GitHub Release ZIP

1. Download the latest `rolequarry-extension-*-chrome.zip` asset from [GitHub Releases](https://github.com/viseshrp/rolequarry/releases).
2. Unzip it to a permanent folder (for example `~/Extensions/rolequarry-chrome`).
3. Open `chrome://extensions`, enable **Developer mode**, click **Load unpacked**, and select the unzipped folder (containing `manifest.json` at its root).
4. Pin **RoleQuarry for Chrome** to the Chrome toolbar.

### Updating

Download and unzip the newer release into the same folder (replacing old files), then click **Reload** on the extension card in `chrome://extensions`. Your saved hub URL and save-only key remain in trusted extension storage.

## One-time hub pairing & key revocation

1. On your RoleQuarry hub host, mint a dedicated save-only key:
   ```sh
   python app/capture_auth.py --private /path/to/private issue --label "Desktop Chrome"
   ```
2. Click the RoleQuarry toolbar icon (or open Extension Options).
3. Enter your hub’s trusted HTTPS root URL (for example `https://hub.example.org:8139`). Paste the save-only key or use **Import a save-only key from a local file** to select the issue command’s JSON output. For a file, redirect output to a new private file with mode 0600. Remove it after pairing. Never share the key.
4. Click **Test Connection** to approve host access for that exact origin and run a non-writing `HEAD /api/v1/captures` check.
5. Click **Save Settings**, return to your job tab, and click the toolbar icon once to save.

To rotate or revoke a key without affecting other installations:

```sh
python app/capture_auth.py --private /path/to/private list
python app/capture_auth.py --private /path/to/private rotate --label "Laptop Chrome" --revoke <old-key-id>
python app/capture_auth.py --private /path/to/private revoke <key-id>
```

## Save states

| State | Badge | Meaning |
| --- | --- | --- |
| **Saving** | `...` | Extracting posting details and uploading to the live hub. |
| **Saved** | `OK` | New canonical posting stored in RoleQuarry (click **Open in RoleQuarry ↗** in the status toast). |
| **Updated** | `UPD` | Meaningful change created a new version and triggered fresh assessments. |
| **Already saved** | `DUP` | Identical content already stored; updated last-seen time and provenance. |
| **Incomplete** | `INC` | Missing title, full description, truncated teaser, loading state, or identity mismatch. |
| **No job found** | `?` | Unsupported browser page, unrelated page, or multiple unselected cards. |
| **Connection failed** | `ERR` | Hub unreachable, invalid/revoked key, missing host permission, or server rejection. |
| **Unconfirmed** | `UNC` | Connection dropped or timed out before a valid receipt arrived; never auto-replayed. |

## Privacy & permissions

See [Privacy Policy](docs/PRIVACY_POLICY.md), [Platform Compatibility Matrix](docs/COMPATIBILITY.md), [Adapter Authoring Guide](docs/ADAPTER_GUIDE.md), [Troubleshooting](docs/TROUBLESHOOTING.md), and the [Wire Contract](../docs/capture-contract.md).

## Development

```sh
cd extension
pnpm install --frozen-lockfile
pnpm build
pnpm quality
pnpm smoke
pnpm test
pnpm test:e2e
pnpm package
```
