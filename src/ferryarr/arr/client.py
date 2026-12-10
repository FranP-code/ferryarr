"""A minimal *arr HTTP client.

- ``X-Api-Key`` auth; the key never appears in logs, errors or ``repr``.
- ``readonly=True`` (selftest mode) refuses every method but GET, before anything goes on the wire.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from ferryarr.config import ArrApp, Settings

log = logging.getLogger("ferryarr.arr")

API_PREFIX: dict[ArrApp, str] = {"radarr": "/api/v3", "sonarr": "/api/v3", "lidarr": "/api/v1"}


class ArrError(Exception):
    pass


class ReadOnlyViolation(ArrError):
    """A non-GET call in read-only (selftest) mode."""


class ArrClient:
    def __init__(
        self,
        app: ArrApp,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 15.0,
        readonly: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.app = app
        self.base_url = base_url.rstrip("/")
        self.readonly = readonly
        self._api_key = api_key
        self._client = httpx.AsyncClient(
            base_url=self.base_url + API_PREFIX[app],
            headers={"X-Api-Key": api_key, "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
            trust_env=False,
        )

    @classmethod
    def from_settings(cls, app: ArrApp, settings: Settings, *, readonly: bool = False) -> ArrClient:
        key = settings.arr_api_key(app)
        if not (settings.arr_url(app) and key):
            raise ArrError(f"{app} is not configured")
        return cls(app, settings.arr_url(app), key, timeout=settings.arr_timeout, readonly=readonly)

    def __repr__(self) -> str:
        return f"ArrClient(app={self.app!r}, base_url={self.base_url!r}, readonly={self.readonly})"

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        method = method.upper()
        if self.readonly and method != "GET":
            raise ReadOnlyViolation(
                f"{self.app}: {method} {path} refused, client is read-only (selftest mode)"
            )
        try:
            resp = await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise ArrError(
                f"{self.app}: {method} {path} failed: {type(exc).__name__}: {self._scrub(str(exc))}"
            ) from None
        if resp.status_code >= 400:
            raise ArrError(f"{self.app}: {method} {path} returned HTTP {resp.status_code}")
        if not resp.content:
            return None
        return resp.json()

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

    async def system_status(self) -> dict[str, Any]:
        return await self.get("/system/status")

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> ArrClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()
