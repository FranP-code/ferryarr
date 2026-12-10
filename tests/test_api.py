"""REST API, SSE, /healthz, /api/system, settings, URL_BASE and the SPA."""

from __future__ import annotations

import asyncio
import json
import secrets
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.conftest import FakeHost, app_client, make_settings, wait_for


async def _settled(client: httpx.AsyncClient, pid: int, timeout: float = 30) -> dict[str, Any]:
    async def check() -> dict[str, Any] | None:
        r = await client.get(f"/api/v1/packages/{pid}")
        body = r.json()
        links_settled = all(link["state"] not in ("pending", "resolving") for link in body["links"])
        return body if links_settled and body["status"] in ("done", "failed") else None

    return await wait_for(check, timeout=timeout, what=f"package {pid} settled")


async def test_healthz_and_openapi(settings) -> None:
    async with app_client(settings) as c:
        r = await c.get("/healthz")
        assert r.status_code == 200 and r.json() == {"status": "ok"}
        assert (await c.get("/api/docs")).status_code == 200
        spec = (await c.get("/api/openapi.json")).json()
        assert "/api/v1/packages" in spec["paths"]
        assert "/api/v1/linkgrabber/resolve" in spec["paths"]


async def test_linkgrabber_resolve(fh: FakeHost, settings) -> None:
    good = fh.url(4321, "Movie.2024.LATINO.mkv", cd="1")
    good2 = fh.url(1000, "extra.txt")
    gone = fh.url(10, "gone.bin", status="404")
    text = f"""
    Links: [main]({good}) and {good2}, again {good}.
    <a href="{gone}">dead</a>
    """
    async with app_client(settings) as c:
        r = await c.post("/api/v1/linkgrabber/resolve", json={"text": text})
        assert r.status_code == 200
        body = r.json()
    assert body["urls"] == [good, good2, gone]
    by_url = {link["url"]: link for link in body["links"]}
    assert by_url[good]["online"] is True
    assert by_url[good]["plugin"] == "http"
    (f,) = by_url[good]["files"]
    assert f["name"] == "Movie.2024.LATINO.mkv" and f["size"] == 4321 and f["host"] == "127.0.0.1"
    assert by_url[gone]["online"] is False and "offline" in by_url[gone]["error"]
    assert body["total_size"] == 5321


async def test_package_lifecycle(fh: FakeHost, settings) -> None:
    u1, u2 = fh.url(50_000, "one.bin"), fh.url(60_000, "two.bin")
    async with app_client(settings) as c:
        r = await c.post("/api/v1/packages", json={"name": "My Package!", "text": f"{u1}\n{u2}\n{u1}"})
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        assert r.json()["dir"] == f"{pid}-my-package"
        body = await _settled(c, pid)
        assert body["status"] == "done"
        assert [f["name"] for f in body["files"]] == ["one.bin", "two.bin"]
        assert body["size"] == 110_000 and body["bytes_done"] == 110_000

        listing = (await c.get("/api/v1/packages")).json()
        assert [p["id"] for p in listing["items"]] == [pid]
        assert listing["queue"]["paused"] is False

        hist = (await c.get("/api/v1/history", params={"package_id": pid})).json()["items"]
        kinds = {e["kind"] for e in hist}
        assert {"package.created", "file.done", "package.done"} <= kinds

        d = settings.download_dir / f"{pid}-my-package"
        assert (d / "one.bin").exists()
        r = await c.delete(f"/api/v1/packages/{pid}", params={"delete_files": "true"})
        assert r.status_code == 204
        assert not d.exists()
        assert (await c.get(f"/api/v1/packages/{pid}")).status_code == 404


async def test_delete_keeps_files_by_default(fh: FakeHost, settings) -> None:
    async with app_client(settings) as c:
        pid = (await c.post("/api/v1/packages", json={"links": [fh.url(100, "keep.bin")]})).json()["id"]
        body = await _settled(c, pid)
        assert body["name"] == "keep.bin"  # defaults to the first file name
        await c.delete(f"/api/v1/packages/{pid}")
        assert (settings.download_dir / body["dir"] / "keep.bin").exists()


async def test_create_validation(settings) -> None:
    async with app_client(settings) as c:
        r = await c.post("/api/v1/packages", json={"text": "nothing here"})
        assert r.status_code == 422


async def test_excluded_files_are_not_downloaded(fh: FakeHost, settings) -> None:
    keep, skip = fh.url(100, "keep.mkv"), fh.url(100, "sample.mkv")
    async with app_client(settings) as c:
        r = await c.post(
            "/api/v1/packages", json={"links": [keep, skip], "excluded": {skip: ["sample.mkv"]}, "name": "x"}
        )
        pid = r.json()["id"]
        body = await _settled(c, pid)
    assert body["status"] == "done"
    assert {f["name"]: f["selected"] for f in body["files"]} == {"keep.mkv": True, "sample.mkv": False}
    assert fh.path(skip) not in fh.stats.gets


