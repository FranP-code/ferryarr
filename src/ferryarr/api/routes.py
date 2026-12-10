"""REST API under /api/v1, plus /api/system and the SSE stream."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sse_starlette.event import ServerSentEvent
from sse_starlette.sse import EventSourceResponse

from ferryarr.api.deps import state
from ferryarr.api.schemas import (
    ExtractRequest,
    FileSelect,
    HostPatch,
    ImportRequest,
    PackageCreate,
    ReorderRequest,
    ResolveRequest,
    ReviewPatch,
    TargetAdd,
    TargetAssign,
)
from ferryarr.app import AppState
from ferryarr.arr.client import ArrError
from ferryarr.arr.importer import ImportBlocked
from ferryarr.arr.service import TargetError, target_title
from ferryarr.db.models import Event, File, ImportState, Package
from ferryarr.engine.core import PackageTooLarge, describe_error, package_summary
from ferryarr.linkgrabber import extract_urls
from ferryarr.system import system_info

S = Annotated[AppState, Depends(state)]

v1 = APIRouter(prefix="/api/v1")
root = APIRouter()

RESOLVE_CONCURRENCY = 8


def _package(st: AppState, package_id: int) -> dict[str, Any]:
    with st.sessions() as s:
        pkg = s.get(Package, package_id, options=[selectinload(Package.files), selectinload(Package.links)])
        if pkg is None:
            raise HTTPException(404, "package not found")
        return package_summary(pkg, st.engine)


# --- packages -------------------------------------------------------------------------------------------
@v1.get("/packages", tags=["packages"])
async def list_packages(st: S) -> dict[str, Any]:
    with st.sessions() as s:
        pkgs = s.scalars(
            select(Package)
            .options(selectinload(Package.files), selectinload(Package.links))
            .order_by(Package.priority, Package.id)
        ).all()
        items = [package_summary(p, st.engine) for p in pkgs]
    return {"items": items, "queue": st.engine.queue_state()}


@v1.post("/packages", status_code=201, tags=["packages"])
async def create_package(body: PackageCreate, st: S) -> dict[str, Any]:
    urls: list[str] = []
    for u in [*body.links, *extract_urls(body.text or "")]:
        for x in extract_urls(u) or []:
            if x not in urls:
                urls.append(x)
    if not urls:
        raise HTTPException(422, "no http(s) links found")
    target: dict[str, Any] | None = None
    if body.target:
        try:
            item = await st.engine.arr.item(body.target.app, body.target.id)
        except ARR_ERRORS as exc:
            raise _http_error(exc) from None
        target = {"app": body.target.app, "id": body.target.id, "title": target_title(item)}
    try:
        pid = st.engine.create_package(
            body.name, urls, excluded=body.excluded, start=body.start, options=body.options, target=target
        )
    except PackageTooLarge as exc:
        raise HTTPException(
            507, {"message": str(exc), "needed": exc.needed, "free": exc.free, "margin": exc.margin}
        ) from None
    return _package(st, pid)


@v1.get("/packages/{package_id}", tags=["packages"])
async def get_package(package_id: int, st: S) -> dict[str, Any]:
    return _package(st, package_id)


@v1.delete("/packages/{package_id}", status_code=204, tags=["packages"])
async def delete_package(package_id: int, st: S, delete_files: bool = False) -> None:
    try:
        await st.engine.delete_package(package_id, delete_files=delete_files)
    except KeyError:
        raise HTTPException(404, "package not found") from None


async def _pkg_action(st: AppState, package_id: int, action: str) -> dict[str, Any]:
    fn = {
        "start": st.engine.start_package,
        "pause": st.engine.pause_package,
        "resume": st.engine.resume_package,
        "retry": st.engine.retry_package,
    }[action]
    try:
        await fn(package_id)
    except KeyError:
        raise HTTPException(404, "package not found") from None
    return _package(st, package_id)


@v1.post("/packages/{package_id}/start", tags=["packages"])
async def start_package(package_id: int, st: S) -> dict[str, Any]:
    return await _pkg_action(st, package_id, "start")


@v1.post("/packages/{package_id}/pause", tags=["packages"])
async def pause_package(package_id: int, st: S) -> dict[str, Any]:
    return await _pkg_action(st, package_id, "pause")


@v1.post("/packages/{package_id}/resume", tags=["packages"])
async def resume_package(package_id: int, st: S) -> dict[str, Any]:
    return await _pkg_action(st, package_id, "resume")


@v1.post("/packages/{package_id}/retry", tags=["packages"])
async def retry_package(package_id: int, st: S) -> dict[str, Any]:
    return await _pkg_action(st, package_id, "retry")


@v1.post("/packages/{package_id}/extract", tags=["packages"])
async def extract_package(package_id: int, st: S, body: ExtractRequest | None = None) -> dict[str, Any]:
    """Run archive extraction again, optionally with more passwords for this package."""
    if body and body.passwords:
        with st.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise HTTPException(404, "package not found")
            opts = dict(pkg.options or {})
            known = list(opts.get("passwords") or [])
            opts["passwords"] = known + [p for p in body.passwords if p and p not in known]
            pkg.options = opts
    try:
        await st.engine.reextract(package_id)
    except KeyError:
        raise HTTPException(404, "package not found") from None
    return _package(st, package_id)


# --- targets and import (M3) ----------------------------------------------------------------------------
def _http_error(exc: Exception) -> HTTPException:
    """Map *arr / target errors to HTTP errors carrying the *arr's message."""
    if isinstance(exc, TargetError):
        return HTTPException(exc.status, str(exc))
    if isinstance(exc, ImportBlocked):
        return HTTPException(409, str(exc))
    if isinstance(exc, KeyError):
        return HTTPException(404, "package not found")
    return HTTPException(502, str(exc))


