<img src="addarr/static/logos/addarr.svg" alt="Addarr logo" width="88" height="88">

# Addarr — Darío's fork

[![Verify](https://github.com/DariodelBarrio/Addarr/actions/workflows/python-app.yml/badge.svg?branch=main)](https://github.com/DariodelBarrio/Addarr/actions/workflows/python-app.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A self-hosted Telegram bot and web administration interface for managing media requests through Radarr, Sonarr and Lidarr, with additional download tracking and indexer diagnostics for home servers and NAS deployments.

This independent fork is maintained by [Darío Del Barrio](https://github.com/DariodelBarrio), based on [Cyneric/Addarr v2.0.0](https://github.com/Cyneric/Addarr/tree/v2.0.0). The original MIT license and attribution are preserved.

## What's new in this fork

| Feature | Description |
| --- | --- |
| [qBittorrent integration](docs/QBITTORRENT.md) | Read-only download progress in Telegram and the web interface, matched by torrent hash and configured Arr download client. |
| [Prowlarr diagnostics](docs/PROWLARR.md) | Administrator-only health and indexer status, refreshed periodically; unavailable or stale results are not reported as healthy. |
| [Live Telegram progress](docs/TELEGRAM.md#download-progress) | Updates the original confirmation and poster caption with per-job progress, speed and ETA when available. |
| SABnzbd compatibility | Existing Usenet download tracking remains available alongside qBittorrent. |
| Isolated Docker deployment | Separate local build, configuration directory and web port, with an unprivileged container and read-only root filesystem. |
| Independent updates | Fork-owned release and image references; local builds are not replaced automatically by upstream images. |
| Reliability | Regression coverage for authentication, redirects, stale observations and download mappings; corrected Telegram transport injection in tests. |

[Optional game requests](docs/GAMES.md) use the Questarr and ROMarrNG request-provider APIs for PC and emulation games.

Prowlarr diagnostics do not execute searches, and qBittorrent tracking does not add, remove or modify torrents. A completed download does not imply the media has been imported.

## Project status

**First functional version — validated in automated test environments; live NAS acceptance not yet completed.**

The initial implementation was merged in [PR #2](https://github.com/DariodelBarrio/Addarr/pull/2). The validated application commit is [`2107c8a`](https://github.com/DariodelBarrio/Addarr/commit/2107c8a07bf13f9968df30215dbcd00ff7dc6f73).

| Verification | Result at the initial implementation |
| --- | --- |
| Python tests | 179 passed (2 dependency deprecation warnings) |
| Ruff and mypy | Passed |
| GitHub Actions | Linux and Windows passed |
| Chromium browser | Desktop and mobile checks passed |
| Docker | AMD64 and ARM64 smoke tests passed |
| Update rollback | AMD64 recovery smoke test passed |
| CodeQL | Workflow passed |

[Verification run](https://github.com/DariodelBarrio/Addarr/actions/runs/52138167754) · [CodeQL run](https://github.com/DariodelBarrio/Addarr/actions/runs/52138167779)

Before calling this a stable production release:

- [ ] Complete an installation on a real NAS with a disposable configuration and confirm connectivity to the intended services.
- [ ] Verify Telegram requests, real download progress and Prowlarr health reporting end to end.
- [ ] Publish and verify the fork's versioned GHCR image. Until then, build locally using the instructions below.

## Core functionality

- Request movies, TV shows and music through Telegram.
- Send approved requests to Radarr, Sonarr and Lidarr.
- Manage users, invitations and request approvals in the web interface.
- View request and download status, manage service settings and create database backups.

Version 2 replaces Addarr Refresh. If you already run Refresh, see [how to import your installation](docs/MIGRATION.md).

![Upstream Addarr overview showing recent requests, download progress and connected services](docs/images/dashboard.png)

*Upstream interface preview; the fork adds the integrations described above.*

## Docker setup

The recommended installation currently builds the validated source, keeping configuration isolated from any existing Addarr instance. Docker Engine and Docker Compose v2 are required; the NAS also needs network access to the build dependencies.

```sh
git clone https://github.com/DariodelBarrio/Addarr.git
cd Addarr
git checkout 2107c8a07bf13f9968df30215dbcd00ff7dc6f73
mkdir -p config/fork-dev
# Ensure the directory is writable by PUID/PGID (default 1000:1000).
docker compose -p addarr-fork -f compose.fork.yml up -d --build
```

Open <http://127.0.0.1:8092> on the host. For access on a private LAN or VPN, set `FORK_BIND` to the host's appropriate private address. Do not expose this service publicly.

| Variable | Default | Purpose |
| --- | --- | --- |
| `FORK_BIND` | `127.0.0.1` | Host address for web interface |
| `FORK_PORT` | `8092` | Host web port |
| `FORK_CONFIG` | `./config/fork-dev` | Private configuration directory |
| `PUID` / `PGID` | `1000` / `1000` | Container user and group |

Keep SQLite on local storage, off SMB and NFS. Do not share a config directory or Telegram bot token with another running Addarr. The optional privileged Docker updater is not required. The registry-based Compose file is for published fork releases only; use the local build above until an image is confirmed available.

### First run

1. Open the setup page and create an admin account with the token from `config/fork-dev/bootstrap-token`. Addarr deletes the token after setup.
2. In **Services**, enter the URL and API key for at least one media service. Use its LAN address or its name on a shared Docker network. `localhost` inside the container points to Addarr itself. Click **Test connection**, then choose your defaults and save. Lidarr also needs a metadata profile.
3. If an older Addarr instance uses the same Telegram bot token, stop that instance first. In **Settings**, enter the token, choose a language and enable the bot.
4. Send `/start` to the bot in a private chat. In **Users**, check your Telegram user ID and approve access. To grant someone else access, you can also send them a single-use invite.
5. In **Downloads**, configure qBittorrent and/or SABnzbd. For qBittorrent, select the corresponding download client for each Arr service and test the connection.
6. In **Diagnostics**, configure Prowlarr's private URL and API key, then enable and refresh its read-only health monitor.

For services in a different Compose project, use a reachable private host address or a deliberately shared Docker network. Do not expose service APIs or store API keys, bot tokens or databases in Git.

Stop the local deployment without deleting its data:

```sh
docker compose -p addarr-fork -f compose.fork.yml down
```

See [rollback instructions](docs/PROWLARR.md#rollback-of-a-local-fork-build) before switching to an older version.

## Using Addarr

In Telegram, send `/start` to open the menu or search with `/movie`, `/series` or `/music`. Requests wait for admin approval by default. Send `/requests` to check their status.

- [Telegram commands, approvals and group chats](docs/TELEGRAM.md)
- [Download progress with SABnzbd](docs/TELEGRAM.md#download-progress)
- [qBittorrent progress](docs/QBITTORRENT.md)
- [Prowlarr diagnostics](docs/PROWLARR.md)
- [Import an older Addarr installation](docs/MIGRATION.md)
- [Update Addarr with Docker Compose or the web updater](docs/UPDATES.md)

## Backups and password recovery

Use **Download backup** in the web sidebar, or run the CLI from a local Python installation with access to the configuration directory:

```sh
uv run addarr --data-dir ./config/fork-dev backup /safe/location/addarr.db
```

Store backups somewhere private. They contain service credentials and admin account data.

To reset a web account's password:

```sh
uv run addarr --data-dir ./config/fork-dev reset-password USERNAME
```

Enter the new password when prompted. The terminal hides what you type. The reset signs out all web sessions.

## Development

Install Python 3.13 and uv, then run:

```sh
uv sync --frozen --group dev
uv run addarr --data-dir ./config serve --host 127.0.0.1
```

After installing the dependencies, you can also start Addarr with `python run.py`. Put `--data-dir` before the subcommand. `--help` and `--version` work without a config file.

To build and run the Docker image from this checkout:

```sh
docker compose -p addarr-fork -f compose.fork.yml up -d --build
```

To run the checks:

```sh
uv run pytest -q
uv run mypy addarr
uv run ruff check addarr tests
```

See the [architecture notes](docs/ARCHITECTURE.md) for request states and error handling, and the [release checklist](docs/RELEASE-CHECKLIST.md) for browser, container, migration and live-service tests.

## License

Addarr uses the [MIT license](LICENSE). See the bundled [HTMX license](addarr/static/htmx.LICENSE) and [logo sources](addarr/static/logos/SOURCES.md).
