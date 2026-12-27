<img src="addarr/static/logos/addarr.svg" alt="Addarr logo" width="88" height="88">

# Addarr

Request movies, TV shows and music in Telegram. Addarr sends approved requests to Radarr, Sonarr or Lidarr. Admins review requests and manage access in the web interface.

Version 2 replaces Addarr Refresh. If you already run Refresh, see [how to import your installation](docs/MIGRATION.md).

![Addarr overview showing recent requests, download progress and connected services](docs/images/dashboard.png)

## Docker setup

This is [Darío's fork](https://github.com/DariodelBarrio/Addarr) of [Cyneric/Addarr v2.0.0](https://github.com/Cyneric/Addarr/tree/v2.0.0). It retains the upstream MIT license and adds qBittorrent progress and Prowlarr diagnostics.

Build from source in an isolated configuration directory:

```sh
git clone https://github.com/DariodelBarrio/Addarr.git
cd Addarr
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

## Using Addarr

In Telegram, send `/start` to open the menu or search with `/movie`, `/series` or `/music`. Requests wait for admin approval by default. Send `/requests` to check their status.

- [Telegram commands, approvals and group chats](docs/TELEGRAM.md)
- [Download progress with SABnzbd](docs/TELEGRAM.md#download-progress)
- [qBittorrent progress](docs/QBITTORRENT.md)
- [Prowlarr diagnostics](docs/PROWLARR.md)
- [Import an older Addarr installation](docs/MIGRATION.md)
- [Update Addarr with Docker Compose or the web updater](docs/UPDATES.md)

## Backups and password recovery

Use **Download backup** in the web sidebar or run:

```sh
uv run addarr --data-dir ./config backup /safe/location/addarr.db
```

Store backups somewhere private. They contain service credentials and admin account data.

To reset a web account's password:

```sh
uv run addarr --data-dir ./config reset-password USERNAME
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
