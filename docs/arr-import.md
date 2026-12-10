# *arr import (Radarr + Sonarr)

How a package with a target ends up in Radarr or Sonarr, and what was verified against the real apps
(Radarr 6.4.4 and Sonarr 4.0.20, linuxserver images). The recorded responses live in `tests/fixtures/arr/`.

## Targets

- `GET /api/v1/targets/{radarr|sonarr}/library?q=` searches the library (cached for 5 minutes;
  `refresh=true` reloads it). Each movie says whether it already has a file, with its quality and languages.
- `GET /api/v1/targets/{app}/lookup?term=` looks up something new (`/movie/lookup`, `/series/lookup`).
  `tmdb:<id>` and `tvdb:<id>` work. Items already in the library come back with their `id`.
- `GET /api/v1/targets/{app}/options` lists root folders, quality profiles, languages and qualities (from
  `/qualitydefinition`, in its order), with the defaults (per app first, see below).
- `POST /api/v1/targets/{app}` with `{tmdb_id}` (Radarr) or `{tvdb_id}` (Sonarr), and optionally
  `root_folder` and `quality_profile` (id or name), adds the item **monitored and without a search**:
  Radarr gets `addOptions: {searchForMovie: false, monitor: movieOnly}`, Sonarr
  `{searchForMissingEpisodes: false, searchForCutoffUnmetEpisodes: false, monitor: all}`. Without a root folder
  the per-app setting `DEFAULT_ROOT_FOLDERS[app]`, then `DEFAULT_ROOT_FOLDER`, is used, else the only root
  folder; without a profile, `DEFAULT_QUALITY_PROFILES[app]`, then `DEFAULT_QUALITY_PROFILE`, else the first one. Adding something that's already there returns it
  (`added: false`).
- A package gets its target on creation (`POST /api/v1/packages` with `target: {app, id}`) or later with
  `PUT /api/v1/packages/{id}/target` (`{"app": null}` clears it). The target can change until the import runs.
  The package keeps the target's poster and year (`target: {app, id, title, poster, year}`).

## The import flow

It starts when a package with a target is downloaded and extracted (or had nothing to extract).

1. **Scan.** `GET /api/v3/manualimport?folder=<package dir as the *arr sees it>&filterExistingFiles=false`.
   `FERRYARR_ARR_PATH_MAP` translates the path when the *arr mounts the download dir elsewhere.
2. **Build the list.** Video files only. Samples and extras are excluded by name (`sample`, `trailer`,
   `featurette`, extras folders, Plex suffixes like `-trailer`) and by size (under 10 % of the largest video
   and under 500 MiB). Every file gets the package language (option `language`, default
   `DEFAULT_LANGUAGE` = `Spanish (Latino)`), resolved by name through `GET /api/v3/language`. Radarr's id is
   37 and Sonarr's is 34, which is why ids are never hard-coded. An unknown name fails the import with a
   message that lists the names the *arr knows. The parsed quality is kept unless changed in review.
3. **Episodes (Sonarr).** The *arr's parse is used when it matched the target series. Otherwise ferryarr
   parses the name itself (`S01E02`, `S01E01-E03`, `1x02`, `Capitulo 12` / `Episodio 3` / `Cap 12`,
   `Temporada 2 Capitulo 3`, and a bare absolute number like `Show - 04`) and matches it against the series'
   episode list (absolute numbers through `absoluteEpisodeNumber`, else a single regular season).
4. **Decide.** Auto-import (setting `AUTO_IMPORT`, or the package option `auto_import`) runs when every
   included file is matched and nothing else blocks it. Otherwise the package goes to **Needs review**.
   Blockers include: a file without episodes, no video at all, two files for one episode, more than one
   video for a movie, and a movie that already has a file without the replacement confirmed.
5. **Import.** `POST /api/v3/command {name: ManualImport, importMode: move, files: [...]}` with the movie id,
   or the series and episode ids, plus the quality and the forced language per file. The command is polled
   (`GET /api/v3/command/{id}`) until it ends.
6. **Confirm.** Each file is confirmed through the *arr's history: a `downloadFolderImported` event whose
   `droppedPath` is our file and whose `fileId` still exists as a movie or episode file. The result is
   recorded per file (`imported_path`, or the error) and in the package history.
7. **Clean up.** Once every included file is imported, the package dir is deleted (setting
   `CLEANUP_AFTER_IMPORT`, package option `cleanup`). Excluded files go with it. After a failure nothing is
   deleted, and the import can be retried from review.

A restart while the command runs doesn't import twice. On start, a package left in `importing` with a
command id is confirmed through the *arr again.

## Review API

- `GET /api/v1/review` lists the packages in Needs review (and failed or partial imports).
- `GET /api/v1/packages/{id}/review` returns, per file: `path`, `relative_path`, `size`, `quality` /
  `quality_name`, `languages` (forced) and `parsed_languages`, `rejections`, `excluded` / `exclude_reason`,
  `parsed_movie` (Radarr) or `episodes` + `episode_source` (`arr`, `SxxEyy`, `1x02`, `Capitulo N`,
  `absolute`, `manual`), and after an import `state`, `imported_path` or `error`. It also returns `problems`
  (what blocks the import), `existing_file` + `needs_replace_confirmation` (Radarr), `series_episodes`
  (Sonarr, to pick from) and the `command` result.
- `PATCH /api/v1/packages/{id}/review` with `files: [{path, excluded?, episode_ids?, language?, quality?}]`
  and `replace_existing?`. Language and quality are names, resolved against the *arr. Manual edits survive a
  rescan.
- `POST /api/v1/packages/{id}/import` (optionally `{"replace_existing": true}`) imports what the review
  shows. It answers 409 with the reasons while something blocks it.
- `POST /api/v1/packages/{id}/rescan` scans again and stops at review.

## Verified behaviour of the real apps

These are what the code relies on. Each was checked against Radarr 6.4.4 / Sonarr 4.0.20, and the CI `e2e`
job checks them again on every PR.

- **Scan by folder only.** Passing `movieId` / `seriesId` to `GET /manualimport` makes the *arr scan the
  item's *library* folder and ignore `folder`. For a movie without files, Radarr answers 500 ("Could not
  find a part of the path"). The target goes into the command instead.
- **The explicit file list wins over rejections.** Every file in a few-second test video is rejected as
  `Sample`, and a second copy of a movie as `Not an upgrade for existing movie file`. Files Sonarr can't
  parse come back as `Unknown Series`. The `ManualImport` command imports them anyway when we pass the
  movie, or the series and episode ids. ferryarr shows rejections as warnings and stops for review where
  it matters.
- **Radarr replaces an existing movie file without asking.** A `ManualImport` for a movie that has a file
  deletes the old one (history: `movieFileDeleted`). That's why ferryarr asks for an explicit confirmation.
- **Plex-style extras are invisible.** Files whose name ends in `-other`, `-trailer`, `-sample`,
  `-featurette`, `-deleted`, `-scene`, `-short` or `-interview` are dropped from the scan. A release group
  like `x264-OTHER` triggers it too. ferryarr reports such videos as "not listed".
- **The scan reads the name, not the media.** A few KiB of random bytes named
  `Ferryarr.Selftest.2024.1080p.WEB-DL.Latino.x264-FERRYARR.mkv` is listed and parsed (quality
  WEBDL-1080p, language Spanish (Latino)). The selftest's read-only `manualimport` check relies on this.
- **"Latino" in a name** parses as `Spanish (Latino)` in Radarr 6 and Sonarr 4. In some older test runs it
  came out as plain `Spanish`. ferryarr forces the language either way.
- **A missing folder** gives an empty list (200), not an error.
