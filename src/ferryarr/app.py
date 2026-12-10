"""FastAPI app factory: DB migration, engine lifecycle, API, SPA and URL_BASE."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy import Engine as SAEngine
from sqlalchemy.orm import Session, sessionmaker
from starlette.types import ASGIApp, Receive, Scope, Send

from ferryarr import backup, logbuffer
from ferryarr.auth import Authenticator, AuthMiddleware
from ferryarr.buildinfo import build_info
from ferryarr.config import Settings, get_settings
from ferryarr.db.session import make_engine, make_session_factory, migrate
from ferryarr.engine.core import Engine
from ferryarr.engine.events import EventBus
from ferryarr.engine.settings_store import SettingsStore
from ferryarr.hosts.netguard import make_client
from ferryarr.hosts.registry import Registry, build_registry
from ferryarr.notify import Notifier

log = logging.getLogger("ferryarr")


@dataclass
class AppState:
    settings: Settings
    db: SAEngine
    sessions: sessionmaker[Session]
    store: SettingsStore
    registry: Registry
    bus: EventBus
    engine: Engine
    notifier: Notifier
    auth: Authenticator
    ready: bool = False


class ConfigError(Exception):
    """A setting combination the server refuses to start with."""


def check_auth_settings(settings: Settings) -> None:
    if settings.auth != "none":
        password = settings.auth_password.get_secret_value() if settings.auth_password else ""
        if not settings.auth_username or not password:
            raise ConfigError(
                f"FERRYARR_AUTH={settings.auth} needs FERRYARR_AUTH_USERNAME and FERRYARR_AUTH_PASSWORD"
            )


def create_app(settings: Settings | None = None, *, start_engine: bool = True) -> FastAPI:
    settings = settings or get_settings()
    logbuffer.install(settings.log_level)
    check_auth_settings(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Held for the server's lifetime: `ferryarr restore` refuses while it's taken.
        with backup.server_lock(settings.config_dir):
            async with _running(app):
                yield

    @asynccontextmanager
    async def _running(app: FastAPI) -> AsyncIterator[AppState]:
        db = make_engine(settings.database_path)
        migrate(db)
        sessions = make_session_factory(db)
        store = SettingsStore(settings, sessions)
        client = make_client(
            allow_private=settings.allow_private_urls,
            timeout=settings.http_timeout,
            user_agent=settings.user_agent,
        )
        registry = build_registry(
            client,
            base_urls=settings.host_base_urls,
            credentials=store.host_credentials,
            enabled=lambda name: bool(store.host_config(name)["enabled"]),
        )
        bus = EventBus()
        engine = Engine(settings, sessions, registry, bus, store)
        notifier = Notifier(settings, sessions, bus)
        password = settings.auth_password.get_secret_value() if settings.auth_password else ""
        auth = Authenticator(
            settings.auth, settings.auth_username, password, store.session_secret(), store.api_key
        )
        store.api_key()  # generated on first start
        st = AppState(settings, db, sessions, store, registry, bus, engine, notifier, auth)
        app.state.ferryarr = st
        background: list[asyncio.Task[None]] = []
        if start_engine:
            await notifier.start()  # subscribed before the engine emits anything
            await engine.start()
            background.append(
                asyncio.create_task(
                    backup.daily_backups(settings.database_path, settings.backups_path, settings.backup_keep),
                    name="daily-backup",
                )
            )
            # Load yt-dlp's extractor list off the event loop, so the first link-grabber match is fast.
            from ferryarr.hosts.ytdlp import _load_extractors

            warmup = asyncio.create_task(asyncio.to_thread(_load_extractors))
            app.state.ytdlp_warmup = warmup
        st.ready = True
        log.info("ferryarr %s (%s) ready", build_info().version, build_info().commit[:12])
        try:
            yield st
        finally:
            st.ready = False
            for t in background:
                t.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            await engine.stop()
            await notifier.stop()
            await registry.aclose()
            await client.aclose()
            db.dispose()

    app = FastAPI(
        title="ferryarr",
        version=build_info().version,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )

    from ferryarr.api.routes import root, v1

    app.include_router(root)
    app.include_router(v1)
    _mount_spa(app, settings)

    # Starlette runs the last added middleware first: UrlBase sets root_path, then auth checks the request.
    app.add_middleware(AuthMiddleware)
    if settings.url_base:
        app.add_middleware(UrlBaseMiddleware, base=settings.url_base)
    return app


def _mount_spa(app: FastAPI, settings: Settings) -> None:
    web_dir = settings.web_dir

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str, request: Request) -> Response:
        if path.startswith("api/") or path == "api":
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        index = web_dir / "index.html"
        if not index.exists():
            return JSONResponse({"detail": "web UI not built"}, status_code=404)
        if path:
            candidate = (web_dir / path).resolve()
            if candidate.is_file() and web_dir.resolve() in candidate.parents:
                headers = (
                    {"Cache-Control": "public, max-age=31536000, immutable"}
                    if path.startswith("assets/")
                    else {}
                )
                return FileResponse(candidate, headers=headers)
        return _index_response(index, request)


def _index_response(index: Path, request: Request) -> Response:
    # The SPA reads its base path from <base href>; inject the effective root_path.
    base = (request.scope.get("root_path") or "").rstrip("/") + "/"
    html = index.read_text(encoding="utf-8").replace("<head>", f'<head><base href="{base}">', 1)
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})


class UrlBaseMiddleware:
    """Serve the app under ``url_base``. ``/healthz`` also answers at the root for the container health check.

    ASGI convention: ``path`` keeps the full path and ``root_path`` carries the prefix; Starlette routes on
    the difference.
    """

    def __init__(self, app: ASGIApp, base: str) -> None:
        self.app = app
        self.base = base

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            path: str = scope["path"]
            if path == self.base or path.startswith(self.base + "/"):
                scope = dict(scope)
                scope["root_path"] = self.base
                if path == self.base:
                    scope["path"] = self.base + "/"
            elif path == "/healthz":
                pass
            elif scope["type"] == "http" and not path.startswith("/api"):
                await _redirect(send, self.base + "/")
                return
            else:
                await _not_found(send)
                return
        await self.app(scope, receive, send)


async def _redirect(send: Send, location: str) -> None:
    await send({"type": "http.response.start", "status": 307, "headers": [(b"location", location.encode())]})
    await send({"type": "http.response.body", "body": b""})


async def _not_found(send: Send) -> None:
    await send(
        {"type": "http.response.start", "status": 404, "headers": [(b"content-type", b"application/json")]}
    )
    await send({"type": "http.response.body", "body": b'{"detail":"Not Found"}'})
