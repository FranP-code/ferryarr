"""The *arr import flow for one package (spec: "*arr integration").

1. ``GET /manualimport?folder=<package dir as the *arr sees it>`` (folder only: see ``arr/client.py``).
2. Build the review list: video files only; samples and extras are excluded by name and size. Each file
   gets the package language (default ``Spanish (Latino)``, resolved by name through ``/language``), the
   parsed quality, and the target: the package's movie, or for Sonarr its series plus the episodes from the
   *arr's parse, else from our own parse (``arr/naming.py``) matched against the series' episode list.
3. Auto-import when every included file is matched (and, for Radarr, the movie has no file yet or the
   replacement was confirmed); otherwise the package goes to **Needs review**.
4. ``ManualImport`` command with ``importMode: move``, tracked until it ends.
5. Each file is confirmed through the *arr: history ``downloadFolderImported`` with our path as
   ``droppedPath`` (and the file record it points at). The result is recorded per file.
6. Once everything is imported, the package dir is deleted (setting ``cleanup_after_import``).

Lidarr (target = an album) differs where music does: the scan passes ``artistId`` too (Lidarr still scans
``folder``), audio files replace videos, no language is forced, and each file gets album tracks of the
album's monitored release, matched by its tags (mutagen), else its name (``01 - Title``, ``1-01 Title``),
else Lidarr's own parse. Tracks that already have a file need the replace confirmation, like a movie.

The review list lives in ``Package.import_detail["files"]`` (one entry per candidate) so the review API can
edit it and the import uses exactly what the user saw.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from ferryarr.arr.client import ArrClient, ArrError, LidarrClient, RadarrClient, SonarrClient
from ferryarr.arr.naming import (
    TrackGuess,
    extra_reason,
    is_audio,
    is_video,
    match_episodes,
    match_track,
    parse_episode,
    parse_track_name,
    read_track_tags,
    sample_by_size,
)

log = logging.getLogger("ferryarr.import")

COMMAND_TIMEOUT = 900.0
CONFIRM_ATTEMPTS = 10
CONFIRM_INTERVAL = 1.0


class ImportBlocked(Exception):
    """The import can't run as asked (nothing to import, a file without a match, an unconfirmed
    replacement). The message is shown to the user."""


@dataclass
class Target:
    app: str  # radarr | sonarr | lidarr (id: the movie, series or album)
    id: int
    title: str | None = None


def _quality_name(q: dict[str, Any] | None) -> str | None:
    if not q:
        return None
    return ((q.get("quality") or {}).get("name")) or None


def _ep_view(e: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": e["id"],
        "season": e.get("seasonNumber"),
        "episode": e.get("episodeNumber"),
        "absolute": e.get("absoluteEpisodeNumber"),
        "title": e.get("title"),
        "has_file": bool(e.get("hasFile")),
    }


async def scan(
    client: ArrClient,
    target: Target,
    local_dir: Path,
    *,
    language: str,
    previous: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Scan the package dir and build the review payload. Manual edits in ``previous`` (matched by path)
    are kept: the user's explicit choice wins over a re-scan."""
    if isinstance(client, LidarrClient):
        return await scan_album(client, target, local_dir, previous=previous)
    lang = await client.language_by_name(language)
    arr_dir = client.arr_path(str(local_dir))
    candidates = await client.manual_import_scan(arr_dir)
    prev = {p["path"]: p for p in previous or []}

    episodes: list[dict[str, Any]] = []
    movie: dict[str, Any] | None = None
    if isinstance(client, SonarrClient):
        episodes = await client.episodes(target.id)
    elif isinstance(client, RadarrClient):
        movie = await client.movie(target.id)

    # Videos the *arr didn't list (dropped by its extras filter, for example) are reported too.
    listed = {c["path"] for c in candidates}
    local_videos = [
        v
        for v in await asyncio.to_thread(_local_videos, local_dir, client.arr_path)
        if v["path"] not in listed
    ]

    largest = max([c.get("size") or 0 for c in candidates] + [0])
    files: list[dict[str, Any]] = []
    for c in candidates:
        rel = c.get("relativePath") or PurePosixPath(c["path"]).name
        size = int(c.get("size") or 0)
        rejections = [r.get("reason") for r in c.get("rejections") or [] if r.get("reason")]
        entry: dict[str, Any] = {
            "path": c["path"],
            "relative_path": rel,
            "size": size,
            "quality": c.get("quality"),
            "quality_name": _quality_name(c.get("quality")),
            "parsed_languages": [x.get("name") for x in c.get("languages") or []],
            "languages": [lang],
            "release_group": c.get("releaseGroup"),
            "release_type": c.get("releaseType"),
            "rejections": rejections,
            "excluded": False,
            "exclude_reason": None,
            "manual": False,
            "state": "pending",
        }
        if not is_video(rel):
            entry.update(excluded=True, exclude_reason="not a video file")
        elif reason := extra_reason(rel):
            entry.update(excluded=True, exclude_reason=reason)
        elif sample_by_size(size, largest):
            entry.update(excluded=True, exclude_reason="much smaller than the main video (sample)")

        if isinstance(client, RadarrClient):
            parsed = c.get("movie") or {}
            entry["parsed_movie"] = (
                {"id": parsed.get("id"), "title": parsed.get("title"), "year": parsed.get("year")}
                if parsed
                else None
            )
            entry["movie_id"] = target.id
        elif isinstance(client, SonarrClient):
            entry["series_id"] = target.id
            parsed_eps = c.get("episodes") or []
            parsed_series = (c.get("series") or {}).get("id")
            if parsed_eps and parsed_series == target.id:
                entry["episodes"] = [_ep_view(e) for e in parsed_eps]
                entry["episode_source"] = "arr"
            else:
                guess = parse_episode(rel)
                found = match_episodes(guess, episodes) if guess else []
                entry["episodes"] = [_ep_view(e) for e in found]
                entry["episode_source"] = guess.source if found and guess else None
                entry["episode_guess"] = guess.describe() if guess else None
        files.append(_merge_manual(entry, prev.get(c["path"])))

    for v in local_videos:
        entry = {
            "path": v["path"],
            "relative_path": v["relativePath"],
            "size": v["size"],
            "quality": None,
            "quality_name": None,
            "parsed_languages": [],
            "languages": [lang],
            "rejections": [f"{client.app} did not list this file"],
            "excluded": True,
            "exclude_reason": extra_reason(v["relativePath"]) or f"{client.app} did not list this file",
            "manual": False,
            "state": "skipped",
        }
        if isinstance(client, RadarrClient):
            entry["movie_id"] = target.id
        elif isinstance(client, SonarrClient):
            entry.update(series_id=target.id, episodes=[], episode_source=None)
        entry = _merge_manual(entry, prev.get(v["path"]))
        if entry["manual"] and not entry["excluded"]:
            entry["state"] = "pending"
        files.append(entry)

    payload: dict[str, Any] = {
        "app": client.app,
        "target_id": target.id,
        "arr_folder": arr_dir,
        "language": lang,
        "files": files,
    }
    if isinstance(client, RadarrClient) and movie is not None:
        payload["existing_file"] = existing_movie_file(movie)
    if isinstance(client, SonarrClient):
        payload["series_episodes"] = [_ep_view(e) for e in episodes if (e.get("seasonNumber") or 0) >= 0]
    return payload


