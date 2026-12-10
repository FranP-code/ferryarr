# ferryarr

A self-hosted direct-download manager for the *arr stack, in the spirit of JDownloader. You paste links
from file hosts (MEGA, MediaFire, Google Drive, pixeldrain, plain HTTP and more). ferryarr downloads and
extracts them, then hands the files to Radarr, Sonarr or Lidarr through their manual-import API,
assigned to the movie, series or album you picked. The *arr app renames, moves and records the files as
usual.

It exists because some releases, dubbed ones such as Spanish (Latino) in particular, are often only on
file hosts, so the *arr apps can't grab them on their own.

## Features

- **Link grabber.** Paste any text. Every URL in it is found, deduplicated, matched to a host plugin and
  checked online before anything downloads. Folder links expand to their files. Untick what you don't
  want (samples, extras) before you start.
- **Host plugins** for MEGA, MediaFire, Google Drive, pixeldrain, Dropbox, OneDrive, 1fichier, gofile,
  plain HTTP(S) and anything yt-dlp supports. Quota and "try again later" errors wait and retry on their
  own. See [Supported hosts](#supported-hosts).
- **A queue like JDownloader's.** Global and per-host concurrency, a speed limit, priorities with drag to
  reorder, and pause/resume per file, per package or for everything. Downloads resume after a restart
  (HTTP Range where the host supports it).
- **Archives.** zip, 7z, rar, rar5 and multi-part sets are extracted once a package is complete. ferryarr
  tries the package passwords, then the global password list, extracts nested archives once and deletes
  the archives afterwards (optional).
- **Radarr, Sonarr and Lidarr import.** Pick the target when you add the links, or later. ferryarr asks
  the *arr to scan the package folder, forces the language you chose (default **Spanish (Latino)**),
  matches episodes or tracks, and imports with the *arr's `ManualImport` command. It never triggers an
  *arr search. Adding a movie, series or artist always has search turned off.
- **Needs review.** When something doesn't match (a file without an episode, a movie that already has a
  file), the package waits in review. There you fix the episode, track, language or quality per file, or
  exclude files, then import.
