"""Package targets and the *arr import, driven by the engine's scheduler.

States (``Package.import_state``): ``none`` (no target, or not downloaded yet) → ``pending`` (scan queued)
→ ``needs_review`` or ``importing`` → ``imported`` | ``partial`` | ``failed``. The review payload and the
result live in ``Package.import_detail`` (see ``arr/importer.py``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from ferryarr.arr import importer
from ferryarr.arr.client import TERMINAL_COMMAND_STATES, ArrError, LanguageNotFound
from ferryarr.arr.importer import ImportBlocked, Target
from ferryarr.arr.service import TargetError, target_meta, target_title
from ferryarr.db.models import Event, FileState, ImportState, Package, PackageStatus, PostState

if TYPE_CHECKING:
    from ferryarr.engine.core import Engine

log = logging.getLogger("ferryarr.import")

# Extraction outcomes after which a package with a target can import.
IMPORTABLE_POST = frozenset({PostState.extracted, PostState.skipped})
# Import states in which the target may still change.
OPEN_IMPORT = frozenset(
    {ImportState.none, ImportState.pending, ImportState.needs_review, ImportState.failed, ImportState.partial}
)


class ImportManager:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.tasks: dict[int, asyncio.Task[None]] = {}
        self._lock = asyncio.Lock()  # one import at a time: the *arr does the heavy lifting

    @property
    def sessions(self) -> Any:
        return self.engine.sessions

    # ---------------------------------------------------------------------------------------------
    # scheduler hooks
    # ---------------------------------------------------------------------------------------------
    def recover(self) -> None:
        """After a restart, an import that was in flight is confirmed again (or re-scanned)."""
        with self.sessions.begin() as s:
            for pkg in s.scalars(select(Package).where(Package.import_state == ImportState.importing)):
                self._requeue_resume(pkg)

    @staticmethod
    def _requeue_resume(pkg: Package) -> None:
        detail = dict(pkg.import_detail or {})
        detail["resume"] = True
        pkg.import_detail = detail
        pkg.import_state = ImportState.pending

    def schedule(self, s: Any) -> None:
        for pid in s.scalars(select(Package.id).where(Package.import_state == ImportState.pending)):
            if pid not in self.tasks:
                self.tasks[pid] = asyncio.create_task(self._run(pid), name=f"import-{pid}")

    def ready_for_import(self, pkg: Package) -> bool:
        return bool(
            pkg.target_app
            and pkg.target_id
            and pkg.status == PackageStatus.done
            and pkg.post_state in IMPORTABLE_POST
        )

    def on_post_done(self, pkg: Package) -> bool:
        """Called inside the session that finishes extraction. True when an import was queued."""
        if self.ready_for_import(pkg) and pkg.import_state == ImportState.none:
            pkg.import_state = ImportState.pending
            return True
        return False

    async def cancel(self, package_id: int) -> None:
        t = self.tasks.get(package_id)
        if t is not None:
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)

    def all_tasks(self) -> list[asyncio.Task[None]]:
        return list(self.tasks.values())

    # ---------------------------------------------------------------------------------------------
    # commands (API)
    # ---------------------------------------------------------------------------------------------
    async def assign_target(self, package_id: int, app: str | None, item_id: int | None) -> None:
        """Set, change or clear a package's target. Allowed any time before the import runs."""
        title: str | None = None
        meta: dict[str, Any] = {}
        if app:
            if item_id is None:
                raise TargetError("target id is required")
            item = await self.engine.arr.item(app, item_id)
            title = target_title(item)
            meta = target_meta(item)
        self._check_target_open(package_id)  # before cancelling: never interrupt a running import
        await self.cancel(package_id)
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            if pkg.import_state not in OPEN_IMPORT:
                state = pkg.import_state.value
                if pkg.import_state == ImportState.importing:
                    # The scan we cancelled had just started the import: let it resume and confirm.
                    self._requeue_resume(pkg)
                    self.engine.wake()
                raise TargetError(f"the package is {state}: its target can't change now", 409)
            pkg.target_app = app or None
            pkg.target_id = item_id if app else None
            pkg.target_title = title
            pkg.target_meta = meta
            pkg.import_detail = {}
            pkg.import_state = ImportState.pending if self.ready_for_import(pkg) else ImportState.none
            s.add(
                Event(
                    kind="package.target",
                    package_id=package_id,
                    message=f"{app}: {title}" if app else "target cleared",
                    data={"app": app, "id": item_id},
                )
            )
        self.engine._emit_package(package_id)
        self.engine.wake()

    def _check_target_open(self, package_id: int) -> None:
        with self.sessions() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            if pkg.import_state not in OPEN_IMPORT:
                state = pkg.import_state.value
                raise TargetError(f"the package is {state}: its target can't change now", 409)

    def review(self, package_id: int) -> dict[str, Any]:
        with self.sessions() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            detail = dict(pkg.import_detail or {})
            files = detail.get("files") or []
            replace = bool(detail.get("replace_existing"))
            existing = bool(detail.get("existing_file") or importer.existing_tracks(files))
            return {
                "package_id": pkg.id,
                "name": pkg.name,
                "import_state": pkg.import_state.value,
                "target": (
                    {"app": pkg.target_app, "id": pkg.target_id, "title": pkg.target_title}
                    if pkg.target_app
                    else None
                ),
                "language": detail.get("language"),
                "arr_folder": detail.get("arr_folder"),
                "existing_file": detail.get("existing_file"),
                "replace_existing": replace,
                "needs_replace_confirmation": existing and not replace,
                "files": files,
                "series_episodes": detail.get("series_episodes"),
                "album_tracks": detail.get("album_tracks"),
                "existing_tracks": importer.existing_tracks(files) if files else None,
                "release": detail.get("release"),
                "problems": importer.problems(detail, replace_confirmed=replace) if files else [],
                "command": detail.get("command"),
                "error": detail.get("error"),
                "cleaned": detail.get("cleaned"),
            }

    async def update_review(self, package_id: int, patch: dict[str, Any]) -> None:
        """Review actions: per file exclude/include, episodes, language, quality; the replace flag."""
        with self.sessions() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            if pkg.import_state in (ImportState.importing, ImportState.imported):
                raise TargetError(f"the package is {pkg.import_state.value}", 409)
            detail = dict(pkg.import_detail or {})
            app = pkg.target_app
            snapshot = (pkg.target_app, pkg.target_id, pkg.import_detail)
        if not detail.get("files") or not app:
            raise TargetError("nothing to review yet: the package has no scan", 409)
        by_path = {f["path"]: dict(f) for f in detail["files"]}
        episodes = {e["id"]: e for e in detail.get("series_episodes") or []}
        album_tracks = {t["id"]: t for t in detail.get("album_tracks") or []}
        need_client = any((f.get("language") or f.get("quality")) for f in patch.get("files") or [])
        langs: list[dict[str, Any]] = []
        qualities: list[dict[str, Any]] = []
        if need_client:
            async with self.engine.arr.client(app) as c:
                langs = [] if app == "lidarr" else await c.languages()
                qualities = await c.quality_definitions()
        for fp in patch.get("files") or []:
            f = by_path.get(fp.get("path"))
            if f is None:
                raise TargetError(f"no such file in the review: {fp.get('path')!r}", 404)
            if "excluded" in fp and fp["excluded"] is not None:
                f["excluded"] = bool(fp["excluded"])
                f["exclude_reason"] = "excluded by you" if f["excluded"] else None
            if fp.get("episode_ids") is not None:
                if app != "sonarr":
                    raise TargetError("episodes only apply to a Sonarr target")
                chosen = []
                for eid in fp["episode_ids"]:
                    if eid not in episodes:
                        raise TargetError(f"episode {eid} is not in this series")
                    chosen.append(episodes[eid])
                f["episodes"] = chosen
                f["episode_source"] = "manual"
            if fp.get("track_ids") is not None:
                if app != "lidarr":
                    raise TargetError("tracks only apply to a Lidarr target")
                picked = []
                for tid in fp["track_ids"]:
                    if tid not in album_tracks:
                        raise TargetError(f"track {tid} is not in this album's release")
                    picked.append(album_tracks[tid])
                f["tracks"] = picked
                f["track_source"] = "manual"
            if fp.get("language") and app == "lidarr":
                raise TargetError("lidarr: music files carry no language")
            if fp.get("language"):
                f["languages"] = [_find_language(langs, fp["language"], app)]
            if fp.get("quality"):
                f["quality"] = _find_quality(qualities, fp["quality"], app)
                f["quality_name"] = f["quality"]["quality"]["name"]
            f["manual"] = True
            by_path[f["path"]] = f
        if patch.get("replace_existing") is not None:
            detail["replace_existing"] = bool(patch["replace_existing"])
        detail["files"] = [by_path[f["path"]] for f in detail["files"]]
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            if (pkg.target_app, pkg.target_id, pkg.import_detail) != snapshot or pkg.import_state in (
                ImportState.importing,
                ImportState.imported,
            ):
                raise TargetError("the package changed while saving: reload the review and try again", 409)
            pkg.import_detail = detail
            if pkg.import_state in (ImportState.failed, ImportState.partial, ImportState.none):
                pkg.import_state = ImportState.needs_review
        self.engine._emit_package(package_id)

    async def rescan(self, package_id: int) -> None:
        """A fresh scan that always ends in review. It supersedes a queued import (``go``) and a scan that
        is still running."""
        self._check_rescan(package_id)
        await self.cancel(package_id)
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            if pkg.import_state == ImportState.importing:
                self._requeue_resume(pkg)  # the cancelled task had started the import: confirm it
                self.engine.wake()
            self._check_rescan_pkg(pkg)
            detail = dict(pkg.import_detail or {})
            detail.pop("go", None)
            detail["force_review"] = True
            pkg.import_detail = detail
            pkg.import_state = ImportState.pending
        self.engine._emit_package(package_id)
        self.engine.wake()

    def _check_rescan(self, package_id: int) -> None:
        with self.sessions() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            self._check_rescan_pkg(pkg)

    def _check_rescan_pkg(self, pkg: Package) -> None:
        if not self.ready_for_import(pkg):
            raise TargetError("the package needs a target and finished downloads/extraction first", 409)
        if pkg.import_state in (ImportState.importing, ImportState.imported):
            raise TargetError(f"the package is {pkg.import_state.value}", 409)
        if (pkg.import_detail or {}).get("resume"):
            raise TargetError("an earlier import command is still being confirmed: wait for it", 409)

    async def start_import(self, package_id: int, replace_existing: bool | None = None) -> None:
        """Import what the review shows. Refuses (ImportBlocked) while a problem remains."""
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            if pkg.import_state in (ImportState.importing, ImportState.imported):
                raise TargetError(f"the package is already {pkg.import_state.value}", 409)
            if not self.ready_for_import(pkg):
                raise TargetError("the package needs a target and finished downloads/extraction first", 409)
            detail = dict(pkg.import_detail or {})
            if replace_existing is not None:
                detail["replace_existing"] = bool(replace_existing)
            if not detail.get("files"):
                raise ImportBlocked("nothing scanned yet: wait for the scan or rescan")
            issues = importer.problems(detail, replace_confirmed=bool(detail.get("replace_existing")))
            if issues:
                pkg.import_detail = detail
                raise ImportBlocked("; ".join(issues))
            detail["go"] = True
            pkg.import_detail = detail
            pkg.import_state = ImportState.pending
        self.engine._emit_package(package_id)
        self.engine.wake()

    # ---------------------------------------------------------------------------------------------
    # the task
    # ---------------------------------------------------------------------------------------------
    async def _run(self, package_id: int) -> None:
        try:
            async with self._lock:
                await self._run_inner(package_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # keep the engine alive
            log.exception("import of package %s crashed", package_id)
            error = f"internal error: {type(exc).__name__}: {exc}"
            self._finish(package_id, ImportState.failed, {"error": error})
        finally:
            self.tasks.pop(package_id, None)

    async def _run_inner(self, package_id: int) -> None:
        with self.sessions() as s:
            pkg = s.get(Package, package_id)
            if pkg is None or pkg.import_state != ImportState.pending:
                return
            if not self.ready_for_import(pkg):
                self._set(package_id, ImportState.none, {})
                return
            detail = dict(pkg.import_detail or {})
            target = Target(str(pkg.target_app), int(pkg.target_id or 0), pkg.target_title)
            local_dir = self.engine.package_dir(pkg)
            language = (pkg.options or {}).get("language") or self.engine.store.get("default_language")
            auto_opt = (pkg.options or {}).get("auto_import")
            auto = bool(self.engine.store.get("auto_import")) if auto_opt is None else bool(auto_opt)
        try:
            async with self.engine.arr.client(target.app) as client:
                if _unresolved_command(detail):
                    # A command the *arr accepted but we never saw end (restart, or polling failed): confirm
                    # it before anything else, so the same files are never sent twice.
                    detail.pop("go", None)
                    detail.pop("force_review", None)
                    await self._resume(client, package_id, detail)
                    return
                detail.pop("resume", None)
                go = bool(detail.pop("go", False))
                force_review = bool(detail.pop("force_review", False))
                if not go:
                    fresh = await importer.scan(
                        client, target, local_dir, language=language, previous=detail.get("files")
                    )
                    fresh["replace_existing"] = bool(detail.get("replace_existing"))
                    detail = fresh
                issues = importer.problems(detail, replace_confirmed=bool(detail.get("replace_existing")))
                if not go and (issues or not auto or force_review):
                    detail["review_reasons"] = issues or (
                        ["auto-import is off"] if not auto else ["rescanned: review and import"]
                    )
                    self._finish(package_id, ImportState.needs_review, detail)
                    return
                if go and await importer.refresh_existing_file(client, detail):
                    # The movie got a file after the review (another package, or by hand): ask again.
                    issues = importer.problems(detail, replace_confirmed=bool(detail.get("replace_existing")))
                if issues:
                    self._finish(package_id, ImportState.needs_review, {**detail, "review_reasons": issues})
                    return
                self._set(package_id, ImportState.importing, detail)
                await importer.run_import(
                    client, detail, on_submitted=lambda d: self._set(package_id, ImportState.importing, d)
                )
                self._conclude(package_id, detail)
        except LanguageNotFound as exc:
            self._finish(package_id, ImportState.failed, {**detail, "error": str(exc)})
        except (ArrError, TargetError) as exc:
            self._finish(package_id, ImportState.failed, {**detail, "error": str(exc)})

    async def _resume(self, client: Any, package_id: int, detail: dict[str, Any]) -> None:
        detail.pop("resume", None)
        self._set(package_id, ImportState.importing, detail)
        await importer.track(client, detail)
        self._conclude(package_id, detail)

    def _conclude(self, package_id: int, detail: dict[str, Any]) -> None:
        included = [f for f in detail["files"] if not f.get("excluded")]
        ok = [f for f in included if f.get("state") == "imported"]
        if ok and len(ok) == len(included):
            state = ImportState.imported
            detail.pop("error", None)
        elif ok:
            state = ImportState.partial
        else:
            state = ImportState.failed
            detail.setdefault("error", (detail.get("command") or {}).get("message") or "nothing was imported")
        if state == ImportState.imported:
            with self.sessions() as s:
                pkg = s.get(Package, package_id)
                cleanup_opt = (pkg.options or {}).get("cleanup") if pkg else None
                local_dir = self.engine.package_dir(pkg) if pkg else None
            cleanup = (
                bool(self.engine.store.get("cleanup_after_import")) if cleanup_opt is None else cleanup_opt
            )
            if cleanup and local_dir is not None:
                detail["cleaned"] = importer.cleanup_dir(local_dir, self.engine.settings.download_dir)
        self.engine.arr.invalidate(detail.get("app", ""))
        self._finish(package_id, state, detail)

    def _set(self, package_id: int, state: ImportState, detail: dict[str, Any]) -> None:
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                return
            pkg.import_state = state
            pkg.import_detail = detail
        self.engine._emit_package(package_id)

    def _finish(self, package_id: int, state: ImportState, detail: dict[str, Any]) -> None:
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id, options=[selectinload(Package.files)])
            if pkg is None:
                return
            pkg.import_state = state
            pkg.import_detail = detail
            self._record_files(pkg, detail)
            level = {
                ImportState.imported: "info",
                ImportState.needs_review: "warning",
                ImportState.partial: "warning",
            }.get(state, "error")
            if state == ImportState.needs_review:
                message = "; ".join(detail.get("review_reasons") or []) or "needs review"
            elif state == ImportState.failed:
                message = str(detail.get("error") or "import failed")
            else:
                imported = [f for f in detail.get("files", []) if f.get("state") == "imported"]
                message = f"{len(imported)} file(s) imported into {pkg.target_app}: {pkg.target_title}"
            s.add(
                Event(
                    level=level,
                    kind=f"package.import.{state.value}",
                    package_id=package_id,
                    message=message,
                    data={
                        "target": {"app": pkg.target_app, "id": pkg.target_id},
                        "files": [
                            {
                                "path": f.get("relative_path"),
                                "state": f.get("state"),
                                "imported_path": f.get("imported_path"),
                            }
                            for f in detail.get("files", [])
                            if not f.get("excluded")
                        ],
                    },
                )
            )
        self.engine._emit_package(package_id)

    def _record_files(self, pkg: Package, detail: dict[str, Any]) -> None:
        """Copy the per-file result onto the downloaded files it came from (when the video was downloaded
        as is, not extracted from an archive)."""
        results = {f["path"]: f for f in detail.get("files", [])}
        if not results:
            return
        for f in pkg.files:
            if f.state != FileState.done:
                continue
            local = self.engine.file_paths(f, pkg)[0]
            r = results.get(to_arr(self.engine, str(local)))
            if r is None:
                continue
            state = r.get("state")
            f.import_state = (
                ImportState.imported
                if state == "imported"
                else ImportState.failed
                if state == "failed"
                else ImportState.needs_review
                if not r.get("excluded")
                else ImportState.none
            )
            f.import_detail = {
                k: r.get(k)
                for k in ("imported_path", "error", "exclude_reason", "episodes", "tracks")
                if r.get(k)
            }


