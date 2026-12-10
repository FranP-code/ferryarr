from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from ferryarr.config import Settings
from ferryarr.db.session import make_engine, make_session_factory, migrate
from ferryarr.engine.core import Engine
from ferryarr.engine.events import EventBus
from ferryarr.engine.settings_store import SettingsStore
from ferryarr.hosts.netguard import make_client
from ferryarr.hosts.registry import build_registry
from tests.fakehost.server import STATS, Server, serve


@pytest.fixture(scope="session")
def fakehost() -> Iterator[Server]:
    srv = serve("127.0.0.1", 0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()


@pytest.fixture
def fh(fakehost: Server) -> FakeHost:
    STATS.reset()
    return FakeHost(fakehost)


class FakeHost:
    def __init__(self, srv: Server) -> None:
        self.port = srv.server_address[1]
        self.stats = STATS

    def url(self, size: int, name: str, host: str = "127.0.0.1", **q: Any) -> str:
        qs = "&".join(f"{k}={v}" for k, v in q.items())
        return f"http://{host}:{self.port}/f/{size}/{name}" + (f"?{qs}" if qs else "")

    def path(self, url: str) -> str:
        return url.split(str(self.port), 1)[1]


def make_settings(tmp_path: Path, **kw: Any) -> Settings:
    base: dict[str, Any] = {
        "config_dir": tmp_path / "config",
        "download_dir": tmp_path / "downloads",
        "web_dir": tmp_path / "web",
        "allow_private_urls": True,
        "retry_base_seconds": 0.05,
        "retry_max_seconds": 0.5,
        "disk_margin_bytes": 0,
        "http_timeout": 10.0,
    }
    base.update(kw)
    # Only pass explicit kwargs so model_fields_set (= "env locked") stays meaningful in tests.
    return Settings(**base)


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    for var in list(__import__("os").environ):
        if var.startswith("FERRYARR_"):
            monkeypatch.delenv(var)
    return make_settings(tmp_path)


class EngineHarness:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = make_engine(settings.database_path)
        migrate(self.db)
        self.sessions = make_session_factory(self.db)
        self.store = SettingsStore(settings, self.sessions)
        self.client = make_client(
            allow_private=settings.allow_private_urls, timeout=settings.http_timeout, user_agent="test"
        )
        self.registry = build_registry(
            self.client,
            base_urls=settings.host_base_urls,
            credentials=self.store.host_credentials,
            enabled=lambda name: bool(self.store.host_config(name)["enabled"]),
        )
        self.bus = EventBus()
        self.engine = Engine(settings, self.sessions, self.registry, self.bus, self.store)

    async def start(self) -> Engine:
        await self.engine.start()
        return self.engine

    async def close(self) -> None:
        await self.engine.stop()
        await self.client.aclose()
        self.db.dispose()


@pytest.fixture
async def harness_factory() -> AsyncIterator[Callable[[Settings], Awaitable[EngineHarness]]]:
    made: list[EngineHarness] = []

    async def factory(settings: Settings) -> EngineHarness:
        h = EngineHarness(settings)
        made.append(h)
        await h.start()
        return h

    yield factory
    for h in made:
        if h.engine.started:
            await h.close()


async def wait_for(
    pred: Callable[[], Any], timeout: float = 20.0, interval: float = 0.05, what: str = ""
) -> Any:
    """Poll until ``pred()`` is truthy (async preds allowed)."""
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        last = pred()
        if asyncio.iscoroutine(last):
            last = await last
        if last:
            return last
        await asyncio.sleep(interval)
    raise AssertionError(f"timed out after {timeout}s waiting for {what or pred}; last={last!r}")


@asynccontextmanager
async def app_client(settings: Settings, start_engine: bool = True) -> AsyncIterator[httpx.AsyncClient]:
    from ferryarr.app import create_app

    app = create_app(settings, start_engine=start_engine)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://ferryarr.test") as client:
            client.app = app  # type: ignore[attr-defined]
            yield client
