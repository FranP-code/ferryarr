"""Plugin registry.

Order matters: ``find`` returns the first plugin whose ``match`` claims the URL. Specific host plugins go
first, then the yt-dlp fallback (it only claims URLs a non-generic yt-dlp extractor supports), and the generic
HTTP plugin is the catch-all, last.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from ferryarr.hosts.base import HostPlugin, PluginContext

STATS_WINDOW = 50


@dataclass
class HostStats:
    recent: deque[bool] = field(default_factory=lambda: deque(maxlen=STATS_WINDOW))
    last_error: str | None = None
    last_at: datetime | None = None

    def record(self, ok: bool, error: str | None = None) -> None:
        self.recent.append(ok)
        self.last_at = datetime.now(UTC)
        if not ok:
            self.last_error = error

    def as_dict(self) -> dict[str, Any]:
        ok = sum(1 for r in self.recent if r)
        return {
            "success": ok,
            "failure": len(self.recent) - ok,
            "last_error": self.last_error,
            "last_at": self.last_at.isoformat() if self.last_at else None,
        }


def _always_enabled(_name: str) -> bool:
    return True


class Registry:
    def __init__(self, plugins: list[HostPlugin], enabled: Callable[[str], bool] = _always_enabled) -> None:
        self.plugins = plugins
        self.enabled = enabled
        self.stats: dict[str, HostStats] = {p.name: HostStats() for p in plugins}

    def find(self, url: str) -> HostPlugin | None:
        """The plugin that owns ``url`` (disabled plugins still own their URLs; callers check ``enabled``)."""
        return next((p for p in self.plugins if p.match(url)), None)

    def get(self, name: str) -> HostPlugin | None:
        return next((p for p in self.plugins if p.name == name), None)

    def is_enabled(self, name: str) -> bool:
        return self.enabled(name)

    def record(self, name: str, ok: bool, error: str | None = None) -> None:
        self.stats.setdefault(name, HostStats()).record(ok, error)

    def describe(self, config: Callable[[str], Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
        out = []
        for p in self.plugins:
            item: dict[str, Any] = {
                "name": p.name,
                "label": p.label or p.name,
                "domains": list(p.domains),
                "capabilities": {
                    "folders": p.capabilities.folders,
                    "resume": p.capabilities.resume,
                    "needs_account": p.capabilities.needs_account,
                    "account": p.capabilities.account,
                    "captcha": p.capabilities.captcha,
                },
                "credential_fields": list(p.credential_fields),
                "default_concurrency": p.default_concurrency,
                "stats": self.stats[p.name].as_dict(),
            }
            if config is not None:
                item.update(config(p.name))
            out.append(item)
        return out

    async def aclose(self) -> None:
        for p in self.plugins:
            await p.aclose()


def build_plugins(ctx: PluginContext) -> list[HostPlugin]:
    from ferryarr.hosts.dropbox import DropboxPlugin
    from ferryarr.hosts.gdrive import GoogleDrivePlugin
    from ferryarr.hosts.gofile import GofilePlugin
    from ferryarr.hosts.http import GenericHttpPlugin
    from ferryarr.hosts.mediafire import MediafirePlugin
    from ferryarr.hosts.mega import MegaPlugin
    from ferryarr.hosts.onedrive import OneDrivePlugin
    from ferryarr.hosts.onefichier import OneFichierPlugin
    from ferryarr.hosts.pixeldrain import PixeldrainPlugin
    from ferryarr.hosts.ytdlp import YtDlpPlugin

    classes: list[type[HostPlugin]] = [
        MediafirePlugin,
        GoogleDrivePlugin,
        MegaPlugin,
        PixeldrainPlugin,
        DropboxPlugin,
        OneDrivePlugin,
        GofilePlugin,
        OneFichierPlugin,
        YtDlpPlugin,  # after every specific host: it only claims what yt-dlp supports and nobody else does
        GenericHttpPlugin,  # catch-all
    ]
    return [cls(ctx) for cls in classes]


def build_registry(
    client: httpx.AsyncClient,
    *,
    base_urls: Mapping[str, str] | None = None,
    credentials: Callable[[str], dict[str, str]] | None = None,
    enabled: Callable[[str], bool] | None = None,
) -> Registry:
    ctx = PluginContext(client=client, base_urls=dict(base_urls or {}))
    if credentials is not None:
        ctx.credentials = credentials
    return Registry(build_plugins(ctx), enabled=enabled or _always_enabled)
