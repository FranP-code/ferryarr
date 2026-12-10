"""Async *arr HTTP clients (Radarr v3, Sonarr v3, Lidarr v1).

- ``X-Api-Key`` auth; the key never appears in logs, errors or ``repr``.
- Timeouts on every call; GETs are retried on 5xx and transport errors with a short backoff. Writes are
  not retried (a POST that timed out may still have happened).
- ``readonly=True`` (selftest mode) refuses every method but GET, before anything goes on the wire.
- ``RadarrClient`` / ``SonarrClient`` / ``LidarrClient`` add the typed calls the import needs: library,
  lookup, add (never with a search), languages, root folders, quality profiles, manual import, commands,
  files and history.

Verified against Radarr 6.4 and Sonarr 4.0 (recorded in ``tests/fixtures/arr``):

- ``GET /manualimport`` must be called with ``folder`` only. Passing ``movieId``/``seriesId`` makes the *arr
  scan the item's *library* folder instead (and Radarr answers 500 when that folder doesn't exist yet). The
  target is set per file in the ``ManualImport`` command instead.
- The ``ManualImport`` command imports files even when the scan rejected them ("Sample", "Not an upgrade",
  "Unknown Series"): the explicit file list wins. For Radarr it **replaces** an existing movie file.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, ClassVar

import httpx

from ferryarr.config import ArrApp, Settings
from ferryarr.pathmap import to_arr_path

log = logging.getLogger("ferryarr.arr")

API_PREFIX: dict[ArrApp, str] = {"radarr": "/api/v3", "sonarr": "/api/v3", "lidarr": "/api/v1"}
RETRY_STATUSES = frozenset({500, 502, 503, 504})
TERMINAL_COMMAND_STATES = frozenset({"completed", "failed", "aborted", "cancelled", "orphaned"})


class ArrError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class ReadOnlyViolation(ArrError):
    """A non-GET call in read-only (selftest) mode."""


class LanguageNotFound(ArrError):
    """The configured language name is not in the *arr's language list."""


