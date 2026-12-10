# ferryarr

A self-hosted direct-download manager for the *arr stack, in the spirit of JDownloader. Paste links from
file hosts (MEGA, MediaFire, Google Drive, pixeldrain, plain HTTP and more), and ferryarr downloads and
extracts them, then hands the files to Radarr / Sonarr / Lidarr through their manual-import API,
assigned to the movie, series or album you picked.

It exists because some releases, dubbed ones such as Spanish (Latino) in particular, are often only
on file hosts, so the *arr apps can't grab them on their own.

## Status

Pre-1.0, built in milestones (see `docs/SPEC.md`). **M1 (foundation)** gave the download engine: a queue
with concurrency limits, resume after restarts, retries, live progress and a `selftest` command. **M2
(hosts + archives)** added the file-host plugins below, folder expansion and an online check in the link
grabber, per-host settings, quota waits, and archive extraction with passwords. **M3** imports into Radarr
and Sonarr. **M4** is the full web UI (below). Lidarr and ops features come in M5.

## Screenshots

Dark by default, with a light theme; it works down to phone width. These are taken by the end-to-end
test run against real Radarr and Sonarr (`web/e2e/04-pages.spec.ts`).

| | Desktop (1280 px) | Phone (390 px) |
|---|---|---|
| **Queue**: packages with their target, live per-file progress, pause/resume, retry, priority, drag to reorder | [![Queue](docs/screenshots/queue-1280.png)](docs/screenshots/queue-1280.png) | [![Queue](docs/screenshots/queue-390.png)](docs/screenshots/queue-390.png) |
| **Add**: paste anything, check the links, untick files, pick the movie or series, options, start | [![Add](docs/screenshots/add-1280.png)](docs/screenshots/add-1280.png) | [![Add](docs/screenshots/add-390.png)](docs/screenshots/add-390.png) |
| **Needs review**: fix the episode, language and quality per file, then import | [![Needs review](docs/screenshots/review-1280.png)](docs/screenshots/review-1280.png) | [![Needs review](docs/screenshots/review-390.png)](docs/screenshots/review-390.png) |
| **History**: what was imported where, with a filter and a search | [![History](docs/screenshots/history-1280.png)](docs/screenshots/history-1280.png) | [![History](docs/screenshots/history-390.png)](docs/screenshots/history-390.png) |
| **Hosts**: capabilities, health, downloads at once, optional accounts | [![Hosts](docs/screenshots/hosts-1280.png)](docs/screenshots/hosts-1280.png) | [![Hosts](docs/screenshots/hosts-390.png)](docs/screenshots/hosts-390.png) |
| **Settings**: *arr connections with a Test button, defaults, downloads, passwords | [![Settings](docs/screenshots/settings-1280.png)](docs/screenshots/settings-1280.png) | [![Settings](docs/screenshots/settings-390.png)](docs/screenshots/settings-390.png) |
| **System**: versions, tools, disk, database, recent logs | [![System](docs/screenshots/system-1280.png)](docs/screenshots/system-1280.png) | [![System](docs/screenshots/system-390.png)](docs/screenshots/system-390.png) |
| **Light theme** | [![Queue, light](docs/screenshots/queue-light-1280.png)](docs/screenshots/queue-light-1280.png) | [![Queue, light](docs/screenshots/queue-light-390.png)](docs/screenshots/queue-light-390.png) |

The *arr connections can be set in **Settings** instead of env vars (env wins and locks the field).
`/add?links=<urlencoded>` opens Add with the links filled in and checked; Ctrl/⌘ Enter checks them, then
starts the package.

## Supported hosts

| Host | Files | Folders | Resume | Notes |
|---|---|---|---|---|
| Plain HTTP(S) | yes | - | yes | Name from Content-Disposition or the URL. |
| MediaFire | yes | yes (subfolders) | yes | sha256 checked. Folder downloads run one at a time by default. |
| Google Drive | yes | yes (subfolders) | yes | Handles the large-file "virus scan" step. "Quota exceeded" waits and retries. |
| MEGA | yes | yes (subfolders) | yes | Downloads with megatools. Transfer-quota errors wait and retry automatically. Optional account. |
| pixeldrain | yes | lists | yes | sha256 checked. Optional API key. |
| Dropbox | shared links | as one zip | yes | |
| OneDrive (personal) | yes | yes (top level) | yes | Best effort: uses OneDrive's guest web API. sha256 checked when published. |
| 1fichier | yes | - | yes | Free downloads wait for the 60 s timer; then a 60 min cooldown per IP. Optional API key. |
| gofile | needs account | needs account | yes | Guests can't list folders: store a premium account token in the host settings. |
| Anything [yt-dlp](https://github.com/yt-dlp/yt-dlp) supports | yes | playlists | - | Only for URLs no other plugin handles. |

Hosts that need a captcha or an account show a clear "unsupported: captcha" / "needs account" state.
Archives (zip, 7z, rar, rar5 and multi-part sets) are extracted once every file of a package is done,
trying the package passwords and then the global password list. See `docs/host-research.md` for how each
host was verified.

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

Check a deployment with the built-in selftest. It reports tool versions, downloads public sample files
and folders from every supported host, extracts sample archives, tests the download folder, and makes
read-only calls to the configured *arr apps:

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
