# Connect Dossier

The shared HTTPS viewer can save jobs into separate [Dossier](https://github.com/AienTech/dossier/releases/tag/v1.16.0) instances. This integration is optional. It uses Dossier's built-in MCP connector and OAuth sign-in. The local demo stays disconnected.

## Set up the two accounts

1. Expose the shared viewer through a trusted HTTPS origin. Each person needs their own Dossier instance. In each instance open **Settings → MCP connector**, enable **Let apps connect** and add that person's exact viewer callback under **Other apps**. For example, the developer instance would accept `https://jobs.example.org/api/dossier/callback/developer` and the product instance would accept `https://jobs.example.org/api/dossier/callback/product`. If you use multiple viewer origins, register each one.
2. Create a private file at `var/lake/dossier.json` using the same HTTPS origins, with no trailing slashes. Use addresses that the viewer container and your browser can both reach. Omit an account to disable its connection. Restrict access to the service user.

```json
{
  "origins": ["https://jobs.example.org"],
  "accounts": {
    "developer": "https://developer.example.org",
    "product": "https://product.example.org"
  }
}
```

3. Rebuild the viewer with `docker compose --env-file var/compose.env up -d --build --no-deps lake`. If using a proxy, preserve the Host header and HTTPS connection to the app. Exclude OAuth callback query strings from access logs. Use one viewer process so token state and locks stay together. For configuration-only changes restart the viewer.

Prefer HTTPS for Dossier. An optional `"allow_lan_http": true` permits explicit private IPv4 addresses on a trusted network. That setting leaves Dossier sign-in, tokens and application traffic unencrypted on that network. The viewer still requires HTTPS.

## Use it

Open a job with an original posting link and choose **Connect**. Sign into the indicated Dossier account and authorize RoleQuarry. Shared jobs let you pick which account to use. Returning from sign-in never creates an application. **Save to Dossier** records an unsent draft with the original URL, saved text, employer, role, known deadline, location and source when available. A card can only supply its saved fields. Documents cannot be sent. Oversized fields are rejected to avoid silent truncation.

Follow **Open in Dossier** to edit the draft, generate a résumé or cover letter with Dossier's configured AI provider, or update the application status. The viewer checks status on opening the job, returning to the tab, or choosing **Refresh status**. It never submits, sends email, generates documents or changes a status on its own.

## Privacy and recovery

- Dossier grants a broad connector scope. RoleQuarry calls only `list_applications`, `get_application` and `track_application`. The browser gets a secure HTTP-only session cookie. Access and refresh tokens stay in server memory for up to eight hours. Disconnect from the job dialog to end that session. Restarting the viewer also clears sessions.
- The posting key, profile, instance origin and application ID live in `var/archive/dossier-links.sqlite`, outside the searchable database. Back up that file with the SQLite backup API. Original descriptions and documents stay in their respective applications.
- Matching uses the posting URL within one profile, ignoring known tracking parameters. Previously linked jobs are looked up by ID. For jobs added outside RoleQuarry, Dossier exposes the 100 most recently active applications per list request, including archived ones when requested. Older manual applications or a different URL for the same role can escape detection.
- A pending link blocks a second write when the result of the first one is unknown. Refresh status to reconcile it. If it cannot be resolved, check Dossier before repairing the link. Removing the private settings file and restarting the viewer disables integration without removing stored applications.
