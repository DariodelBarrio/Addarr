# Optional game requests

Addarr can send approved game requests to two independent, self-hosted providers.
The feature is off by default; the existing Radarr, Sonarr and Lidarr settings,
download mappings and workflows are unchanged.

- [Questarr](https://github.com/Doezer/Questarr) handles PC games (Windows, Linux
  and macOS). Its architecture preference defaults to x64.
- [ROMarrNG](https://github.com/snapetech-org/ROMarrNG) handles console games for
  emulation. The provider must advertise the corresponding platform and a
  configured IGDB catalog. Unrecognized or ambiguous catalog platform names
  are omitted instead of guessing. RomM is an optional separate library frontend.

Use the providers' documented SeerrNG **API v1, request contract v2**.
Integration references: [Questarr](https://doezer.github.io/Questarr/docs/SEERRNG.html)
and [ROMarrNG](https://github.com/snapetech-org/ROMarrNG/blob/main/docs/SEERRNG-INTEGRATION.md).
This initial integration uses the IGDB catalog; DAT browsing, editions, patches,
asset streaming, provider-side cancellation and direct client management are outside
its scope.

## Setup

1. Deploy one or both managers separately, with their own configuration and game
   storage. Configure their authorized sources and downloader in the manager.
   Use separate download categories and library destinations for games, not the
   movie or series folders. Only use sources you have permission to access.
2. Generate each manager's dedicated SeerrNG request key (not its global admin
   key). Keep the services on the private network; use HTTPS where available.
3. In the authenticated Addarr web administration, open **Video games**,
   enter the manager URL and request key, test the connection, then enable and
   save it. A successful test does not enable the service. Test drafts expire.
4. In Telegram, use **Video games** or `/games`, choose PC or console,
   search a title, select its platform, then confirm. The existing Addarr
   approval policy applies. Providers perform their own searches and imports.
   The manager's status is shown on the request page and the existing Telegram
   confirmation card.

Addarr does not mount, download, extract, install or execute game files. It
does not send credentials to Telegram or access provider asset endpoints.
The manager's own acquisition policy determines what gets downloaded; a
completed import does not certify that a file is safe or playable. Keep PC
execution manual and use verified sources. The existing qBittorrent speed and
ETA mechanism applies to Arr requests; game requests display the provider's
reported phase and percentage only if that provider reports a valid percentage.
No inferred torrent association is used.

A game request uses an opaque persistent identifier, so retrying the submission
with a lost response does not trigger a new transfer. Provider-side failed or
cancelled requests must be reviewed in the manager; retrying within Addarr
reconciles the existing request and never invokes the remote retry endpoint.
As with other Addarr requests, local cancellation or deletion only affects
Addarr tracking, not an already accepted remote transfer. Changing a provider
URL or key pauses existing requests bound to the old configuration; review
their status in that manager before creating replacements.

There is no database schema migration. Game requests use the existing request
and settings tables, with additional game identity fields. Before deploying a
version of Addarr that supports games, keep a backup of the current data; restoring
a version without game support requires restoring its matching backup.

## Validation

Automated tests use fictional catalog results and simulated HTTP responses.
Check the real manager versions, API access scope, catalog, a legitimate test
request and the corresponding import before enabling the integration in a
live installation.