- **Notifications** through [Apprise](https://github.com/caronc/apprise-api): finished, failed, needs
  review, or waiting on a host quota for more than an hour. One notification per package and state.
- **Auth.** `none` (for setups behind a reverse proxy with its own login), `basic` or `form` (a login
  page with a session cookie), plus an API key for scripts and tools (`X-Api-Key`).
- **Send links from anywhere.** `/add?links=…` opens the Add page pre-filled. A bookmarklet on the
  Settings page and share-sheet shortcuts for iOS and Android use it.
- **Backups.** A daily SQLite backup to `/config/backups/` (the last 7 are kept), plus `ferryarr backup`
  and `ferryarr restore <file>`.
- **Selftest.** `ferryarr selftest --json` checks the tools, the download folder, sample downloads from
  every host, archive extraction and read-only calls to your *arr apps.
- **Arr-style web UI.** Dark by default, with a light theme. It works down to phone width and updates
  live.

## Screenshots

These come from the end-to-end test run against real Radarr and Sonarr (`web/e2e/04-pages.spec.ts`).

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

## Quick start

Try it with `docker run`:

```sh
docker run -d --name ferryarr -p 8484:8484 \
  -e FERRYARR_DOWNLOAD_DIR=/data/downloads/ferryarr \
  -v "$PWD/ferryarr-config:/config" \
  -v "$PWD/media:/data" \
  ghcr.io/franp-code/ferryarr:latest
```

Open `http://<host>:8484`, go to **Add**, paste your links, check them and start. Set up your *arr
connections in **Settings** (or with env vars, below).

### In an *arr compose stack

For imports, ferryarr runs as one more service in the stack and must see the **same media mount**
(`/data`) as Radarr, Sonarr and Lidarr, at the same path. The download folder then sits on the same
filesystem as the library, and an import is an instant rename instead of a copy.

```yaml
services:
  ferryarr:
    image: ghcr.io/franp-code/ferryarr:0.5.0   # pin a version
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
      # optional
      # - FERRYARR_AUTH=form
      # - FERRYARR_AUTH_USERNAME=admin
      # - FERRYARR_AUTH_PASSWORD=${FERRYARR_PASSWORD}
      # - FERRYARR_APPRISE_URL=http://apprise:8000
      # - FERRYARR_APPRISE_KEY=ferryarr
    ports: ["8484:8484"]
    volumes:
      - ${INSTALL_DIRECTORY}/config/ferryarr:/config
      - ${MEDIA_DIRECTORY}:/data
    restart: unless-stopped
```

The paths follow the common single-`/data` layout (TRaSH guides, YAMS). If your *arr apps see the
download folder under another path, set `FERRYARR_ARR_PATH_MAP=/local/prefix:/arr/prefix`.

Check a deployment with the built-in selftest:

```sh
docker exec ferryarr ferryarr selftest --json
```

It prints one JSON line, `{ok, checks: [{name, ok, detail, seconds, required}]}`, and exits non-zero
when a required check failed. It only makes GET requests to your *arr apps.

## Configuration

Everything is configured with `FERRYARR_*` environment variables, each with a default. Settings you can
also change in the web UI are stored in the database. When the env var is set, it wins and the UI shows
the field as locked. [`docs/configuration.md`](docs/configuration.md) lists every variable.

The ones you most likely want:

| Variable | Default | What |
|---|---|---|
| `FERRYARR_DOWNLOAD_DIR` | `/data/downloads/ferryarr` | Where packages are downloaded. Put it on the media mount. |
| `FERRYARR_RADARR_URL` / `_API_KEY` (and `SONARR`, `LIDARR`) | *(empty)* | *arr connections. Can also be set in Settings. |
| `FERRYARR_DEFAULT_LANGUAGE` | `Spanish (Latino)` | Language forced on import, matched by name. |
| `FERRYARR_AUTH` | `none` | `none`, `basic` or `form`. `basic` and `form` need `FERRYARR_AUTH_USERNAME` and `FERRYARR_AUTH_PASSWORD`. |
| `FERRYARR_API_KEY` | *(generated)* | API key for scripts. Generated on first start; shown and regenerated in Settings. |
| `FERRYARR_APPRISE_URL` / `_KEY` | *(empty)* | Apprise API server and config key for notifications (posts to `<url>/notify/<key>`). |

## Supported hosts

| Host | Files | Folders | Resume | Notes |
|---|---|---|---|---|
| Plain HTTP(S) | yes | - | yes | Name from Content-Disposition or the URL. Private and local addresses are refused unless `FERRYARR_ALLOW_PRIVATE_URLS=true`. |
| MediaFire | yes | yes (subfolders) | yes | sha256 checked. Folder downloads run one at a time by default. |
| Google Drive | yes | yes (subfolders) | yes | Handles the large-file "virus scan" step. "Quota exceeded" waits and retries. |
| MEGA | yes | yes (subfolders) | yes | Downloads with megatools. Transfer-quota errors wait and retry automatically. Optional account for a higher quota. |
| pixeldrain | yes | lists | yes | sha256 checked. Optional API key. |
| Dropbox | shared links | as one zip | yes (files) | Folders download as one zip, which is then extracted. |
| OneDrive (personal) | yes | yes (top level) | yes | Best effort: uses OneDrive's guest web API. sha256 checked when published. |
| 1fichier | yes | - | yes | Free downloads wait for the 60 s timer, then a 60 min cooldown per IP. Optional API key. |
| gofile | needs account | needs account | yes | Guests can't list folders: store a premium account token in the host settings. |
| Anything [yt-dlp](https://github.com/yt-dlp/yt-dlp) supports | yes | playlists | - | Only for URLs no other plugin handles. |

Hosts that need a captcha or an account show a clear "unsupported: captcha" / "needs account" state
instead of hanging. [`docs/host-research.md`](docs/host-research.md) records how each host was verified.
Want another host? See [CONTRIBUTING.md](CONTRIBUTING.md#adding-a-host-plugin) or open a host request.

## Importing into Radarr, Sonarr and Lidarr

1. On **Add**, pick a target: search your library, or look up something new and add it (monitored, with
   search off).
2. When the package is downloaded and extracted, ferryarr asks the *arr to scan the package folder
   (`GET /manualimport?folder=…`). It keeps the media files, drops samples and extras, and sets the
   language and the parsed quality on each file.
3. If every file has a match, it imports right away (setting `FERRYARR_AUTO_IMPORT`). Otherwise the
   package goes to **Needs review**.
4. After the import, ferryarr confirms each file through the *arr's history and deletes the package
   folder.

[`docs/arr-import.md`](docs/arr-import.md) has the details and the behaviour verified against the real
apps.

## Send links from your phone or browser

Every way below opens `<your ferryarr>/add?links=<urlencoded links>`. The Add page fills in the links and
checks them. You pick the target and start. If auth is on, you log in first.

### Bookmarklet

**Settings** shows a bookmarklet built for your ferryarr's address. Drag it to the bookmarks bar. On a
file-host page, click it, and ferryarr opens in a new tab with that page's URL.

### iOS (Shortcuts)

1. In **Shortcuts**, create a new shortcut and turn on **Show in Share Sheet** (accepts URLs and text).
2. Add **Get URLs from Input** (from Shortcut Input).
3. Add **Combine Text** with **New Lines**.
4. Add **URL Encode**.
5. Add **Text**: `https://ferryarr.example/add?links=` followed by the **URL Encoded Text** variable.
6. Add **Open URLs**.

Now **Share → ferryarr** in Safari, or on any link, sends it to ferryarr.

### Android

Use an app that adds a custom target to the share sheet and opens a URL, for example
[HTTP Shortcuts](https://http-shortcuts.rmy.ch/):

1. Create a shortcut of type **Browser Shortcut**.
2. Set its URL to `https://ferryarr.example/add?links={shared_text}`, using the app's variable for the
   shared text (it URL-encodes the value).
3. Enable **Show in Share menu** for that shortcut.

Sharing a link to that shortcut opens ferryarr's Add page with it.

### API

Scripts and tools use the API key (Settings → API key, or `FERRYARR_API_KEY`), sent as `X-Api-Key` or as
`?apikey=`:

```sh
curl -fsS -H "X-Api-Key: $FERRYARR_API_KEY" -H "Content-Type: application/json" \
  https://ferryarr.example/api/v1/packages \
  -d '{"name": "Some package", "links": ["https://www.mediafire.com/file/…"]}'
```

The interactive API docs are at `/api/docs`.

## Backups

ferryarr makes an online SQLite backup every day to `/config/backups/ferryarr-<date>.db` and keeps the
last 7. You can also run one by hand, and restore one while the server is stopped:

```sh
docker exec ferryarr ferryarr backup
docker stop ferryarr
docker run --rm -v ${INSTALL_DIRECTORY}/config/ferryarr:/config ghcr.io/franp-code/ferryarr:0.5.0 \
  ferryarr restore /config/backups/ferryarr-2026-12-11.db
docker start ferryarr
```

`restore` refuses to run while the server is running.

## FAQ

**Can I run ferryarr behind my VPN (gluetun)?**
Don't put it in a VPN container's network namespace (`network_mode: service:gluetun`). Many file hosts
block VPN and datacenter IPs, or give them much smaller quotas. ferryarr is meant to use the host's normal
network.

**Why not torrents or usenet?**
Radarr, Sonarr and Lidarr already handle those through their download clients. ferryarr is for content
that only exists on file hosts, such as many dubbed releases. It doesn't search for anything: you bring
the links.

**Radarr replaced my movie file. Why?**
Radarr keeps one file per movie. Importing a second file for the same movie replaces the first, even
when Radarr calls it "not an upgrade". So when the movie already has a file, ferryarr stops at **Needs
review** and only imports after you confirm the replacement.

**Which language do imported files get?**
The package's language, which defaults to `Spanish (Latino)` (`FERRYARR_DEFAULT_LANGUAGE`, or Settings).
You can change it per package on Add and per file in review. It's matched by name against the *arr's own
language list, so use the name exactly as Radarr, Sonarr or Lidarr show it.

**Where are my files?**
While downloading, in `<FERRYARR_DOWNLOAD_DIR>/<package id>-<name>/`. After a successful import, the *arr
moved them into your library and ferryarr deleted the package folder. Packages without a target stay in
the download folder. History shows where each imported file went.

**Do I need auth behind a reverse proxy?**
`FERRYARR_AUTH=none` (the default) is fine when the reverse proxy already requires a login (Authelia,
Authentik, basic auth at the proxy). Otherwise use `basic` or `form`. `/healthz` always stays open for
health checks, and the API key always works for scripts. Serving under a sub-path works with
`FERRYARR_URL_BASE=/ferryarr`.

**Does ferryarr touch my *arr settings?**
It adds movies, series or artists only when you ask (always without a search), and imports files.
`ferryarr selftest` only reads.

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

- [CONTRIBUTING.md](CONTRIBUTING.md): rules, and how to add a host plugin.
- [docs/development.md](docs/development.md): layout, migrations, CI jobs and the live check.
- [docs/SPEC.md](docs/SPEC.md): the spec.
- [CHANGELOG.md](CHANGELOG.md): what changed in each release.

## License

[MIT](LICENSE)
