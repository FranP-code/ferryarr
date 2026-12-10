"""An in-process fake *arr (Radarr/Sonarr v3, Lidarr v1) built from recorded real responses.

The fixtures in ``tests/fixtures/arr`` were recorded from Radarr 6.4.4, Sonarr 4.0.20 and Lidarr 3.1.6
(linuxserver images) and trimmed. The fake is stateful where the import flow needs it:

- a library (``/movie``, ``/series``, ``/episode``), lookups and adds. An add **fails with 400 unless every
  search flag in ``addOptions`` is false**, so a test can't pass while a search would be triggered.
- ``/manualimport?folder=`` lists the video files that really exist in that folder (paths are the *arr's
  view: ``path_map`` maps them back to local paths), parsed like the recorded responses: the movie, or the
  series with episodes from an ``SxxEyy`` / ``1x02`` name; anything else is "Unknown Series". Like the real
  apps, passing ``movieId``/``seriesId`` scans the item's *library* folder instead.
- ``POST /command`` (``ManualImport``) moves each file into the library folder, records a
  ``downloadFolderImported`` history entry and a movie/episode file, and finishes on the next poll.
  ``fail_import`` makes the command fail like the recorded "File doesn't exist" case, ``skip_import`` leaves
  named files alone (a per-file failure), ``hold_commands`` keeps commands "started".
- Lidarr: a library of one artist (Nine Inch Nails) with two albums (The Slip, id 3, monitored release 51 and
  its 15 tracks; Year Zero). ``/album/lookup`` and ``POST /album`` (refused unless ``searchForNewAlbum``
  and, for a new artist, ``searchForMissingAlbums`` are false). ``/manualimport?folder=&artistId=`` scans the
  folder (like the real Lidarr, the artist id doesn't redirect it): audio files whose ``album`` tag names a
  library album come back matched to it, with tracks of *another* release (Lidarr picks its own, as
  recorded: release 48), others with "Couldn't find similar album". ``ManualImport`` records
  ``trackFileImported``.
"""

from __future__ import annotations

import copy
import itertools
import json
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qs

import httpx

FIXTURES = Path(__file__).parent / "fixtures" / "arr"
PREFIX = {"radarr": "/api/v3", "sonarr": "/api/v3", "lidarr": "/api/v1"}
VIDEO = {".mkv", ".mp4", ".avi", ".m4v", ".ts", ".mov", ".wmv", ".webm"}
AUDIO = {".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav"}
AUDIO_QUALITY = {".flac": "FLAC", ".mp3": "MP3-128", ".m4a": "AAC-256", ".ogg": "OGG Vorbis Q5"}
# The release Lidarr's own matcher picked in the recording (not the album's monitored release).
LIDARR_PARSED_RELEASE = 48


def load(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text())