async def test_actions_pause_resume_retry_reorder(fh: FakeHost, settings) -> None:
    async with app_client(settings) as c:
        slow = fh.url(600_000, "slow.bin", rate=300_000)
        p1 = (await c.post("/api/v1/packages", json={"links": [slow], "name": "a"})).json()["id"]
        p2 = await c.post(
            "/api/v1/packages", json={"links": [fh.url(10, "x.bin", status="410")], "name": "b"}
        )
        p2 = p2.json()["id"]

        async def downloading() -> bool:
            return (await c.get(f"/api/v1/packages/{p1}")).json()["status"] == "downloading"

        await wait_for(downloading, what="downloading")
        r = await c.post(f"/api/v1/packages/{p1}/pause")
        assert r.json()["status"] == "paused" and r.json()["paused"] is True
        r = await c.post(f"/api/v1/packages/{p1}/resume")
        assert r.json()["paused"] is False

        fid = r.json()["files"][0]["id"]
        r = await c.post(f"/api/v1/files/{fid}/pause")
        assert r.json()["files"][0]["state"] == "paused"
        r = await c.post(f"/api/v1/files/{fid}/resume")
        assert r.json()["files"][0]["state"] in ("queued", "resolving", "downloading")

        r = await c.post("/api/v1/queue/pause")
        assert r.json()["paused"] is True
        r = await c.post("/api/v1/queue/resume")
        assert r.json()["paused"] is False

        r = await c.post("/api/v1/packages/reorder", json={"ids": [p2, p1]})
        assert [p["id"] for p in r.json()["items"]] == [p2, p1]

        failed = await _settled(c, p2)
        assert failed["status"] == "failed"
        assert failed["links"][0]["state"] == "offline"
        r = await c.post(f"/api/v1/packages/{p2}/retry")
        assert r.status_code == 200

        assert (await _settled(c, p1))["status"] == "done"
        for action in ("start", "pause", "resume", "retry"):
            assert (await c.post(f"/api/v1/packages/9999/{action}")).status_code == 404


async def test_hosts(settings) -> None:
    async with app_client(settings) as c:
        items = (await c.get("/api/v1/hosts")).json()["items"]
    http = next(h for h in items if h["name"] == "http")
    assert http["capabilities"] == {
        "folders": False,
        "resume": True,
        "needs_account": False,
        "account": False,
        "captcha": False,
    }
    assert set(http["stats"]) >= {"success", "failure"}


async def test_settings_get_patch_and_env_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = make_settings(tmp_path, max_concurrent=4)  # explicitly set → behaves like an env var: locked
    async with app_client(s) as c:
        body = (await c.get("/api/v1/settings")).json()
        assert body["max_concurrent"] == {"value": 4, "locked": True}
        assert body["speed_limit"] == {"value": 0, "locked": False}
        assert body["archive_passwords"]["value"] == {"count": 0}

        r = await c.patch("/api/v1/settings", json={"speed_limit": 1_000_000, "max_per_host": 3})
        assert r.status_code == 200, r.text
        assert r.json()["speed_limit"]["value"] == 1_000_000
        assert c.app.state.ferryarr.engine.limiter.rate == 1_000_000  # type: ignore[attr-defined]

        assert (await c.patch("/api/v1/settings", json={"max_concurrent": 1})).status_code == 409
        assert (await c.patch("/api/v1/settings", json={"max_per_host": 0})).status_code == 422
        assert (await c.patch("/api/v1/settings", json={"nope": 1})).status_code == 422

    # Persisted in the DB across restarts.
    async with app_client(s) as c:
        assert (await c.get("/api/v1/settings")).json()["speed_limit"]["value"] == 1_000_000


async def test_settings_env_var_locks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ferryarr.config import Settings

    monkeypatch.setenv("FERRYARR_SPEED_LIMIT", "5000")
    s = Settings(config_dir=tmp_path / "c", download_dir=tmp_path / "d")
    async with app_client(s) as c:
        assert (await c.get("/api/v1/settings")).json()["speed_limit"] == {"value": 5000, "locked": True}


