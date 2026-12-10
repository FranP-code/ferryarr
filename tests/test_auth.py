"""FERRYARR_AUTH=none|basic|form and the API key, for the UI, the API, the SSE stream and /healthz. Also
URL_BASE with form auth, the login throttle, open-redirect and CSRF guards, and API key regeneration."""

from __future__ import annotations

import asyncio
import base64
import secrets
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from ferryarr.app import ConfigError, create_app
from ferryarr.auth import COOKIE, Authenticator
from tests.conftest import make_settings, wait_for

USER = "admin"


def _web(tmp_path: Path) -> Path:
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<html><head></head><body>ferryarr ui</body></html>")
    (web / "assets" / "app.js").write_text("console.log(1)")
    (web / "favicon.svg").write_text("<svg/>")
    return web


def auth_settings(tmp_path: Path, mode: str, **kw: Any):  # type: ignore[no-untyped-def]
    password = kw.pop("password", secrets.token_urlsafe(12))
    return make_settings(
        tmp_path,
        auth=mode,
        auth_username=USER,
        auth_password=SecretStr(password),
        web_dir=_web(tmp_path),
        **kw,
    ), password


@asynccontextmanager
async def app_client(settings: Any) -> AsyncIterator[httpx.AsyncClient]:
    """A real uvicorn server: SSE must stream through the auth middleware (ASGITransport buffers)."""
    import uvicorn

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    app = create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    await wait_for(lambda: server.started, what="uvicorn started")
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10) as c:
            c.app = app  # type: ignore[attr-defined]
            yield c
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 15)


