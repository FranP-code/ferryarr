from __future__ import annotations

import logging
import secrets

import pytest

from ferryarr.arr.client import ArrClient, ArrError, ReadOnlyViolation
from tests.fakearr import FakeArr


@pytest.mark.parametrize(
    ("app", "prefix"), [("radarr", "/api/v3"), ("sonarr", "/api/v3"), ("lidarr", "/api/v1")]
)
async def test_system_status_uses_the_right_api_and_key(app: str, prefix: str) -> None:
    key = secrets.token_hex(16)
    fake = FakeArr(app, key)
    async with ArrClient(app, "http://arr.test:1234/", key, transport=fake.transport) as c:  # type: ignore[arg-type]
        status = await c.system_status()
    assert status["appName"].lower() == app
    (req,) = fake.requests
    assert req.url.path == f"{prefix}/system/status"
    assert req.headers["X-Api-Key"] == key


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
async def test_readonly_client_refuses_non_get(method: str) -> None:
    key = secrets.token_hex(16)
    fake = FakeArr("radarr", key)
    async with ArrClient("radarr", "http://arr.test", key, readonly=True, transport=fake.transport) as c:
        with pytest.raises(ReadOnlyViolation):
            await c.request(method, "/command", json={"name": "RescanMovie"})
        with pytest.raises(ReadOnlyViolation):
            await c.post("/command", json={})
        with pytest.raises(ReadOnlyViolation):
            await c.put("/movie/1", json={})
        with pytest.raises(ReadOnlyViolation):
            await c.delete("/movie/1")
        assert (await c.get("/system/status"))["appName"] == "Radarr"
    # Nothing but the one GET reached the server.
    assert [r.method for r in fake.requests] == ["GET"]


async def test_writable_client_can_post() -> None:
    key = secrets.token_hex(16)
    fake = FakeArr("radarr", key)
    async with ArrClient("radarr", "http://arr.test", key, readonly=False, transport=fake.transport) as c:
        with pytest.raises(ArrError):  # the fake answers 404, but the request went out
            await c.post("/command", json={})
    assert [r.method for r in fake.requests] == ["POST"]


async def test_errors_and_repr_never_contain_the_key(caplog: pytest.LogCaptureFixture) -> None:
    key = secrets.token_hex(16)
    caplog.set_level(logging.DEBUG)
    c = ArrClient("sonarr", "http://127.0.0.1:9", key, timeout=1)
    assert key not in repr(c)
    with pytest.raises(ArrError) as exc:
        await c.system_status()
    await c.aclose()
    assert key not in str(exc.value)
    assert key not in caplog.text
    wrong = FakeArr("sonarr", secrets.token_hex(16))
    async with ArrClient("sonarr", "http://arr.test", key, transport=wrong.transport) as c2:
        with pytest.raises(ArrError) as exc2:
            await c2.system_status()
    assert "401" in str(exc2.value) and key not in str(exc2.value)
