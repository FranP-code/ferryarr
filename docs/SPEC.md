# ferryarr: spec

ferryarr is a self-hosted direct-download manager for the *arr stack, similar to JDownloader. You paste
links from file hosts (MEGA, MediaFire, Google Drive, pixeldrain, plain HTTP, and others). ferryarr
resolves them into files, downloads them, extracts archives, and hands the result to Radarr / Sonarr /
Lidarr through their manual-import API, assigned to the movie, show or album you picked. The *arr app
then renames, moves, records history and notifies the media server as usual.

Why it exists: dubbed content (for example Spanish (Latino)) is often only on file hosts, not on
torrents or usenet, so the *arr apps cannot grab it themselves.

## Overrides (win over everything below)

1. **Not a Dokploy app.** It ships as a public Docker image, `ghcr.io/franp-code/ferryarr`, and runs inside
   the existing YAMS *arr stack on the homelab (Proxmox CT 102, `/opt/yams`). There are no
   dokploy-previews and no `pr<N>-…dokploy.pessano.dev` URLs. The per-PR gates are CI plus a **live
   check** (below) that the coordinator runs on CT 102 against the PR image.
2. **Bind mounts are required.** Unlike other internal apps, ferryarr must write into the media mount
   (`/data` = host `HDD/media`) that Radarr/Sonarr see. The download dir sits on that same mount, so the
   *arr import is an instant rename, not a copy.
3. **Egress goes through the home line, never through the VPN** (gluetun). The container joins
   `yams_network` normally. It does not use `network_mode: service:gluetun`.
4. **Open-source ready.** The repo is private for now, but the founder may open-source it. Write it as
   a general product: no homelab hostnames, IPs or keys in code, and everything homelab-specific is env
   config. Docs are in English.
5. **SQLite, not Postgres.** It's a single container, like the *arr apps themselves: SQLite in WAL mode
   at `/config/ferryarr.db`.

## Stack

- Backend: Python 3.13, FastAPI + uvicorn, SQLAlchemy 2 + Alembic (migrations run at startup), httpx
  (async), pydantic-settings. The engine runs asyncio tasks inside the same process. Package and
  dependency management: `uv`, with exact pins in `uv.lock`.
- Downloaders: native Python HTTP for most hosts, `megatools` (`megadl`) for MEGA, `gdown` logic or
  native HTTP for Google Drive, `yt-dlp` as a generic fallback for sites it supports. Archives: `7zz`
  (7-Zip with RAR5 support) plus `unrar` if needed. `docs/host-research.md` has the verified per-host
  methods and the apt packages that work on Debian trixie.
- Frontend: React 19 + TypeScript + Vite + Tailwind 4 (shadcn-style components are fine), built in a
  node stage of the Dockerfile and served as static files by FastAPI. Live updates over SSE.
  Package manager: pnpm.
- Tooling: ruff (lint + format), pyright (basic) or mypy, pytest + pytest-asyncio, vitest, Playwright,
  biome or eslint for the web. **One command, `./scripts/verify.sh`,** runs every check (Python lint,
  types, tests, web lint, typecheck, unit tests, build). The CI `verify` job runs exactly that.
- Image: `python:3.13-slim` (trixie) base, multi-stage, non-root by default, `tini` as PID 1. Platforms:
  `linux/amd64` on PRs and main, `linux/amd64,linux/arm64` on release tags.

## Runtime contract (how it runs in the arr stack)

```yaml
# /opt/yams/docker-compose.custom.yaml (the coordinator adds this at first deploy)
ferryarr:
  image: ghcr.io/franp-code/ferryarr:vX.Y.Z   # pinned, bumped by hand / by the deploy gate
  container_name: ferryarr
  user: "1000:1000"
  group_add: ["10000"]          # hddshare: write access to the HDD trees
  environment:
    - TZ=America/Argentina/Buenos_Aires
    - UMASK=002
    - FERRYARR_RADARR_URL=http://radarr:7878
    - FERRYARR_RADARR_API_KEY=${RADARR_API_KEY}
    - FERRYARR_SONARR_URL=http://sonarr:8989
    - FERRYARR_SONARR_API_KEY=${SONARR_API_KEY}
    - FERRYARR_LIDARR_URL=http://lidarr:8686
    - FERRYARR_LIDARR_API_KEY=${LIDARR_API_KEY}
    - FERRYARR_DOWNLOAD_DIR=/data/downloads/ferryarr
  ports: ["8484:8484"]
  volumes:
    - ${INSTALL_DIRECTORY}/config/ferryarr:/config
    - ${MEDIA_DIRECTORY}:/data
  restart: unless-stopped
```

