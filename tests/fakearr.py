"""An in-process fake *arr (Radarr/Sonarr v3, Lidarr v1) built from recorded responses."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

FIXTURES = Path(__file__).parent / "fixtures" / "arr"
PREFIX = {"radarr": "/api/v3", "sonarr": "/api/v3", "lidarr": "/api/v1"}


class FakeArr:
    def __init__(self, app: str, api_key: str) -> None:
        self.app = app
        self.api_key = api_key
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("X-Api-Key") != self.api_key:
            return httpx.Response(401, json={"error": "Unauthorized"})
        path = request.url.path
        if path == f"{PREFIX[self.app]}/system/status" and request.method == "GET":
            data: Any = json.loads((FIXTURES / f"{self.app}-system-status.json").read_text())
            return httpx.Response(200, json=data)
        return httpx.Response(404, json={"message": "NotFound"})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)