async def test_api_system_never_contains_api_keys(tmp_path: Path) -> None:
    """Random keys for every *arr app (unreachable URLs) must not show up anywhere in /api/system."""
    keys = {app: secrets.token_hex(16) for app in ("radarr", "sonarr", "lidarr")}
    s = make_settings(
        tmp_path,
        radarr_url="http://127.0.0.1:9",
        radarr_api_key=keys["radarr"],
        sonarr_url="http://127.0.0.1:9",
        sonarr_api_key=keys["sonarr"],
        lidarr_url="http://127.0.0.1:9",
        lidarr_api_key=keys["lidarr"],
        arr_timeout=1.0,
    )
    async with app_client(s) as c:
        for path in (
            "/api/system",
            "/api/v1/system",
            "/api/v1/settings",
            "/api/v1/hosts",
            "/api/openapi.json",
        ):
            text = (await c.get(path)).text
            for key in keys.values():
                assert key not in text, path
        body = (await c.get("/api/system")).json()
    assert set(body) >= {"version", "commit", "build_date", "python", "tools", "arr", "download_dir", "db"}
    assert body["db"]["path"] == str(s.database_path)
    assert isinstance(body["db"]["size_bytes"], int) and body["db"]["size_bytes"] > 0
    assert body["arr"]["radarr"]["configured"] is True
    assert body["arr"]["radarr"]["reachable"] is False
    assert body["download_dir"]["path"] == str(s.download_dir)
    assert isinstance(body["download_dir"]["free_bytes"], int)
    assert "yt_dlp" in body["tools"] and "7z" in body["tools"] and "megadl" in body["tools"]


async def test_api_system_build_info(settings, monkeypatch: pytest.MonkeyPatch) -> None:
    sha = secrets.token_hex(20)
    monkeypatch.setenv("FERRYARR_COMMIT", sha)
    monkeypatch.setenv("FERRYARR_VERSION", "1.2.3")
    async with app_client(settings) as c:
        body = (await c.get("/api/system")).json()
    assert body["commit"] == sha and body["version"] == "1.2.3"
    monkeypatch.delenv("FERRYARR_VERSION")
    async with app_client(settings) as c:
        assert (await c.get("/api/system")).json()["version"] == "0.0.0-dev"


async def test_sse_emits_progress_and_state_changes(fh: FakeHost, settings) -> None:
    """Drive the SSE endpoint as a client would and collect events until the package is done."""
    from ferryarr.app import create_app

    app = create_app(settings)
    async with app.router.lifespan_context(app):
        st = app.state.ferryarr
        events: list[tuple[str, dict[str, Any]]] = []
        connected = asyncio.Event()
        done = asyncio.Event()

        async def consume() -> None:
            from ferryarr.api.routes import events as events_endpoint

            class FakeRequest:
                async def is_disconnected(self) -> bool:
                    return done.is_set()

            resp = await events_endpoint(FakeRequest(), st)  # type: ignore[arg-type]
            async for ev in resp.body_iterator:  # ServerSentEvent objects
                events.append((ev.event, json.loads(ev.data)))  # type: ignore[union-attr]
                if ev.event == "hello":  # type: ignore[union-attr]
                    connected.set()
                if ev.event == "package" and json.loads(ev.data)["status"] == "done":  # type: ignore[union-attr]
                    done.set()
                    break

        task = asyncio.create_task(consume())
        await asyncio.wait_for(connected.wait(), 5)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            await c.post("/api/v1/packages", json={"links": [fh.url(1_200_000, "sse.bin", rate=800_000)]})
        await asyncio.wait_for(task, 30)

    types = [t for t, _ in events]
    assert types[0] == "hello"
    progress = [d for t, d in events if t == "progress"]
    assert len(progress) >= 2
    assert all({"id", "bytes_done", "size", "speed", "eta"} <= set(d) for d in progress)
    assert progress[-1]["bytes_done"] > progress[0]["bytes_done"]
    file_states = [d["state"] for t, d in events if t == "file"]
    assert "downloading" in file_states and file_states[-1] == "done"
    assert [d["status"] for t, d in events if t == "package"][-1] == "done"
    # Throttle: about 2 progress events per second per file (1.5 s download → well under 10).
    assert len(progress) <= 8


async def test_sse_over_a_real_server(fh: FakeHost, settings) -> None:
    """uvicorn on a free port (httpx's ASGI transport buffers whole responses, so SSE needs a socket)."""
    import socket

    import uvicorn

    from ferryarr.app import create_app

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="warning")
    )
    task = asyncio.create_task(server.serve())
    await wait_for(lambda: server.started, what="uvicorn started")
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10) as c:
            assert (await c.get("/healthz")).json() == {"status": "ok"}
            seen: list[str] = []
            async with c.stream("GET", "/api/v1/events") as r:
                assert r.headers["content-type"].startswith("text/event-stream")
                lines = r.aiter_lines()
                async for line in lines:
                    if line.startswith("event:"):
                        seen.append(line.split(":", 1)[1].strip())
                        if seen == ["hello"]:
                            await c.post("/api/v1/packages", json={"links": [fh.url(100, "s.bin")]})
                    if line.startswith("data:") and seen[-1] == "package" and '"status": "done"' in line:
                        break
            assert "hello" in seen and "file" in seen and "package" in seen
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 15)


