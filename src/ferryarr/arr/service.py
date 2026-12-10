"""*arr targets for the API and the engine: clients from settings, a cached library, lookups, and adding
an item without a search."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

from ferryarr.arr.client import CLIENTS, ArrClient, ArrError, RadarrClient, SonarrClient
from ferryarr.config import ARR_APPS, ArrApp, Settings

TARGET_APPS = ("radarr", "sonarr")
LIBRARY_TTL = 300.0


class TargetError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


def _image(item: dict[str, Any]) -> str | None:
    for img in item.get("images") or []:
        if img.get("coverType") == "poster":
            return img.get("remoteUrl") or img.get("url")
    return None


def movie_view(m: dict[str, Any]) -> dict[str, Any]:
    mf = m.get("movieFile") or {}
    return {
        "app": "radarr",
        "id": m.get("id") or None,
        "title": m.get("title"),
        "year": m.get("year"),
        "tmdb_id": m.get("tmdbId"),
        "in_library": bool(m.get("id")),
        "has_file": bool(m.get("hasFile")),
        "file": (
            {
                "quality": ((mf.get("quality") or {}).get("quality") or {}).get("name"),
                "languages": [x.get("name") for x in mf.get("languages") or []],
                "size": mf.get("size"),
                "relative_path": mf.get("relativePath"),
            }
            if m.get("hasFile") and mf
            else None
        ),
        "path": m.get("path"),
        "poster": _image(m),
    }


def series_view(s: dict[str, Any]) -> dict[str, Any]:
    stats = s.get("statistics") or {}
    return {
        "app": "sonarr",
        "id": s.get("id") or None,
        "title": s.get("title"),
        "year": s.get("year"),
        "tvdb_id": s.get("tvdbId"),
        "in_library": bool(s.get("id")),
        "episode_files": stats.get("episodeFileCount"),
        "episodes": stats.get("episodeCount"),
        "series_type": s.get("seriesType"),
        "path": s.get("path"),
        "poster": _image(s),
    }


def target_title(item: dict[str, Any]) -> str:
    title = str(item.get("title") or "?")
    year = item.get("year")
    return f"{title} ({year})" if year and f"({year})" not in title else title


def target_meta(item: dict[str, Any]) -> dict[str, Any]:
    """What a package keeps about its target for the UI (``Package.target_meta``)."""
    return {"poster": item.get("poster"), "year": item.get("year")}


class ArrService:
    def __init__(
        self,
        settings: Settings,
        *,
        get_setting: Callable[[str], Any] | None = None,
        settings_provider: Callable[[], Settings] | None = None,
        transport_factory: Callable[[str], httpx.AsyncBaseTransport | None] | None = None,
    ) -> None:
        self._settings = settings
        self._settings_provider = settings_provider
        self._get_setting = get_setting or (lambda key: getattr(settings, key))
        self._transport_factory = transport_factory
        self._library: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    @property
    def settings(self) -> Settings:
        """The effective settings (the *arr URLs and keys may come from the UI)."""
        return self._settings_provider() if self._settings_provider else self._settings

    def invalidate_all(self) -> None:
        self._library.clear()

    def _default(self, app: str, kind: str) -> Any:
        """Per-app default (``default_root_folders[app]``), else the global one (``default_root_folder``)."""
        per_app: dict[str, str] = self._get_setting(f"default_{kind}s") or {}
        return per_app.get(app) or self._get_setting(f"default_{kind}") or None

    def configured(self, app: str) -> bool:
        return app in TARGET_APPS and self.settings.arr_configured(app)  # type: ignore[arg-type]

    def client(self, app: str) -> Any:
        if app not in TARGET_APPS:
            raise TargetError(f"unknown app {app!r}: expected radarr or sonarr")
        if not self.configured(app):
            raise TargetError(
                f"{app} is not configured (set its URL and API key in Settings, or "
                f"FERRYARR_{app.upper()}_URL and _API_KEY)",
                409,
            )
        transport = self._transport_factory(app) if self._transport_factory else None
        return ArrClient.from_settings(app, self.settings, transport=transport)  # type: ignore[arg-type]

    async def test_connection(
        self, app: ArrApp, url: str | None = None, api_key: str | None = None
    ) -> dict[str, Any]:
        """``GET system/status`` through a read-only client, with the given URL/key or else the effective
        ones. Never raises and never echoes the key."""
        assert app in ARR_APPS
        eff = self.settings
        url = (url or "").strip() or eff.arr_url(app)
        key = (api_key or "").strip() or eff.arr_api_key(app)
        if not (url and key):
            return {"ok": False, "version": None, "error": "not configured"}
        if not url.lower().startswith(("http://", "https://")):
            return {"ok": False, "version": None, "error": "the URL must start with http:// or https://"}
        transport = self._transport_factory(app) if self._transport_factory else None
        klass: type[ArrClient] = CLIENTS.get(app, ArrClient)
        try:
            async with klass(
                app, url, key, timeout=eff.arr_timeout, readonly=True, transport=transport
            ) as client:
                status = await client.system_status()
            version = status.get("version") if isinstance(status, dict) else None
            if not version:
                return {"ok": False, "version": None, "error": f"{app}: no version in system/status"}
        except Exception as exc:
            message = str(exc) if isinstance(exc, ArrError) else f"{app}: {type(exc).__name__}: {exc}"
            return {"ok": False, "version": None, "error": message.replace(key, "***")}
        return {"ok": True, "version": str(version), "error": None}

    # --- library ----------------------------------------------------------------------------------
    async def library(self, app: str, *, refresh: bool = False) -> list[dict[str, Any]]:
        cached = self._library.get(app)
        if cached and not refresh and time.monotonic() - cached[0] < LIBRARY_TTL:
            return cached[1]
        async with self.client(app) as c:
            raw = await (c.movies() if isinstance(c, RadarrClient) else c.series_list())
        view = movie_view if app == "radarr" else series_view
        items = sorted((view(x) for x in raw), key=lambda x: str(x["title"]).casefold())
        self._library[app] = (time.monotonic(), items)
        return items

    def invalidate(self, app: str) -> None:
        self._library.pop(app, None)

    async def search(self, app: str, query: str, *, refresh: bool = False) -> list[dict[str, Any]]:
        items = await self.library(app, refresh=refresh)
        q = query.strip().casefold()
        if not q:
            return items
        words = q.split()
        return [i for i in items if all(w in f"{i['title']} {i.get('year') or ''}".casefold() for w in words)]

    async def item(self, app: str, item_id: int) -> dict[str, Any]:
        async with self.client(app) as c:
            try:
                raw = await (c.movie(item_id) if isinstance(c, RadarrClient) else c.series(item_id))
            except ArrError as exc:
                if exc.status == 404:
                    raise TargetError(f"{app} has no item {item_id}", 404) from None
                raise
        return movie_view(raw) if app == "radarr" else series_view(raw)

    # --- lookup / add -----------------------------------------------------------------------------
    async def lookup(self, app: str, term: str) -> list[dict[str, Any]]:
        term = term.strip()
        if not term:
            return []
        async with self.client(app) as c:
            if isinstance(c, RadarrClient) and term.lower().startswith("tmdb:") and term[5:].isdigit():
                raw = [await c.lookup_tmdb(int(term[5:]))]
            else:
                raw = await c.lookup(term)
        view = movie_view if app == "radarr" else series_view
        items = [view(x) for x in raw[:25]]
        # Lookups don't always say what's already added (the TMDB lookup never does): use the library.
        key = "tmdb_id" if app == "radarr" else "tvdb_id"
        library = {i[key]: i for i in await self.library(app) if i.get(key)}
        return [library.get(i[key], i) if not i["in_library"] else i for i in items]

    async def options(self, app: str) -> dict[str, Any]:
        """Root folders, quality profiles and the language list, plus the configured defaults."""
        async with self.client(app) as c:
            roots = await c.root_folders()
            profiles = await c.quality_profiles()
            langs = await c.languages()
            definitions = await c.quality_definitions()
        return {
            "root_folders": [{"id": r.get("id"), "path": r.get("path")} for r in roots],
            "quality_profiles": [{"id": p.get("id"), "name": p.get("name")} for p in profiles],
            "languages": [{"id": x.get("id"), "name": x.get("name")} for x in langs],
            "qualities": [
                {"id": (d.get("quality") or {}).get("id"), "name": (d.get("quality") or {}).get("name")}
                for d in definitions
            ],
            "defaults": {
                "root_folder": self._default(app, "root_folder"),
                "quality_profile": self._default(app, "quality_profile"),
                "language": self._get_setting("default_language"),
            },
        }

    async def add(
        self,
        app: str,
        *,
        tmdb_id: int | None = None,
        tvdb_id: int | None = None,
        root_folder: str | None = None,
        quality_profile: str | int | None = None,
    ) -> dict[str, Any]:
        """Add a movie (by TMDB id) or a series (by TVDB id): monitored, never searched. When it's already
        in the library, the existing item comes back (``added: false``)."""
        async with self.client(app) as c:
            # The library is checked first: Radarr's /movie/lookup/tmdb carries no `id` even for a movie
            # that is already added (verified on Radarr 6.4), so the lookup can't tell. Root folder and
            # profile only matter for a new item, so they're resolved after.

            async def creation_options() -> tuple[str, int]:
                roots = await c.root_folders()
                profiles = await c.quality_profiles()
                root = _pick_root(roots, root_folder or self._default(app, "root_folder"))
                wanted_profile = quality_profile or self._default(app, "quality_profile")
                return root, _pick_profile(profiles, wanted_profile)

            if isinstance(c, RadarrClient):
                if not tmdb_id:
                    raise TargetError("tmdb_id is required to add a movie")
                existing = next((m for m in await c.movies() if m.get("tmdbId") == tmdb_id), None)
                if existing is not None:
                    return {"added": False, "item": movie_view(existing)}
                root, profile_id = await creation_options()
                found = await c.lookup_tmdb(tmdb_id)
                created = await c.add_movie(found, root_folder=root, quality_profile_id=profile_id)
                view = movie_view(created)
            else:
                assert isinstance(c, SonarrClient)
                if not tvdb_id:
                    raise TargetError("tvdb_id is required to add a series")
                existing = next((x for x in await c.series_list() if x.get("tvdbId") == tvdb_id), None)
                if existing is not None:
                    return {"added": False, "item": series_view(existing)}
                root, profile_id = await creation_options()
                results = await c.lookup(f"tvdb:{tvdb_id}")
                found_s = next((r for r in results if r.get("tvdbId") == tvdb_id), None)
                if found_s is None:
                    raise TargetError(f"sonarr found no series with tvdbId {tvdb_id}", 404)
                created = await c.add_series(found_s, root_folder=root, quality_profile_id=profile_id)
                view = series_view(created)
        self.invalidate(app)
        return {"added": True, "item": view}


def _pick_root(roots: list[dict[str, Any]], wanted: str | None) -> str:
    paths = [str(r.get("path", "")).rstrip("/") for r in roots]
    if wanted:
        w = str(wanted).rstrip("/")
        if w in paths:
            return w
        raise TargetError(f"root folder {wanted!r} is not configured in the *arr (known: {', '.join(paths)})")
    if len(paths) == 1:
        return paths[0]
    if not paths:
        raise TargetError("the *arr has no root folder: add one in its settings first")
    raise TargetError(f"several root folders, pick one: {', '.join(paths)}")


def _pick_profile(profiles: list[dict[str, Any]], wanted: str | int | None) -> int:
    if wanted not in (None, ""):
        for p in profiles:
            if str(p.get("id")) == str(wanted) or str(p.get("name", "")).casefold() == str(wanted).casefold():
                return int(p["id"])
        names = ", ".join(str(p.get("name")) for p in profiles)
        raise TargetError(f"quality profile {wanted!r} not found (known: {names})")
    if not profiles:
        raise TargetError("the *arr has no quality profile")
    return int(profiles[0]["id"])