def existing_movie_file(movie: dict[str, Any]) -> dict[str, Any] | None:
    mf = movie.get("movieFile") or {}
    if not (movie.get("hasFile") and mf):
        return None
    return {
        "id": mf.get("id") or movie.get("movieFileId"),
        "path": mf.get("path"),
        "relative_path": mf.get("relativePath"),
        "quality": _quality_name(mf.get("quality")),
        "languages": [x.get("name") for x in mf.get("languages") or []],
        "size": mf.get("size"),
    }


async def refresh_existing_file(client: ArrClient, payload: dict[str, Any]) -> bool:
    """Re-read the movie's current file (Lidarr: the tracks' files) right before an import that reuses a
    reviewed list. A file that appeared (or changed) since the review resets the replace confirmation.
    True when it changed."""
    if isinstance(client, LidarrClient):
        current = {t["id"]: _track_view(t) for t in await client.tracks(int(payload["target_id"]))}
        for f in payload.get("files", []):
            f["tracks"] = [current.get(t["id"], t) for t in f.get("tracks") or []]
        before = {t["id"] for t in payload.get("existing_tracks") or []}
        payload["existing_tracks"] = existing_tracks(payload.get("files", []))
        changed = {t["id"] for t in payload["existing_tracks"]} - before
        if changed:
            payload["replace_existing"] = False
        return bool(changed)
    if not isinstance(client, RadarrClient):
        return False
    current = existing_movie_file(await client.movie(int(payload["target_id"])))
    before = payload.get("existing_file")
    changed = (current or {}).get("path") != (before or {}).get("path") or (current or {}).get("id") != (
        before or {}
    ).get("id")
    payload["existing_file"] = current
    if changed and current:
        payload["replace_existing"] = False
    return changed


