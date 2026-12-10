# AGENTS.md: ferryarr

**Purpose.** A self-hosted direct-download manager for the *arr stack, similar to JDownloader. You paste
file-host links (MEGA, MediaFire, Google Drive, pixeldrain, plain HTTP, …), ferryarr downloads and
extracts them, and Radarr / Sonarr / Lidarr import the files through their manual-import API, assigned
to the item you picked. It exists because dubbed content (for example Spanish (Latino)) is often only on
file hosts.

**Spec.** `docs/SPEC.md`. Its "Overrides" section wins over the rest. `docs/host-research.md` holds the
verified per-host download methods, measured from a residential connection. Trust it over memory.

**Stack.** Python 3.13 + FastAPI + SQLAlchemy 2/Alembic (SQLite, WAL) + httpx, managed with uv (exact pins).
Web: React 19 + TS + Vite + Tailwind 4 (pnpm), built into the image and served by FastAPI.
Tools in the image: megatools, 7-Zip (`7zz`), yt-dlp, unrar if needed.

**Commands.**
- `./scripts/verify.sh`: the only gate. It runs lint, types, tests and build for Python and web. CI job
  `verify` runs exactly this.
- `docker build -t ferryarr:dev .`, then `docker run -p 8484:8484 -v $PWD/.dev/config:/config -v $PWD/.dev/data:/data ferryarr:dev`.
- `pytest -m live`: opt-in tests against real public sample links (`tests/live/sample-links.json`).
- `ferryarr selftest --json` (inside the image): the live check run on a real *arr deployment.

**Rules.**
- No preview environments. Per-PR gates are the CI jobs `verify`, `secrets`, `e2e` and `image`, plus the
  maintainer's **live check**: it pulls `ghcr.io/franp-code/ferryarr:pr-<N>` on a real *arr deployment and
  runs `ferryarr selftest --json` there.
- Public repo (MIT): no personal hostnames, IPs, keys or personal paths in code, tests or docs. Everything
  site-specific is env config with a documented default.
- Never trigger an *arr search: adding a movie or series always disables the search.
- In selftest mode the *arr clients refuse anything but GET (tested).
- Tests never hit real file hosts or real *arr instances, except the opt-in `live` marker and the CI
  `e2e` job (real Radarr/Sonarr containers, fake file hosts).
- No credential-shaped literals anywhere (`scheme://user:pass@…`, `sk-…`), not even fake ones. Build them
  from parts.
- Conventional Commits. One PR per milestone. Never push to `main`. The maintainer merges.