def basic(user: str, password: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


async def sse_status(c: httpx.AsyncClient, path: str = "/api/v1/events", **kw: Any) -> tuple[int, str]:
    """Open the SSE stream and read its first event (or the error)."""

    async def run() -> tuple[int, str]:
        async with c.stream("GET", path, **kw) as r:
            if r.status_code != 200:
                await r.aread()
                return r.status_code, r.text
            async for line in r.aiter_lines():
                if line.startswith("event:"):
                    return 200, line
        return r.status_code, ""

    return await asyncio.wait_for(run(), 10)


async def _api_key(c: httpx.AsyncClient, **kw: Any) -> str:
    r = await c.get("/api/v1/settings/api_key", **kw)
    assert r.status_code == 200, r.text
    key = r.json()["api_key"]
    assert len(key) == 32
    return key


async def test_none_mode_everything_open(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, web_dir=_web(tmp_path))
    async with app_client(settings) as c:
        assert (await c.get("/healthz")).status_code == 200
        assert (await c.get("/")).status_code == 200
        assert (await c.get("/api/v1/packages")).status_code == 200
        assert await sse_status(c) == (200, "event: hello")
        assert 'name="password"' not in (await c.get("/login")).text  # no login form without form auth
        # An API key exists from the first start (for tools) even with auth off.
        key = await _api_key(c)
        server = (await c.get("/api/v1/settings/server")).json()
        assert server["auth"] == "none" and server["api_key_set"] is True
        assert key not in str(server)


async def test_basic_mode(tmp_path: Path) -> None:
    settings, password = auth_settings(tmp_path, "basic")
    async with app_client(settings) as c:
        good = basic(USER, password)
        # /healthz stays open
        assert (await c.get("/healthz")).json() == {"status": "ok"}
        # UI, API and SSE ask for credentials
        for path in ("/", "/queue", "/assets/app.js", "/api/v1/packages", "/api/system", "/api/docs"):
            r = await c.get(path)
            assert r.status_code == 401, path
            assert r.headers["www-authenticate"].startswith("Basic realm=")
        assert (await sse_status(c))[0] == 401
        assert (await c.get("/", headers=basic(USER, "wrong"))).status_code == 401
        assert (await c.get("/", headers=basic("root", password))).status_code == 401
        # ... and accept them
        r = await c.get("/", headers=good)
        assert r.status_code == 200 and "ferryarr ui" in r.text
        assert (await c.get("/api/v1/packages", headers=good)).status_code == 200
        assert await sse_status(c, headers=good) == (200, "event: hello")
        # the API key works on every route, as a header or a query parameter
        key = await _api_key(c, headers=good)
        assert (await c.get("/api/v1/packages", headers={"X-Api-Key": key})).status_code == 200
        assert (await c.get(f"/api/v1/packages?apikey={key}")).status_code == 200
        assert await sse_status(c, params={"apikey": key}) == (200, "event: hello")
        assert (await c.get("/api/v1/packages", headers={"X-Api-Key": key[:-1] + "x"})).status_code == 401
        r = await c.post("/api/v1/packages", json={"links": []}, headers={"X-Api-Key": key})
        assert r.status_code == 422  # through auth, refused by validation


async def test_form_mode(tmp_path: Path) -> None:
    settings, password = auth_settings(tmp_path, "form")
    async with app_client(settings) as c:
        assert (await c.get("/healthz")).status_code == 200
        # A page redirects to the login page, keeping where it was going; API and SSE get 401.
        r = await c.get("/add?links=https%3A%2F%2Fexample.com%2Fa")
        assert r.status_code == 302
        assert r.headers["location"] == "/login?next=%2Fadd%3Flinks%3Dhttps%253A%252F%252Fexample.com%252Fa"
        assert (await c.get("/api/v1/packages")).status_code == 401
        assert (await c.post("/api/v1/queue/pause")).status_code == 401
        assert (await sse_status(c))[0] == 401
        assert (await c.get("/favicon.svg")).status_code == 200

        page = await c.get("/login?next=/add")
        assert page.status_code == 200 and 'name="password"' in page.text
        assert 'value="/add"' in page.text

        r = await c.post("/login", data={"username": USER, "password": "nope", "next": "/add"})
        assert r.status_code == 401 and "Wrong user name or password" in r.text
        assert COOKIE not in r.headers.get("set-cookie", "")

        r = await c.post("/login", data={"username": USER, "password": password, "next": "/add?links=x"})
        assert r.status_code == 303 and r.headers["location"] == "/add?links=x"
        cookie = r.headers["set-cookie"]
        assert cookie.startswith(f"{COOKIE}=") and "HttpOnly" in cookie and "SameSite=Lax" in cookie
        assert "Secure" not in cookie  # plain http in the test
        # httpx keeps the cookie: the UI, API and SSE work now
        assert (await c.get("/")).status_code == 200
        assert (await c.get("/api/v1/packages")).status_code == 200
        assert await sse_status(c) == (200, "event: hello")
        assert (await c.post("/api/v1/queue/pause")).status_code == 200

        # a tampered cookie is refused
        value = c.cookies[COOKIE]
        c.cookies.set(COOKIE, value[:-2] + ("aa" if not value.endswith("aa") else "bb"))
        assert (await c.get("/api/v1/packages")).status_code == 401
        c.cookies.set(COOKIE, value)

        # logout clears it
        r = await c.get("/logout")
        assert r.status_code == 303 and r.headers["location"] == "/login"
        assert "Max-Age=0" in r.headers["set-cookie"]
        c.cookies.clear()
        assert (await c.get("/api/v1/packages")).status_code == 401

        # API key without a session
        key = await _api_key(c, headers={"X-Api-Key": await _key_from_store(c)})
        assert (await c.get("/api/v1/packages", headers={"X-Api-Key": key})).status_code == 200
        assert await sse_status(c, params={"apikey": key}) == (200, "event: hello")
        # a key in the query also opens a page (the bookmarklet's /add?apikey=... link)
        assert (await c.get(f"/add?apikey={key}")).status_code == 200


async def _key_from_store(c: httpx.AsyncClient) -> str:
    return c.app.state.ferryarr.store.api_key()  # type: ignore[attr-defined]


async def test_form_mode_https_and_url_base(tmp_path: Path) -> None:
    settings, password = auth_settings(tmp_path, "form", url_base="/ferryarr")
    async with app_client(settings) as c:
        assert (await c.get("/healthz")).status_code == 200  # root health check stays open
        assert (await c.get("/ferryarr/healthz")).status_code == 200
        r = await c.get("/ferryarr/queue")
        assert r.status_code == 302 and r.headers["location"] == "/ferryarr/login?next=%2Fqueue"
        page = await c.get("/ferryarr/login")
        assert 'action="/ferryarr/login"' in page.text
        r = await c.post(
            "/ferryarr/login",
            data={"username": USER, "password": password, "next": "/queue"},
            headers={"X-Forwarded-Proto": "https"},
        )
        assert r.status_code == 303 and r.headers["location"] == "/ferryarr/queue"
        assert "Path=/ferryarr" in r.headers["set-cookie"] and "Secure" in r.headers["set-cookie"]


async def test_form_open_redirect_and_throttle(tmp_path: Path) -> None:
    settings, password = auth_settings(tmp_path, "form")
    async with app_client(settings) as c:
        for nxt in ("https://evil.example/", "//evil.example/x", "/\\evil.example", "/login"):
            r = await c.post("/login", data={"username": USER, "password": password, "next": nxt})
            assert r.status_code == 303 and r.headers["location"] == "/", nxt
        for _ in range(10):
            r = await c.post("/login", data={"username": USER, "password": "wrong"})
            assert r.status_code == 401
        r = await c.post("/login", data={"username": USER, "password": password})
        assert r.status_code == 429  # locked for a while, even with the right password


async def test_cross_site_writes_refused_with_browser_credentials(tmp_path: Path) -> None:
    settings, password = auth_settings(tmp_path, "basic")
    async with app_client(settings) as c:
        good = basic(USER, password)
        cross = {**good, "Sec-Fetch-Site": "cross-site"}
        assert (await c.post("/api/v1/queue/pause", headers=cross)).status_code == 403
        assert (await c.get("/api/v1/packages", headers=cross)).status_code == 200  # reads are fine
        assert (
            await c.post("/api/v1/queue/pause", headers={**good, "Sec-Fetch-Site": "same-origin"})
        ).status_code == 200
        # the API key is not a browser credential: allowed from anywhere
        key = await _key_from_store(c)
        r = await c.post("/api/v1/queue/resume", headers={"X-Api-Key": key, "Sec-Fetch-Site": "cross-site"})
        assert r.status_code == 200


async def test_regenerate_api_key(tmp_path: Path) -> None:
    settings, _ = auth_settings(tmp_path, "basic")
    async with app_client(settings) as c:
        old = await _key_from_store(c)
        r = await c.post("/api/v1/settings/api_key/regenerate", headers={"X-Api-Key": old})
        new = r.json()["api_key"]
        assert r.status_code == 200 and new != old
        assert (await c.get("/api/v1/packages", headers={"X-Api-Key": old})).status_code == 401
        assert (await c.get("/api/v1/packages", headers={"X-Api-Key": new})).status_code == 200
    # it survives a restart (stored in the DB)
    async with app_client(settings) as c:
        assert await _key_from_store(c) == new


async def test_env_api_key_wins_and_locks(tmp_path: Path) -> None:
    key = secrets.token_hex(16)
    settings, _ = auth_settings(tmp_path, "basic", api_key=SecretStr(key))
    async with app_client(settings) as c:
        assert (await c.get("/api/v1/packages", headers={"X-Api-Key": key})).status_code == 200
        r = await c.post("/api/v1/settings/api_key/regenerate", headers={"X-Api-Key": key})
        assert r.status_code == 409 and "locked" in r.json()["detail"]
        server = (await c.get("/api/v1/settings/server", headers={"X-Api-Key": key})).json()
        assert server["api_key_locked"] is True and server["auth_username"] == USER


def test_auth_needs_credentials(tmp_path: Path) -> None:
    for mode in ("basic", "form"):
        with pytest.raises(ConfigError, match="AUTH_USERNAME"):
            create_app(make_settings(tmp_path, auth=mode))
        with pytest.raises(ConfigError):
            create_app(make_settings(tmp_path, auth=mode, auth_username=USER))


def test_session_expiry_and_password_change() -> None:
    a = Authenticator("form", USER, "one", "s", lambda: "")
    cookie = a.make_session()
    assert a.session_ok(cookie)
    assert not a.session_ok(a.make_session(now=1.0))  # long expired
    # a new password signs everyone out
    assert not Authenticator("form", USER, "two", "s", lambda: "").session_ok(cookie)
    # an empty stored key never matches
    assert not a.api_key_ok("") and not a.api_key_ok(None)
