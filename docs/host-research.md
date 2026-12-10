# Host research: file-host reachability from a residential connection (2026-12-10)

Measured once from a residential connection (not a VPN or datacenter IP), the same kind of network the
reference deployment uses. Trust this over memory and update it when you learn more. Key facts:

- On Debian trixie the `7zip` package installs `7z` (no `7zz`). RAR5 needs `7zip-rar` (non-free) or `unrar`
  (non-free). Enable the components with
  `sed -i 's/^Components: main$/Components: main contrib non-free non-free-firmware/' /etc/apt/sources.list.d/debian.sources`.
- No small public MediaFire sample was found during the first probe; the ones in `tests/live/sample-links.json`
  were found and verified later (M2).

Setup: a throwaway `python:3.13-slim` container (Debian 13 trixie) on a Docker default bridge, egress through a residential line (checked, not a VPN).
Tool versions: megatools 1.11.5-1, 7zip 25.01+dfsg-1~deb13u2 (+ 7zip-rar 25.00+ds-1+deb13u1), unrar 1:7.1.8-1 (UNRAR 7.12), curl 8.14.1, gdown 6.5.2, yt-dlp 2026.12.06, httpx 0.29.0.
All downloads went to a scratch dir, with ranged GETs for anything large. No secrets were recorded (the gofile guest token is redacted).

## Verdict table

| Host | Verdict | Method / tool |
|---|---|---|
| MediaFire | WORKS | public JSON API for listing; file page scrape for direct URL; ranged GET |
| Google Drive (file, small) | WORKS | `gdown` or raw `drive.usercontent.google.com/download?id=..&export=download&confirm=t` |
| Google Drive (folder) | WORKS | `gdown --json <folder>` or `gdown.download_folder(skip_download=True)` |
| Google Drive (big file) | FLAKY from a residential IP | big public test file returned "Quota exceeded" HTML (HTTP 200) on 1st MB, 206 on small probes |
| MEGA file + folder | WORKS | `megadl` (megatools 1.11.5), no account |
| pixeldrain | WORKS | `/api/file/<id>/info`, `/api/file/<id>?download` (Range ok) |
| Dropbox (dl=1) | WORKS | plain curl/httpx UA only; two redirects; Range ok |
| OneDrive (personal) | WORKS (M2 update) | guest token from `api-badgerp.svc.ms`, then `my.microsoftpersonalcontent.com/_api/v2.0/shares/u!<b64>/driveitem` (see §5) |
| 1fichier | WORKS WITH WAIT (M2 update) | GET page, wait `ct` (60 s), POST `dl_no_ssl=on` -> one-time direct link; then a 60 min per-IP cooldown |
| gofile | BLOCKED for guest API | guest token OK; `/contents/<id>` -> `error-notPremium` (HTTP 401) |
| yt-dlp | WORKS (archive.org) | `--simulate` OK; extractors for mediafire/pixeldrain/mega/gofile absent or removed |
| Archives | WORKS | `7zip` + `7zip-rar` (non-free) or `unrar` (non-free) |
| E2E candidates | FOUND | Radarr: Big Buck Bunny tmdb 10378; Sonarr: Superman (1941) tvdb 102621 |

## 1. MediaFire - WORKS

Listing (a public folder, key `<folder_key>`):
```
curl -s 'https://www.mediafire.com/api/1.5/folder/get_content.php?folder_key=<folder_key>&content_type=files&response_format=json&chunk=1&chunk_size=100'
-> HTTP/2 200 application/json; result=Success, more_chunks=no, chunk_number=1, files array
content_type=folders -> Success, 0 folders
```
Per file fields: quickkey, filename, size (string), hash (64 hex chars = SHA-256), created, mimetype, privacy=public, permissions. Chunking: `more_chunks` = "yes"/"no" plus `chunk` param (not exercised beyond chunk 1 in the first probe).

Direct URL: `curl -A <browser UA> https://www.mediafire.com/file/<quickkey>` -> HTTP/2 200 text/html, server cloudflare, 317 KB. Download link: `https://download1334.mediafire.com/<175-char token>/<quickkey>/<urlencoded filename>` found with regex `https?://download[0-9]*\.mediafire\.com/[^"' ]+` (anchor `id="downloadButton"`). Default curl UA also returned the link (page 200, 1 match).
No `data-scrambled-url` in this page version. Word "captcha" appears in page markup (2x) but no captcha/"dangerous file" interstitial was served for this video file.