**Map.** (Each milestone keeps this section current.)
- `docs/SPEC.md` is the spec, `docs/host-research.md` the verified host methods (with M2 implementation notes), `tests/live/sample-links.json` the public samples (files, folders, archives).
- `docs/configuration.md`: every `FERRYARR_*` env var (a test fails if a setting is missing there). `docs/development.md`: layout, migrations, CI jobs, live check.
- `src/ferryarr/config.py`: pydantic-settings. `UI_SETTINGS` are DB-editable; env wins and locks them (`engine/settings_store.py`).
- `src/ferryarr/db/`: models (packages, links, files, settings, events; target/post/import columns ready for M2/M3) and Alembic migrations in `db/migrations/versions/`, run at startup.
- `src/ferryarr/engine/core.py`: the scheduler, file states, retries/backoff, Range resume, pause/resume, disk guard, restart recovery. `engine/events.py` feeds SSE.
- `src/ferryarr/hosts/`: `base.py` plugin interface, `PluginContext` (client, `FERRYARR_HOST_BASE_URLS` overrides, credentials) + typed errors; `registry.py` the plugin list (specific hosts, then `ytdlp`, then generic `http`); one module per host: `mediafire`, `gdrive`, `mega` (native listing + megatools), `pixeldrain`, `dropbox`, `onedrive`, `gofile`, `onefichier`, `ytdlp`; `http.py` generic plugin + `stream_download`; `netguard.py` SSRF guard (checked at connect time); `filenames.py` RFC 6266/5987.
- `src/ferryarr/archives.py`: archive sets (multi-part naming), 7-Zip extraction (unrar fallback), password loop, nested once, zip-slip guard. The engine runs it per package (`post_state`, SSE `extract` events).
- `engine/settings_store.py` also holds per-host settings (enabled, concurrency, write-only credentials) behind `GET/PATCH /api/v1/hosts`.
- `src/ferryarr/api/routes.py`: `/api/v1/*` (incl. `hosts`, `packages/{id}/extract`; M3: `targets/{app}/library|lookup|options`, `POST targets/{app}`, `packages/{id}/target|review|import|rescan`, `review`; M4: `arr/{app}/test`, `settings/archive_passwords|server`, `history/packages`, `system/logs`), `/api/system`, `/healthz`, SSE. `src/ferryarr/app.py`: app factory, SPA fallback, `URL_BASE`.
- `src/ferryarr/arr/`: *arr integration (`docs/arr-import.md` has the flow and the behaviour verified on real Radarr 6.4 / Sonarr 4.0 / Lidarr 3.1). `client.py` typed `RadarrClient`/`SonarrClient`/`LidarrClient` (M5: albums, tracks via the monitored release, `/history/artist`) (GET retries on 5xx, `readonly=True` refuses non-GET, `manual_import_scan` is folder-only); `service.py` targets (cached library, lookup, add with search off); `naming.py` samples/extras + our episode parse + Lidarr track matching (mutagen tags, then the file name); `importer.py` scan → review list → ManualImport → confirm via history → cleanup. `engine/imports.py` `ImportManager` (scheduler-driven `import_state`, review actions, restart-safe confirm).
- M5 ops: `src/ferryarr/auth.py` (`AuthMiddleware`, plain ASGI so SSE streams: `FERRYARR_AUTH=none|basic|form`, `/login` page + HMAC session cookie, API key via `X-Api-Key`/`?apikey=`, `/healthz` open, cross-site write guard); the API key + cookie secret live in the settings table (`settings_store.api_key()`, env `FERRYARR_API_KEY` wins). `src/ferryarr/notify.py` (`Notifier`: Apprise API POSTs for finished/failed/needs_review/quota>1h, dedup per package+state via `notify.<state>` Event rows; bus listener + sweep). `src/ferryarr/backup.py` (online SQLite backup, daily task, keep 7, `server_lock` flock on `/config/ferryarr.lock`, `restore` refuses while it's held). `files.quota_since` (migration 0002).
- `src/ferryarr/selftest.py` + `cli.py`: `ferryarr selftest --json`, `ferryarr backup`, `ferryarr restore <file>` (`run_sample`: file, folder and archive samples, shared with `pytest -m live`; `arr:<app>:rootfolder|qualityprofile|language|manualimport` read-only checks for Radarr/Sonarr; Lidarr: `rootfolder|qualityprofile|metadataprofile|manualimport`, no language). `src/ferryarr/tools.py`: tool versions (`7z`, falling back to `7zz`). `src/ferryarr/logbuffer.py`: in-memory ring buffer of recent `ferryarr` log records (`GET /api/v1/system/logs`).
- `web/`: React UI (M4; `docs/development.md` "The web UI"). `src/App.tsx` shell (sidebar + tide gauge, phone menu, offline banner, theme toggle, error boundary); `src/pages/` Queue, Add, Review (Needs review), History, Hosts, Settings, System; `src/components/` `ui.tsx` (chips, skeletons, panels, switch, ErrorBoundary), `TargetPicker.tsx`, `Poster.tsx`, `TideGauge.tsx`, `HostBadge.tsx`, `icons.tsx`; `src/lib/store.ts` SSE store (backoff reconnect), `theme.ts`. `web/e2e/` Playwright suite (`01-smoke` … `05-manage`: arr flows in the UI, queue actions, axe + overflow + screenshots per page) → `docs/screenshots/`.
- `tests/fakehost/server.py`: stdlib fake file host (Range on/off, Content-Disposition, 5xx, resets, throttling, `/a/<asset>`), used by pytest and the e2e stack; `emu_mediafire.py`/`emu_gdrive.py` emulate those hosts from a posted catalogue.
- `tests/fixtures/<host>/`: recorded, trimmed host responses, replayed with `tests/hostfixtures.py`. `tests/fixtures/archives/`: test archives (`make.sh`; also the `test-assets` GitHub release used by the live samples). `tests/fakebin/`: fake megatools. `tests/fakearr.py` + `tests/fixtures/arr/`: stateful fake Radarr/Sonarr/Lidarr from recorded real responses (refuses an add that would search). `tests/fixtures/audio/`: tiny tagged FLAC/MP3 for the Lidarr track matching.
- `tests/e2e/`: `compose.yml` (ferryarr + fakehost with emulated MediaFire/Google Drive + the real pinned linuxserver Radarr/Sonarr/Lidarr, one shared `/data`), `driver.py` (API flow with a kill/restart, then the hosts + password-protected multi-part extraction flow), `arr_driver.py` (M3: add via ferryarr with search off, movie + 2-episode import checked through the real apps' API, review case, replace confirmation), `lidarr_driver.py` (M5: add an album with search off, auto-import tagged FLACs, review an untagged MP3, replace, no search), `make-media.sh` (ffmpeg test videos), `make-music.sh` (tagged FLAC/MP3 of The Slip), `run.sh` (what CI `e2e` runs; generates the *arr API keys).
- `tests/e2e/ops_check.sh` (M5): own throwaway container of the image: form + basic auth (UI, API, SSE, API key, regenerate), `ferryarr backup`, restore refused while running, restore round trip. `tests/test_auth.py`, `test_notify.py` (fake Apprise HTTP server), `test_backup.py`.
- Release docs: `README.md`, `CHANGELOG.md` (Keep a Changelog), `CONTRIBUTING.md` (host plugin template), `.github/ISSUE_TEMPLATE/`, `renovate.json` (weekly groups; yt-dlp alone).
- `Dockerfile`: node → uv → python:3.13-slim (trixie); apt list in `APT_PACKAGES` (`7zip 7zip-rar unrar megatools`, non-free enabled). `.github/workflows/ci.yml`: `verify`, `secrets`, `e2e`, `image`.