ARR_ERRORS = (TargetError, ImportBlocked, ArrError, KeyError)


@v1.get("/targets/{app}/library", tags=["targets"])
async def target_library(app: str, st: S, q: str = "", refresh: bool = False) -> dict[str, Any]:
    """Search the *arr's library (cached for a few minutes; ``refresh=true`` reloads it)."""
    try:
        return {"items": await st.engine.arr.search(app, q, refresh=refresh)}
    except ARR_ERRORS as exc:
        raise _http_error(exc) from None


@v1.get("/targets/{app}/lookup", tags=["targets"])
async def target_lookup(app: str, term: str, st: S) -> dict[str, Any]:
    """Look up something new (``/movie/lookup``, ``/series/lookup``). ``tmdb:<id>`` / ``tvdb:<id>`` work."""
    try:
        return {"items": await st.engine.arr.lookup(app, term)}
    except ARR_ERRORS as exc:
        raise _http_error(exc) from None


@v1.get("/targets/{app}/options", tags=["targets"])
async def target_options(app: str, st: S) -> dict[str, Any]:
    """Root folders, quality profiles and languages, with the configured defaults."""
    try:
        return await st.engine.arr.options(app)
    except ARR_ERRORS as exc:
        raise _http_error(exc) from None


@v1.post("/targets/{app}", status_code=201, tags=["targets"])
async def target_add(app: str, body: TargetAdd, st: S) -> dict[str, Any]:
    """Add a movie or series: monitored, and never searched."""
    try:
        return await st.engine.arr.add(
            app,
            tmdb_id=body.tmdb_id,
            tvdb_id=body.tvdb_id,
            root_folder=body.root_folder,
            quality_profile=body.quality_profile,
        )
    except ARR_ERRORS as exc:
        raise _http_error(exc) from None


@v1.put("/packages/{package_id}/target", tags=["packages"])
async def assign_target(package_id: int, body: TargetAssign, st: S) -> dict[str, Any]:
    """Set, change or clear the target. Allowed until the import runs."""
    try:
        await st.engine.imports.assign_target(package_id, body.app, body.id)
    except ARR_ERRORS as exc:
        raise _http_error(exc) from None
    return _package(st, package_id)


@v1.get("/packages/{package_id}/review", tags=["packages"])
async def get_review(package_id: int, st: S) -> dict[str, Any]:
    """Per file: parsed movie or episodes, quality, languages, rejections, size, exclusion; plus problems
    that block the import and the existing-file flag (Radarr)."""
    try:
        return st.engine.imports.review(package_id)
    except ARR_ERRORS as exc:
        raise _http_error(exc) from None


@v1.patch("/packages/{package_id}/review", tags=["packages"])
async def patch_review(package_id: int, body: ReviewPatch, st: S) -> dict[str, Any]:
    try:
        await st.engine.imports.update_review(package_id, body.model_dump(exclude_unset=True))
        return st.engine.imports.review(package_id)
    except ARR_ERRORS as exc:
        raise _http_error(exc) from None


@v1.post("/packages/{package_id}/import", tags=["packages"])
async def import_package(package_id: int, st: S, body: ImportRequest | None = None) -> dict[str, Any]:
    """Import what the review shows (409 with the reasons while something blocks it)."""
    try:
        await st.engine.imports.start_import(package_id, body.replace_existing if body else None)
    except ARR_ERRORS as exc:
        raise _http_error(exc) from None
    return _package(st, package_id)


