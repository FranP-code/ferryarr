"""Plugin registry. Specific host plugins go first; the generic HTTP plugin is the catch-all, last."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from ferryarr.hosts.base import HostPlugin
from ferryarr.hosts.http import GenericHttpPlugin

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


class Registry:
    def __init__(self, plugins: list[HostPlugin]) -> None:
        self.plugins = plugins
        self.stats: dict[str, HostStats] = {p.name: HostStats() for p in plugins}

    def find(self, url: str) -> HostPlugin | None:
        return next((p for p in self.plugins if p.match(url)), None)

    def get(self, name: str) -> HostPlugin | None:
        return next((p for p in self.plugins if p.name == name), None)

    def record(self, name: str, ok: bool, error: str | None = None) -> None:
        self.stats.setdefault(name, HostStats()).record(ok, error)

    def describe(self) -> list[dict[str, Any]]:
        return [
            {
                "name": p.name,
                "domains": list(p.domains),
                "capabilities": {
                    "folders": p.capabilities.folders,
                    "resume": p.capabilities.resume,
                    "needs_account": p.capabilities.needs_account,
                },
                "default_concurrency": p.default_concurrency,
                "stats": self.stats[p.name].as_dict(),
            }
            for p in self.plugins
        ]

    async def aclose(self) -> None:
        for p in self.plugins:
            await p.aclose()


def build_registry(client: httpx.AsyncClient) -> Registry:
    # M2 adds mediafire, gdrive, mega, pixeldrain, dropbox, ... before the generic plugin and yt-dlp.
    plugins: list[HostPlugin] = [GenericHttpPlugin(client)]
    return Registry(plugins)
