# Development, CI and the live check

## Layout

| Path | What |
|---|---|
| `src/ferryarr/` | The Python package. `cli.py` (console script `ferryarr serve|selftest`), `app.py` (FastAPI factory, SPA, `URL_BASE`), `config.py` (env settings). |
| `src/ferryarr/engine/` | The asyncio download engine: scheduler, states, retries, resume, pause/resume, disk guard, SSE event bus, settings store. |
| `src/ferryarr/hosts/` | Host plugins. `base.py` is the interface and typed errors, `registry.py` the plugin list, `http.py` the generic HTTP(S) plugin, `netguard.py` the SSRF guard, `filenames.py` Content-Disposition parsing. |
| `src/ferryarr/db/` | SQLAlchemy models and Alembic migrations (run at startup). |
| `src/ferryarr/api/` | REST API under `/api/v1`, `/api/system`, `/healthz`, SSE at `/api/v1/events`. |
| `src/ferryarr/arr/` | *arr API client (read-only mode for the selftest). |
| `src/ferryarr/selftest.py` | `ferryarr selftest`. |
| `web/` | React 19 + TypeScript + Vite + Tailwind 4 UI. Playwright smoke in `web/e2e/`. |
| `tests/` | pytest suite. `tests/fakehost/` is a stdlib fake file host used by the tests and the e2e stack; `tests/fakearr.py` + `tests/fixtures/arr/` a fake *arr; `tests/e2e/` the CI e2e stack; `tests/live/sample-links.json` the public samples. |

## Adding a migration

Change `src/ferryarr/db/models.py`, then:

```sh
uv run python -c "from alembic import command; from ferryarr.db.session import alembic_config; \
  command.revision(alembic_config(url='sqlite:////tmp/gen.db'), message='what changed', autogenerate=True, rev_id='0002')"
```

Start from an up-to-date `/tmp/gen.db` (run `command.upgrade(..., 'head')` first), review the generated
file, and keep migrations free of imports from `ferryarr.*`.

## CI jobs (`.github/workflows/ci.yml`)

Triggers: pull requests, pushes to `main`, `v*` tags and manual dispatch.

| Job | What it does |
|---|---|
| `verify` | Runs `./scripts/verify.sh`: ruff check, ruff format --check, pyright, pytest, then biome, tsc, vitest and the Vite build. |
| `secrets` | The gitleaks CLI (pinned release, checksum-verified) over the full git history. |
| `e2e` | Builds the image and runs `tests/e2e/run.sh`: docker compose starts ferryarr (as `1000:1000` plus group `10000`, with empty bind-mounted `/config` and `/data`) next to the fake file host. Through the public API it resolves a multi-file package (with and without Range and Content-Disposition), kills the ferryarr container mid-download, starts it again, and checks the queue continues (Range resume, or restart from zero when the server ignores Range), the final sizes and sha256, and the file mode (`UMASK=002`). Then it runs the Playwright smoke (Add, Queue updating live over SSE, done) at 1280 and 390 px, and `ferryarr selftest --json` inside the container with samples pointing at the fake host. M3 adds real Radarr/Sonarr services to `tests/e2e/compose.yml`. |
| `image` | Builds and pushes `ghcr.io/franp-code/ferryarr` with `GITHUB_TOKEN`. Pull requests from this repo get `:pr-<N>` (fork PRs build without pushing). `main` gets `:edge` and `:sha-<7>`. A `vX.Y.Z` tag gets `:X.Y.Z`, `:X.Y` and `:latest` for `linux/amd64,linux/arm64`. The image carries `FERRYARR_COMMIT` = the PR head sha (not the merge sha) or the pushed sha, which `/api/system` reports; the job checks it after pushing. Uses the buildx GHA cache. |

Run the e2e stack yourself (needs Docker and a built image):

```sh
docker build -t ferryarr:e2e .
./tests/e2e/run.sh            # FERRYARR_IMAGE, EXPECT_COMMIT, SKIP_PLAYWRIGHT=1 are optional
```

With a remote Docker host, set `DOCKER_CONTEXT`, `E2E_HOST` (where its ports are reachable),
`E2E_BIND=0.0.0.0`, and `E2E_STATE_DIR` / `E2E_FAKEHOST_DIR` to directories that exist on that host.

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
  host plugins and checks name and size. Samples marked `"required": false` don't fail the run;
- calls `GET /api/v3/system/status` on Radarr and Sonarr and `GET /api/v1/system/status` on Lidarr. The
  *arr client is read-only in selftest mode and refuses any other method before it reaches the network;
- deletes its run dir and prints `{ok, version, commit, run_id, checks: [{name, ok, detail, seconds, required}]}`.

It exits 0 only when every required check passed. The PR is ready once the live check returns
`"ok": true` with `commit` equal to the PR head sha.

## Opt-in live tests

`uv run pytest -m live` downloads the public samples from `tests/live/sample-links.json`. CI never
requires it. When you change the sample list, measure each file with `curl -sIL <url>` and record the
exact size. Prefer immutable URLs (release assets) and files of 10 MB or less.
