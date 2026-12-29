# qBittorrent progress

The fork adds optional, read-only qBittorrent Web API tracking alongside SABnzbd.

1. Open Addarr's **Downloads** page as an administrator.
2. Enter the qBittorrent Web UI base URL (for example `http://qbittorrent:8080` on a shared private Docker network) and a dedicated account's Web UI credentials. Do not disable Web UI authentication or CSRF protection.
3. Test the connection. Select the corresponding qBittorrent download client for each Arr service you intend to track. Explicit mappings are required: the bot does not guess which client owns a download.
4. Enable and save. Requests with matching Arr download IDs display progress in the web interface and Telegram request status.

The adapter accepts both legacy qBittorrent login responses (HTTP 200 and `Ok.`) and qBittorrent 5.2+ login responses (HTTP 204). It reuses the actual session-cookie name returned by the server, including port-qualified and configured names, and requires one valid cookie before making authenticated requests.

The adapter uses the Web API authentication and torrent-info endpoints only. Its queries are scoped to validated torrent hashes, in bounded batches. It does not add, remove, pause, resume or modify torrents. A finished torrent is waiting for import, not evidence that the requested media is available. If connectivity is lost, old observations expire to unknown. Credentials are stored in the application's existing private SQLite settings; backups contain sensitive data. Use a private network or HTTPS and do not expose credentials or backup files.

SABnzbd tracking remains independent and may be enabled simultaneously. Provider-specific instance identities separate the download records. The live Telegram card feature adds optional per-job size and speed fields in schema v5; see [Telegram download progress](TELEGRAM.md#download-progress) for migration and rollback details.

Validation: local isolated HTTP mock and SQLite tests cover scoped reads, repeated authentication failures, redirects, expired sessions, state normalization, simultaneous SABnzbd and qBittorrent tracking, stale results and mapping changes. The full lint/type checks and tests are included in GitHub Actions. Live service acceptance is separate; no personal NAS services were accessed.