async def test_spa_and_url_base(tmp_path: Path) -> None:
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text(
        "<!doctype html><html><head><title>ferryarr</title></head><body></body></html>"
    )
    (web / "assets" / "app.js").write_text("console.log(1)")

    s = make_settings(tmp_path, web_dir=web)
    async with app_client(s) as c:
        r = await c.get("/")
        assert r.status_code == 200 and '<base href="/">' in r.text
        assert (await c.get("/queue")).text == r.text  # SPA fallback
        assert (await c.get("/assets/app.js")).text == "console.log(1)"
        assert (await c.get("/api/nope")).status_code == 404
        assert (await c.get("/../../etc/passwd")).status_code in (200, 404)

    s = make_settings(tmp_path, web_dir=web, url_base="/ferryarr/")
    assert s.url_base == "/ferryarr"
    async with app_client(s) as c:
        r = await c.get("/ferryarr/")
        assert r.status_code == 200 and '<base href="/ferryarr/">' in r.text
        assert (await c.get("/ferryarr/add")).status_code == 200
        assert (await c.get("/ferryarr/assets/app.js")).text == "console.log(1)"
        assert (await c.get("/ferryarr/api/v1/packages")).status_code == 200
        assert (await c.get("/ferryarr/healthz")).status_code == 200
        assert (await c.get("/healthz")).status_code == 200  # container health check
        r = await c.get("/")
        assert r.status_code == 307 and r.headers["location"] == "/ferryarr/"
        assert (await c.get("/api/v1/packages")).status_code == 404
        spec = (await c.get("/ferryarr/api/openapi.json")).json()
        assert "/api/v1/packages" in spec["paths"]


async def test_archive_passwords_endpoint(settings) -> None:
    pw = [secrets.token_hex(8), secrets.token_hex(8)]
    async with app_client(settings) as c:
        assert (await c.get("/api/v1/settings/archive_passwords")).json() == {"items": []}
        r = await c.patch("/api/v1/settings", json={"archive_passwords": pw})
        assert r.status_code == 200 and r.json()["archive_passwords"]["value"] == {"count": 2}
        assert pw[0] not in (await c.get("/api/v1/settings")).text
        assert (await c.get("/api/v1/settings/archive_passwords")).json() == {"items": pw}


async def test_server_settings_endpoint(tmp_path: Path) -> None:
    key = secrets.token_hex(16)
    s = make_settings(tmp_path, api_key=key, url_base="/ferry", log_level="warning")
    async with app_client(s) as c:
        r = await c.get("/ferry/api/v1/settings/server")
        assert r.status_code == 200
        assert key not in r.text
    assert r.json() == {
        "auth": "none",
        "auth_username": None,
        "api_key_set": True,
        "api_key_locked": True,
        "url_base": "/ferry",
        "download_dir": str(s.download_dir),
        "log_level": "warning",
        "config_dir": str(s.config_dir),
        "notifications": {
            "configured": False,
            "on": ["failed", "finished", "needs_review", "quota"],
            "quota_seconds": 3600,
        },
        "backups": {"dir": str(s.config_dir / "backups"), "keep": 7},
    }


async def test_system_logs(settings) -> None:
    import logging

    from ferryarr import logbuffer

    async with app_client(settings) as c:
        marker = secrets.token_hex(6)
        logging.getLogger("ferryarr.test").info("first %s", marker)
        logging.getLogger("ferryarr.test").debug("hidden %s", marker)  # below INFO: not kept
        logging.getLogger("ferryarr.test").warning("second %s", marker)
        items = (await c.get("/api/v1/system/logs", params={"limit": 1000})).json()["items"]
        mine = [i for i in items if marker in i["message"]]
        assert [(i["level"], i["logger"], i["message"]) for i in mine] == [
            ("INFO", "ferryarr.test", f"first {marker}"),
            ("WARNING", "ferryarr.test", f"second {marker}"),
        ]
        assert mine[0]["ts"] <= mine[1]["ts"] and "T" in mine[0]["ts"]
        last = (await c.get("/api/v1/system/logs", params={"limit": 1})).json()["items"]
        assert last == [mine[1]]
        assert (await c.get("/api/v1/system/logs", params={"limit": 1001})).status_code == 422
    # Attached once, however many apps are created.
    async with app_client(settings):
        pass
    handlers = [
        h for h in logging.getLogger("ferryarr").handlers if isinstance(h, logbuffer.RingBufferHandler)
    ]
    assert len(handlers) == 1
    assert handlers[0].records.maxlen == 1000