def _local_videos(local_dir: Path, arr_path: Any) -> list[dict[str, Any]]:
    return _local_files(local_dir, arr_path, is_video)


def _local_files(local_dir: Path, arr_path: Any, wanted: Callable[[str], bool]) -> list[dict[str, Any]]:
    if not local_dir.exists():
        return []
    out = []
    for p in sorted(local_dir.rglob("*")):
        if p.is_file() and wanted(p.name):
            rel = p.relative_to(local_dir).as_posix()
            out.append({"path": arr_path(str(p)), "relativePath": rel, "size": p.stat().st_size})
    return out


def _track_view(t: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": t["id"],
        "disc": t.get("mediumNumber"),
        "number": t.get("absoluteTrackNumber"),
        "title": t.get("title"),
        "has_file": bool(t.get("hasFile")),
    }


def monitored_release(album: dict[str, Any]) -> dict[str, Any] | None:
    releases = album.get("releases") or []
    return next((r for r in releases if r.get("monitored")), releases[0] if releases else None)


async def scan_album(
    client: LidarrClient,
    target: Target,
    local_dir: Path,
    *,
    previous: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The Lidarr scan: ``GET /manualimport?folder=&artistId=`` plus our own track match per file."""
    album = await client.album(target.id)
    artist_id = int(album.get("artistId") or (album.get("artist") or {}).get("id") or 0)
    release = monitored_release(album)
    tracks = await client.tracks(target.id)  # the monitored release's tracks
    arr_dir = client.arr_path(str(local_dir))
    candidates = await client.manual_import_scan_artist(arr_dir, artist_id)
    prev = {p["path"]: p for p in previous or []}
    by_id = {t["id"]: t for t in tracks}

    def rel_of(arr_path: str) -> str:
        if arr_path.startswith(arr_dir.rstrip("/") + "/"):
            return arr_path[len(arr_dir.rstrip("/")) + 1 :]
        return PurePosixPath(arr_path).name

    listed = {c["path"] for c in candidates}
    local_audio = [
        a
        for a in await asyncio.to_thread(_local_files, local_dir, client.arr_path, is_audio)
        if a["path"] not in listed
    ]
    files: list[dict[str, Any]] = []
    for c in candidates:
        rel = c.get("relativePath") or rel_of(c["path"])
        entry: dict[str, Any] = {
            "path": c["path"],
            "relative_path": rel,
            "size": int(c.get("size") or 0),
            "quality": c.get("quality"),
            "quality_name": _quality_name(c.get("quality")),
            "parsed_languages": [],
            "languages": [],
            "rejections": [r.get("reason") for r in c.get("rejections") or [] if r.get("reason")],
            "excluded": False,
            "exclude_reason": None,
            "manual": False,
            "state": "pending",
            "album_id": target.id,
        }
        if not is_audio(rel):
            entry.update(excluded=True, exclude_reason="not an audio file")
        if (entry["quality_name"] or "Unknown") == "Unknown":
            entry["quality"] = None
            entry["quality_name"] = None
        found, source, guess = await _match_track(local_dir / rel, rel, c, target.id, tracks)
        entry["tracks"] = [_track_view(found)] if found else []
        entry["track_source"] = source if found else None
        entry["track_guess"] = guess.describe() if guess else None
        files.append(_merge_manual(entry, prev.get(c["path"])))

    for a in local_audio:
        entry = {
            "path": a["path"],
            "relative_path": a["relativePath"],
            "size": a["size"],
            "quality": None,
            "quality_name": None,
            "parsed_languages": [],
            "languages": [],
            "rejections": [f"{client.app} did not list this file"],
            "excluded": True,
            "exclude_reason": f"{client.app} did not list this file",
            "manual": False,
            "state": "skipped",
            "album_id": target.id,
            "tracks": [],
            "track_source": None,
        }
        entry = _merge_manual(entry, prev.get(a["path"]))
        if entry["manual"] and not entry["excluded"]:
            entry["state"] = "pending"
        files.append(entry)

    # A manual track choice from an earlier scan keeps the track's current has_file.
    for f in files:
        f["tracks"] = [_track_view(by_id[t["id"]]) if t["id"] in by_id else t for t in f.get("tracks") or []]
    return {
        "app": client.app,
        "target_id": target.id,
        "artist_id": artist_id,
        "album_release_id": (release or {}).get("id"),
        "release": (
            {
                "id": release.get("id"),
                "title": release.get("title"),
                "format": release.get("format"),
                "track_count": release.get("trackCount"),
            }
            if release
            else None
        ),
        "arr_folder": arr_dir,
        "language": None,
        "files": files,
        "album_tracks": [_track_view(t) for t in tracks],
        "existing_tracks": existing_tracks(files),
    }


async def _match_track(
    local: Path, rel: str, candidate: dict[str, Any], album_id: int, tracks: list[dict[str, Any]]
) -> tuple[dict[str, Any] | None, str | None, TrackGuess | None]:
    """Tags, then the file name, then Lidarr's own parse (mapped onto the monitored release by title and
    number: Lidarr may have matched another release of the album)."""
    tags = await asyncio.to_thread(read_track_tags, str(local))  # None for a missing file
    name = parse_track_name(rel)
    for guess in (tags, name):
        if guess is not None:
            found = match_track(guess, tracks)
            if found is not None:
                return found, guess.source, guess
    parsed_album = (candidate.get("album") or {}).get("id")
    for t in candidate.get("tracks") or [] if parsed_album == album_id else []:
        guess = TrackGuess(
            "arr", title=t.get("title"), number=t.get("absoluteTrackNumber"), disc=t.get("mediumNumber")
        )
        found = match_track(guess, tracks)
        if found is not None:
            return found, "arr", guess
    return None, None, tags or name


def existing_tracks(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Included files whose track already has a file: Lidarr would replace it."""
    out = []
    for f in files:
        if f.get("excluded") or f.get("state") == "imported":
            continue
        out.extend({**t, "file": f["relative_path"]} for t in f.get("tracks") or [] if t.get("has_file"))
    return out