@v1.post("/packages/{package_id}/rescan", tags=["packages"])
async def rescan_package(package_id: int, st: S) -> dict[str, Any]:
    """Scan the package dir again (keeps manual review edits) and stop at review."""
    try:
        await st.engine.imports.rescan(package_id)
    except ARR_ERRORS as exc:
        raise _http_error(exc) from None
    return _package(st, package_id)


@v1.get("/review", tags=["packages"])
async def review_list(st: S) -> dict[str, Any]:
    """Packages waiting in Needs review (and failed or partial imports)."""
    states = (ImportState.needs_review, ImportState.failed, ImportState.partial)
    with st.sessions() as s:
        pkgs = s.scalars(
            select(Package)
            .where(Package.import_state.in_(states))
            .options(selectinload(Package.files), selectinload(Package.links))
            .order_by(Package.priority, Package.id)
        ).all()
        return {"items": [package_summary(p, st.engine) for p in pkgs]}


@v1.post("/packages/reorder", tags=["packages"])
async def reorder_packages(body: ReorderRequest, st: S) -> dict[str, Any]:
    st.engine.reorder(body.ids)
    return await list_packages(st)


# --- files ----------------------------------------------------------------------------------------------
async def _file_action(st: AppState, file_id: int, action: str) -> dict[str, Any]:
    fn = {"pause": st.engine.pause_file, "resume": st.engine.resume_file, "retry": st.engine.retry_file}[
        action
    ]
    try:
        await fn(file_id)
    except KeyError:
        raise HTTPException(404, "file not found") from None
    with st.sessions() as s:
        f = s.get(File, file_id)
        assert f is not None
        pid = f.package_id
    return _package(st, pid)


@v1.post("/files/{file_id}/pause", tags=["files"])
async def pause_file(file_id: int, st: S) -> dict[str, Any]:
    return await _file_action(st, file_id, "pause")


@v1.post("/files/{file_id}/resume", tags=["files"])
async def resume_file(file_id: int, st: S) -> dict[str, Any]:
    return await _file_action(st, file_id, "resume")


@v1.post("/files/{file_id}/retry", tags=["files"])
async def retry_file(file_id: int, st: S) -> dict[str, Any]:
    return await _file_action(st, file_id, "retry")


@v1.patch("/files/{file_id}", tags=["files"])
async def select_file(file_id: int, body: FileSelect, st: S) -> dict[str, Any]:
    try:
        await st.engine.set_file_selected(file_id, body.selected)
    except KeyError:
        raise HTTPException(404, "file not found") from None
    with st.sessions() as s:
        f = s.get(File, file_id)
        assert f is not None
        pid = f.package_id
    return _package(st, pid)


# --- queue ----------------------------------------------------------------------------------------------
@v1.get("/queue", tags=["queue"])
async def queue_state(st: S) -> dict[str, Any]:
    return st.engine.queue_state()


@v1.post("/queue/pause", tags=["queue"])
async def pause_queue(st: S) -> dict[str, Any]:
    await st.engine.pause_queue_and_wait()
    return st.engine.queue_state()


@v1.post("/queue/resume", tags=["queue"])
async def resume_queue(st: S) -> dict[str, Any]:
    st.engine.resume_queue()
    return st.engine.queue_state()


# --- link grabber ---------------------------------------------------------------------------------------
@v1.post("/linkgrabber/resolve", tags=["linkgrabber"])
async def linkgrabber_resolve(body: ResolveRequest, st: S) -> dict[str, Any]:
    urls = extract_urls(body.text)
    sem = asyncio.Semaphore(RESOLVE_CONCURRENCY)

    async def one(url: str) -> dict[str, Any]:
        plugin = st.registry.find(url)
        entry: dict[str, Any] = {
            "url": url,
            "plugin": plugin.name if plugin else None,
            "host_label": (plugin.label or plugin.name) if plugin else None,
            "folder": False,
            "files": [],
            "error": None,
            "error_kind": None,
        }
        if plugin is None:
            entry.update(
                online=False, error="unsupported: no host plugin matches this URL", error_kind="unsupported"
            )
            return entry
        async with sem:
            try:
                _name, files = await st.engine.resolve_url(url, use_cache=False)
            except Exception as exc:
                kind, message = describe_error(exc)
                entry.update(online=False, error=message, error_kind=kind)
                return entry
        entry["online"] = any(f.online for f in files) if files else False
        entry["folder"] = (
            len(files) > 1 or any(f.rel_path for f in files) or bool(files and files[0].handle.get("folder"))
        )
        if not files:
            entry["error"], entry["error_kind"] = "empty folder", "offline"
        entry["files"] = [
            {
                "key": f.key,
                "name": f.name,
                "rel_path": f.rel_path,
                "size": f.size,
                "host": plugin.host_key_for(f),
                "online": f.online,
                "error": f.error,
                "supports_range": f.supports_range,
                "hash": f.hash_type,
            }
            for f in files
        ]
        return entry

    links = await asyncio.gather(*(one(u) for u in urls))
    total = sum(f["size"] or 0 for link in links for f in link["files"] if f["online"])
    files = [f for link in links for f in link["files"]]
    return {
        "urls": urls,
        "links": links,
        "total_size": total,
        "counts": {
            "links": len(links),
            "files": len(files),
            "online": sum(1 for f in files if f["online"]),
            "offline": sum(1 for f in files if not f["online"]),
            "failed_links": sum(1 for link in links if link["error"]),
        },
    }


