"""An in-process fake *arr (Radarr/Sonarr v3, Lidarr v1) built from recorded real responses.

The fixtures in ``tests/fixtures/arr`` were recorded from Radarr 6.4.4 and Sonarr 4.0.20 (linuxserver
images) and trimmed. The fake is stateful where the import flow needs it:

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
        if app == "radarr" and not empty_library:
            for m in load("radarr-movie-list"):
                self.items[m["id"]] = dict(m, hasFile=False, movieFileId=0)
        if app == "sonarr" and not empty_library:
            for s in load("sonarr-series-list"):
                self.items[s["id"]] = dict(s)
            self.episodes = [dict(e, hasFile=False, episodeFileId=0) for e in load("sonarr-episode-list")]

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
        if app == "lidarr":
            return None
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

    # --- manual import ------------------------------------------------------------------------------
    def scan(self, q: dict[str, str]) -> list[dict[str, Any]]:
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