- Port **8484**, served at `/` (support an optional `FERRYARR_URL_BASE` for reverse proxies on a sub-path).
- `GET /healthz` returns 200 `{"status":"ok"}` without auth, once the DB is migrated and the engine is up.
- `GET /api/system` returns `{version, commit, build_date, python, tools: {megadl, 7zz, yt_dlp, …: version},
  arr: {radarr|sonarr|lidarr: {configured, reachable, version}}, download_dir: {path, free_bytes}}`.
  It never returns a secret.
- Runs as whatever uid/gid the container is given. It applies `UMASK` (default 002), so files it
  creates are group-writable for the *arr apps.
- The *arr apps must see the download dir at the same path. For setups where they don't, provide
  `FERRYARR_ARR_PATH_MAP=/local/prefix:/arr/prefix` (like a remote path mapping).
- Restart-safe: after a restart, queued and interrupted items resume. Partial files continue with HTTP
  Range when the host supports it; otherwise they restart from zero.
- Every setting comes from env with a sane default. Settings the UI can change (concurrency, speed
  limit, default language, default root folder or profile, password list) are stored in the DB. Env
  values win when set, and the UI shows them as locked.

## Concepts

- **Package**: what the user creates in one go. It has a name, one or more links, an optional
  **target** (an *arr item), options (language, archive passwords, auto-import on/off, keep or delete
  archives) and a state. Like JDownloader, one package equals one download folder:
  `<DOWNLOAD_DIR>/<package-id>-<slug>/`.
- **Link**: a pasted URL. Resolving it gives one or many **files** (a folder link expands to its files,
  keeping the subfolder structure).
- **File**: one remote file to download. It tracks state, size, bytes done, speed, ETA, attempts and
  the last error.
- **Target**: a Radarr movie, Sonarr series (episodes are matched per file) or Lidarr album. It's
  optional: packages without a target are download-only and can get a target assigned later, then
  imported.
- **Host plugin**: a module per host with a common interface. `match(url) -> bool`,
  `resolve(url) -> list[RemoteFile]` (name, size, relative path, an opaque handle, `supports_range`) and
  `download(remote_file, dest_path, progress) -> None`. A plugin raises typed errors:
  `Offline` (file deleted), `QuotaExceeded(retry_after)`, `TemporarilyUnavailable(retry_after)`,
  `CaptchaRequired`, `AuthRequired`, `Unsupported`. The engine maps them to states and retry
  behaviour. Plugins are registered in one list, and `GET /api/hosts` reports each one with its
  domains, capabilities (folders, resume, needs account) and a recent success/failure counter.

## Host support (M2; verified methods in `docs/host-research.md`)

Required: generic HTTP(S) direct links (filename from Content-Disposition or the URL), MediaFire (file +
folder), Google Drive (file + folder, including the large-file confirm step), MEGA (file + folder, with
transfer-quota detection that waits and retries automatically), pixeldrain (file + list), Dropbox shared
links, and a yt-dlp fallback for any URL yt-dlp claims (`yt_dlp.extractor` suitable check) that no other
plugin matches. Best effort if research shows they work without a captcha: OneDrive public links,
gofile, 1fichier (free wait timer). A host that needs a captcha or an account gets a clear
"unsupported: captcha" / "needs account" state, never a silent hang.

Optional per-host credentials (for example a MEGA account for a higher quota) go through the plugin
interface and Settings, but no host may require one for public links.

## Engine (JDownloader-like behaviour)

- **Link grabber**: paste any text. Every URL in it is extracted, deduplicated and matched to a plugin,
  then resolved concurrently (online check) before anything downloads. The UI shows each file's name,
  size, host and online/offline state. The user can untick files (for example skip samples or extras)
  before starting.
- **Queue**: a global max of concurrent downloads (default 3), a per-host max (default 1 for MEGA and
  MediaFire folders, 2 otherwise; configurable per host), and a global speed limit (default off).
  Packages run in priority order (top first, drag to reorder in the UI). Pause/resume works per file,
  per package and globally.
- **Retries**: exponential backoff (up to 5 attempts by default) for network errors. Quota and
  temporary errors wait for the host's `retry_after` (shown as a countdown) and don't count as
  attempts. `Offline` fails the file at once.