def _unresolved_command(detail: dict[str, Any]) -> bool:
    """A ManualImport the *arr accepted whose end we never saw (or never confirmed after a restart)."""
    cmd = detail.get("command") or {}
    if not cmd.get("id"):
        return False
    return bool(detail.get("resume")) or cmd.get("status") not in TERMINAL_COMMAND_STATES


def to_arr(engine: Engine, local_path: str) -> str:
    from ferryarr.pathmap import to_arr_path

    return to_arr_path(local_path, engine.settings.arr_path_map)


def _find_language(langs: list[dict[str, Any]], name: str, app: str) -> dict[str, Any]:
    for lang in langs:
        if str(lang.get("name", "")).casefold() == name.strip().casefold():
            return {"id": lang["id"], "name": lang["name"]}
    raise TargetError(f"{app}: unknown language {name!r}")


def _find_quality(defs: list[dict[str, Any]], name: str, app: str) -> dict[str, Any]:
    wanted = name.strip().casefold()
    for d in defs:
        q = d.get("quality") or {}
        if wanted in (str(q.get("name", "")).casefold(), str(d.get("title", "")).casefold()):
            return {"quality": q, "revision": {"version": 1, "real": 0, "isRepack": False}}
    raise TargetError(f"{app}: unknown quality {name!r}")


__all__ = ["ImportBlocked", "ImportManager"]
