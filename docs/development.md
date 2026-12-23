# Development, CI and the live check

## Layout

| Path | What |
|---|---|
| `src/ferryarr/` | The Python package. `cli.py` (console script `ferryarr serve|selftest|backup|restore`), `app.py` (FastAPI factory, SPA, `URL_BASE`), `config.py` (env settings). |
| `src/ferryarr/engine/` | The asyncio download engine: scheduler, states, retries, resume, pause/resume, disk guard, SSE event bus, settings store. |
| `src/ferryarr/hosts/` | Host plugins. `base.py` is the interface, `PluginContext` (client, base URL overrides, credentials) and typed errors; `registry.py` the plugin list (order matters: specific hosts, then `ytdlp`, then the generic `http` catch-all); `http.py` the generic HTTP(S) plugin and the shared `stream_download`; one module per host (`mediafire`, `gdrive`, `mega`, `pixeldrain`, `dropbox`, `onedrive`, `gofile`, `onefichier`, `ytdlp`); `netguard.py` the SSRF guard; `filenames.py` Content-Disposition parsing. |
| `src/ferryarr/archives.py` | Archive set detection (multi-part naming), extraction with 7-Zip (unrar fallback), password loop, nested once, zip-slip guard. The engine runs it once a package's selected files are done. |
| `src/ferryarr/db/` | SQLAlchemy models and Alembic migrations (run at startup). |
| `src/ferryarr/api/` | REST API under `/api/v1`, `/api/system`, `/healthz`, SSE at `/api/v1/events`. |
| `src/ferryarr/arr/` | *arr integration (M3, see `docs/arr-import.md`): `client.py` typed Radarr/Sonarr/Lidarr clients (timeouts, GET retries on 5xx, key never logged, read-only mode for the selftest); `service.py` targets (cached library, lookup, add without search); `naming.py` our own release-name parse (samples/extras, SxxEyy, 1x02, Capitulo N, absolute) and Lidarr track matching (tags, then the file name); `importer.py` scan → review list → ManualImport → confirm → cleanup. `engine/imports.py` runs it from the scheduler. |
| `src/ferryarr/selftest.py` | `ferryarr selftest`. |
| `src/ferryarr/linkgrabber.py`, `pathmap.py` | Pull URLs out of pasted text; `FERRYARR_ARR_PATH_MAP` path translation for the import. |
| `src/ferryarr/system.py`, `buildinfo.py` | `GET /api/system`; build metadata baked into the image. |
| `src/ferryarr/tools.py`, `logbuffer.py` | Versions of the external tools; the in-memory buffer of recent log records (`GET /api/v1/system/logs`). |
| `src/ferryarr/auth.py`, `notify.py`, `backup.py` | M5 ops: the auth middleware and login page, Apprise notifications, SQLite backups (`ferryarr backup` / `restore`). See `docs/configuration.md`. |
| `web/` | React 19 + TypeScript + Vite + Tailwind 4 UI (see "The web UI" below). Playwright suite in `web/e2e/`. |
| `tests/` | pytest suite. `tests/fakehost/` is a stdlib fake file host used by the tests and the e2e stack, with emulated MediaFire and Google Drive endpoints (`emu_*.py`); `tests/fixtures/<host>/` recorded host responses (trimmed) replayed with `tests/hostfixtures.py`; `tests/fixtures/archives/` the test archives (`make.sh` rebuilds them; also the `test-assets` release); `tests/fakebin/` a fake `megatools`; `tests/fakearr.py` + `tests/fixtures/arr/` a stateful fake Radarr/Sonarr/Lidarr built from recorded Radarr 6.4 / Sonarr 4.0 / Lidarr 3.1 responses (refuses an add that would search, simulates scan, ManualImport, history and files); `tests/fixtures/audio/` tiny tagged FLAC/MP3 for the track matching; `tests/e2e/` the CI e2e stack; `tests/live/sample-links.json` the public samples (`tests/live/host-samples.json` the research's candidate list). |

## Adding a host plugin

1. Read `docs/host-research.md` and probe the host from a residential connection; record what you learn there.
2. Write `src/ferryarr/hosts/<host>.py`: a `HostPlugin` with `match`, `resolve` (files and folders, `rel_path` for
   subfolders, `hash_type`/`hash_value` when the host publishes one) and `download` (Range resume via `offset`, or
   raise `RangeNotSupported`). Build every request URL from `self.ctx.base(name, default)` so tests and the e2e stack
   can point it elsewhere. Map host answers to the typed errors in `base.py`; never wait without a bound.
3. Add it to `build_plugins` in `registry.py` (before `ytdlp` and `http`).
4. Record trimmed responses in `tests/fixtures/<host>/` (no personal data, no credential-shaped strings) and test
   resolve/download with `tests/hostfixtures.Replay`. Add a public sample to `tests/live/sample-links.json`.

## Adding a migration

Change `src/ferryarr/db/models.py`, then:

```sh
uv run python -c "from alembic import command; from ferryarr.db.session import alembic_config; \
  command.revision(alembic_config(url='sqlite:////tmp/gen.db'), message='what changed', autogenerate=True, rev_id='0003')"
```

Set `rev_id` to the next number after the newest file in `src/ferryarr/db/migrations/versions/`. Start from an up-to-date `/tmp/gen.db` (run `command.upgrade(..., 'head')` first), review the generated
file, and keep migrations free of imports from `ferryarr.*`.

## CI jobs (`.github/workflows/ci.yml`)

Triggers: pull requests, pushes to `main`, `v*` tags and manual dispatch.

| Job | What it does |
|---|---|
| `verify` | Installs 7-Zip with the RAR codec (`7zip`, `7zip-rar`), then runs `./scripts/verify.sh`: ruff check, ruff format --check, pyright, pytest, then biome, tsc, vitest and the Vite build. `FERRYARR_REQUIRE_7Z=1` makes the archive tests fail instead of skip when 7-Zip or the RAR codec is missing (locally they skip). |
| `secrets` | The gitleaks CLI (pinned release, checksum-verified) over the full git history. |
| `e2e` | Builds the image and runs `tests/e2e/run.sh`: docker compose starts ferryarr (as `1000:1000` plus group `10000`, with empty bind-mounted `/config` and `/data`) next to the fake file host. Through the public API it resolves a multi-file package (with and without Range and Content-Disposition), kills the ferryarr container mid-download, starts it again, and checks the queue continues (Range resume, or restart from zero when the server ignores Range), the final sizes and sha256, and the file mode (`UMASK=002`). Then a package whose files come from the fake MediaFire (a folder) and the fake Google Drive (a file behind the large-file confirm step) downloads and its password-protected multi-part RAR5 is extracted with a password from the global list (`FERRYARR_HOST_BASE_URLS` points both plugins at the fake host). Then `tests/e2e/arr_driver.py` runs against the **real** Radarr and Sonarr (pinned `lscr.io/linuxserver` images, API keys generated per run and passed as `RADARR__AUTH__APIKEY` / `SONARR__AUTH__APIKEY`, one `/data` bind mount at the same path in all three containers): root folders are created through their API, Big Buck Bunny (TMDB 10378) and Superman (1941) (TVDB 102621) are added through ferryarr with search off (falls back to the recorded lookup if the metadata servers are down, and logs `FALLBACK`), a movie package and a 2-episode package (ffmpeg-made videos from `tests/e2e/make-media.sh`, served by the fake host) import with `Spanish (Latino)`, the package dirs are gone, an unmatched file goes to review, gets its episode and imports, a second copy of the movie needs the replace confirmation, and neither app ran a search. Then `tests/e2e/ops_check.sh` runs the image in its own container with `FERRYARR_AUTH=form` and then `basic` (login page, session cookie, API key as header and `?apikey=`, SSE in each mode, `/healthz` open, key regeneration) and checks `ferryarr backup` while running, a refused `ferryarr restore` while running, and a restore with the server stopped. Then `tests/e2e/lidarr_driver.py` runs against the **real** Lidarr (pinned `lscr.io/linuxserver/lidarr`, key `LIDARR__AUTH__APIKEY`): Nine Inch Nails – The Slip (a Creative Commons album) is added through ferryarr with search off (only that album monitored), a package of tagged FLACs (`tests/e2e/make-music.sh`) auto-imports, an untagged MP3 goes to review and imports after picking the track, a re-import needs the replace confirmation, and no search command ran. Then the Playwright UI suite runs (see "The web UI"), and `ferryarr selftest --json` inside the container with samples pointing at the fake host; it must report the `arr:<app>:*` checks green. The page screenshots are uploaded as the `ui-screenshots` artifact. |
| `image` | Builds and pushes `ghcr.io/franp-code/ferryarr` with `GITHUB_TOKEN`. Pull requests from this repo get `:pr-<N>` (fork PRs build without pushing). `main` gets `:edge` and `:sha-<7>`. A `vX.Y.Z` tag gets `:X.Y.Z`, `:X.Y` and `:latest` for `linux/amd64,linux/arm64`. The image carries `FERRYARR_COMMIT` = the PR head sha (not the merge sha) or the pushed sha, which `/api/system` reports; the job checks it after pushing. Uses the buildx GHA cache. |

Run the e2e stack yourself (needs Docker and a built image):

```sh
docker build -t ferryarr:e2e .
./tests/e2e/run.sh            # FERRYARR_IMAGE, EXPECT_COMMIT, SKIP_PLAYWRIGHT=1 are optional
```

The e2e needs `ffmpeg` on the machine running `run.sh` (it generates the test videos). With a remote Docker
host, set `DOCKER_CONTEXT`, `E2E_HOST` (where its ports are reachable), `E2E_BIND=0.0.0.0`, and `E2E_STATE_DIR`
(with `config`, `radarr`, `sonarr`, `lidarr` and `data/{movies,tv,music,downloads/ferryarr}` inside, mode 0777) /
`E2E_FAKEHOST_DIR` / `E2E_ASSETS_DIR` (`tests/fixtures/archives` plus the output of `tests/e2e/make-media.sh`) to
directories that exist on that host. `RADARR_E2E_PORT` / `SONARR_E2E_PORT` / `LIDARR_E2E_PORT` (default 27878 / 28989 / 28686) move the *arr ports; `OPS_PORT` (default 28585) the auth/backup check's container. `make-music.sh` needs ffmpeg with `flac` and `libmp3lame`. Lidarr's key is generated per run like the others (`E2E_LIDARR_API_KEY`).

## The live check

There are no preview environments. Besides the CI jobs, every PR passes a **live check** that the
maintainer runs on a real *arr deployment:

1. CI pushes `ghcr.io/franp-code/ferryarr:pr-<N>`.
2. The maintainer's deployment host pulls it and starts it on the same Docker network as the real
   Radarr / Sonarr / Lidarr, with a throwaway `/config` and a scratch download dir on the media mount.
3. It runs `ferryarr selftest --json` there and prints one JSON line.

The selftest (`src/ferryarr/selftest.py`):

- reports the versions of `megadl`, `7z` (or `7zz`), `unrar` and `yt-dlp`. Tools the image ships
  (`FERRYARR_SHIPPED_TOOLS`) are required checks; others are only reported;
- writes, renames and reads back a file in `<DOWNLOAD_DIR>/.selftest/<run-id>/`;
- downloads every sample in the sample list (default `/app/tests/live/sample-links.json`) with the real
  host plugins: `file` samples check name and size, `folder` samples the file count and total size, and
  `archive` samples (volumes from this repo's `test-assets` release) are extracted with their passwords and the
  extracted files checked. Samples marked `"required": false` don't fail the run;
- calls `GET /api/v3/system/status` on Radarr and Sonarr and `GET /api/v1/system/status` on Lidarr. For
  Radarr and Sonarr it also checks (each a required check, named `arr:<app>:<check>`): `rootfolder` (at least
  one), `qualityprofile` (at least one), `language` (the configured import language, default
  `Spanish (Latino)`, exists by name) and `manualimport`: it writes one tiny file named like a real release
  into `<run dir>/manualimport-<app>/` and asserts that `GET /manualimport?folder=…` lists and parses it
  (nothing is imported). The *arr client is read-only in selftest mode and refuses any other method before
  it reaches the network;
- deletes its run dir and prints `{ok, version, commit, run_id, checks: [{name, ok, detail, seconds, required}]}`.

It exits 0 only when every required check passed. The PR is ready once the live check returns
`"ok": true` with `commit` equal to the PR head sha.

## Opt-in live tests

`uv run pytest -m live` downloads the public samples from `tests/live/sample-links.json` with the same runner
as the selftest (optional samples that fail are reported as xfail). CI never requires it. MEGA samples need
`megatools` and the RAR5 sample needs a RAR codec (7-Zip with `7zip-rar`, or `unrar`); the image has both. When you change the sample list, measure each file with `curl -sIL <url>` and record the
exact size. Prefer immutable URLs (release assets) and files of 10 MB or less.

## The web UI

`web/src/`: `App.tsx` is the shell (left sidebar with the live tide gauge, pause-all and the theme toggle; a top
bar and menu on phones; the offline banner; an error boundary per page). `pages/` has one file per page: Queue,
Add, Review (Needs review), History, Hosts, Settings, System. `components/ui.tsx` holds the shared pieces
(buttons, status chips, skeletons, empty states, panels, switches); `components/TargetPicker.tsx` the library
search / lookup-and-add picker; `components/Poster.tsx` target posters. `lib/store.ts` keeps packages live over
SSE and reconnects with exponential backoff (1 s … 30 s); `lib/theme.ts` and the inline script in `index.html`
apply the remembered theme before the first paint. Colours are tokens in `index.css` (`@theme`), redefined
for `[data-theme="light"]`.

Unit tests (`*.test.tsx`, vitest + Testing Library) stub `fetch`. The Playwright suite in `web/e2e/` runs in
file order with one worker against the CI e2e stack, at 1280 px (`desktop`) and 390 px (`mobile`):

| Spec | Covers |
|---|---|
| `01-smoke` | Add plain links, live progress over SSE, done, System commit. |
| `02-arr-flows` | (desktop) Add → download → auto-import into the real Sonarr, done in the UI (target picker, Ctrl+Enter); History; the review flow (season/episode pickers, import); the replace-existing confirmation with the real Radarr. |
| `03-queue` | File, package and global pause/resume; retry of a failed file; priority menu; drag (or keyboard) reorder; remove with files; the offline banner while SSE is down, gone after the backoff reconnects. |
| `04-pages` | Every page: axe-core (no `serious`/`critical` violations), no horizontal overflow (`scrollWidth <= innerWidth`), a full-page screenshot into `SCREENSHOTS_DIR` (default `docs/screenshots/`); the light theme. |
| `05-manage` | (desktop) Settings (Test against the real apps, env locks, speed limit, passwords), Hosts (concurrency, write-only credentials), System (DB size, logs, API docs). |

Run it against any running ferryarr: `cd web && FERRYARR_E2E_URL=http://127.0.0.1:8484/ FAKEHOST_URL=http://127.0.0.1:8080 pnpm exec playwright test`
(with `python tests/fakehost/server.py --port 8080` and `FERRYARR_ALLOW_PRIVATE_URLS=true`). Without
`SONARR_PUBLIC`, `02-arr-flows` skips. `docs/screenshots/` is refreshed from a run on the e2e stack (the CI
`ui-screenshots` artifact, or `SCREENSHOTS_DIR` locally).