- **Integrity**: check the final size against the resolved size. Use host hashes when the host gives
  one (MediaFire gives a hash, for example). Write to `<name>.part` and rename when done.
- **Post-processing per package**, once every selected file is done: detect archives (zip, 7z, rar, rar5,
  multi-part `.partN.rar` / `.r00` / `.7z.001` / `.zip.001`), extract them with the package passwords and
  then the global password list, extract nested archives once, delete the archives after a successful
  extraction (setting), and flag wrong-password and corrupt archives with a clear state.
- **Disk guard**: refuse to start a package when free space is below the package size plus a margin
  (setting, default 5 GiB), and pause the queue if free space drops below the margin.
- **SSRF guard**: by default the generic HTTP plugin refuses private, loopback and link-local
  destinations (resolved IPs). `FERRYARR_ALLOW_PRIVATE_URLS=true` turns that off (tests use it).

## *arr integration (M3; Lidarr in M5)

- Clients for the Radarr v3, Sonarr v3 and Lidarr v1 APIs (`X-Api-Key`), with timeouts, typed errors
  and logs that never contain the key.
- **Target picker**: search the existing library (`GET /movie`, `/series`, `/artist` + albums, cached
  and refreshed), plus a lookup to add something new (`/movie/lookup`, `/series/lookup`). Adding uses a
  root folder and a quality profile (defaults from settings, overridable per package), `monitored: true`,
  and **never triggers a search** (`addOptions.searchForMovie=false`, `searchForMissingEpisodes=false`).
  Otherwise the *arr would start grabbing torrents for it.
- The picker shows whether a movie already has a file, with its quality and languages, and asks for
  confirmation before replacing it (Radarr keeps one file per movie).
- **Import flow** (when the package is extracted and has a target):
  1. `GET /api/v3/manualimport?folder=<package dir as the *arr sees it>&movieId|seriesId=…&filterExistingFiles=false`
     returns candidates with parsed quality, language, episodes and rejections.
  2. Build the import list: video files only (skip samples by name and size), forcing the package
     language (default **Spanish (Latino)**; the language list comes from `GET /api/v3/language` by
     name, never hard-coded ids), keeping the parsed quality unless overridden, and for Sonarr the
     matched episodes.
  3. If auto-import is on and every video file has a target (and, for Sonarr, episodes), post
     `POST /api/v3/command {name: "ManualImport", importMode: "move", files: [...]}`. Otherwise the package
     goes to **Needs review**, where the UI shows each file with its match and lets the user fix the
     movie, episodes, language and quality, or exclude files, then import.
  4. Track the command (`GET /api/v3/command/{id}`) until it completes or fails, then confirm through
     the item's files or history that each file was imported. Record the result per file.
  5. Clean up the package dir once everything is imported (leftover non-media files are deleted;
     setting).
- Show rejections as warnings in review. The user's explicit choice wins. Verify against the real
  Radarr/Sonarr in e2e that the ManualImport command imports files that carry rejections such as
  "not an upgrade", and document the behaviour.
- Lidarr (M5): `GET /api/v1/manualimport?folder=…&artistId=…` and the ManualImport command with
  album, release and track ids. Same review and auto rules.

## API

REST under `/api/v1/…` (JSON), plus `GET /api/v1/events` (SSE) for live progress. A minimum set of
resources: packages (CRUD, start, pause, resume, retry, reorder, assign target, import, review payload),
linkgrabber (`POST /api/v1/linkgrabber/resolve` with free text, returns the resolved files), hosts,
targets (search, lookup, add), settings, system, history.

