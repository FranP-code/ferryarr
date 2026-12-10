"""Apprise notifications against a fake Apprise API endpoint (a real HTTP server on localhost): finished,
failed, needs review and the long quota wait, the request format and basic auth, and the dedup per package and
state (repeated updates, a restart, the periodic sweep)."""

from __future__ import annotations

import base64
import json
import secrets
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from ferryarr.db.models import Event, File, FileState, Package, utcnow
from ferryarr.notify import Notifier, apprise_endpoint
from tests.conftest import FakeHost, app_client, make_settings, wait_for


class FakeApprise:
    """Records every POST. ``status`` sets the answer (Apprise API answers 200 on success)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.status = 200
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.calls.append(
                    {
                        "path": self.path,
                        "json": json.loads(body or b"{}"),
                        "auth": self.headers.get("Authorization"),
                        "content_type": self.headers.get("Content-Type"),
                    }
                )
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def titles(self) -> list[str]:
        return [c["json"]["title"] for c in self.calls]

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture
def apprise():  # type: ignore[no-untyped-def]
    fake = FakeApprise()
    yield fake
    fake.close()


def notify_settings(tmp_path: Path, apprise: FakeApprise, **kw: Any):  # type: ignore[no-untyped-def]
    return make_settings(tmp_path, apprise_url=SecretStr(apprise.url), apprise_key="ferryarr", **kw)


async def _settled(c, pid: int, status: str = "done") -> dict[str, Any]:  # type: ignore[no-untyped-def]
    async def check() -> dict[str, Any] | None:
        p = (await c.get(f"/api/v1/packages/{pid}")).json()
        return (
            p if p["status"] == status and p["post_state"] not in ("none", "pending", "extracting") else None
        )

    return await wait_for(check, what=f"package {pid} {status}")


def _notify_events(app: Any, pid: int) -> list[Event]:
    with app.state.ferryarr.sessions() as s:
        return list(
            s.scalars(
                select(Event).where(Event.package_id == pid, Event.kind.like("notify.%")).order_by(Event.id)
            )
        )


def test_endpoint() -> None:
    s = make_settings(Path("/tmp/x"))
    assert apprise_endpoint(s) is None
    s = make_settings(Path("/tmp/x"), apprise_url=SecretStr("http://apprise:8000/"), apprise_key="/abc/")
    assert apprise_endpoint(s) == "http://apprise:8000/notify/abc"
    s = make_settings(Path("/tmp/x"), apprise_url=SecretStr("http://apprise:8000/notify/xyz"))
    assert apprise_endpoint(s) == "http://apprise:8000/notify/xyz"


async def test_finished_once_with_basic_auth(fh: FakeHost, tmp_path: Path, apprise: FakeApprise) -> None:
    password = secrets.token_hex(8)
    settings = notify_settings(
        tmp_path, apprise, apprise_username="notify", apprise_password=SecretStr(password)
    )
    async with app_client(settings) as c:
        r = await c.post("/api/v1/packages", json={"name": "Done Pkg", "links": [fh.url(2048, "a.bin")]})
        pid = r.json()["id"]
        await _settled(c, pid)
        await wait_for(lambda: apprise.calls, what="the finished notification")
        (call,) = apprise.calls
        assert call["path"] == "/notify/ferryarr"
        assert call["content_type"] == "application/json"
        assert call["json"]["title"] == "ferryarr: Done Pkg finished"
        assert call["json"]["type"] == "success"
        assert "1 file(s)" in call["json"]["body"]
        assert call["auth"] == "Basic " + base64.b64encode(f"notify:{password}".encode()).decode()
        assert password not in json.dumps(call["json"])

        # More updates for the same package (a re-extract emits package events again) and a sweep: no
        # second notification for the same state.
        await c.post(f"/api/v1/packages/{pid}/extract")
        await _settled(c, pid)
        await c.app.state.ferryarr.notifier.sweep()  # type: ignore[attr-defined]
        (ev,) = _notify_events(c.app, pid)  # type: ignore[attr-defined]
        assert ev.kind == "notify.finished" and ev.data["sent"] is True
    assert len(apprise.calls) == 1

    # A restart doesn't send it again (the dedup lives in the database).
    async with app_client(settings) as c:
        await c.app.state.ferryarr.notifier.sweep()  # type: ignore[attr-defined]
    assert len(apprise.calls) == 1


async def test_failed(fh: FakeHost, tmp_path: Path, apprise: FakeApprise) -> None:
    async with app_client(notify_settings(tmp_path, apprise)) as c:
        r = await c.post(
            "/api/v1/packages", json={"name": "Gone", "links": [fh.url(10, "gone.bin", status="404")]}
        )
        pid = r.json()["id"]
        await wait_for(lambda: apprise.calls, what="the failed notification")
        (call,) = apprise.calls
        assert call["json"]["title"] == "ferryarr: Gone failed"
        assert call["json"]["type"] == "failure"
        assert [e.kind for e in _notify_events(c.app, pid)] == ["notify.failed"]  # type: ignore[attr-defined]


async def test_quota_wait_over_an_hour(fh: FakeHost, tmp_path: Path, apprise: FakeApprise) -> None:
    """A file on a quota wait notifies once it has waited longer than the threshold, once."""
    settings = notify_settings(tmp_path, apprise)
    async with app_client(settings) as c:
        st = c.app.state.ferryarr  # type: ignore[attr-defined]
        await st.engine.pause_queue_and_wait()
        r = await c.post("/api/v1/packages", json={"name": "Mega Pkg", "links": [fh.url(4096, "q.bin")]})
        pid = r.json()["id"]
        await wait_for(lambda: await_files(st, pid), what="the file is resolved", timeout=10)
        (fid,) = await_files(st, pid)
        st.engine._set_waiting(fid, 7200, "quota", "transfer quota exceeded", count_attempt=False)
        await st.notifier.sweep()
        assert apprise.calls == []  # not an hour yet
        with st.sessions.begin() as s:
            f = s.get(File, fid)
            assert f is not None and f.quota_since is not None
            first = f.quota_since
            f.quota_since = utcnow() - timedelta(minutes=61)
        # Another quota answer keeps the original start time.
        st.engine._set_waiting(fid, 7200, "quota", "transfer quota exceeded", count_attempt=False)
        with st.sessions() as s:
            f = s.get(File, fid)
            assert f is not None and f.quota_since is not None and f.quota_since < first
        await st.notifier.sweep()
        await st.notifier.sweep()
        (call,) = apprise.calls
        assert call["json"]["title"] == "ferryarr: Mega Pkg is waiting on a host quota"
        assert "q.bin" in call["json"]["body"] and call["json"]["type"] == "warning"
        assert [e.kind for e in _notify_events(c.app, pid)] == ["notify.quota"]  # type: ignore[attr-defined]


def await_files(st: Any, pid: int) -> list[int]:
    with st.sessions() as s:
        return list(s.scalars(select(File.id).where(File.package_id == pid)))


async def test_needs_review_and_state_filter(tmp_path: Path, apprise: FakeApprise) -> None:
    """Each state notifies independently; NOTIFY_ON filters them. Driven straight through the notifier."""
    settings = notify_settings(tmp_path, apprise, notify_on="needs_review,failed")
    async with app_client(settings, start_engine=False) as c:
        st = c.app.state.ferryarr  # type: ignore[attr-defined]
        notifier = Notifier(settings, st.sessions, st.bus)
        try:
            with st.sessions.begin() as s:
                pkg = Package(name="Show", slug="show", target_app="sonarr", target_id=1, target_title="Show")
                pkg.files = [
                    File(name="e.mkv", url="http://x/e.mkv", plugin="http", state=FileState.done, size=5)
                ]
                s.add(pkg)
                s.flush()
                pid = pkg.id
                pkg.status = pkg.status.done
                pkg.post_state = pkg.post_state.skipped
                pkg.import_state = pkg.import_state.needs_review
                pkg.import_detail = {"review_reasons": ["e.mkv: no episode match"]}
            assert await notifier.check_package(pid) == ["needs_review"]
            assert await notifier.check_package(pid) == []
            (call,) = apprise.calls
            assert call["json"]["title"] == "ferryarr: Show needs review"
            assert "no episode match" in call["json"]["body"]
            with st.sessions.begin() as s:
                p = s.get(Package, pid)
                assert p is not None
                p.import_state = p.import_state.imported  # finished: filtered out by NOTIFY_ON
            assert await notifier.check_package(pid) == []
            with st.sessions.begin() as s:
                p = s.get(Package, pid)
                assert p is not None
                p.import_state = p.import_state.failed
                p.import_detail = {"error": "sonarr: command failed"}
            assert await notifier.check_package(pid) == ["failed"]
            assert apprise.titles() == ["ferryarr: Show needs review", "ferryarr: Show failed"]
        finally:
            await notifier.stop()


async def test_send_failure_is_recorded_not_resent(tmp_path: Path, apprise: FakeApprise) -> None:
    apprise.status = 500
    settings = notify_settings(tmp_path, apprise)
    async with app_client(settings, start_engine=False) as c:
        st = c.app.state.ferryarr  # type: ignore[attr-defined]
        notifier = Notifier(settings, st.sessions, st.bus)
        notifier.retry_delay = 0.01
        try:
            with st.sessions.begin() as s:
                pkg = Package(name="P", slug="p")
                pkg.files = [File(name="a", url="http://x/a", plugin="http", state=FileState.failed)]
                s.add(pkg)
                s.flush()
                pid = pkg.id
                pkg.status = pkg.status.failed
            assert await notifier.check_package(pid) == ["failed"]
            assert len(apprise.calls) == 3  # retried on 5xx
            (ev,) = _notify_events(c.app, pid)  # type: ignore[attr-defined]
            assert ev.data == {"state": "failed", "sent": False, "error": "Apprise answered HTTP 500"}
            assert ev.level == "warning"
            assert await notifier.check_package(pid) == []
            assert len(apprise.calls) == 3
        finally:
            await notifier.stop()


async def test_test_endpoint_and_unconfigured(tmp_path: Path, apprise: FakeApprise, fh: FakeHost) -> None:
    async with app_client(notify_settings(tmp_path / "a", apprise)) as c:
        r = (await c.post("/api/v1/notifications/test")).json()
        assert r == {"ok": True, "error": None}
        assert apprise.titles() == ["ferryarr: test notification"]
        server = (await c.get("/api/v1/settings/server")).json()
        assert server["notifications"]["configured"] is True
        assert apprise.url not in json.dumps(server)
    # Not configured: nothing is ever sent.
    async with app_client(make_settings(tmp_path / "b")) as c:
        assert (await c.post("/api/v1/notifications/test")).json()["ok"] is False
        r = await c.post("/api/v1/packages", json={"links": [fh.url(100, "x.bin")]})
        await _settled(c, r.json()["id"])
    assert apprise.titles() == ["ferryarr: test notification"]