# --- hosts / settings / history -------------------------------------------------------------------------
@v1.get("/hosts", tags=["hosts"])
async def hosts(st: S) -> dict[str, Any]:
    """Every host plugin: domains, capabilities, its settings (credentials never included) and recent
    success/failure counts."""
    return {"items": st.registry.describe(_host_config(st))}


def _host_config(st: AppState) -> Callable[[str], dict[str, Any]]:
    def cfg(name: str) -> dict[str, Any]:
        plugin = st.registry.get(name)
        public = st.store.host_public(name)
        default = plugin.default_limit(name) if plugin else None
        public["effective_concurrency"] = public["concurrency"] or default or st.store.get("max_per_host")
        return public

    return cfg


@v1.patch("/hosts/{name}", tags=["hosts"])
async def patch_host(name: str, body: HostPatch, st: S) -> dict[str, Any]:
    """Enable/disable a host, set its concurrency, or store/clear its optional account credentials."""
    plugin = st.registry.get(name)
    if plugin is None:
        raise HTTPException(404, "unknown host")
    patch = body.model_dump(exclude_unset=True)
    if "credentials" in patch and not plugin.credential_fields and patch["credentials"]:
        raise HTTPException(422, f"{plugin.label or name} has no account settings")
    try:
        st.store.update_host(name, patch, plugin.credential_fields)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    st.engine.apply_settings()
    return next(h for h in st.registry.describe(_host_config(st)) if h["name"] == name)


@v1.get("/settings", tags=["settings"])
async def get_settings(st: S) -> dict[str, Any]:
    return st.store.as_dict()


@v1.patch("/settings", tags=["settings"])
async def patch_settings(patch: dict[str, Any], st: S) -> dict[str, Any]:
    try:
        st.store.update(patch)
    except PermissionError as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    st.engine.apply_settings()
    return st.store.as_dict()


@v1.get("/history", tags=["history"])
async def history(
    st: S, package_id: int | None = None, limit: Annotated[int, Query(le=1000)] = 200
) -> dict[str, Any]:
    with st.sessions() as s:
        q = select(Event).order_by(Event.id.desc()).limit(limit)
        if package_id is not None:
            q = q.where(Event.package_id == package_id)
        rows = s.scalars(q).all()
        return {
            "items": [
                {
                    "id": e.id,
                    "ts": e.ts.isoformat(),
                    "level": e.level,
                    "kind": e.kind,
                    "package_id": e.package_id,
                    "file_id": e.file_id,
                    "message": e.message,
                    "data": e.data,
                }
                for e in rows
            ]
        }


# --- events (SSE) ---------------------------------------------------------------------------------------
@v1.get("/events", tags=["events"])
async def events(request: Request, st: S) -> EventSourceResponse:
    async def stream() -> AsyncIterator[ServerSentEvent]:
        async with st.bus.subscribe() as q:
            yield ServerSentEvent(event="hello", data=json.dumps({"queue": st.engine.queue_state()}))
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15.0)
                except TimeoutError:
                    yield ServerSentEvent(event="queue", data=json.dumps(st.engine.queue_state()))
                    continue
                yield ServerSentEvent(id=str(ev.id), event=ev.type, data=json.dumps(ev.data))

    return EventSourceResponse(stream(), ping=15, headers={"X-Accel-Buffering": "no"})


# --- system ---------------------------------------------------------------------------------------------
@root.get("/healthz", tags=["system"])
async def healthz(st: S) -> Any:
    from fastapi.responses import JSONResponse

    if not st.ready:
        return JSONResponse({"status": "starting"}, status_code=503)
    return {"status": "ok"}


@root.get("/api/system", tags=["system"])
async def api_system(st: S) -> dict[str, Any]:
    return await system_info(st.settings)


@v1.get("/system", tags=["system"])
async def api_v1_system(st: S) -> dict[str, Any]:
    return await system_info(st.settings)
