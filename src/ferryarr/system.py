"""``GET /api/system``: versions, tools, *arr reachability, disk and DB. Never returns a secret."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import Any

from ferryarr.arr.client import ArrClient, ArrError
from ferryarr.buildinfo import build_info
from ferryarr.config import ARR_APPS, ArrApp, Settings
from ferryarr.engine.disk import free_bytes
from ferryarr.tools import tool_versions


async def arr_status(app: ArrApp, settings: Settings, *, readonly: bool = True) -> dict[str, Any]:
    if not settings.arr_configured(app):
        return {"configured": False, "reachable": False, "version": None}
    try:
        async with ArrClient.from_settings(app, settings, readonly=readonly) as client:
            status = await client.system_status()
        return {"configured": True, "reachable": True, "version": status.get("version")}
    except ArrError as exc:
        return {"configured": True, "reachable": False, "version": None, "error": str(exc)}


async def system_info(settings: Settings) -> dict[str, Any]:
    tools, *arr = await asyncio.gather(tool_versions(), *(arr_status(a, settings) for a in ARR_APPS))
    try:
        free: int | None = free_bytes(settings.download_dir)
    except OSError:
        free = None
    return {
        **asdict(build_info()),
        "tools": {k: v["version"] for k, v in tools.items()},
        "arr": dict(zip(ARR_APPS, arr, strict=True)),
        "download_dir": {"path": str(settings.download_dir), "free_bytes": free},
        "db": db_info(settings),
    }


def db_info(settings: Settings) -> dict[str, Any]:
    """The SQLite file and its size (main file plus the ``-wal`` file when present)."""
    path = settings.database_path
    size: int | None = None
    try:
        size = path.stat().st_size
        wal = path.with_name(path.name + "-wal")
        if wal.exists():
            size += wal.stat().st_size
    except OSError:
        size = None
    return {"path": str(path), "size_bytes": size}
