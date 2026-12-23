# AGENTS.md: ferryarr

A self-hosted direct-download manager for the *arr stack: you paste file-host links, ferryarr downloads and
extracts them, and Radarr / Sonarr / Lidarr import the files through their manual-import API.

## Map

The module-by-module layout is the "Layout" table in `docs/development.md`; add new modules there.

- `docs/SPEC.md`: the spec. Its "Overrides" section wins over the rest.
- `docs/host-research.md`: the per-host download methods, verified from a residential connection. Trust it
  over memory.
- `docs/arr-import.md`: the import flow and how the real *arr apps behave. Read it before changing
  `src/ferryarr/arr/`; where it differs from the spec, it has the verified behaviour.
- `docs/development.md`: also migrations, CI jobs, the web UI, running the e2e stack and the live check.
- `docs/configuration.md`: every `FERRYARR_*` env var (a test fails when a setting is missing there).
- `CONTRIBUTING.md`: running the app locally and the host plugin template.

## Verify, test, deploy

- `./scripts/verify.sh`: the only local gate (lint, types, tests and build for Python and web). CI job
  `verify` runs exactly this. Without 7-Zip and the RAR codec the archive tests skip locally; CI requires
  them.
- `docker build -t ferryarr:dev .`, then
  `docker run -p 8484:8484 -v $PWD/.dev/config:/config -v $PWD/.dev/data:/data ferryarr:dev`.
- `./tests/e2e/run.sh`: what CI `e2e` runs. It needs Docker, a built `ferryarr:e2e` image, ffmpeg and
  Playwright's Chromium (or `SKIP_PLAYWRIGHT=1`).
- `uv run pytest -m live`: opt-in tests against real public sample links (`tests/live/sample-links.json`).
- `ferryarr selftest --json` (inside the image): the live check run on a real *arr deployment.
- There are no preview environments. A PR has to pass the CI jobs `verify`, `secrets`, `e2e` and `image`, plus
  the maintainer's live check: it pulls `ghcr.io/franp-code/ferryarr:pr-<N>` on a real *arr deployment and
  runs the selftest there.
- CI publishes the images: `:pr-<N>` for same-repo PRs, `:edge` on `main`, `:X.Y.Z` and `:latest` on a
  `vX.Y.Z` tag.

## Rules

- Public repo (MIT): no personal hostnames, IPs, keys or personal paths in code, tests or docs. Everything
  site-specific is env config with a documented default.
- No credential-shaped literals anywhere (`scheme://user:pass@…`, `sk-…`, inline hex API keys), not even
  fake ones, because gitleaks scans the full history. Generate them at runtime or build them from parts.
- Never trigger an *arr search: adding a movie, series, artist or album always turns search off, or the app
  starts grabbing torrents for it.
- In selftest mode the *arr clients refuse anything but GET (tested), because the live check runs against
  real *arr instances.
- Radarr replaces an existing movie file without asking, so ferryarr's replace confirmation is the only
  guard. Keep that check, and the same one for Lidarr tracks.
- Host plugins use the shared `self.client`, which carries the SSRF guard, and build request URLs with
  `self.ctx.base(...)` so tests and e2e can point them at the fake host.
- Tests never hit real file hosts or real *arr instances, except the opt-in `live` marker and the CI `e2e`
  job (real *arr containers, fake file host). Use `tests/fixtures/`, `tests/fakehost/` and `tests/fakearr.py`.
- In async tests, poll until a settled state with a timeout (`tests.conftest.wait_for`); don't assert right
  after enqueueing.
- Dependencies are pinned to exact versions.
- Conventional Commits. One PR per change. Never push to `main`. The maintainer merges.