Ranged GET on direct URL:
```
Range: bytes=0-1048575 -> HTTP/1.1 206, server bd-0.1.32, content-type video/mp4, accept-ranges: bytes,
 content-range: bytes 0-1048575/<size>, content-length 1048576,
 content-disposition: attachment; filename="<name>.mp4", cache-control: no-store
HEAD (no range) -> 200, content-length <size>, accept-ranges: bytes
Reuse after 60 s (bytes=1048576-1049599) -> 206, 1024 bytes
```
Each page fetch gives a DIFFERENT token URL (not cached). Expiry beyond 60 s not measured; resolve the link right before downloading and re-resolve on 403/410.

## 2. Google Drive

Public ids come from gdown's README/tests.
- Small file `0B9P1L--7Wd2vU3VUVlFnbTgtS2c` (spam.txt, 5 B): `gdown "https://drive.google.com/uc?id=..." -O f` -> OK (5 B). Raw: `https://drive.usercontent.google.com/download?id=..&export=download&confirm=t` with `Range: bytes=0-1023` -> 206, `content-disposition: attachment; filename="spam.txt"`, `content-range: bytes 0-4/5`.
- Old endpoint `drive.google.com/uc?export=download&id=` -> HTTP 303 to drive.usercontent.google.com (curl without -L stops there).
- Folder `15uNXeRBIhVvZJIhL4yTw4IsStMhUaaxl`: `gdown --folder <url> -O dir` downloaded 80 tiny files before the probe was stopped (32 KB). Listing only: `gdown --json <folder-url>` (beta flag) -> JSON array of `{url, path}`, 332 entries; Python: `gdown.download_folder(url=..., skip_download=True, quiet=True)` -> list of `GoogleDriveFileToDownload(id, path, local_path)`. There is NO `--skip-download` CLI flag in gdown 6.5.2 (argparse error). `remaining_ok` kwarg does not exist in this version.
- Big file `1l_5RK28JRL19wpT22B-DY9We3TVXnnQQ` (fcn8s_from_caffe.npz, 498,881,336 B):
  - Without `confirm=t`: HTTP 200 text/html titled "Google Drive - Virus scan warning", form fields id/export/confirm=t/uuid, action `https://drive.usercontent.google.com/download`.
  - With `confirm=t` and `Range: bytes=0-0`: 206, `accept-ranges: bytes`, `content-range: bytes 0-0/498881336`, filename in content-disposition.
  - With `Range: bytes=0-1048575`: sometimes 206 (also 0-1023 OK), but repeated tries returned HTTP 200 with 2040 B HTML "Quota exceeded - Too many users have viewed or downloaded this file recently ... may take up to 24 hours" (with `server: UploadServer`, `x-guploader-uploadid`). `bytes=1048576-2097151` returned the same quota page. httpx flow reproduced it (200 text/html, 2040 B), the 1-byte probe gave 206.
  - gdown on this file prints "Too many users have viewed or downloaded this file recently... but Gdown can't. Please check connections and permissions." (quota error, exit non-zero).
  - Lesson: detect quota/interstitial by `content-type: text/html` on a download response, not by status code (status is 200 even for ranged requests).
  - A third gdown id (`0B_NiLAzvehC9R2stRmQyM3ZiVjQ`, `0B9P1L--7Wd2vNm9zMTJWOGxobkU`) returned HTTP 302 on raw probe (not followed; likely needs login/gone) - unused.
  - gdown speed flag syntax: `--speed 2MB` (not bytes).

## 3. MEGA - WORKS (file + folder, anonymous)

