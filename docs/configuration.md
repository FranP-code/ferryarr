# Configuration

Every setting comes from an environment variable with the prefix `FERRYARR_`, and every one has a
default. Settings marked **UI** can also be changed in the web UI (stored in `/config/ferryarr.db`). When
the env var is set it wins, and the UI shows that setting as locked.

Booleans accept `true`/`false`/`1`/`0`. Lists and maps (`ARCHIVE_PASSWORDS`, `PER_HOST_LIMITS`, `DEFAULT_ROOT_FOLDERS`, …) are JSON.
Some settings are defined now and used by a later milestone; the **Since** column says when they take
effect.

## Server

| Variable | Default | Since | Description |
|---|---|---|---|
| `FERRYARR_HOST` | `0.0.0.0` | M1 | Bind address. |
| `FERRYARR_PORT` | `8484` | M1 | HTTP port. |
| `FERRYARR_URL_BASE` | *(empty)* | M1 | Serve under a sub-path behind a reverse proxy, for example `/ferryarr`. `/healthz` also answers at the root. |
| `FERRYARR_LOG_LEVEL` | `info` | M1 | `debug`, `info`, `warning` or `error`. |
| `FERRYARR_UMASK` (or `UMASK`) | `002` | M1 | Applied at startup, so the files ferryarr creates are group-writable for the *arr apps. |
| `FERRYARR_AUTH` | `none` | M5 | `none`, `basic` or `form`. `none` is meant for setups behind a reverse proxy with its own access control. See [Authentication](#authentication). |
| `FERRYARR_AUTH_USERNAME` | *(empty)* | M5 | User name for `basic` and `form`. Required by both. |
| `FERRYARR_AUTH_PASSWORD` | *(empty)* | M5 | Password for `basic` and `form`. Required by both. Changing it signs out every session. |
| `FERRYARR_API_KEY` | *(generated)* | M5 | API key for external tools (`X-Api-Key` header or `?apikey=`). When unset, one is generated on first start, stored in the database, shown in Settings and can be regenerated there. When set, it wins and can't be regenerated. |

## Paths

| Variable | Default | Since | Description |
|---|---|---|---|
| `FERRYARR_CONFIG_DIR` | `/config` | M1 | Holds the database. Mount it as a volume. |
| `FERRYARR_DB_PATH` | `<CONFIG_DIR>/ferryarr.db` | M1 | SQLite database (WAL mode). Migrated at startup. |
| `FERRYARR_DOWNLOAD_DIR` | `/data/downloads/ferryarr` | M1 | Where packages are downloaded (`<DOWNLOAD_DIR>/<id>-<slug>/`). Put it on the same mount the *arr apps see, so imports are an instant rename. |
| `FERRYARR_WEB_DIR` | `/app/web` | M1 | The built web UI. |
| `FERRYARR_ARR_PATH_MAP` | *(empty)* | M3 | When the *arr apps see the download dir under another path: `/local/prefix:/arr/prefix` (several separated by `;`). |

## *arr apps

| Variable | Default | Since | Description |
|---|---|---|---|
| `FERRYARR_RADARR_URL` | *(empty)* | M1 | For example `http://radarr:7878`. **UI** (M4) |
| `FERRYARR_RADARR_API_KEY` | *(empty)* | M1 | Radarr API key. Never logged or returned by the API. **UI** (M4, write-only) |
| `FERRYARR_SONARR_URL` | *(empty)* | M1 | For example `http://sonarr:8989`. **UI** (M4) |
| `FERRYARR_SONARR_API_KEY` | *(empty)* | M1 | Sonarr API key. **UI** (M4, write-only) |
| `FERRYARR_LIDARR_URL` | *(empty)* | M1 | For example `http://lidarr:8686`. **UI** (M4) |
| `FERRYARR_LIDARR_API_KEY` | *(empty)* | M1 | Lidarr API key. **UI** (M4, write-only) |
| `FERRYARR_ARR_TIMEOUT` | `15` | M1 | Seconds per *arr API call. |

Since M4 the *arr URLs and API keys can also be set in the web UI (`PATCH /api/v1/settings`); as for every UI
setting, an env var wins and locks the field. The API keys are write-only: `GET /api/v1/settings` only reports
`{"set": true|false}`, and `PATCH` takes a string (`""` or `null` clears it). `POST /api/v1/arr/{app}/test`
checks a URL/key (`GET system/status`, read-only) before saving. `ferryarr selftest` only uses the env vars.

## Network

| Variable | Default | Since | Description |
|---|---|---|---|
| `FERRYARR_ALLOW_PRIVATE_URLS` | `false` | M1 | The SSRF guard refuses downloads from private, loopback and link-local addresses (checked on the resolved IPs at connect time, redirects included). `true` turns it off, for example to download from a NAS on your LAN. |
| `FERRYARR_HTTP_TIMEOUT` | `30` | M1 | Seconds before a host connection or read times out. |
| `FERRYARR_USER_AGENT` | a desktop-like UA | M1 | User-Agent sent to file hosts. |
| `FERRYARR_HOST_BASE_URLS` | `{}` | M2 | For tests only: JSON map that points a host plugin's API at another server, keyed by plugin name or `<plugin>.<endpoint>` (for example `{"mediafire": "http://fakehost:8080/mediafire"}`). Pasted links keep their real domains. The CI e2e stack uses it to run MediaFire and Google Drive against fake endpoints. |

## Downloads (UI)

| Variable | Default | Since | Description |
|---|---|---|---|
| `FERRYARR_MAX_CONCURRENT` | `3` | M1 | Global maximum of concurrent downloads. **UI** |
| `FERRYARR_MAX_PER_HOST` | `2` | M1 | Default maximum of concurrent downloads per host. **UI** |
| `FERRYARR_PER_HOST_LIMITS` | `{}` | M1 | Per-host overrides keyed by hostname or plugin name, for example `{"mega": 1}`. A concurrency set for a host in its host settings (`PATCH /api/v1/hosts/<name>`) wins over this. Plugin defaults: MEGA 1, MediaFire folder files 1, 1fichier 1. **UI** |
| `FERRYARR_SPEED_LIMIT` | `0` | M1 | Global speed limit in bytes per second (`0` = unlimited). **UI** |
| `FERRYARR_MAX_ATTEMPTS` | `5` | M1 | Attempts per file for network errors (exponential backoff). Quota and temporary host waits don't count. **UI** |
| `FERRYARR_RETRY_BASE_SECONDS` | `10` | M1 | First backoff delay; it doubles each attempt (±20 % jitter). |
| `FERRYARR_RETRY_MAX_SECONDS` | `600` | M1 | Backoff cap. |
| `FERRYARR_DISK_MARGIN_BYTES` | `5368709120` (5 GiB) | M1 | Disk guard: a package doesn't start unless free space ≥ its remaining size + this margin, and the queue pauses if free space drops below it. **UI** |

## Defaults for packages (UI)

| Variable | Default | Since | Description |
|---|---|---|---|
| `FERRYARR_DEFAULT_LANGUAGE` | `Spanish (Latino)` | M3 | Language forced on import (matched by name against the *arr language list). **UI** |
| `FERRYARR_DEFAULT_ROOT_FOLDER` | *(empty)* | M3 | Root folder used when adding a movie or series. **UI** |
| `FERRYARR_DEFAULT_QUALITY_PROFILE` | *(empty)* | M3 | Quality profile used when adding. **UI** |
| `FERRYARR_DEFAULT_ROOT_FOLDERS` | `{}` | M4 | Per-app root folder, JSON keyed by `radarr`/`sonarr`/`lidarr`, for example `{"radarr": "/data/movies"}`. Wins over `DEFAULT_ROOT_FOLDER`. **UI** |
| `FERRYARR_DEFAULT_QUALITY_PROFILES` | `{}` | M4 | Per-app quality profile (id or name), JSON keyed by app. Wins over `DEFAULT_QUALITY_PROFILE`. **UI** |
| `FERRYARR_ARCHIVE_PASSWORDS` | `[]` | M2 | Global archive password list (JSON array). Extraction tries no password, then the package's own passwords, then this list. Never returned in full by the API. **UI** |
| `FERRYARR_DELETE_ARCHIVES` | `true` | M2 | Delete archives after a successful extraction (a package can override it with the option `delete_archives`). **UI** |
| `FERRYARR_AUTO_IMPORT` | `true` | M3 | Import automatically when every video file has a match. **UI** |
| `FERRYARR_CLEANUP_AFTER_IMPORT` | `true` | M3 | Delete leftover files once a package is imported. **UI** |

## Host settings (UI)

Each host plugin has settings stored in the database (not env vars), changed through
`PATCH /api/v1/hosts/<name>` (the Hosts page arrives in M4):

- `enabled` (default `true`): a disabled host's links resolve to "host … is disabled" and its queued files wait.
- `concurrency` (default: the plugin's default, else `MAX_PER_HOST`).
- `credentials`: an optional account slot, write-only. The fields depend on the host (`GET /api/v1/hosts` lists
  them as `credential_fields`): MEGA `email` + `password`, pixeldrain `api_key`, 1fichier `api_key`, gofile `token`.
  The API never returns them; it only reports `has_credentials`. No host needs an account for public links, except
  gofile folders (gofile only lists folders for premium accounts).

`GET /api/v1/hosts` also reports each host's domains, capabilities and recent success/failure counts.

## Notifications (Apprise)

| Variable | Default | Since | Description |
|---|---|---|---|
| `FERRYARR_APPRISE_URL` | *(empty)* | M5 | Your [Apprise API](https://github.com/caronc/apprise-api) server, for example `http://apprise:8000`. Nothing is sent when unset. |
| `FERRYARR_APPRISE_KEY` | *(empty)* | M5 | The Apprise config key. With a key, ferryarr posts to `<APPRISE_URL>/notify/<key>`; without one it posts to `APPRISE_URL` exactly as given (for example `http://apprise:8000/notify/ferryarr`). |
| `FERRYARR_APPRISE_USERNAME` | *(empty)* | M5 | Optional basic auth user for the Apprise server. |
| `FERRYARR_APPRISE_PASSWORD` | *(empty)* | M5 | Optional basic auth password. |
| `FERRYARR_NOTIFY_ON` | `finished,failed,needs_review,quota` | M5 | Which events notify (comma-separated). |
| `FERRYARR_NOTIFY_QUOTA_SECONDS` | `3600` | M5 | A file that has waited on a host quota (MEGA, for example) this long triggers the `quota` notification. |

Each package notifies at most once per state: **finished** (downloaded, extracted, and imported when it has a
target), **failed** (download, extraction or import), **needs review**, and **quota** (waiting on a host quota for
longer than `NOTIFY_QUOTA_SECONDS`). Each notification is recorded in the history (`notify.<state>`, with
whether Apprise accepted it), which is also what prevents duplicates across restarts. A failed send is retried
three times and then only logged. Bodies hold package names, targets and reasons, never a secret.

## Backups

| Variable | Default | Since | Description |
|---|---|---|---|
| `FERRYARR_BACKUP_DIR` | `<CONFIG_DIR>/backups` | M5 | Where the daily backups go. |
| `FERRYARR_BACKUP_KEEP` | `7` | M5 | How many daily backups to keep (`0` turns the daily backup off). |

While the server runs, it makes one backup a day (`ferryarr-<YYYY-MM-DD>.db`, UTC date, with SQLite's online
backup API so it's consistent while downloads run) and deletes all but the newest `BACKUP_KEEP`. By hand:

```sh
docker exec ferryarr ferryarr backup                 # now; replaces today's file
docker stop ferryarr
docker run --rm -v /path/to/config:/config ghcr.io/franp-code/ferryarr:latest \
  ferryarr restore /config/backups/ferryarr-2026-12-01.db
docker start ferryarr
```

`restore` checks the file (SQLite integrity and ferryarr's tables), refuses while the server runs (it holds
`/config/ferryarr.lock`), and first copies the current database to `backups/ferryarr-pre-restore-<time>.db`.
Migrations run on the next start, so an older backup works with a newer image.

## Authentication

- `none` (default): no login. Use it behind a reverse proxy that has its own access control.
- `basic`: the browser asks for `AUTH_USERNAME` / `AUTH_PASSWORD` (HTTP Basic) on every page, API call and the
  live event stream.
- `form`: a login page at `/login`. Signing in sets a session cookie (HttpOnly, SameSite=Lax, `Secure` over
  HTTPS, 30 days). Pages without a session redirect to the login page; API calls answer 401. Ten failed
  sign-ins in five minutes lock the form for a while.

In `basic` and `form` mode the API key works too, on every route: `X-Api-Key: <key>` or `?apikey=<key>`
(handy for the bookmarklet and phone share shortcuts). `/healthz` is always open. Requests signed in with a
cookie or Basic auth that a browser marks as cross-site are refused unless they only read (GET), so other sites
can't act through your session. The API key is in Settings → Security (`GET /api/v1/settings/api_key`,
`POST /api/v1/settings/api_key/regenerate`).

## Misc

| Variable | Default | Since | Description |
|---|---|---|---|
| `FERRYARR_SELFTEST_SAMPLES` | `/app/tests/live/sample-links.json` | M1 | Default sample list for `ferryarr selftest`. |
| `FERRYARR_SHIPPED_TOOLS` | *(set by the image)* | M1 | Comma-separated tools the image ships (`megadl,7z,unrar,yt_dlp`). The selftest requires these; other tools are only reported. |

## Build metadata (set by the image)

These come from Docker build args and are reported by `/api/system`. They are not settings.

| Variable | Default | Description |
|---|---|---|
| `FERRYARR_VERSION` | `0.0.0-dev` | Release version. |
| `FERRYARR_COMMIT` | `unknown` | Full git sha the image was built from. |
| `FERRYARR_BUILD_DATE` | `unknown` | Build timestamp (UTC, ISO 8601). |