class ArrClient:
    retries: int = 2
    retry_delay: float = 0.5

    def __init__(
        self,
        app: ArrApp,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 15.0,
        readonly: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        path_map: str = "",
    ) -> None:
        self.app = app
        self.base_url = base_url.rstrip("/")
        self.readonly = readonly
        self.path_map = path_map
        self._api_key = api_key
        self._client = httpx.AsyncClient(
            base_url=self.base_url + API_PREFIX[app],
            headers={"X-Api-Key": api_key, "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
            trust_env=False,
        )

    @classmethod
    def from_settings(
        cls,
        app: ArrApp,
        settings: Settings,
        *,
        readonly: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> Any:
        key = settings.arr_api_key(app)
        if not (settings.arr_url(app) and key):
            raise ArrError(f"{app} is not configured")
        klass: type[ArrClient] = CLIENTS.get(app, ArrClient)
        return klass(
            app,
            settings.arr_url(app),
            key,
            timeout=settings.arr_timeout,
            readonly=readonly,
            transport=transport,
            path_map=settings.arr_path_map,
        )

    def __repr__(self) -> str:
        name = type(self).__name__
        return f"{name}(app={self.app!r}, base_url={self.base_url!r}, readonly={self.readonly})"

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        method = method.upper()
        if self.readonly and method != "GET":
            raise ReadOnlyViolation(
                f"{self.app}: {method} {path} refused, client is read-only (selftest mode)"
            )
        attempts = 1 + (self.retries if method == "GET" else 0)
        for attempt in range(attempts):
            last = attempt == attempts - 1
            try:
                resp = await self._client.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                if not last:
                    await asyncio.sleep(self.retry_delay * (2**attempt))
                    continue
                raise ArrError(
                    f"{self.app}: {method} {path} failed: {type(exc).__name__}: {self._scrub(str(exc))}"
                ) from None
            if resp.status_code in RETRY_STATUSES and not last:
                log.info("%s: %s %s returned %s, retrying", self.app, method, path, resp.status_code)
                await asyncio.sleep(self.retry_delay * (2**attempt))
                continue
            if resp.status_code >= 400:
                raise ArrError(
                    f"{self.app}: {method} {path} returned HTTP {resp.status_code}{self._message(resp)}",
                    status=resp.status_code,
                )
            if not resp.content:
                return None
            return resp.json()
        raise AssertionError("unreachable")  # pragma: no cover

    def _message(self, resp: httpx.Response) -> str:
        """The *arr's own error text (validation errors, "movie exists", ...), scrubbed and shortened."""
        try:
            data = resp.json()
        except ValueError:
            return ""
        parts: list[str] = []
        items = data if isinstance(data, list) else [data]
        for item in items[:3]:
            if isinstance(item, dict):
                msg = item.get("errorMessage") or item.get("message")
                if isinstance(msg, str) and msg:
                    parts.append(msg)
        return (": " + self._scrub("; ".join(parts))[:300]) if parts else ""

    def _scrub(self, text: str) -> str:
        return text.replace(self._api_key, "***") if self._api_key else text

    async def get(self, path: str, **params: Any) -> Any:
        return await self.request("GET", path, params=params or None)

    async def post(self, path: str, json: Any = None) -> Any:
        return await self.request("POST", path, json=json)

    async def put(self, path: str, json: Any = None) -> Any:
        return await self.request("PUT", path, json=json)

    async def delete(self, path: str) -> Any:
        return await self.request("DELETE", path)

    # --- shared typed calls -------------------------------------------------------------------------
    async def system_status(self) -> dict[str, Any]:
        return await self.get("/system/status")

    async def root_folders(self) -> list[dict[str, Any]]:
        return await self.get("/rootfolder")

    async def quality_profiles(self) -> list[dict[str, Any]]:
        return await self.get("/qualityprofile")

    async def quality_definitions(self) -> list[dict[str, Any]]:
        return await self.get("/qualitydefinition")

    async def languages(self) -> list[dict[str, Any]]:
        return await self.get("/language")

    async def language_by_name(self, name: str) -> dict[str, Any]:
        """``{"id", "name"}`` for a language name (case-insensitive), never a hard-coded id."""
        langs = await self.languages()
        wanted = name.strip().casefold()
        for lang in langs:
            if str(lang.get("name", "")).casefold() == wanted:
                return {"id": lang["id"], "name": lang["name"]}
        known = ", ".join(str(lang.get("name")) for lang in langs)
        raise LanguageNotFound(f"{self.app}: unknown language {name!r}; this {self.app} knows: {known}")

    def arr_path(self, local_path: str) -> str:
        """A local path as the *arr sees it (``FERRYARR_ARR_PATH_MAP``)."""
        return to_arr_path(local_path, self.path_map)

    async def manual_import_scan(self, folder: str) -> list[dict[str, Any]]:
        """Candidates in a folder (``folder`` is the *arr's view of the path). Folder only, see the module
        docstring."""
        return await self.get("/manualimport", folder=folder, filterExistingFiles="false")

    async def manual_import(self, files: list[dict[str, Any]], import_mode: str = "move") -> dict[str, Any]:
        body = {"name": "ManualImport", "importMode": import_mode, "files": files}
        return await self.post("/command", body)

    async def command(self, command_id: int) -> dict[str, Any]:
        return await self.get(f"/command/{command_id}")

    async def wait_command(
        self, command_id: int, *, timeout: float = 600.0, interval: float = 1.0
    ) -> dict[str, Any]:
        """Poll ``/command/{id}`` until it reaches a terminal state (or time out)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            cmd = await self.command(command_id)
            if cmd.get("status") in TERMINAL_COMMAND_STATES:
                return cmd
            if loop.time() >= deadline:
                status = cmd.get("status")
                raise ArrError(f"{self.app}: command {command_id} still {status} after {timeout:.0f}s")
            await asyncio.sleep(interval)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> Any:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()


class RadarrClient(ArrClient):
    kind: ClassVar[str] = "movie"

    async def movies(self) -> list[dict[str, Any]]:
        return await self.get("/movie")

    async def movie(self, movie_id: int) -> dict[str, Any]:
        return await self.get(f"/movie/{movie_id}")

    async def lookup(self, term: str) -> list[dict[str, Any]]:
        return await self.get("/movie/lookup", term=term)

    async def lookup_tmdb(self, tmdb_id: int) -> dict[str, Any]:
        return await self.get("/movie/lookup/tmdb", tmdbId=tmdb_id)

    async def add_movie(
        self, item: dict[str, Any], *, root_folder: str, quality_profile_id: int, monitored: bool = True
    ) -> dict[str, Any]:
        """Add a movie from a lookup result. Never searches: ``searchForMovie`` is always false."""
        body = {k: v for k, v in item.items() if k not in ("id", "addOptions")}
        body.update(
            rootFolderPath=root_folder,
            qualityProfileId=quality_profile_id,
            monitored=monitored,
            minimumAvailability=item.get("minimumAvailability") or "released",
            addOptions={"searchForMovie": False, "monitor": "movieOnly"},
        )
        return await self.post("/movie", body)

    async def movie_files(self, movie_id: int) -> list[dict[str, Any]]:
        return await self.get("/moviefile", movieId=movie_id)

    async def history(self, movie_id: int) -> list[dict[str, Any]]:
        return await self.get("/history/movie", movieId=movie_id)


class SonarrClient(ArrClient):
    kind: ClassVar[str] = "series"

    async def series_list(self) -> list[dict[str, Any]]:
        return await self.get("/series")

    async def series(self, series_id: int) -> dict[str, Any]:
        return await self.get(f"/series/{series_id}")

    async def lookup(self, term: str) -> list[dict[str, Any]]:
        return await self.get("/series/lookup", term=term)

    async def add_series(
        self, item: dict[str, Any], *, root_folder: str, quality_profile_id: int, monitored: bool = True
    ) -> dict[str, Any]:
        """Add a series from a lookup result. Never searches: both search flags are always false."""
        body = {k: v for k, v in item.items() if k not in ("id", "addOptions")}
        body.update(
            rootFolderPath=root_folder,
            qualityProfileId=quality_profile_id,
            monitored=monitored,
            seasonFolder=True,
            addOptions={
                "searchForMissingEpisodes": False,
                "searchForCutoffUnmetEpisodes": False,
                "monitor": "all",
            },
        )
        return await self.post("/series", body)

    async def episodes(self, series_id: int) -> list[dict[str, Any]]:
        return await self.get("/episode", seriesId=series_id)

    async def episode_files(self, series_id: int) -> list[dict[str, Any]]:
        return await self.get("/episodefile", seriesId=series_id)

    async def history(self, series_id: int) -> list[dict[str, Any]]:
        return await self.get("/history/series", seriesId=series_id)


class LidarrClient(ArrClient):
    """Lidarr v1. Verified against Lidarr 3.1.6 (recorded in ``tests/fixtures/arr/lidarr-*``):

    - ``GET /manualimport?folder=…&artistId=…`` scans ``folder`` (unlike Radarr/Sonarr, the artist id doesn't
      redirect the scan to the library folder); it only narrows the album match to that artist.
    - The ``ManualImport`` command takes ``artistId``, ``albumId``, ``albumReleaseId`` and ``trackIds`` per
      file and imports even files the scan rejected ("Couldn't find similar album", "Has missing tracks").
    - Imports show up in ``/history/artist`` as ``trackFileImported`` with ``droppedPath`` / ``importedPath``.
    - There is no per-file language for music: nothing is forced.
    """

    kind: ClassVar[str] = "album"

    async def artists(self) -> list[dict[str, Any]]:
        return await self.get("/artist")

    async def artist(self, artist_id: int) -> dict[str, Any]:
        return await self.get(f"/artist/{artist_id}")

    async def albums(self, artist_id: int | None = None) -> list[dict[str, Any]]:
        return await (self.get("/album", artistId=artist_id) if artist_id else self.get("/album"))

    async def album(self, album_id: int) -> dict[str, Any]:
        return await self.get(f"/album/{album_id}")

    async def lookup(self, term: str) -> list[dict[str, Any]]:
        """Albums (with their artist) for a search term; ``lidarr:<album MBID>`` finds one album."""
        return await self.get("/album/lookup", term=term)

    async def lookup_artist(self, term: str) -> list[dict[str, Any]]:
        return await self.get("/artist/lookup", term=term)

    async def metadata_profiles(self) -> list[dict[str, Any]]:
        return await self.get("/metadataprofile")

    async def add_album(
        self,
        item: dict[str, Any],
        *,
        root_folder: str,
        quality_profile_id: int,
        metadata_profile_id: int,
    ) -> dict[str, Any]:
        """Add one album (and its artist when it's new) from an album lookup result. Never searches: the
        album gets ``searchForNewAlbum: false`` and a new artist ``searchForMissingAlbums: false`` with only
        this album monitored (``monitor: none`` + ``albumsToMonitor``), verified on Lidarr 3.1."""
        body = {k: v for k, v in item.items() if k not in ("id", "addOptions")}
        artist = {k: v for k, v in (item.get("artist") or {}).items() if k != "addOptions"}
        artist.update(
            rootFolderPath=artist.get("rootFolderPath") or root_folder,
            qualityProfileId=artist.get("qualityProfileId") or quality_profile_id,
            metadataProfileId=artist.get("metadataProfileId") or metadata_profile_id,
            monitored=True,
            monitorNewItems=artist.get("monitorNewItems") if artist.get("id") else "none",
            addOptions={
                "monitor": "none",
                "albumsToMonitor": [item.get("foreignAlbumId")],
                "monitored": True,
                "searchForMissingAlbums": False,
            },
        )
        body.update(
            monitored=True,
            anyReleaseOk=True,
            artist=artist,
            addOptions={"searchForNewAlbum": False},
        )
        return await self.post("/album", body)

    async def tracks(self, album_id: int) -> list[dict[str, Any]]:
        return await self.get("/track", albumId=album_id)

    async def track_files(self, album_id: int) -> list[dict[str, Any]]:
        return await self.get("/trackfile", albumId=album_id)

    async def history(self, artist_id: int, album_id: int | None = None) -> list[dict[str, Any]]:
        if album_id:
            return await self.get("/history/artist", artistId=artist_id, albumId=album_id)
        return await self.get("/history/artist", artistId=artist_id)

    async def manual_import_scan_artist(self, folder: str, artist_id: int) -> list[dict[str, Any]]:
        return await self.get("/manualimport", folder=folder, artistId=artist_id, filterExistingFiles="false")


CLIENTS: dict[str, type[ArrClient]] = {
    "radarr": RadarrClient,
    "sonarr": SonarrClient,
    "lidarr": LidarrClient,
}