Auth: `FERRYARR_AUTH=none|basic|form` (default `none`, because the homelab puts it behind the
reverse proxy's access list). Also an API key (generated on first start, shown in Settings), accepted
as `X-Api-Key`, for external tools. The `/add?links=<urlencoded>` page pre-fills the link grabber, so
a bookmarklet or phone share can send links.

## UI (arr-style)

Dark-first and responsive (works at 390 px), with a left sidebar like Sonarr/Radarr: **Queue** (active
packages with per-file progress, speed, ETA, countdowns for quota waits, actions), **Add** (paste box →
resolved file list → target picker → options → Start), **Needs review**, **History** (finished and
failed packages, with what was imported where), **Hosts** (supported hosts and their health),
**Settings** (arr connections with a Test button, defaults, downloads, passwords, auth) and **System**
(versions, tools, disk, logs). Use a distinctive, polished look, not a bare template. Toasts for
actions, empty states, and keyboard-friendly forms. Load the `frontend-design` or `ui-ux-pro-max` skill
when doing UI work, if it's available.

## Notifications

Optional Apprise: `FERRYARR_APPRISE_URL` (an Apprise API endpoint plus key, with optional basic auth).
It sends a notification for each package that finishes, fails, needs review, or waits on quota for
more than an hour. Nothing is sent when it isn't set.

## Testing and gates

- Unit tests per plugin against **recorded fixtures** (HTML/JSON trimmed from real responses, in
  `tests/fixtures/<host>/`). No real hosts in the default test run.
- `pytest -m live`: an opt-in suite that downloads the public samples in `tests/live/sample-links.json`
  and checks name and size. CI never requires it. It can run as a non-required CI job.
- A fake *arr server (in-process FastAPI, built from recorded real responses) for unit and integration
  tests.
- **CI `e2e` job**: builds the image, then runs docker compose with ferryarr, the **real**
  `lscr.io/linuxserver/radarr` and `lscr.io/linuxserver/sonarr` (API keys set through env,
  `RADARR__AUTH__APIKEY`), a shared `/data` volume, and a local fake file host serving generated test
  media (ffmpeg, a few seconds, realistic scene names) through the generic HTTP plugin and through
  fake MediaFire/Google Drive endpoints (plugin base URLs are overridable by env for tests). It adds a
  movie (Big Buck Bunny, TMDB 10378) and a series in the real apps with search disabled, runs a package
  end to end through the API, and asserts that the real Radarr/Sonarr imported the file with the
  forced language. It then runs the Playwright UI flow against the same stack.
- **CI `image` job**: builds the image and pushes `ghcr.io/franp-code/ferryarr:pr-<N>` for PRs (same-repo
  only), `:edge` and `:sha-<7>` on main, and `:X.Y.Z`, `:X.Y`, `:latest` on `vX.Y.Z` tags. Use
  `GITHUB_TOKEN` with `packages: write`. OCI labels carry the version and commit.
- CI `secrets`: gitleaks on the full history.
- **`ferryarr selftest --json`** (a CLI inside the image): used by the coordinator's live check on the
  real homelab. It (a) reports tool versions, (b) downloads each entry of a sample list (default
  `/app/tests/live/sample-links.json`, baked into the image) into
  `<DOWNLOAD_DIR>/.selftest/<run-id>/`, checking name and size, (c) extracts the archive samples,
  (d) calls only **read-only GET** endpoints on each configured *arr (system/status, rootfolder,
  language, and manualimport on the selftest folder), (e) deletes its run dir, and (f) prints one JSON
  object `{ok, checks: [{name, ok, detail, seconds}]}` and exits 0 only when every required check passed.
  Hosts known to be flaky can be marked `required: false` in the sample list. The *arr client must
  refuse any non-GET call while in selftest mode (tested).
- Every gate is described in `AGENTS.md`.

## Milestones

- **M1 Foundation**: scaffold, config, DB and migrations, engine with the generic HTTP plugin (resume,
  progress, retries, SSE), REST basics, a minimal UI shell (Queue + Add with plain links), Dockerfile,
  `verify.sh`, CI (`verify`, `secrets`, `image`, a first `e2e` running the image and downloading
  through the generic plugin), `selftest` with the HTTP samples, README.
- **M2 Hosts + archives**: every plugin from Host support, the link grabber online check, per-host
  limits, quota waits, archive extraction with passwords, a live suite and the full sample list.
- **M3 *arr integration**: Radarr + Sonarr clients, target picker (search, lookup, add without
  search), import flow with the forced language, review payload and actions, command tracking,
  history, and the full CI `e2e` with real Radarr/Sonarr.
- **M4 UI**: the complete arr-style UI from the section above, Playwright flows, and screenshots at
  1280 and 390 px.
- **M5 Ops + Lidarr**: Lidarr import, Apprise notifications, optional auth and API key, the `/add`
  bookmarklet, a DB backup on a schedule (`/config/backups`, keep 7), polished README and
  docs (install, compose example, env reference, host table, FAQ), and a `CHANGELOG.md`.

Every milestone is one PR. Merging is done by the coordinator after the gates pass. Each merge is
followed by a release tag (`v0.<M>.0`) and a deploy to the homelab.
