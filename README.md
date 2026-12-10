# ferryarr

A self-hosted direct-download manager for the *arr stack, in the spirit of JDownloader. Paste links from
file hosts (MEGA, MediaFire, Google Drive, pixeldrain, plain HTTP and more), and ferryarr downloads and
extracts them, then hands the files to Radarr / Sonarr / Lidarr through their manual-import API,
assigned to the movie, series or album you picked.

It exists because some releases, dubbed ones such as Spanish (Latino) in particular, are often only
on file hosts, so the *arr apps can't grab them on their own.

## Status

Pre-1.0, built in milestones (see `docs/SPEC.md`). **M1 (foundation)** gives you the download engine
with plain HTTP(S) links: a queue with concurrency limits, resume after restarts, retries, live
progress in the web UI, and a `selftest` command. More file hosts and archive extraction come in M2,
*arr import in M3, the full UI in M4, and Lidarr and ops features in M5.

## Quick start

Add ferryarr as one more service in your *arr compose stack. It must see the same media mount
(`/data`) as Radarr and Sonarr, so imports are an instant rename instead of a copy.

```yaml
services:
  ferryarr:
    image: ghcr.io/franp-code/ferryarr:latest   # pin a version, e.g. :0.1.0
    container_name: ferryarr
    user: "1000:1000"
    group_add: ["10000"]          # optional: a shared group that may write the media tree
    environment:
      - TZ=Etc/UTC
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

Then open `http://<host>:8484`, go to **Add**, paste your links, check them and start.

Don't run ferryarr inside a VPN container's network namespace: many file hosts block VPN and
datacenter IPs.

Check a deployment with the built-in selftest. It reports tool versions, downloads a few public sample
files, tests the download folder, and makes read-only calls to the configured *arr apps:

```sh
docker exec ferryarr ferryarr selftest --json
```

## Configuration

Everything is configured with `FERRYARR_*` environment variables, each with a default. See
[`docs/configuration.md`](docs/configuration.md) for the full reference.

## Development

You need [uv](https://docs.astral.sh/uv/), Node 22 and pnpm.

```sh
./scripts/verify.sh          # the one gate: Python lint/format/types/tests + web lint/types/tests/build
```

Run it locally:

```sh
uv sync
(cd web && pnpm install && pnpm build)
FERRYARR_CONFIG_DIR=.dev/config FERRYARR_DOWNLOAD_DIR=.dev/data FERRYARR_WEB_DIR=web/dist \
  uv run ferryarr serve       # http://127.0.0.1:8484
(cd web && pnpm dev)          # optional: Vite dev server on :5173, proxies /api to :8484
```

Or build the image:

```sh
docker build -t ferryarr:dev .
docker run -p 8484:8484 -v $PWD/.dev/config:/config -v $PWD/.dev/data:/data ferryarr:dev
```

[`docs/development.md`](docs/development.md) explains the CI jobs and the live check.

## License

MIT
