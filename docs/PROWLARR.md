# Prowlarr diagnostics

Open **Diagnostics** as an administrator. Enter the private base URL (for example
`http://prowlarr:9696` on a shared Docker network), API key, enable and save.
Use **Check now** to refresh. The monitor polls every minute and marks
observations older than three minutes unavailable. A failed request never
presents old results as current.

The read-only API reports health warning/error counts and indexer metadata:
disabled, in backoff, recorded failure, no recorded failure, or unknown.
"No recorded failure" is not a live connectivity test. The monitor does not
query indexers, change settings, or perform downloads. API credentials are
stored in private SQLite settings; back up securely. The key is never rendered
in the HTML, and redirects are not followed.

Use a private network or HTTPS. If Addarr runs behind Gluetun or a separate
Compose network, use the service's reachable private address or explicitly
attach Addarr to the appropriate shared network. Do not publish Prowlarr on the internet.

## Rollback of a local fork build

Record the current Git commit and image ID, stop Addarr, and copy its entire
configuration directory to a private backup. Rebuild the previous commit using
a separate checkout and restore the matching configuration backup if needed.
Never run two instances against the same directory or reuse a running bot token.