Third-party links found by GitHub code search (could vanish): see sample-links.json.
```
megatools dl --ignore-config-file --no-progress --print-names --path /tmp/mg1 'https://mega.nz/file/2wAmAbBA#g1Hr...'
-> prints "MDCAT 2017 Reconduct.pdf", rc=0, file 1,458,626 B
megatools dl ... 'https://mega.nz/folder/D1wjTIbB#vLzTnfKrN4IXpA7KO_dbpg'   # folder
-> downloads all 5 PDFs flat into --path (names printed with --print-names), rc=0
```
Folder links work the same as file links; subfolders are recreated under --path (a nested folder `sW9mHbIS` created googletest/, w64devkit/ dirs).
Flags in 1.11.5: `--path`, `--no-progress`, `--print-names`, `--choose-files` (interactive), `--disable-resume`, `--limit-speed KiB/s`, `--proxy`, `--netif`, `--ignore-config-file`, `--no-ask-password`, `--debug`. Use `megatools dl` (the `megadl` command exists too).
Progress format (stderr, CR-separated, contains a non-ASCII NBSP before KiB):
```
ECAT Past Paper 2012.pdf: 0.00% - 0 bytes of 422.3 KiB
ECAT Past Paper 2012.pdf: 10.72% - 45.2 KiB (46336 bytes) of 422.3 KiB (45.1 KiB/s)
Downloaded ECAT Past Paper 2012.pdf
```
Parse `name: P% - ...` per line, or use `--no-progress --print-names` and poll file sizes (partial file is `.megatmp.<handle>` in --path; replaced by the real name on completion).
`megatools ls` on a public link needs an account (asks for username), so there is no public listing via megatools; folder contents are only known after download starts. For listing use the MEGA API directly (not tested).
Errors seen:
- Dead folder: `ERROR: Can't open folder '<url>': API call 'f' failed: Server returned error ENOENT` (rc=1)
- Dead file: `ERROR: Download failed for '<url>': API call 'g' failed: Server returned error ENOENT` (rc=1)
- Wrong key: `ERROR: Download failed for '<url>': Invalid key` (rc=1)
- Existing file: `ERROR: File already exists at /path/name` (rc=1; megatools won't overwrite, so use a clean dir per job)
- Invalid text: `WARNING: Skipping invalid Mega download link: download.txt` (rc=0!)
- Timeouts leave `.megatmp.*` files.
Quota exceeded: NOT triggered. From the megatools binary strings: `Server returned %ld (over quota)`, `Server returned error EOVERQUOTA`, `ETOOMANYCONNECTIONS`, `EAGAIN`, `EBLOCKED`. Expect `ERROR: Download failed for '<url>': ... Server returned 509 (over quota)` or `... EOVERQUOTA`; MEGA SDK: API_EOVERQUOTA = -17, plus HTTP 509 from the download server. Match on `over quota|EOVERQUOTA` (case-insensitive) and back off (anonymous IP limit resets after a few hours).

## 4. pixeldrain - WORKS
```
GET https://pixeldrain.com/api/file/4m3c84ht/info -> {"success":true,"name":"Xray-Linux.7z","size":30478890,"mime_type":"application/x-7z-compressed","hash_sha256":"fea0f5...","can_download":true,...}
GET https://pixeldrain.com/api/file/QfmACJAG?download  Range: bytes=0-1048575
 -> 206, accept-ranges: bytes, content-range: bytes 0-1048575/682958831, content-disposition: attachment; filename=pixelization_checkpoints.7z,
    cache-control: public, max-age=31536000, x-ratelimit-limit: 6000, x-ratelimit-remaining: 5997, x-ratelimit-reset: <epoch>
 first bytes 37 7a bc af 27 1c = 7z magic. HEAD works (200, content-length). Mid-file range 206.
Missing id: info -> {"success":false,...}; /api/list/<bad> -> 404 {"success":false,"value":"not_found"}
```
Info JSON has `sha256` so integrity can be checked. Pixeldrain applies per-file download-bandwidth limits to guests ("downloads"/"bandwidth_used" counters); not hit here. List API: `/api/list/<id>` (not tested with a live list).

## 5. Dropbox / OneDrive
Dropbox: `https://www.dropbox.com/scl/fi/<id>/<name>?rlkey=..&dl=1` with curl/httpx default UA, `Range: bytes=0-1023`, `-L`:
`302 -> https://uc...dl.dropboxusercontent.com/... -> (302 /cd/0/inline2/...) -> 206`, `accept-ranges: bytes`, `content-range: bytes 0-1023/65696958`, `content-type: application/binary`, `content-disposition: attachment; filename=unspecified` (name must come from the URL path). With a browser User-Agent, the same URL returns the 245 KB HTML viewer (200) - do NOT send a browser UA. Legacy `/s/<id>/<name>?dl=1` redirects (302) to the new `/scl/fi/...` form. Dead link (`/scl/fi/zzzz...`) returns HTTP 200 text/html (no 404), so check content-type. 3 of 3 GitHub sample links worked after the redirect chain (including a 6.4 GB file, ranged only); `rlkey` must be kept. A fake id returned HTML 200.
OneDrive: 1drv.ms links 301 to onedrive.live.com (redirect ok); `api.onedrive.com/v1.0/shares/u!<b64>/root/content` returned 403 "sharing link no longer exists" for one and 401 unauthenticated for two. No working public sample found -> NOT TESTED / unverified.

## 6. 1fichier and gofile
1fichier (6 GitHub ids tried; 4 = 404 deleted, 2 alive):
- GET `https://1fichier.com/?owilwri8303p58o3x72u` -> 200, "Free download in ... " page with form `f1` (method post, fields `dl_no_ssl`, `dlinline`), JS countdown `var ct = 60`, no captcha markup (no g-recaptcha/hcaptcha/turnstile strings found).
- POST `dl_no_ssl=on&adz=1` with cookie jar immediately (no wait) -> 200, 8.4 KB page: "You're downloading as a guest, with limited speed, ads and waiting time" + "Start your download" button, no direct link yet. The real flow needs the 60 s wait then a second POST; not completed (the spec limits effort). Verdict: free flow is possible with a wait timer; there may be a per-IP cooldown that was not tested. Premium/API key would be more reliable.
gofile: `POST https://api.gofile.io/accounts` -> 200 `{"status":"ok","data":{"tier":"guest","token":..}}` (guest account creation works from this IP). `GET /contents/<id>` with `Authorization: Bearer <token>` -> HTTP 401 `{"status":"error-notPremium"}` for 5 different public folder ids; with no token -> 401 `error-token`. The site now uses an obfuscated `/js/wt.obf.js` (website token) - not reverse engineered. Verdict: guest API listing blocked. yt-dlp's gofile extractor is no help: it was removed ("no longer supported since it has been determined to be primarily used for piracy").

## 7. yt-dlp
`yt-dlp --version` 2026.12.06. `yt-dlp --simulate --print ... https://archive.org/details/Popeye_forPresident` -> `Popeye_forPresident | Popeye for President | ogv | 26138707 | 370.2`. Item `SupermanTheMechanicalMonsters1941` as `--flat-playlist` -> 1 entry. Extractors present: archive.org, Dropbox, GoogleDrive(+Folder), SharePoint; none for mediafire/pixeldrain/mega/1fichier; gofile removed.

## 8. Archives (trixie, python:3.13-slim)
```
apt: sources only have `Components: main`. Enable: sed -i 's/^Components: main$/Components: main contrib non-free non-free-firmware/' /etc/apt/sources.list.d/debian.sources
7zip 25.01+dfsg (main): binary is /usr/bin/7z (also 7za, 7zr); there is NO `7zz`.
 `7z i` lists Rar + Rar5 as FORMATS, but without the codec: "ERROR: Unsupported Method" on compressed RAR5 (it only listed/extracted stored data).
7zip-rar 25.00+ds-1+deb13u1 (non-free): /usr/lib/7zip/Codecs/Rar.so; adds codecs Rar1/2/3/5.
 With it: RAR5 plain, -p (content pw), -hp (header pw), multi-part (multi5.part1.rar, 3 parts, -hp) all "Everything is Ok".
unrar 1:7.1.8-1 (non-free, UNRAR 7.12): `unrar x -y -pSECRET -idq multi5.part1.rar out/` rc=0 extracted both files; wrong password -> "Incorrect password for multi5.part1.rar", rc=11.
rar 2:7.11-1 (non-free) was only installed to build test archives; not needed in the app.
unrar-free 1:0.3.1-1 is in `main` (not tested; known to lack RAR5/rar5-encryption support historically - unverified).
```
Recommended: `apt-get install -y --no-install-recommends megatools 7zip 7zip-rar curl ca-certificates` (+ `unrar` as fallback) with non-free enabled. Exit codes: unrar 11 = bad password, 10 = cannot open.

## 9. E2E candidates
(a) Big Buck Bunny: `https://download.blender.org/peach/bigbuckbunny_movies/` (directory listing HTTP 200). Bare .mp4/.mov URLs are 404; the files are zips. `BigBuckBunny_320x180.mp4.zip` -> HEAD 200, content-length 64,657,225, accept-ranges: bytes, application/zip; range 0-1MB -> 206 (starts with `PK\x03\x04`). Also `BigBuckBunny_640x360.m4v.zip` (121,284,117). Radarr `movie/lookup?term=Big Buck Bunny` -> `Big Buck Bunny` 2008, tmdbId **10378**, imdb tt1254207, runtime 8, status released (second hit tmdb 1627969 is a junk entry). `term=tmdb:10378` also works. Needs unzip step (7z handles .zip).
(b) archive.org: item `SupermanTheMechanicalMonsters1941` -> files: `Superman - The Mechanical Monsters (1941).mp4` (h.264, 63,838,741 B), `.MP4` (MPEG4, 48,632,976 B), `.ogv` (45,869,031 B). `https://archive.org/download/<item>/<file>` -> 302 to mirror, range 206, accept-ranges bytes. Sonarr `series/lookup?term=Superman 1941` -> first hit **Superman (1941)** tvdbId **102621**, imdb tt0034247, NBC, runtime 8, ended ("seventeen" animated shorts). Also found `Fleischer Studios Cartoons` tvdb 280234. Mechanical Monsters is S01E?? of tvdb 102621 (episode numbering must be checked in Sonarr before the import test: not verified). License: the archive.org item has no licenseurl; Fleischer Superman is generally treated as public domain in the US (not legally verified).

## M2 implementation notes (2026-12-10)

What the plugins in `src/ferryarr/hosts/` actually do, and what was learned while building them. All probes from
a residential connection.

**MediaFire** (`mediafire.py`)
- `file/get_info.php?quick_key=` gives name, size and sha256; an unknown key answers
  `{"result":"Error","error":110,"message":"Unknown or Invalid QuickKey"}`, an unknown folder error 112, a missing
  parameter 111, invalid parameters 129.
- `folder/get_content.php` never goes below `chunk_size=100`. Pagination verified on a 162-file folder: chunk 1 has
  100 files with `more_chunks=yes`, chunk 2 has 62 with `no`; asking past the end returns an empty list. Folder
  entries already carry `quickkey`, `hash` (sha256), `filename`, `size`, `privacy` and `password_protected`.
- A deleted file's page `/file/<qk>` answers 302 to `error.php?errno=320`, a 404 page "Invalid or Deleted File".
- Every normal file page contains the words "captcha" and "passwordPrompt" in its CSS: interstitials are only
  looked for when the page has no `downloadButton` link.
- The download server answers HTTP 400 (not 416) to a Range starting past the end of the file.
- Public samples: MediaFire's own press-kit file and its "iOS Update Press Photos" folder (13 files, 4 subfolders).

**Google Drive** (`gdrive.py`, native, no gdown)
- `HEAD drive.usercontent.google.com/download?id=..&export=download&confirm=t` gives name, Content-Length and
  `accept-ranges: bytes`, even for the 476 MB file, without an interstitial. Without `confirm=t` the big file's HEAD is
  `text/html` with length 0.
- The virus-scan form has hidden inputs `id`, `export`, `confirm=t` and `uuid` (no `at`) and posts to
  `drive.usercontent.google.com/download`. The plugin keeps the fields and resubmits once if a download hits it.
- Missing id: 404 `text/html`. A Google Doc id on usercontent: 404. A private file: 302 to `accounts.google.com`.
  A 0-byte file answers `Range: bytes=0-0` with 416 `text/html`, hence HEAD probes instead of ranged GETs.
- Folders: `drive/folders/<id>` embeds only the first 50 children (`_DRIVE_ivd`). `embeddedfolderview?id=<id>` lists
  every entry (verified 100 of 100) but has no sizes; sizes come from HEAD probes (8 at a time, folders up to 200 files).
- The quota page did not reproduce on this day (two 1 MB ranges of the big file returned 206).

**MEGA** (`mega.py`): listing is native (public API `a:"g"` / `a:"f"` with `?n=`, decrypted with `cryptography`),
downloads go through megatools.
- megatools 1.11.5 accepts the per-node link `/folder/<h>#<k>/file/<node>` and downloads only that file, so folder
  files need no native downloader. Rerunning in the same `--path` resumes `.megatmp.<node>`; progress restarts at
  "0 bytes of <remaining>". Progress lines end with ESC[0K and a carriage return.
- A wrong key prints `WARNING: Skipping invalid Mega download link` and exits 0, so the output is checked, not only
  the exit code. A dead folder: `ERROR: Can't open folder …: API call 'f' failed: … ENOENT` (rc 1).
- The API answers `[-9]` for a missing file and a bare `-9` for a missing folder. Folder node keys are
  `<h>:<b64>` and unwrap with AES-ECB under the folder key.
- The sample folder totals 17,159,008 bytes (the earlier note said 17,158,008).
- Quota: still not triggered; `over quota|EOVERQUOTA|509` and API -17/-4 map to a wait of 30 min by default.

**pixeldrain** (`pixeldrain.py`)
- `/api/list/<id>` returns `{success, id, title, file_count, files:[{id, name, size, hash_sha256, availability,
  can_download, …}]}`; a missing list answers 404 `{"success":false,"value":"not_found"}`.
- A ranged download answers 206 with `Content-Disposition: attachment` and `X-Ratelimit-*` (reset is an epoch time).

**Dropbox** (`dropbox.py`)
- The User-Agent `ferryarr/1` gets the file (302 to `uc….dl.dropboxusercontent.com`, then 206). This time
  Content-Disposition carried the real filename (earlier probes saw `unspecified`; the plugin takes the URL name).
- A dead `scl/fi` link answers 200 `text/html` "Dropbox - Invalid Link".
- Folder links (`/scl/fo/…?dl=1`) serve the whole folder as one zip (Content-Length known, Range ignored).

**OneDrive** (`onedrive.py`): the anonymous `api.onedrive.com/v1.0/shares/u!…` route is dead (401
`unauthenticated` for all 20 links tried). What works is the guest token the OneDrive web app uses:
`POST https://api-badgerp.svc.ms/v1.0/token` (the web app's public app id), then
`GET https://my.microsoftpersonalcontent.com/_api/v2.0/shares/u!<b64url>/driveitem` with
`Authorization: Badger <token>` and `Prefer: autoredeem` → name, size, `file.hashes.sha256Hash` and a pre-authenticated
`@content.downloadUrl` (Range ok). Folders list via `/driveitem/children`; subfolders of a shared folder are 403 as a
guest (shown offline: paste the subfolder's own link). Undocumented, so its sample is `required: false`.

**1fichier** (`onefichier.py`): the free flow completes. The page gives the name (`tier-name`), a rounded size and
`var ct = 60`; after 60 s, `POST dl_no_ssl=on` with the same cookies returns a one-time direct link
(`http://c-1.1fichier.com/c<n>`, 206, Range, exact size). Straight after, the page shows `var ct = 60*60` "You must
wait 60 minutes", mapped to a 60 min quota wait. No captcha markup was seen. An API key (`api.1fichier.com`) skips the
wait. No small public sample exists (the known ids are 44 GB), so there is no live sample.

**gofile** (`gofile.py`): still guest-blocked (`/contents/<id>` 401 `error-notPremium` with a guest token, also with
the old website token; the current one comes from an obfuscated `/js/wt.obf.js`). Links resolve to "needs account"
unless a premium account token is stored in the host settings.

**yt-dlp** (`ytdlp.py`): plain direct URLs (`.zip`, `.mp4`, GitHub release assets, archive.org `/download/` files)
only match the `Generic` extractor and are left to the HTTP plugin. gofile is only claimed by `KnownPiracy` (skipped).
MEGA, MediaFire, pixeldrain, 1fichier and OneDrive have no extractor. Downloads use `-f b` (one file, no ffmpeg).

**Archives**
- `rar` 7.x can no longer create RAR4 (`-ma4` is gone), so old-style `.rNN` volumes can't be built for tests; their
  grouping is unit-tested by name.
- rar 7 writes compression method `v6` even with `-ma5`; with `-md4m` the test archive still extracts with 7-Zip 23
  (Ubuntu 24.04 `7zip-rar`), 7-Zip 25 (trixie `7zip-rar`) and unrar 7. Without `7zip-rar`, 7-Zip reports
  `Unsupported Method` on compressed RAR5: the extractor then falls back to `unrar`.
- 7-Zip prompts for a password on encrypted archives unless `-p` is passed: an empty `-p` means "no password".
  Wrong password: `Cannot open encrypted archive. Wrong password?` (rc 2).
- Homebrew's `sevenzip` (`7zz`) has no RAR codec.

## Not verified / blockers
- MediaFire: how long a direct URL stays valid (only 60 s reuse tested); chunk>1 pagination; behaviour for archives flagged as dangerous (no sample).
- Google Drive: a stable >100 MB public file (the only one found was quota-limited at test time); 24 h quota duration is quoted from Google's page.
- MEGA: real over-quota error (not triggered; derived from binary strings/SDK).
- OneDrive business (SharePoint) links: no sample; anonymous `?download=1` is untested. Gofile: guest listing blocked.
  1fichier: per-IP cooldown length beyond the first 60 min not measured.
- Radarr/Sonarr: Sonarr episode id mapping for the Superman short not checked.