MANUAL_KEYS = (
    "excluded",
    "exclude_reason",
    "episodes",
    "episode_source",
    "languages",
    "quality",
    "movie_id",
    "tracks",
    "track_source",
)


def _merge_manual(entry: dict[str, Any], prev: dict[str, Any] | None) -> dict[str, Any]:
    if not prev or not prev.get("manual"):
        return entry
    for key in MANUAL_KEYS:
        if key in prev:
            entry[key] = prev[key]
    entry["quality_name"] = _quality_name(entry.get("quality"))
    entry["manual"] = True
    return entry


def problems(payload: dict[str, Any], *, replace_confirmed: bool) -> list[str]:
    """Why this payload can't auto-import (empty: it can)."""
    out: list[str] = []
    included = [f for f in payload.get("files", []) if not f.get("excluded")]
    music = payload.get("app") == "lidarr"
    if not included:
        out.append("no audio file to import" if music else "no video file to import")
    for f in included:
        if payload.get("app") == "sonarr" and not f.get("episodes"):
            out.append(f"{f['relative_path']}: no episode match")
        if music and not f.get("tracks"):
            out.append(f"{f['relative_path']}: no track match")
        if not f.get("quality"):
            out.append(f"{f['relative_path']}: no quality")
    if payload.get("app") == "radarr":
        if len(included) > 1:
            out.append("more than one video for one movie: pick one, exclude the others")
        if payload.get("existing_file") and not replace_confirmed:
            out.append("the movie already has a file: confirm the replacement")
    if payload.get("app") == "sonarr":
        seen: dict[int, str] = {}
        for f in included:
            for e in f.get("episodes") or []:
                if e["id"] in seen:
                    out.append(f"episode {e['id']} is assigned to {seen[e['id']]} and {f['relative_path']}")
                seen[e["id"]] = f["relative_path"]
    if music:
        taken: dict[int, str] = {}
        for f in included:
            for t in f.get("tracks") or []:
                if t["id"] in taken:
                    label = f"{t.get('number')}. {t.get('title')}"
                    out.append(f"track {label} is assigned to {taken[t['id']]} and {f['relative_path']}")
                taken[t["id"]] = f["relative_path"]
        existing = existing_tracks(payload.get("files", []))
        if existing and not replace_confirmed:
            out.append(f"{len(existing)} track(s) already have a file: confirm the replacement")
    return out


