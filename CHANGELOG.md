# Changelog

All notable changes to ferryarr are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Before 1.0, a minor version can include
breaking changes; they are called out below.

## [Unreleased]

### Changed

- Updated yt-dlp from 2026.12.6 to 2026.12.12.

### Fixed

- Two backups at the same moment (the daily one at server start and `ferryarr backup` or the API) no longer
  break each other: they take turns, and both leave a whole file. A backup that fails or is killed no longer
  leaves its temporary file behind for good.

## [0.5.0] - 2026-12-11

Milestone M5: ops, Lidarr and release polish.

### Added

- Lidarr v1 client and import: artist/album target picker (library search and lookup; adding an artist or
  album never searches), import through `GET /api/v1/manualimport?folder=…&artistId=…` and the
  `ManualImport` command with album, release and track ids. Tracks are matched by tag (mutagen) and file
  name. Same review and auto-import rules as Radarr and Sonarr.
- Selftest: read-only Lidarr checks (root folder, quality profile, manual import scan).
- CI `e2e` imports an album into the real `lscr.io/linuxserver/lidarr`.
- Notifications through an Apprise API endpoint (`FERRYARR_APPRISE_URL`, optional key and basic auth):
  package finished, failed, needs review, or waiting on a host quota for more than an hour. One
  notification per package and state.
- Auth: `FERRYARR_AUTH=none|basic|form` (form: a login page and a session cookie). An API key, accepted as
  `X-Api-Key` or `?apikey=`, generated on first start and regenerated from Settings. `/healthz` stays
  open; the SSE stream and the static UI follow the auth mode.
- `/add?links=` pre-fills the Add page; a bookmarklet on the Settings page; share-sheet recipes for iOS
  and Android in the README.
- Daily online SQLite backup to `/config/backups/ferryarr-<date>.db`, keeping the last 7.
  `ferryarr backup` and `ferryarr restore <file>` (restore refuses while the server runs).
- Release docs: README (features, quick start, compose example, hosts table, FAQ), complete
  `docs/configuration.md`, this changelog, `CONTRIBUTING.md` with a host-plugin template, issue templates.
- Renovate config: one weekly group for non-major updates, yt-dlp on its own.

## [0.4.0] - 2026-12-10

Milestone M4: the full web UI.

### Added

- Arr-style UI, dark by default with a light theme, responsive down to 390 px: Queue, Add, Needs review,
  History, Hosts, Settings and System pages.
- Queue: live tide gauge and pause-all in the sidebar, target posters, per-file progress, pause/resume,
  retry, priority menu, drag (or keyboard) reorder, remove with files.
- Add: folder tree per link, target picker, options; Ctrl/⌘ Enter checks the links, then starts.
- Needs review: season/episode pickers, language and quality per file, exclude, replace confirmation.
- History with a filter and a search; Hosts with health, concurrency and write-only credentials; Settings
  with *arr connections and a Test button, defaults, downloads and archive passwords; System with
  versions, tools, disk, database size and recent logs.
- SSE reconnects with exponential backoff and shows an offline banner.
- Backend for the UI: *arr URLs and API keys editable in Settings (env wins and locks the field, keys are
  write-only), per-app root folder and quality profile defaults, qualities in target options, target
  posters, `POST /api/v1/arr/{app}/test`, `GET /api/v1/settings/archive_passwords`,
  `GET /api/v1/settings/server`, `GET /api/v1/history/packages`, `GET /api/v1/system/logs`.
- Playwright suite against the e2e stack: *arr flows in the UI, queue actions, axe checks, overflow checks
  and screenshots of every page at 1280 and 390 px (`docs/screenshots/`).

## [0.3.0] - 2026-12-10

Milestone M3: Radarr and Sonarr integration.

### Added

- Typed async Radarr v3 and Sonarr v3 clients: timeouts, GET retries on 5xx, the API key never logged,
  and a read-only mode for the selftest that refuses any non-GET call.
- Targets: cached library search, lookup (`tmdb:` / `tvdb:` ids work) and add, always monitored and never
  searched.
- Import flow: manual-import scan of the package folder, video files only (samples and extras out),
  language forced by name (default `Spanish (Latino)`), episodes from the *arr's parse or ferryarr's own
  (`SxxEyy`, `1x02`, `Capitulo N`, absolute numbers), auto-import or Needs review, `ManualImport` with
  move, confirmation through the *arr's history, then cleanup of the package folder.
- Review API (`/api/v1/packages/{id}/review`, `import`, `rescan`, `/api/v1/review`). Replacing a movie
  that already has a file needs an explicit confirmation.
- Selftest checks `arr:<app>:rootfolder|qualityprofile|language|manualimport` (read-only).
- CI `e2e` with the real Radarr and Sonarr: adds Big Buck Bunny and Superman (1941) with search off,
  imports a movie and two episodes with `Spanish (Latino)`, a review case and the replace confirmation.
- `docs/arr-import.md` documents the flow and the verified behaviour of the real apps.

### Fixed

- A reviewed import re-reads the movie's file first, so a file that appeared since the review needs the
  replacement confirmed again.
- A retry after a partial import sends only the files not imported yet.
- An accepted import command is stored right away and confirmed after a restart, never sent twice.

## [0.2.0] - 2026-12-10

Milestone M2: host plugins and archive extraction.

### Added

- Host plugins with recorded-fixture tests: MediaFire (files, folders with subfolders, sha256), Google
  Drive (files, folders, large-file confirm, quota), MEGA (native listing, megatools download, quota
  waits), pixeldrain (files and lists), Dropbox, a yt-dlp fallback, and best-effort OneDrive, gofile
  (account) and 1fichier (free wait).
- Per-host settings (enabled, concurrency, write-only credentials) behind `GET/PATCH /api/v1/hosts`, with
  capabilities and recent success/failure counts.
- Link grabber online check with folder expansion and per-file untick.
- Archive extraction with 7-Zip (unrar fallback): zip, 7z, rar, rar5 and multi-part sets, package
  passwords then the global list, nested archives once, delete after success, wrong-password and corrupt
  states, zip-slip and symlink entries refused. `POST /api/v1/packages/{id}/extract` runs it again.
- `FERRYARR_HOST_BASE_URLS` to point plugins at fake hosts in tests.
- Live samples for every host, shared by `pytest -m live` and `ferryarr selftest`.
- The image ships `7zip`, `7zip-rar`, `unrar` and `megatools`.

## [0.1.0] - 2026-12-10

Milestone M1: foundation.

### Added

- Python 3.13 package managed with uv; settings from `FERRYARR_*` env vars with documented defaults;
  SQLite (WAL) with Alembic migrations at startup.
- Download engine: global and per-host concurrency, `.part` files with Range resume (restart from zero
  when the server ignores Range), exponential backoff, size checks, restart recovery, pause/resume per
  file, package and queue, a disk guard.
- Host-plugin interface with typed errors, and the generic HTTP(S) plugin with RFC 6266/5987 file names.
- SSRF guard on the resolved IPs at connect time.
- REST API under `/api/v1`, SSE events, `/healthz`, `/api/system`, `FERRYARR_URL_BASE`.
- `ferryarr serve` and `ferryarr selftest --json`.
- Minimal web UI: Queue, Add and System, live over SSE.
- Multi-stage Docker image (non-root, tini), CI jobs `verify`, `secrets`, `e2e` and `image`.

[Unreleased]: https://github.com/franp-code/ferryarr/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/franp-code/ferryarr/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/franp-code/ferryarr/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/franp-code/ferryarr/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/franp-code/ferryarr/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/franp-code/ferryarr/releases/tag/v0.1.0