class FakeArr:
    def __init__(
        self,
        app: str,
        api_key: str,
        *,
        path_map: tuple[str, str] | None = None,
        library_root: Path | None = None,
        empty_library: bool = False,
    ) -> None:
        self.app = app
        self.api_key = api_key
        self.requests: list[httpx.Request] = []
        self.path_map = path_map  # (arr prefix, local prefix)
        self.library_root = library_root
        self.fail_import: str | None = None
        self.hold_commands = False  # commands stay "started" until this is cleared
        self.skip_import: set[str] = set()  # file names the command leaves alone (a per-file failure)
        self.server_errors: dict[str, int] = {}  # path -> number of 503s to answer first
        self.commands: dict[int, dict[str, Any]] = {}
        self.posted_commands: list[dict[str, Any]] = []
        self.added: list[dict[str, Any]] = []
        self._ids = itertools.count(100)
        self.history: list[dict[str, Any]] = []
        self.files: dict[int, dict[str, Any]] = {}
        self.items: dict[int, dict[str, Any]] = {}
        self.episodes: list[dict[str, Any]] = []
        self.artists: dict[int, dict[str, Any]] = {}
        self.tracks: list[dict[str, Any]] = []
        if app == "radarr" and not empty_library:
            for m in load("radarr-movie-list"):
                self.items[m["id"]] = dict(m, hasFile=False, movieFileId=0)
        if app == "sonarr" and not empty_library:
            for s in load("sonarr-series-list"):
                self.items[s["id"]] = dict(s)
            self.episodes = [dict(e, hasFile=False, episodeFileId=0) for e in load("sonarr-episode-list")]
        if app == "lidarr" and not empty_library:
            for a in load("lidarr-artist-list"):
                self.artists[a["id"]] = dict(a)
            for al in load("lidarr-album-list"):
                al = dict(al)
                al.pop("artist", None)
                self.items[al["id"]] = al
            self.tracks = [dict(t, hasFile=False, trackFileId=0) for t in load("lidarr-track-list")]

    # --- helpers ------------------------------------------------------------------------------------
    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def local(self, arr_path: str) -> Path:
        if self.path_map and (arr_path == self.path_map[0] or arr_path.startswith(self.path_map[0] + "/")):
            return Path(self.path_map[1] + arr_path[len(self.path_map[0]) :])
        return Path(arr_path)

    def arr(self, local_path: Path) -> str:
        s = str(local_path)
        if self.path_map and (s == self.path_map[1] or s.startswith(self.path_map[1] + "/")):
            return self.path_map[0] + s[len(self.path_map[1]) :]
        return s

    def give_movie_file(self, movie_id: int, quality: str = "WEBDL-1080p") -> None:
        """Pretend the movie already has a file (the replace-existing case)."""
        fid = next(self._ids)
        rec = copy.deepcopy(load("radarr-moviefile")[0])
        rec.update(id=fid, movieId=movie_id)
        rec["quality"]["quality"]["name"] = quality
        self.files[fid] = rec
        self.items[movie_id].update(hasFile=True, movieFileId=fid, movieFile=rec)

    def search_commands(self) -> list[dict[str, Any]]:
        return [c for c in self.posted_commands if "search" in str(c.get("name", "")).lower()]

    # --- dispatch -----------------------------------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("X-Api-Key") != self.api_key:
            return httpx.Response(401, json={"error": "Unauthorized"})
        path = request.url.path.removeprefix(PREFIX[self.app])
        left = self.server_errors.get(path, 0)
        if left:
            self.server_errors[path] = left - 1
            return httpx.Response(503, json={"message": "Service Unavailable"})
        q = {k: v[-1] for k, v in parse_qs(request.url.query.decode()).items()}
        body = json.loads(request.content) if request.content else None
        method = request.method
        try:
            data = self.route(method, path, q, body)
        except KeyError as exc:
            return httpx.Response(404, json={"message": f"NotFound: {exc}"})
        except ValueError as exc:
            return httpx.Response(400, json=[{"propertyName": "", "errorMessage": str(exc)}])
        if data is None:
            return httpx.Response(404, json={"message": "NotFound"})
        status, payload = data if isinstance(data, tuple) else (200, data)
        return httpx.Response(status, json=payload)

    def route(self, method: str, path: str, q: dict[str, str], body: Any) -> Any:
        app = self.app
        if method == "GET" and path == "/system/status":
            return load(f"{app}-system-status")
        if app == "lidarr" and method == "GET" and path == "/metadataprofile":
            return load("lidarr-metadataprofile")
        if app == "lidarr" and path == "/language":
            return None  # not used for music: the fake makes a call to it fail loudly
        if method == "GET" and path in ("/language", "/rootfolder", "/qualityprofile", "/qualitydefinition"):
            return load(f"{app}-{path[1:]}")
        if method == "GET" and path == "/manualimport":
            return self.scan(q)
        if method == "POST" and path == "/command":
            return 201, self.post_command(body)
        if method == "GET" and (m := re.fullmatch(r"/command/(\d+)", path)):
            return self.poll_command(int(m.group(1)))
        if app == "radarr":
            return self.route_radarr(method, path, q, body)
        if app == "lidarr":
            return self.route_lidarr(method, path, q, body)
        return self.route_sonarr(method, path, q, body)

    def route_radarr(self, method: str, path: str, q: dict[str, str], body: Any) -> Any:
        if method == "GET" and path == "/movie":
            return list(self.items.values())
        if method == "GET" and (m := re.fullmatch(r"/movie/(\d+)", path)):
            return self.items[int(m.group(1))]
        if method == "GET" and path == "/movie/lookup/tmdb":
            # Like the real Radarr 6.4: the TMDB lookup never carries the library `id`, even when added.
            found = load("radarr-movie-lookup-tmdb")
            if int(q["tmdbId"]) != found["tmdbId"]:
                raise KeyError(q["tmdbId"])
            return found
        if method == "GET" and path == "/movie/lookup":
            return load("radarr-movie-lookup")
        if method == "POST" and path == "/movie":
            opts = body.get("addOptions") or {}
            if opts.get("searchForMovie") is not False:
                raise ValueError("test fake: addOptions.searchForMovie must be false")
            if any(i["tmdbId"] == body["tmdbId"] for i in self.items.values()):
                raise ValueError("This movie has already been added")
            mid = next(self._ids)
            item = dict(body, id=mid, hasFile=False, movieFileId=0)
            item["path"] = f"{body['rootFolderPath']}/{body['title']} ({body['year']})"
            item.pop("addOptions", None)
            self.items[mid] = item
            self.added.append(body)
            return 201, item
        if method == "GET" and path == "/moviefile":
            mid = int(q["movieId"])
            return [f for f in self.files.values() if f["movieId"] == mid]
        if method == "GET" and path == "/history/movie":
            mid = int(q["movieId"])
            return [h for h in reversed(self.history) if h["movieId"] == mid]
        return None

    def route_sonarr(self, method: str, path: str, q: dict[str, str], body: Any) -> Any:
        if method == "GET" and path == "/series":
            return list(self.items.values())
        if method == "GET" and (m := re.fullmatch(r"/series/(\d+)", path)):
            return self.items[int(m.group(1))]
        if method == "GET" and path == "/series/lookup":
            found = load("sonarr-series-lookup")
            out = []
            for s in found:
                existing = next((i for i in self.items.values() if i.get("tvdbId") == s["tvdbId"]), None)
                out.append(existing or s)
            return out
        if method == "POST" and path == "/series":
            opts = body.get("addOptions") or {}
            for flag in ("searchForMissingEpisodes", "searchForCutoffUnmetEpisodes"):
                if opts.get(flag) is not False:
                    raise ValueError(f"test fake: addOptions.{flag} must be false")
            if any(i.get("tvdbId") == body["tvdbId"] for i in self.items.values()):
                raise ValueError("This series has already been added")
            sid = next(self._ids)
            item = dict(body, id=sid)
            item["path"] = f"{body['rootFolderPath']}/{body['title']}"
            item.pop("addOptions", None)
            self.items[sid] = item
            self.added.append(body)
            for e in load("sonarr-episode-list"):
                self.episodes.append(
                    dict(e, id=next(self._ids), seriesId=sid, hasFile=False, episodeFileId=0)
                )
            return 201, item
        if method == "GET" and path == "/episode":
            sid = int(q["seriesId"])
            return [e for e in self.episodes if e["seriesId"] == sid]
        if method == "GET" and path == "/episodefile":
            sid = int(q["seriesId"])
            return [f for f in self.files.values() if f["seriesId"] == sid]
        if method == "GET" and path == "/history/series":
            sid = int(q["seriesId"])
            return [h for h in reversed(self.history) if h["seriesId"] == sid]
        return None

    # --- Lidarr -------------------------------------------------------------------------------------
    def album_out(self, al: dict[str, Any]) -> dict[str, Any]:
        """An album as Lidarr returns it: with its artist and live statistics."""
        out = copy.deepcopy(al)
        tracks = [t for t in self.tracks if t["albumId"] == al["id"]]
        with_file = sum(1 for t in tracks if t["hasFile"])
        stats = dict(out.get("statistics") or {})
        stats.update(trackFileCount=with_file, trackCount=with_file)
        out["statistics"] = stats
        artist = self.artists.get(al["artistId"])
        out["artist"] = copy.deepcopy(artist) if artist else None
        return out

    def lidarr_lookup(self) -> list[dict[str, Any]]:
        """The recorded album lookup, with library ids filled in like the real Lidarr does."""
        out = []
        for found in load("lidarr-album-lookup"):
            existing = next(
                (a for a in self.items.values() if a["foreignAlbumId"] == found["foreignAlbumId"]), None
            )
            if existing:
                out.append(self.album_out(existing))
                continue
            artist = next(
                (
                    a
                    for a in self.artists.values()
                    if a["foreignArtistId"] == found["artist"]["foreignArtistId"]
                ),
                None,
            )
            if artist:
                found = dict(found, artist=copy.deepcopy(artist), artistId=artist["id"])
            out.append(found)
        return out

    def route_lidarr(self, method: str, path: str, q: dict[str, str], body: Any) -> Any:
        if method == "GET" and path == "/artist":
            return list(self.artists.values())
        if method == "GET" and (m := re.fullmatch(r"/artist/(\d+)", path)):
            return self.artists[int(m.group(1))]
        if method == "GET" and path == "/album":
            albums = list(self.items.values())
            if q.get("artistId"):
                albums = [a for a in albums if a["artistId"] == int(q["artistId"])]
            return [self.album_out(a) for a in albums]
        if method == "GET" and (m := re.fullmatch(r"/album/(\d+)", path)):
            return self.album_out(self.items[int(m.group(1))])
        if method == "GET" and path == "/album/lookup":
            term = q.get("term", "")
            found = self.lidarr_lookup()
            if term.startswith("lidarr:"):
                return [a for a in found if a["foreignAlbumId"] == term[7:]]
            return found
        if method == "GET" and path == "/artist/lookup":
            return load("lidarr-artist-lookup")
        if method == "POST" and path == "/album":
            return 201, self.add_album(body)
        if method == "GET" and path == "/track":
            return [t for t in self.tracks if t["albumId"] == int(q["albumId"])]
        if method == "GET" and path == "/trackfile":
            key, val = ("albumId", q["albumId"]) if "albumId" in q else ("artistId", q["artistId"])
            return [f for f in self.files.values() if f[key] == int(val)]
        if method == "GET" and path == "/history/artist":
            aid = int(q["artistId"])
            out = [h for h in reversed(self.history) if h["artistId"] == aid]
            if q.get("albumId"):
                out = [h for h in out if h["albumId"] == int(q["albumId"])]
            return out
        return None

    def add_album(self, body: dict[str, Any]) -> dict[str, Any]:
        if (body.get("addOptions") or {}).get("searchForNewAlbum") is not False:
            raise ValueError("test fake: addOptions.searchForNewAlbum must be false")
        artist_in = body.get("artist") or {}
        artist = next(
            (a for a in self.artists.values() if a["foreignArtistId"] == artist_in.get("foreignArtistId")),
            None,
        )
        if artist is None:
            if (artist_in.get("addOptions") or {}).get("searchForMissingAlbums") is not False:
                raise ValueError("test fake: artist addOptions.searchForMissingAlbums must be false")
            for k in ("rootFolderPath", "qualityProfileId", "metadataProfileId"):
                if not artist_in.get(k):
                    raise ValueError(f"test fake: a new artist needs {k}")
            aid = next(self._ids)
            artist = {k: v for k, v in artist_in.items() if k != "addOptions"}
            artist.update(id=aid, path=f"{artist_in['rootFolderPath']}/{artist_in['artistName']}")
            self.artists[aid] = artist
        if any(a["foreignAlbumId"] == body["foreignAlbumId"] for a in self.items.values()):
            raise ValueError("This album has already been added")
        album_id = next(self._ids)
        album = {k: v for k, v in body.items() if k not in ("addOptions", "artist")}
        album.update(id=album_id, artistId=artist["id"], monitored=True)
        release_id = next(self._ids)
        album["releases"] = [
            dict(r, id=release_id, albumId=album_id) for r in (body.get("releases") or [])[:1]
        ]
        if album["releases"]:
            album["releases"][0]["monitored"] = True
        self.items[album_id] = album
        self.added.append(body)
        # Tracks of the new album's release: the recorded ones, under new ids.
        for t in load("lidarr-track-list")[:10]:
            self.tracks.append(
                dict(
                    t,
                    id=next(self._ids),
                    albumId=album_id,
                    artistId=artist["id"],
                    hasFile=False,
                    trackFileId=0,
                )
            )
        return self.album_out(album)

    def lidarr_candidate(self, p: Path, folder: Path) -> dict[str, Any]:
        base: dict[str, Any] = {
            "path": self.arr(p),
            "name": p.stem,
            "size": p.stat().st_size,
            "id": next(self._ids),
            "artist": None,
            "album": None,
            "albumReleaseId": 0,
            "tracks": [],
            "indexerFlags": 0,
            "additionalFile": False,
            "replaceExistingFiles": True,
            "disableReleaseSwitching": False,
        }
        qname = AUDIO_QUALITY.get(p.suffix.lower(), "Unknown")
        qual = next(
            (d["quality"] for d in load("lidarr-qualitydefinition") if d["quality"]["name"] == qname), None
        )
        base["quality"] = {
            "quality": qual or {"id": 0, "name": "Unknown"},
            "revision": {"version": 1, "real": 0, "isRepack": False},
        }
        tags = _tags(p)
        album = next(
            (
                a
                for a in self.items.values()
                if tags.get("album") and a["title"].lower() == tags["album"].lower()
            ),
            None,
        )
        if album is None:
            base["rejections"] = [
                {"reason": f"Couldn't find similar album for [{self.arr(folder)}]", "type": "permanent"}
            ]
            return base
        base["artist"] = copy.deepcopy(self.artists[album["artistId"]])
        base["album"] = {k: v for k, v in self.album_out(album).items() if k != "artist"}
        base["albumReleaseId"] = LIDARR_PARSED_RELEASE
        number = tags.get("tracknumber")
        own = next(
            (
                t
                for t in self.tracks
                if t["albumId"] == album["id"]
                and t["mediumNumber"] == 1
                and t["absoluteTrackNumber"] == number
            ),
            None,
        )
        if own:
            # Another release of the album: same title and position, different track ids.
            base["tracks"] = [dict(own, id=own["id"] + 50_000)]
        base["rejections"] = [
            {
                "reason": "Album match is not close enough: 76.7 % vs 80 % [tracks, missing tracks]",
                "type": "permanent",
            },
            {"reason": "Has missing tracks", "type": "permanent"},
        ]
        return base

    def import_track_file(self, f: dict[str, Any], src: Path) -> None:
        album = self.items[f["albumId"]]
        artist = self.artists[album["artistId"]]
        if f.get("artistId") != artist["id"]:
            raise ValueError("artistId does not match the album")
        if f.get("albumReleaseId") not in {r["id"] for r in album.get("releases") or []}:
            raise ValueError("albumReleaseId is not a release of the album")
        tracks = [t for t in self.tracks if t["id"] in f["trackIds"] and t["albumId"] == album["id"]]
        if not tracks or len(tracks) != len(f["trackIds"]):
            raise ValueError("unknown track id")
        dest_dir = self.local(artist["path"])
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / src.name
        shutil.move(str(src), dest)
        fid = next(self._ids)
        for t in tracks:
            old = t.get("trackFileId")
            if old and old in self.files:
                del self.files[old]
                self.history.append(
                    {
                        "eventType": "trackFileDeleted",
                        "artistId": artist["id"],
                        "albumId": album["id"],
                        "trackId": t["id"],
                        "data": {"reason": "Upgrade"},
                        "id": next(self._ids),
                    }
                )
            t.update(hasFile=True, trackFileId=fid)
        self.files[fid] = {
            "id": fid,
            "artistId": artist["id"],
            "albumId": album["id"],
            "path": self.arr(dest),
            "size": dest.stat().st_size,
            "quality": f["quality"],
        }
        self.history.append(
            {
                "eventType": "trackFileImported",
                "artistId": artist["id"],
                "albumId": album["id"],
                "trackId": tracks[0]["id"],
                "sourceTitle": PurePosixPath(f["path"]).stem,
                "quality": f["quality"],
                "data": {"fileId": str(fid), "droppedPath": f["path"], "importedPath": self.arr(dest)},
                "id": next(self._ids),
            }
        )

    # --- manual import ------------------------------------------------------------------------------
    def scan(self, q: dict[str, str]) -> list[dict[str, Any]]:
        if self.app == "lidarr":
            # Lidarr scans `folder` even with an artistId (verified on Lidarr 3.1).
            folder = self.local(q["folder"])
            if not folder.exists():
                return []
            return [
                self.lidarr_candidate(p, folder)
                for p in sorted(folder.rglob("*"))
                if p.is_file() and p.suffix.lower() in AUDIO
            ]
        item_key = "movieId" if self.app == "radarr" else "seriesId"
        if q.get(item_key):
            # Like the real apps: an item id makes it scan the item's library folder, not `folder`.
            item = self.items[int(q[item_key])]
            folder = self.local(item["path"])
            if not folder.exists():
                raise ValueError(f"Could not find a part of the path '{item['path']}'.")
        else:
            folder = self.local(q["folder"])
        if not folder.exists():
            return []
        out = []
        for p in sorted(folder.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in VIDEO:
                continue
            if re.search(r"-(trailer|sample|featurette|other|deleted|scene|short|interview)$", p.stem, re.I):
                continue  # the *arr apps drop Plex-style extras from a scan
            out.append(self.candidate(p, folder))
        return out

    def candidate(self, p: Path, folder: Path) -> dict[str, Any]:
        rel = p.relative_to(folder).as_posix()
        if self.app == "radarr":
            base = copy.deepcopy(load("radarr-manualimport-movie")[0])
            title_words = [w.lower() for w in re.split(r"[ ._-]+", p.stem)]
            movie = next(
                (
                    m
                    for m in self.items.values()
                    if all(w.lower() in title_words for w in re.split(r"\W+", m["title"]) if w)
                ),
                None,
            )
            base["movie"] = copy.deepcopy(movie) if movie else None
            rejections = [{"reason": "Sample", "type": "permanent"}]
            if not movie:
                rejections = [{"reason": "Unknown Movie", "type": "permanent"}]
            elif movie.get("hasFile"):
                rejections.append({"reason": "Not an upgrade for existing movie file.", "type": "permanent"})
            base["rejections"] = rejections
        else:
            base = copy.deepcopy(load("sonarr-manualimport-series")[0])
            se = re.search(r"[Ss](\d+)[Ee](\d+)", p.stem) or re.search(r"(?<!\d)(\d{1,2})x(\d{2})", p.stem)
            series = next(iter(self.items.values()), None)
            if se and series:
                season, ep = int(se.group(1)), int(se.group(2))
                eps = [
                    e
                    for e in self.episodes
                    if e["seriesId"] == series["id"]
                    and e["seasonNumber"] == season
                    and e["episodeNumber"] == ep
                ]
                base["series"] = copy.deepcopy(series)
                base["seasonNumber"] = season
                base["episodes"] = copy.deepcopy(eps)
                base["rejections"] = [{"reason": "Sample", "type": "permanent"}]
            else:
                for k in ("series", "seasonNumber", "episodes"):
                    base.pop(k, None)
                base["episodes"] = []
                base["rejections"] = [{"reason": "Unknown Series", "type": "permanent"}]
        base.update(
            path=self.arr(p),
            relativePath=rel,
            name=p.stem,
            size=p.stat().st_size,
            id=next(self._ids),
        )
        return base

    def post_command(self, body: dict[str, Any]) -> dict[str, Any]:
        self.posted_commands.append(body)
        cid = next(self._ids)
        cmd = {"id": cid, "name": body.get("name"), "status": "queued", "body": body, "polls": 0}
        self.commands[cid] = cmd
        return {k: v for k, v in cmd.items() if k != "polls"}

    def poll_command(self, cid: int) -> dict[str, Any]:
        cmd = self.commands[cid]
        cmd["polls"] += 1
        if cmd["status"] == "queued":
            cmd["status"] = "started"
        elif cmd["status"] == "started" and not self.hold_commands:
            self.execute(cmd)
        return {k: v for k, v in cmd.items() if k != "polls"}

    def execute(self, cmd: dict[str, Any]) -> None:
        if cmd["name"] != "ManualImport":
            cmd.update(status="completed", result="successful", message="Completed")
            return
        if self.fail_import:
            failed = load("radarr-command-manualimport-failed")
            cmd.update(
                status="failed", result="unknown", message=failed["message"], exception=self.fail_import
            )
            return
        for f in cmd["body"]["files"]:
            if Path(f["path"]).name in self.skip_import:
                continue  # like the real apps: one file failing doesn't fail the command
            src = self.local(f["path"])
            if not src.exists() and self.app == "lidarr":
                cmd.update(
                    status="failed", result="unknown", message="Failed", exception="File doesn't exist"
                )
                return
            if self.app == "lidarr":
                self.import_track_file(f, src)
                continue
            if not src.exists():
                cmd.update(
                    status="failed",
                    result="unknown",
                    message="Failed",
                    exception=f"System.IO.FileNotFoundException: File doesn't exist: {f['path']}",
                )
                return
            self.import_one(f, src)
        cmd.update(
            status="completed",
            result="successful",
            message=f"Manually imported {len(cmd['body']['files'])} files",
        )

    def import_one(self, f: dict[str, Any], src: Path) -> None:
        fid = next(self._ids)
        eps: list[dict[str, Any]] = []
        if self.app == "radarr":
            item = self.items[f["movieId"]]
            dest_dir = self.local(item["path"])
        else:
            item = self.items[f["seriesId"]]
            eps = [e for e in self.episodes if e["id"] in f["episodeIds"]]
            if len(eps) != len(f["episodeIds"]):
                raise ValueError("unknown episode id")
            dest_dir = self.local(item["path"]) / f"Season {eps[0]['seasonNumber']}"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / src.name
        shutil.move(str(src), dest)
        record: dict[str, Any] = {
            "id": fid,
            "path": self.arr(dest),
            "relativePath": src.name if self.app == "radarr" else f"{dest_dir.name}/{src.name}",
            "size": dest.stat().st_size,
            "languages": f["languages"],
            "quality": f["quality"],
        }
        entry: dict[str, Any] = {
            "eventType": "downloadFolderImported",
            "sourceTitle": PurePosixPath(f["path"]).stem,
            "languages": f["languages"],
            "quality": f["quality"],
            "data": {"fileId": str(fid), "droppedPath": f["path"], "importedPath": self.arr(dest)},
            "id": next(self._ids),
        }
        if self.app == "radarr":
            old = item.get("movieFileId")
            if old and old in self.files:
                del self.files[old]
            record["movieId"] = item["id"]
            entry["movieId"] = item["id"]
            item.update(hasFile=True, movieFileId=fid, movieFile=record)
        else:
            record["seriesId"] = item["id"]
            record["seasonNumber"] = eps[0]["seasonNumber"]
            for e in eps:
                e.update(hasFile=True, episodeFileId=fid)
            entry.update(seriesId=item["id"], episodeId=eps[0]["id"])
        self.files[fid] = record
        self.history.append(entry)


def _tags(p: Path) -> dict[str, Any]:
    """``album`` and ``tracknumber`` from an audio file's tags (the fake's stand-in for Lidarr's matcher)."""
    try:
        import mutagen

        audio = mutagen.File(str(p), easy=True)  # pyright: ignore[reportPrivateImportUsage]
    except Exception:
        return {}
    if audio is None or not audio.tags:
        return {}
    tags = audio.tags
    album = (tags.get("album") or [None])[0]  # pyright: ignore[reportAttributeAccessIssue,reportOptionalMemberAccess]
    num = (tags.get("tracknumber") or [""])[0]  # pyright: ignore[reportAttributeAccessIssue,reportOptionalMemberAccess]
    m = re.match(r"(\d+)", str(num))
    return {"album": album, "tracknumber": int(m.group(1)) if m else None}
