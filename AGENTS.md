# AGENTS.md: ferryarr

**Purpose.** A self-hosted direct-download manager for the *arr stack, similar to JDownloader. You paste
file-host links (MEGA, MediaFire, Google Drive, pixeldrain, plain HTTP, …), ferryarr downloads and
extracts them, and Radarr / Sonarr / Lidarr import the files through their manual-import API, assigned
to the item you picked. It exists because dubbed content (for example Spanish (Latino)) is often only on
file hosts.

**Spec.** `docs/SPEC.md`. Its "Overrides" section wins over the rest. `docs/host-research.md` holds the
verified per-host download methods, measured from the real deployment network. Trust it over memory.

**Stack.** Python 3.13 + FastAPI + SQLAlchemy 2/Alembic (SQLite, WAL) + httpx, managed with uv (exact pins).
Web: React 19 + TS + Vite + Tailwind 4 (pnpm), built into the image and served by FastAPI.
Tools in the image: megatools, 7-Zip (`7zz`), yt-dlp, unrar if needed.

**Commands.**
- `./scripts/verify.sh`: the only gate. It runs lint, types, tests and build for Python and web. CI job
  `verify` runs exactly this.
- `docker build -t ferryarr:dev .`, then `docker run -p 8484:8484 -v $PWD/.dev/config:/config -v $PWD/.dev/data:/data ferryarr:dev`.
- `pytest -m live`: opt-in tests against real public sample links (`tests/live/sample-links.json`).
- `ferryarr selftest --json` (inside the image): the live check the coordinator runs on the real homelab.

**Rules.**
- Not a Dokploy app: no previews. Per-PR gates are the CI jobs `verify`, `secrets`, `e2e` and `image`, plus
  the coordinator's **live check**: it pulls `ghcr.io/franp-code/ferryarr:pr-<N>` on the real homelab,
  starts it next to the real Radarr/Sonarr and runs `ferryarr selftest --json`.
- Open-source ready: no homelab hostnames, IPs, keys or personal paths in code, tests or docs. Everything
  site-specific is env config with a documented default.
- Never trigger an *arr search: adding a movie or series always disables the search.
- In selftest mode the *arr clients refuse anything but GET (tested).
- Tests never hit real file hosts or real *arr instances, except the opt-in `live` marker and the CI
  `e2e` job (real Radarr/Sonarr containers, fake file hosts).
- No credential-shaped literals anywhere (`scheme://user:pass@…`, `sk-…`), not even fake ones. Build them
  from parts.
- Conventional Commits. One PR per milestone. Never push to `main`. The coordinator merges.

**Map.** (Each milestone keeps this section current.)
- `docs/SPEC.md` is the spec, `docs/host-research.md` the host methods, `tests/live/sample-links.json` the public samples.
