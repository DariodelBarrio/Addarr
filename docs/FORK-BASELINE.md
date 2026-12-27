# Fork baseline and roadmap

Upstream: Cyneric/Addarr, stable v2.0.0 (5fc3a0dc290daeb86d24075c54a74223a969ed35).
The upstream MIT license and attribution remain unchanged.

## Preliminary review

Reviewed architecture and release documentation, pyproject.toml, Dockerfile, Compose configurations, and selected domain, web, download tracking and update code. This is a static baseline review, not a complete security audit or independently reproduced release acceptance.

- The active package is `addarr/`; older `src/` and Helm files are historical and must not be used for new functionality.
- SQLite transactions, a request state machine and durable operation/outbox tracking are existing foundations. Preserve their identity and recovery behavior.
- Download tracking currently supports SABnzbd; qBittorrent should be added through read-only adapters, stable download IDs and explicit Arr client mapping. Do not equate completed downloads with imported or available media.
- The upstream Compose file points to upstream GHCR images. The update module also hardcodes upstream GitHub and GHCR references, and the optional updater mounts the Docker socket. Do not enable that companion for fork builds. Local builds have revision `unknown`; do not advertise them as upstream immutable builds.
- SQLite backups may contain credentials. Keep them private and never commit real configuration, tokens, databases or backup files.

## Isolated development

Use a separate checkout and an empty disposable configuration directory. Never point it to your production Addarr database. Do not reuse the production Telegram token or production service credentials for tests.

```sh
mkdir -p config/fork-dev
# If needed, ensure the directory is writable by PUID/PGID.
docker compose -p addarr-fork-dev -f compose.fork.yml config
docker compose -p addarr-fork-dev -f compose.fork.yml up -d --build
```

The development service builds local source, defaults to loopback port 8092, has a read-only root filesystem, drops capabilities, and runs unprivileged. Its separate config directory is ignored by Git. Access locally or through an explicitly configured private access path; do not expose publicly. This configuration has not been run against the NAS.

To stop it, use `docker compose -p addarr-fork-dev -f compose.fork.yml down`. Do not delete the data directory unless you intentionally want to reset the test installation.

## Validation gate

Before feature work is accepted:

```sh
uv sync --frozen --group dev
uv run ruff check addarr tests
uv run mypy addarr
uv run pytest -q
```

Run browser/container smoke checks documented in RELEASE-CHECKLIST.md using disposable services. Record actual results; upstream's release results are not fork test results. No deployment against a personal NAS until test results are reviewed.

## Planned increments

1. Reproduce baseline tests; review authorization, secret handling, update isolation, schema migrations and CI workflows.
2. Read-only qBittorrent progress with hash-based correlation, timeouts, stale state, bounded polling and tests for outages; retain existing SABnzbd behavior.
3. Read-only Prowlarr diagnostics and notification deduplication (never display API keys).
4. Quality/profile selection improvements respecting Radarr/Sonarr semantics and existing configuration. Avoid silently changing user profiles.
5. Review fork-owned image publication, dependency automation and version-pinned upgrades; keep upstream attribution and sync upstream changes through review.

Use feature branches and PRs; no direct production deployment or automatic merge. Only use test credentials and disposable services in CI.