def pending_files(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The included files that aren't imported yet: a retry after a partial import sends only these (the
    imported ones were moved out of the package dir)."""
    return [f for f in payload["files"] if not f.get("excluded") and f.get("state") != "imported"]


def command_files(payload: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for f in pending_files(payload):
        if payload["app"] == "lidarr":
            out.append(
                {
                    "path": f["path"],
                    "artistId": payload["artist_id"],
                    "albumId": f.get("album_id") or payload["target_id"],
                    "albumReleaseId": payload["album_release_id"],
                    "trackIds": [t["id"] for t in f.get("tracks") or []],
                    "quality": f["quality"],
                    "indexerFlags": 0,
                    # Keep the release we matched the tracks against (verified on Lidarr 3.1).
                    "disableReleaseSwitching": True,
                }
            )
            continue
        item: dict[str, Any] = {
            "path": f["path"],
            "quality": f["quality"],
            "languages": f["languages"],
            "releaseGroup": f.get("release_group"),
            "indexerFlags": 0,
        }
        if payload["app"] == "radarr":
            item["movieId"] = f.get("movie_id") or payload["target_id"]
        else:
            item["seriesId"] = payload["target_id"]
            item["episodeIds"] = [e["id"] for e in f.get("episodes") or []]
            item["releaseType"] = f.get("release_type") or (
                "multiEpisode" if len(item["episodeIds"]) > 1 else "singleEpisode"
            )
        out.append(item)
    return out


async def run_import(
    client: ArrClient,
    payload: dict[str, Any],
    on_submitted: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
) -> dict[str, Any]:
    """Post the ManualImport command, track it, then confirm each file. Returns the updated payload with a
    per-file ``state`` (imported | failed) and the command summary. ``on_submitted`` runs right after the
    *arr accepted the command, so its id is stored before the (long) wait: a restart then confirms that
    command instead of sending another one."""
    payload.pop("error", None)
    for f in pending_files(payload):
        f["state"] = "pending"
        f.pop("error", None)
    files = command_files(payload)
    cmd = await client.manual_import(files, "move")
    payload["command"] = {"id": cmd.get("id"), "status": cmd.get("status")}
    if on_submitted is not None:
        res = on_submitted(payload)
        if res is not None:
            await res
    await track(client, payload)
    return payload


async def track(client: ArrClient, payload: dict[str, Any]) -> dict[str, Any]:
    """Wait for the stored command to end, then confirm each file through the *arr. A command the *arr no
    longer knows (it restarted) counts as ended: history decides what was imported."""
    cmd_id = int(payload["command"]["id"])
    try:
        done = await client.wait_command(cmd_id, timeout=COMMAND_TIMEOUT)
    except ArrError as exc:
        if exc.status != 404:
            raise
        message = f"{client.app} no longer knows command {cmd_id}"
        done = {"id": cmd_id, "status": "orphaned", "message": message}
    payload["command"] = {
        "id": done.get("id"),
        "status": done.get("status"),
        "result": done.get("result"),
        "message": done.get("message"),
        "exception": (done.get("exception") or "").splitlines()[0] if done.get("exception") else None,
    }
    await confirm(client, payload)
    return payload


async def confirm(client: ArrClient, payload: dict[str, Any]) -> None:
    """Mark each included file imported or failed from the *arr's history (``droppedPath``) and its files.
    History is written right after the command finishes; retry a few times to ride out the lag."""
    wanted = {f["path"]: f for f in payload["files"] if not f.get("excluded")}
    target_id = int(payload["target_id"])
    for attempt in range(CONFIRM_ATTEMPTS):
        imported = await _imported_paths(client, target_id, payload)
        for path, f in wanted.items():
            hit = imported.get(path)
            if hit:
                f["state"] = "imported"
                f.pop("error", None)
                f["imported_path"] = hit["imported_path"]
                f["file_id"] = hit["file_id"]
                f["imported_languages"] = hit.get("languages")
        if all(f.get("state") == "imported" for f in wanted.values()):
            return
        if payload.get("command", {}).get("status") != "completed" or attempt == CONFIRM_ATTEMPTS - 1:
            break
        await asyncio.sleep(CONFIRM_INTERVAL)
    for f in wanted.values():
        if f.get("state") != "imported":
            f["state"] = "failed"
            cmd = payload.get("command") or {}
            f["error"] = (
                cmd.get("exception")
                or cmd.get("message")
                or f"not found in {client.app} history after the import command"
            )


async def _imported_paths(
    client: ArrClient, target_id: int, payload: dict[str, Any] | None = None
) -> dict[str, dict[str, Any]]:
    event = "downloadFolderImported"
    if isinstance(client, RadarrClient):
        history = await client.history(target_id)
        files = {f["id"]: f for f in await client.movie_files(target_id)}
    elif isinstance(client, SonarrClient):
        history = await client.history(target_id)
        files = {f["id"]: f for f in await client.episode_files(target_id)}
    elif isinstance(client, LidarrClient):
        # Lidarr records a ManualImport as `trackFileImported` (verified on Lidarr 3.1).
        event = "trackFileImported"
        artist_id = int((payload or {}).get("artist_id") or 0)
        history = await client.history(artist_id, target_id)
        files = {f["id"]: f for f in await client.track_files(target_id)}
    else:  # pragma: no cover
        raise ArrError(f"{client.app}: import is not supported")
    out: dict[str, dict[str, Any]] = {}
    for h in history:
        if h.get("eventType") != event:
            continue
        data = h.get("data") or {}
        dropped = data.get("droppedPath")
        try:
            file_id = int(data.get("fileId") or 0)
        except (TypeError, ValueError):
            file_id = 0
        record = files.get(file_id)
        if not dropped or record is None:
            continue  # the file was replaced or deleted since: not ours to confirm
        out.setdefault(
            dropped,
            {
                "imported_path": data.get("importedPath") or record.get("path"),
                "file_id": file_id,
                "languages": [x.get("name") for x in record.get("languages") or []],
            },
        )
    return out


def cleanup_dir(local_dir: Path, download_root: Path) -> bool:
    """Delete the package dir (only below the download root). True when it's gone."""
    root = download_root.resolve()
    target = local_dir.resolve()
    if target == root or root not in target.parents:
        return False
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    return not target.exists()
