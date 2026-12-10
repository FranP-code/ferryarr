"""The download engine.

Everything runs on the server's event loop: API handlers call the engine's methods directly, so state
changes never race. The DB is the source of truth for states; the ``.part`` file on disk is the source of
truth for how many bytes are done.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import logging
import random
import re
import shutil
import time
import unicodedata
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from ferryarr.archives import Extractor, SetResult, find_sets
from ferryarr.arr.service import ArrService
from ferryarr.config import Settings
from ferryarr.db.models import (
    ACTIVE_FILE_STATES,
    TERMINAL_FILE_STATES,
    Event,
    File,
    FileState,
    Link,
    LinkState,
    Package,
    PackageStatus,
    PostState,
    utcnow,
)
from ferryarr.engine.disk import check_space, free_bytes
from ferryarr.engine.events import EventBus
from ferryarr.engine.ratelimit import RateLimiter
from ferryarr.engine.settings_store import QUEUE_PAUSED_KEY, SettingsStore
from ferryarr.hosts.base import (
    AuthRequired,
    CaptchaRequired,
    HashMismatch,
    HostError,
    Offline,
    QuotaExceeded,
    RangeNotSupported,
    RemoteFile,
    SizeMismatch,
    TemporarilyUnavailable,
    Unsupported,
)
from ferryarr.hosts.filenames import pick_filename, sanitize_filename
from ferryarr.hosts.netguard import BlockedDestination
from ferryarr.hosts.registry import Registry

log = logging.getLogger("ferryarr.engine")

PROGRESS_INTERVAL = 0.5  # seconds between progress events per file (about 2/s)
PERSIST_INTERVAL = 2.0  # seconds between bytes_done writes to the DB
SCHEDULER_TICK = 1.0
DISK_CHECK_INTERVAL = 10.0
RESOLVE_CACHE_TTL = 600.0
LINK_RESOLVE_ATTEMPTS = 3
DEFAULT_WAIT = 60.0
LINK_POSITION_STRIDE = 100_000  # file position = link position * stride + index within the link


class PackageTooLarge(Exception):
    def __init__(self, message: str, needed: int, free: int, margin: int) -> None:
        super().__init__(message)
        self.needed, self.free, self.margin = needed, free, margin


def slugify(name: str, max_len: int = 60) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return s[:max_len].strip("-") or "package"


@dataclass
class LiveProgress:
    bytes_done: int
    size: int | None
    samples: deque[tuple[float, int]] = field(default_factory=lambda: deque(maxlen=32))
    last_emit: float = 0.0
    last_persist: float = 0.0

    def add(self, n: int) -> None:
        self.bytes_done += n
        self.samples.append((time.monotonic(), self.bytes_done))

    @property
    def speed(self) -> float:
        now = time.monotonic()
        recent = [s for s in self.samples if now - s[0] <= 3.0]
        if len(recent) < 2:
            return 0.0
        (t0, b0), (t1, b1) = recent[0], recent[-1]
        # Include the time since the last sample so a stalled download decays toward zero.
        dt = max(now, t1) - t0
        return (b1 - b0) / dt if dt > 0 else 0.0

    @property
    def eta(self) -> float | None:
        sp = self.speed
        if not self.size or sp <= 0:
            return None
        return max(0.0, (self.size - self.bytes_done) / sp)


class Engine:
    def __init__(
        self,
        settings: Settings,
        sessions: sessionmaker[Session],
        registry: Registry,
        bus: EventBus,
        store: SettingsStore,
        arr: ArrService | None = None,
    ) -> None:
        from ferryarr.engine.imports import ImportManager

        self.settings = settings
        self.sessions = sessions
        self.registry = registry
        self.bus = bus
        self.store = store
        self.arr = arr or ArrService(
            settings, get_setting=store.get, settings_provider=store.effective_settings
        )
        self.imports = ImportManager(self)
        self.limiter = RateLimiter(store.get("speed_limit"))
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._task_hosts: dict[int, str] = {}
        self._link_tasks: dict[int, asyncio.Task[None]] = {}
        self._post_tasks: dict[int, asyncio.Task[None]] = {}
        self._post_lock = asyncio.Lock()  # one extraction at a time: it's disk-bound
        self._stop_state: dict[int, FileState] = {}
        self._live: dict[int, LiveProgress] = {}
        self._wake = asyncio.Event()
        self._main: asyncio.Task[None] | None = None
        self._closing = False
        self._resolve_cache: dict[str, tuple[float, list[RemoteFile]]] = {}
        self.queue_paused: bool = bool(store.get_state(QUEUE_PAUSED_KEY, False))
        self.queue_pause_reason: str | None = store.get_state(QUEUE_PAUSED_KEY + "_reason", None)
        self.max_seen_concurrency = 0
        self.started = False

    # ------------------------------------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------------------------------------
    async def start(self) -> None:
        self.settings.download_dir.mkdir(parents=True, exist_ok=True)
        self._recover()
        self._closing = False
        self._main = asyncio.create_task(self._run(), name="ferryarr-scheduler")
        self.started = True

    async def stop(self) -> None:
        """Graceful shutdown: running files go back to queued and resume on the next start."""
        self._closing = True
        if self._main:
            self._main.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._main
        tasks = (
            list(self._tasks.values())
            + list(self._link_tasks.values())
            + list(self._post_tasks.values())
            + self.imports.all_tasks()
        )
        for fid in list(self._tasks):
            self._stop_state[fid] = FileState.queued
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.started = False

    def _recover(self) -> None:
        """After a restart (graceful or not), interrupted work goes back to the queue."""
        with self.sessions.begin() as s:
            interrupted = s.scalars(select(File).where(File.state.in_(ACTIVE_FILE_STATES))).all()
            for f in interrupted:
                f.state = FileState.queued
                f.bytes_done = self._part_size(f, s)
            for link in s.scalars(select(Link).where(Link.state == LinkState.resolving)):
                link.state = LinkState.pending
            for pkg in s.scalars(select(Package).where(Package.post_state == PostState.extracting)):
                # Interrupted mid-extraction: start that package's extraction over.
                pkg.post_state = PostState.pending
            if interrupted:
                s.add(
                    Event(kind="engine.recovered", message=f"{len(interrupted)} interrupted file(s) requeued")
                )
        self.imports.recover()
        self._refresh_all_packages()

    def wake(self) -> None:
        self._wake.set()

    # ------------------------------------------------------------------------------------------------
    # scheduler
    # ------------------------------------------------------------------------------------------------
    async def _run(self) -> None:
        last_disk = 0.0
        while True:
            try:
                now = time.monotonic()
                if now - last_disk >= DISK_CHECK_INTERVAL:
                    last_disk = now
                    self._disk_watch()
                self._schedule()
            except Exception:  # keep the scheduler alive no matter what
                log.exception("scheduler tick failed")
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), SCHEDULER_TICK)

    def _limit_for(self, host_key: str, plugin_name: str) -> int:
        """Concurrency for a host bucket: per-host setting (Hosts page) > ``per_host_limits`` (by bucket or
        plugin name) > the plugin's default > ``max_per_host``."""
        configured = self.store.host_config(plugin_name).get("concurrency")
        if configured:
            return int(configured)
        per_host: dict[str, int] = self.store.get("per_host_limits") or {}
        if host_key in per_host:
            return int(per_host[host_key])
        if plugin_name in per_host:
            return int(per_host[plugin_name])
        plugin = self.registry.get(plugin_name)
        if plugin:
            default = plugin.default_limit(host_key)
            if default:
                return default
        return int(self.store.get("max_per_host"))

    def _schedule(self) -> None:
        if self._closing:
            return
        now = utcnow()
        with self.sessions() as s:
            # Links waiting to be resolved, paused packages included (an online check downloads nothing).
            # Resolution doesn't count against download slots.
            for link in s.scalars(
                select(Link)
                .join(Package)
                .where(Link.state == LinkState.pending)
                .order_by(Package.priority, Package.id, Link.position)
            ):
                if link.id not in self._link_tasks:
                    self._link_tasks[link.id] = asyncio.create_task(self._resolve_link(link.id))

            # Packages whose downloads are done and wait for extraction.
            for pid in s.scalars(select(Package.id).where(Package.post_state == PostState.pending)):
                if pid not in self._post_tasks:
                    self._post_tasks[pid] = asyncio.create_task(self._postprocess(pid), name=f"post-{pid}")

            # Packages with a target, downloaded and extracted: scan and import (M3).
            self.imports.schedule(s)

            if self.queue_paused:
                return
            max_global = int(self.store.get("max_concurrent"))
            if len(self._tasks) >= max_global:
                return
            running_per_host: dict[str, int] = {}
            for h in self._task_hosts.values():
                running_per_host[h] = running_per_host.get(h, 0) + 1

            candidates = s.scalars(
                select(File)
                .join(Package)
                .where(
                    Package.paused.is_(False),
                    File.selected.is_(True),
                    File.state.in_((FileState.queued, FileState.waiting)),
                )
                .order_by(Package.priority, Package.id, File.position, File.id)
            ).all()
            started_packages: set[int] = set()
            refused_packages: set[int] = set()
            for f in candidates:
                if len(self._tasks) >= max_global:
                    break
                if f.id in self._tasks or f.package_id in refused_packages:
                    continue
                if f.state == FileState.waiting and f.retry_after and f.retry_after > now:
                    continue
                if not self.registry.is_enabled(f.plugin):
                    continue  # host disabled in Settings: its files wait until it's enabled again
                if running_per_host.get(f.host_key, 0) >= self._limit_for(f.host_key, f.plugin):
                    continue
                if f.package_id not in started_packages and not self._package_fits(s, f.package_id):
                    refused_packages.add(f.package_id)
                    continue
                started_packages.add(f.package_id)
                running_per_host[f.host_key] = running_per_host.get(f.host_key, 0) + 1
                self._task_hosts[f.id] = f.host_key
                self._tasks[f.id] = asyncio.create_task(self._download(f.id), name=f"file-{f.id}")
            self.max_seen_concurrency = max(self.max_seen_concurrency, len(self._tasks))

    # ------------------------------------------------------------------------------------------------
    # disk guard
    # ------------------------------------------------------------------------------------------------
    def _remaining_bytes(self, s: Session, package_id: int) -> int:
        rows = s.execute(
            select(File.size, File.bytes_done).where(
                File.package_id == package_id,
                File.selected.is_(True),
                File.state.not_in(TERMINAL_FILE_STATES),
            )
        ).all()
        return sum(max(0, (size or 0) - (done or 0)) for size, done in rows)

    def _package_fits(self, s: Session, package_id: int) -> bool:
        """Refuse to start a package that doesn't fit (only checked when none of its files is running)."""
        if any(self._tasks.get(fid) is not None for fid in self._running_file_ids_for(s, package_id)):
            return True
        needed = self._remaining_bytes(s, package_id)
        chk = check_space(self.settings.download_dir, needed, int(self.store.get("disk_margin_bytes")))
        if chk.ok:
            return True
        pkg = s.get(Package, package_id)
        if pkg is not None and pkg.error != chk.message:
            with self.sessions.begin() as ws:
                p = ws.get(Package, package_id)
                if p is not None:
                    p.paused = True
                    p.error = chk.message
                    p.status = PackageStatus.paused
                    ws.add(
                        Event(
                            level="warning", kind="package.disk", package_id=package_id, message=chk.message
                        )
                    )
            self._emit_package(package_id)
        return False

    def _running_file_ids_for(self, s: Session, package_id: int) -> list[int]:
        if not self._tasks:
            return []
        return list(
            s.scalars(select(File.id).where(File.package_id == package_id, File.id.in_(list(self._tasks))))
        )

    def _disk_watch(self) -> None:
        margin = int(self.store.get("disk_margin_bytes"))
        if not self._tasks or margin <= 0:
            return
        free = free_bytes(self.settings.download_dir)
        if free < margin:
            self.pause_queue(
                reason=f"low disk space: {free / 1024**3:.2f} GiB free, margin {margin / 1024**3:.2f} GiB"
            )

    # ------------------------------------------------------------------------------------------------
    # link resolution
    # ------------------------------------------------------------------------------------------------
    def cache_resolved(self, url: str, files: list[RemoteFile]) -> None:
        self._resolve_cache[url] = (time.monotonic(), files)

    def cached_resolved(self, url: str) -> list[RemoteFile] | None:
        hit = self._resolve_cache.get(url)
        if hit and time.monotonic() - hit[0] <= RESOLVE_CACHE_TTL:
            return hit[1]
        return None

    async def resolve_url(self, url: str, *, use_cache: bool = True) -> tuple[str | None, list[RemoteFile]]:
        """Resolve one URL with its plugin. Raises the plugin's typed errors."""
        plugin = self.registry.find(url)
        if plugin is None:
            raise Unsupported("no host plugin matches this URL")
        if not self.registry.is_enabled(plugin.name):
            raise Unsupported(f"host {plugin.label or plugin.name} is disabled in Settings")
        if use_cache:
            hit = self.cached_resolved(url)
            if hit is not None:
                return plugin.name, hit
        files = await plugin.resolve(url)
        self.cache_resolved(url, files)
        return plugin.name, files

    async def _resolve_link(self, link_id: int) -> None:
        try:
            with self.sessions.begin() as s:
                link = s.get(Link, link_id)
                if link is None or link.state != LinkState.pending:
                    return
                link.state = LinkState.resolving
                url, package_id = link.url, link.package_id
            self._emit_package(package_id)
            plugin_name: str | None = None
            files: list[RemoteFile] = []
            error: str | None = None
            state = LinkState.resolved
            for attempt in range(LINK_RESOLVE_ATTEMPTS):
                try:
                    plugin_name, files = await self.resolve_url(url)
                    error = None
                    break
                except Offline as exc:
                    state, error = LinkState.offline, str(exc) or "offline"
                    break
                except (Unsupported, CaptchaRequired, AuthRequired, BlockedDestination) as exc:
                    state, error = LinkState.failed, _err(exc)
                    break
                except (httpx.HTTPError, HostError, OSError) as exc:
                    state, error = LinkState.failed, _err(exc)
                    if attempt < LINK_RESOLVE_ATTEMPTS - 1:
                        await asyncio.sleep(1.0 * 2**attempt)
            if error is None:
                state = LinkState.resolved
            elif state != LinkState.pending:
                # A link that can't be resolved counts as a failure for its host (Hosts page stats).
                owner = plugin_name or (p.name if (p := self.registry.find(url)) else None)
                if owner:
                    self.registry.record(owner, False, error)
            with self.sessions.begin() as s:
                link = s.get(Link, link_id)
                if link is None:
                    return
                link.state, link.error, link.plugin = state, error, plugin_name or link.plugin
                link.resolved_at = utcnow()
                if state == LinkState.resolved and plugin_name:
                    self._add_files(s, link, plugin_name, files)
                if error:
                    s.add(
                        Event(
                            level="warning",
                            kind="link.failed",
                            package_id=link.package_id,
                            message=f"{url}: {error}",
                        )
                    )
            self._refresh_package(package_id)
            self.wake()
        finally:
            self._link_tasks.pop(link_id, None)

    def _add_files(self, s: Session, link: Link, plugin_name: str, files: Iterable[RemoteFile]) -> None:
        plugin = self.registry.get(plugin_name)
        excluded = set(link.excluded or [])
        # Files keep the paste order of their links, whatever order the links finish resolving in.
        pos = link.position * LINK_POSITION_STRIDE - 1
        taken = {
            (r, n.lower())
            for r, n in s.execute(select(File.rel_path, File.name).where(File.package_id == link.package_id))
        }
        for rf in files:
            pos += 1
            name = sanitize_filename(rf.name)
            rel = "/".join(sanitize_filename(p) for p in rf.rel_path.split("/") if p) if rf.rel_path else ""
            name = _unique_name(name, rel, taken)
            taken.add((rel, name.lower()))
            s.add(
                File(
                    package_id=link.package_id,
                    link_id=link.id,
                    position=pos,
                    name=name,
                    rel_path=rel,
                    url=rf.url,
                    plugin=plugin_name,
                    host_key=plugin.host_key_for(rf) if plugin else plugin_name,
                    handle=rf.handle,
                    supports_range=rf.supports_range,
                    size=rf.size,
                    hash_type=rf.hash_type,
                    hash_value=rf.hash_value,
                    selected=rf.key not in excluded,
                    state=FileState.queued if rf.online else FileState.offline,
                    last_error=None if rf.online else (rf.error or "offline"),
                )
            )

    # ------------------------------------------------------------------------------------------------
    # downloading
    # ------------------------------------------------------------------------------------------------
    def file_paths(self, f: File, pkg: Package) -> tuple[Path, Path]:
        folder = self.package_dir(pkg)
        if f.rel_path:
            folder = folder / f.rel_path
        final = folder / f.name
        return final, final.with_name(final.name + ".part")

    def package_dir(self, pkg: Package) -> Path:
        return self.settings.download_dir / pkg.dir_name

    def _part_size(self, f: File, s: Session) -> int:
        pkg = s.get(Package, f.package_id)
        if pkg is None:
            return 0
        final, part = self.file_paths(f, pkg)
        if final.exists():
            return final.stat().st_size
        return part.stat().st_size if part.exists() else 0

    async def _download(self, file_id: int) -> None:
        try:
            await self._download_inner(file_id)
        except asyncio.CancelledError:
            target = self._stop_state.pop(file_id, FileState.queued)
            self._finish_interrupted(file_id, target)
            raise
        except Exception as exc:  # unexpected bug: fail the file, keep the engine alive
            log.exception("download of file %s crashed", file_id)
            self._set_failed(file_id, f"internal error: {_err(exc)}")
        finally:
            self._tasks.pop(file_id, None)
            self._task_hosts.pop(file_id, None)
            self._live.pop(file_id, None)
            self._stop_state.pop(file_id, None)
            self.wake()

    async def _download_inner(self, file_id: int) -> None:
        with self.sessions.begin() as s:
            f = s.get(File, file_id)
            if f is None:
                return
            pkg = s.get(Package, f.package_id)
            assert pkg is not None
            final, part = self.file_paths(f, pkg)
            f.state = FileState.resolving
            f.retry_after = None
            f.wait_reason = None
            f.started_at = f.started_at or utcnow()
            remote = RemoteFile(
                name=f.name,
                url=f.url,
                size=f.size,
                rel_path=f.rel_path,
                handle=dict(f.handle or {}),
                supports_range=f.supports_range,
                hash_type=f.hash_type,
                hash_value=f.hash_value,
            )
            plugin_name, package_id = f.plugin, f.package_id
        self._emit_file(file_id)
        self._refresh_package(package_id)

        plugin = self.registry.get(plugin_name)
        if plugin is None:
            self._set_failed(file_id, f"host plugin {plugin_name!r} is not available")
            return

        final.parent.mkdir(parents=True, exist_ok=True)
        # Already finished before a crash, between the rename and the DB update.
        if (
            final.exists()
            and not part.exists()
            and (remote.size is None or final.stat().st_size == remote.size)
        ):
            self._set_done(file_id, final.stat().st_size)
            return

        offset = part.stat().st_size if part.exists() else 0
        if remote.size is not None and offset > remote.size:
            part.unlink()
            offset = 0
        live = LiveProgress(bytes_done=offset, size=remote.size)
        live.samples.append((time.monotonic(), offset))
        self._live[file_id] = live
        state_flag = {"downloading": False}

        async def progress(n: int) -> None:
            if not state_flag["downloading"]:
                state_flag["downloading"] = True
                self._set_state(file_id, FileState.downloading)
            live.add(n)
            await self.limiter.consume(n)
            self._maybe_emit_progress(file_id, package_id, live)

        try:
            try:
                if remote.size is None or offset < remote.size:
                    await plugin.download(remote, part, progress, offset=offset)
            except RangeNotSupported as exc:
                # The server ignored Range: start over from zero (and record it).
                part.unlink(missing_ok=True)
                live.bytes_done = 0
                live.samples.clear()
                with self.sessions.begin() as s:
                    f = s.get(File, file_id)
                    assert f is not None
                    f.range_restarts += 1
                    f.bytes_done = 0
                    s.add(
                        Event(
                            level="warning",
                            kind="file.range_restart",
                            package_id=package_id,
                            file_id=file_id,
                            message=f"{remote.name}: {exc}; restarting from zero",
                        )
                    )
                await plugin.download(remote, part, progress, offset=0)

            actual = part.stat().st_size if part.exists() else 0
            if remote.size is not None and actual != remote.size:
                if actual > remote.size:
                    part.unlink(missing_ok=True)
                raise SizeMismatch(f"size mismatch: expected {remote.size} bytes, got {actual}")
            if remote.hash_type and remote.hash_value:
                await self._verify_hash(part, remote.hash_type, remote.hash_value)
            part.replace(final)
            self._set_done(file_id, actual)
            self.registry.record(plugin_name, True)
        except Offline as exc:
            self.registry.record(plugin_name, False, _err(exc))
            self._set_terminal(file_id, FileState.offline, str(exc) or "offline")
        except (QuotaExceeded, TemporarilyUnavailable) as exc:
            reason = "quota" if isinstance(exc, QuotaExceeded) else "unavailable"
            self._set_waiting(
                file_id, exc.retry_after or DEFAULT_WAIT, reason, _err(exc), count_attempt=False
            )
        except CaptchaRequired as exc:
            self.registry.record(plugin_name, False, _err(exc))
            self._set_failed(file_id, f"unsupported: captcha ({exc})" if str(exc) else "unsupported: captcha")
        except AuthRequired as exc:
            self.registry.record(plugin_name, False, _err(exc))
            self._set_failed(file_id, f"needs account ({exc})" if str(exc) else "needs account")
        except (Unsupported, BlockedDestination) as exc:
            self.registry.record(plugin_name, False, _err(exc))
            self._set_failed(file_id, _err(exc))
        except httpx.HTTPStatusError as exc:
            self.registry.record(plugin_name, False, _err(exc))
            if exc.response.status_code >= 500:
                self._retry_or_fail(file_id, _err(exc))
            else:
                self._set_failed(file_id, _err(exc))
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                self._set_failed(file_id, "disk full")
                self.pause_queue(reason="disk full")
            else:
                self._retry_or_fail(file_id, _err(exc))
        except (httpx.HTTPError, HostError) as exc:
            # Network errors (connect, reset, timeout, protocol) and size mismatches: back off and retry.
            self.registry.record(plugin_name, False, _err(exc))
            self._retry_or_fail(file_id, _err(exc))

    async def _verify_hash(self, path: Path, hash_type: str, expected: str) -> None:
        """Check the host's published hash. A mismatch deletes the .part (the next attempt starts over)."""
        algo = hash_type.lower()
        if algo not in ("sha256", "sha1", "md5"):
            return
        got = await asyncio.to_thread(file_digest, path, algo)
        if got.lower() != expected.lower():
            path.unlink(missing_ok=True)  # noqa: ASYNC240 - one unlink
            raise HashMismatch(f"{algo} mismatch: the host published {expected[:12]}…, got {got[:12]}…")

    def _maybe_emit_progress(
        self, file_id: int, package_id: int, live: LiveProgress, force: bool = False
    ) -> None:
        now = time.monotonic()
        if not force and now - live.last_emit < PROGRESS_INTERVAL:
            return
        live.last_emit = now
        self.bus.publish(
            "progress",
            {
                "id": file_id,
                "package_id": package_id,
                "bytes_done": live.bytes_done,
                "size": live.size,
                "speed": round(live.speed),
                "eta": round(live.eta) if live.eta is not None else None,
            },
        )
        if now - live.last_persist >= PERSIST_INTERVAL:
            live.last_persist = now
            with self.sessions.begin() as s:
                f = s.get(File, file_id)
                if f is not None:
                    f.bytes_done = live.bytes_done

    # ------------------------------------------------------------------------------------------------
    # post-processing (archive extraction)
    # ------------------------------------------------------------------------------------------------
    def _passwords_for(self, pkg: Package) -> list[str]:
        """Package passwords first, then the global list (duplicates removed, order kept)."""
        opts = pkg.options or {}
        raw = opts.get("passwords") or opts.get("archive_passwords") or []
        if isinstance(raw, str):
            raw = raw.splitlines()
        out: list[str] = []
        for pw in [*raw, *(self.store.get("archive_passwords") or [])]:
            if isinstance(pw, str) and pw and pw not in out:
                out.append(pw)
        return out

    def _delete_archives_for(self, pkg: Package) -> bool:
        opt = (pkg.options or {}).get("delete_archives")
        return bool(self.store.get("delete_archives")) if opt is None else bool(opt)

    async def _postprocess(self, package_id: int) -> None:
        try:
            async with self._post_lock:
                await self._postprocess_inner(package_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # keep the engine alive
            log.exception("post-processing of package %s crashed", package_id)
            self._set_post(package_id, PostState.failed, {"error": f"internal error: {_err(exc)}"})
        finally:
            self._post_tasks.pop(package_id, None)

    async def _postprocess_inner(self, package_id: int) -> None:
        with self.sessions() as s:
            pkg = s.get(Package, package_id, options=[selectinload(Package.files)])
            if pkg is None or pkg.post_state != PostState.pending:
                return
            if pkg.status != PackageStatus.done:
                return
            root = self.package_dir(pkg)
            paths = [
                self.file_paths(f, pkg)[0] for f in pkg.files if f.selected and f.state == FileState.done
            ]
            passwords = self._passwords_for(pkg)
            delete = self._delete_archives_for(pkg)
        if (pkg.options or {}).get("extract") is False:
            self._set_post(
                package_id, PostState.skipped, {"reason": "extraction turned off for this package"}
            )
            return
        sets = find_sets(p for p in paths if p.exists())
        if not sets:
            self._set_post(package_id, PostState.skipped, {"reason": "no archives"})
            return
        self._set_post(
            package_id, PostState.extracting, {"total": len(sets), "archives": [x.name for x in sets]}
        )

        async def progress(data: dict[str, Any]) -> None:
            self.bus.publish("extract", {"package_id": package_id, **data})

        extractor = Extractor(root=root, passwords=passwords, delete_archives=delete, progress=progress)
        results = await extractor.run(paths)
        detail = {
            "archives": [r.as_dict() for r in results],
            "extracted": sum(1 for r in results if r.state == "extracted"),
            "total": len(results),
        }
        self._set_post(package_id, _post_state(results), detail)

    def _set_post(self, package_id: int, state: PostState, detail: dict[str, Any]) -> None:
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                return
            pkg.post_state = state
            pkg.post_detail = detail
            queued_import = self.imports.on_post_done(pkg)
            if state not in (PostState.pending, PostState.extracting):
                level = "info" if state in (PostState.extracted, PostState.skipped) else "error"
                bad = [a for a in detail.get("archives", []) if a.get("state") != "extracted"]
                msg = "; ".join(f"{a['name']}: {a['state']} ({a['detail']})" for a in bad)
                s.add(
                    Event(
                        level=level,
                        kind=f"package.post.{state.value}",
                        package_id=package_id,
                        message=msg or pkg.name,
                        data={"extracted": detail.get("extracted"), "total": detail.get("total")},
                    )
                )
        self._emit_package(package_id)
        if queued_import:
            self.wake()

    async def reextract(self, package_id: int) -> None:
        """Run extraction again (after adding a password, for example)."""
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            if package_id in self._post_tasks:
                return
            pkg.post_state = PostState.pending if pkg.status == PackageStatus.done else PostState.none
            pkg.post_detail = {}
        self._emit_package(package_id)
        self.wake()

    # ------------------------------------------------------------------------------------------------
    # state transitions
    # ------------------------------------------------------------------------------------------------
    def _set_state(self, file_id: int, state: FileState) -> None:
        with self.sessions.begin() as s:
            f = s.get(File, file_id)
            if f is None:
                return
            f.state = state
            if state == FileState.downloading:
                f.quota_since = None  # bytes flow again: a later quota wait starts a new clock
            package_id = f.package_id
        self._emit_file(file_id)
        self._refresh_package(package_id)

    def _set_done(self, file_id: int, size: int) -> None:
        with self.sessions.begin() as s:
            f = s.get(File, file_id)
            if f is None:
                return
            f.state, f.bytes_done, f.last_error = FileState.done, size, None
            f.size = f.size if f.size is not None else size
            f.retry_after, f.wait_reason, f.quota_since = None, None, None
            f.finished_at = utcnow()
            package_id = f.package_id
            s.add(Event(kind="file.done", package_id=package_id, file_id=file_id, message=f.name))
        self._emit_file(file_id)
        self._refresh_package(package_id)

    def _set_terminal(self, file_id: int, state: FileState, error: str) -> None:
        with self.sessions.begin() as s:
            f = s.get(File, file_id)
            if f is None:
                return
            f.state, f.last_error, f.retry_after, f.wait_reason = state, error, None, None
            f.quota_since = None
            f.finished_at = utcnow()
            package_id = f.package_id
            s.add(
                Event(
                    level="error",
                    kind=f"file.{state.value}",
                    package_id=package_id,
                    file_id=file_id,
                    message=f"{f.name}: {error}",
                )
            )
        self._emit_file(file_id)
        self._refresh_package(package_id)

    def _set_failed(self, file_id: int, error: str) -> None:
        self._set_terminal(file_id, FileState.failed, error)

    def _backoff(self, attempts: int) -> float:
        base = float(self.settings.retry_base_seconds)
        cap = float(self.settings.retry_max_seconds)
        delay = min(cap, base * 2 ** max(0, attempts - 1))
        return delay * random.uniform(0.8, 1.2)  # noqa: S311 - jitter, not crypto

    def _retry_or_fail(self, file_id: int, error: str) -> None:
        with self.sessions() as s:
            f = s.get(File, file_id)
            attempts = (f.attempts if f else 0) + 1
        if attempts >= int(self.store.get("max_attempts")):
            with self.sessions.begin() as s:
                f = s.get(File, file_id)
                if f is not None:
                    f.attempts = attempts
            self._set_failed(file_id, f"{error} (gave up after {attempts} attempts)")
            return
        self._set_waiting(file_id, self._backoff(attempts), "backoff", error, count_attempt=True)

    def _set_waiting(
        self, file_id: int, seconds: float, reason: str, error: str, *, count_attempt: bool
    ) -> None:
        with self.sessions.begin() as s:
            f = s.get(File, file_id)
            if f is None:
                return
            if count_attempt:
                f.attempts += 1
            f.state = FileState.waiting
            f.retry_after = utcnow() + timedelta(seconds=seconds)
            f.wait_reason = reason
            if reason == "quota":
                f.quota_since = f.quota_since or utcnow()
            else:
                f.quota_since = None
            f.last_error = error
            package_id = f.package_id
            s.add(
                Event(
                    level="warning",
                    kind="file.waiting",
                    package_id=package_id,
                    file_id=file_id,
                    message=f"{f.name}: {error}; retry in {seconds:.0f}s ({reason})",
                    data={"reason": reason, "seconds": seconds},
                )
            )
        self._emit_file(file_id)
        self._refresh_package(package_id)

    def _finish_interrupted(self, file_id: int, target: FileState) -> None:
        try:
            with self.sessions.begin() as s:
                f = s.get(File, file_id)
                if f is None:
                    return
                if f.state in TERMINAL_FILE_STATES:
                    return
                f.state = target
                f.bytes_done = self._part_size(f, s)
                package_id = f.package_id
            self._emit_file(file_id)
            self._refresh_package(package_id)
        except Exception:  # pragma: no cover - best effort during shutdown
            log.exception("could not record interruption of file %s", file_id)

    # ------------------------------------------------------------------------------------------------
    # package status + events
    # ------------------------------------------------------------------------------------------------
    def _refresh_all_packages(self) -> None:
        with self.sessions() as s:
            ids = list(s.scalars(select(Package.id)))
        for pid in ids:
            self._refresh_package(pid, emit=False)

    def _refresh_package(self, package_id: int, emit: bool = True) -> None:
        wake = False
        with self.sessions.begin() as s:
            pkg = s.get(
                Package, package_id, options=[selectinload(Package.files), selectinload(Package.links)]
            )
            if pkg is None:
                return
            old = pkg.status
            new = derive_status(pkg)
            if new == PackageStatus.done and pkg.post_state == PostState.none:
                # Every selected file is done: extraction runs next (the scheduler picks it up).
                pkg.post_state = PostState.pending
                wake = True
            if new != old:
                pkg.status = new
                if new in (PackageStatus.done, PackageStatus.failed):
                    pkg.finished_at = utcnow()
                    s.add(
                        Event(
                            level="info" if new == PackageStatus.done else "error",
                            kind=f"package.{new.value}",
                            package_id=package_id,
                            message=pkg.name,
                        )
                    )
                else:
                    pkg.finished_at = None
        if emit:
            self._emit_package(package_id)
        if wake:
            self.wake()

    def _emit_package(self, package_id: int) -> None:
        with self.sessions() as s:
            pkg = s.get(
                Package, package_id, options=[selectinload(Package.files), selectinload(Package.links)]
            )
            if pkg is not None:
                self.bus.publish("package", package_summary(pkg, self))

    def _emit_file(self, file_id: int) -> None:
        with self.sessions() as s:
            f = s.get(File, file_id)
            if f is not None:
                self.bus.publish("file", file_view(f, self))

    def live(self, file_id: int) -> LiveProgress | None:
        return self._live.get(file_id)

    # ------------------------------------------------------------------------------------------------
    # commands (called by the API)
    # ------------------------------------------------------------------------------------------------
    def create_package(
        self,
        name: str | None,
        urls: list[str],
        *,
        excluded: dict[str, list[str]] | None = None,
        start: bool = True,
        options: dict[str, Any] | None = None,
        target: dict[str, Any] | None = None,
    ) -> int:
        if not urls:
            raise ValueError("no links")
        excluded = excluded or {}
        # Disk guard up front when the link grabber already knows the sizes.
        known = 0
        for url in urls:
            for rf in self.cached_resolved(url) or []:
                if rf.key not in set(excluded.get(url, [])) and rf.size:
                    known += rf.size
        margin = int(self.store.get("disk_margin_bytes"))
        chk = check_space(self.settings.download_dir, known, margin)
        if not chk.ok:
            raise PackageTooLarge(chk.message, chk.needed, chk.free, chk.margin)
        if not name:
            first = (self.cached_resolved(urls[0]) or [None])[0]
            name = first.name if first else pick_filename(None, urls[0], urls[0])
        name = name.strip()[:255] or "package"
        with self.sessions.begin() as s:
            prio = s.scalar(select(func.coalesce(func.max(Package.priority), 0))) or 0
            pkg = Package(
                name=name, slug=slugify(name), priority=prio + 1, paused=not start, options=options or {}
            )
            if target:
                pkg.target_app = target["app"]
                pkg.target_id = int(target["id"])
                pkg.target_title = target.get("title")
                pkg.target_meta = dict(target.get("meta") or {})
            s.add(pkg)
            s.flush()
            for i, url in enumerate(urls):
                s.add(Link(package_id=pkg.id, url=url, position=i, excluded=list(excluded.get(url, []))))
            s.add(Event(kind="package.created", package_id=pkg.id, message=name, data={"links": len(urls)}))
            pid = pkg.id
        self._refresh_package(pid)
        self.wake()
        return pid

    def _cancel_files(self, file_ids: Iterable[int], target: FileState) -> list[asyncio.Task[None]]:
        out = []
        for fid in file_ids:
            t = self._tasks.get(fid)
            if t is not None:
                self._stop_state[fid] = target
                t.cancel()
                out.append(t)
        return out

    async def _await(self, tasks: list[asyncio.Task[None]]) -> None:
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def pause_package(self, package_id: int) -> None:
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            pkg.paused = True
            ids = list(s.scalars(select(File.id).where(File.package_id == package_id)))
            for f in s.scalars(
                select(File).where(
                    File.package_id == package_id, File.state.in_((FileState.queued, FileState.waiting))
                )
            ):
                f.state = FileState.paused
        await self._await(self._cancel_files(ids, FileState.paused))
        self._refresh_package(package_id)
        self._emit_files(package_id)

    async def resume_package(self, package_id: int) -> None:
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            pkg.paused = False
            pkg.error = None
            for f in s.scalars(
                select(File).where(File.package_id == package_id, File.state == FileState.paused)
            ):
                f.state = FileState.queued
        self._refresh_package(package_id)
        self._emit_files(package_id)
        self.wake()

    start_package = resume_package

    async def pause_file(self, file_id: int) -> None:
        with self.sessions.begin() as s:
            f = s.get(File, file_id)
            if f is None:
                raise KeyError(file_id)
            if f.state in TERMINAL_FILE_STATES:
                return
            if file_id not in self._tasks:
                f.state = FileState.paused
            package_id = f.package_id
        await self._await(self._cancel_files([file_id], FileState.paused))
        self._emit_file(file_id)
        self._refresh_package(package_id)

    async def resume_file(self, file_id: int) -> None:
        with self.sessions.begin() as s:
            f = s.get(File, file_id)
            if f is None:
                raise KeyError(file_id)
            if f.state == FileState.paused:
                f.state = FileState.queued
            package_id = f.package_id
            pkg = s.get(Package, package_id)
            if pkg is not None and pkg.paused:
                pkg.paused = False
                pkg.error = None
        self._emit_file(file_id)
        self._refresh_package(package_id)
        self.wake()

    async def retry_package(self, package_id: int) -> None:
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            pkg.paused = False
            pkg.error = None
            for f in s.scalars(
                select(File).where(
                    File.package_id == package_id,
                    File.state.in_(
                        (FileState.failed, FileState.offline, FileState.waiting, FileState.paused)
                    ),
                )
            ):
                self._reset_file(f)
            for link in s.scalars(
                select(Link).where(
                    Link.package_id == package_id, Link.state.in_((LinkState.failed, LinkState.offline))
                )
            ):
                link.state, link.error = LinkState.pending, None
                self._resolve_cache.pop(link.url, None)
        self._refresh_package(package_id)
        self._emit_files(package_id)
        self.wake()

    async def retry_file(self, file_id: int) -> None:
        with self.sessions.begin() as s:
            f = s.get(File, file_id)
            if f is None:
                raise KeyError(file_id)
            if f.state in (FileState.failed, FileState.offline, FileState.waiting, FileState.paused):
                self._reset_file(f)
            package_id = f.package_id
        self._emit_file(file_id)
        self._refresh_package(package_id)
        self.wake()

    @staticmethod
    def _reset_file(f: File) -> None:
        f.state, f.attempts, f.retry_after, f.wait_reason, f.last_error = (
            FileState.queued,
            0,
            None,
            None,
            None,
        )
        f.finished_at = None
        f.quota_since = None

    async def set_file_selected(self, file_id: int, selected: bool) -> None:
        with self.sessions.begin() as s:
            f = s.get(File, file_id)
            if f is None:
                raise KeyError(file_id)
            f.selected = selected
            package_id = f.package_id
        if not selected:
            await self._await(self._cancel_files([file_id], FileState.queued))
        self._emit_file(file_id)
        self._refresh_package(package_id)
        self.wake()

    async def delete_package(self, package_id: int, delete_files: bool = False) -> None:
        with self.sessions() as s:
            pkg = s.get(Package, package_id)
            if pkg is None:
                raise KeyError(package_id)
            ids = list(s.scalars(select(File.id).where(File.package_id == package_id)))
            folder = self.package_dir(pkg)
            link_ids = list(s.scalars(select(Link.id).where(Link.package_id == package_id)))
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is not None:
                pkg.paused = True  # stop the scheduler from picking it up while we cancel
        await self.imports.cancel(package_id)
        tasks = self._cancel_files(ids, FileState.queued)
        for lid in link_ids:
            lt = self._link_tasks.get(lid)
            if lt is not None:
                lt.cancel()
                tasks.append(lt)
        await self._await(tasks)
        with self.sessions.begin() as s:
            pkg = s.get(Package, package_id)
            if pkg is not None:
                name = pkg.name
                s.delete(pkg)
                s.add(
                    Event(
                        kind="package.deleted",
                        package_id=package_id,
                        message=name,
                        data={"delete_files": delete_files},
                    )
                )
        if delete_files:
            root = self.settings.download_dir.resolve()
            target = folder.resolve()
            if target != root and root in target.parents and target.exists():
                await asyncio.to_thread(shutil.rmtree, target, True)
        self.bus.publish("package_removed", {"id": package_id})
        self.wake()

    def reorder(self, ids: list[int]) -> None:
        with self.sessions.begin() as s:
            all_ids = list(s.scalars(select(Package.id).order_by(Package.priority, Package.id)))
            rest = [i for i in all_ids if i not in ids]
            order = [i for i in ids if i in all_ids] + rest
            for prio, pid in enumerate(order, start=1):
                pkg = s.get(Package, pid)
                if pkg is not None:
                    pkg.priority = prio
        self.bus.publish("order", {"ids": order})
        self.wake()

    def _emit_files(self, package_id: int) -> None:
        with self.sessions() as s:
            for f in s.scalars(select(File).where(File.package_id == package_id)):
                self.bus.publish("file", file_view(f, self))

    def pause_queue(self, reason: str | None = None) -> None:
        if self.queue_paused and self.queue_pause_reason == reason:
            return
        self.queue_paused = True
        self.queue_pause_reason = reason
        self.store.set_state(QUEUE_PAUSED_KEY, True)
        self.store.set_state(QUEUE_PAUSED_KEY + "_reason", reason)
        self._cancel_files(list(self._tasks), FileState.queued)
        with self.sessions.begin() as s:
            s.add(
                Event(level="warning" if reason else "info", kind="queue.paused", message=reason or "paused")
            )
        self.bus.publish("queue", self.queue_state())

    async def pause_queue_and_wait(self, reason: str | None = None) -> None:
        tasks = list(self._tasks.values())
        self.pause_queue(reason)
        await self._await(tasks)

    def resume_queue(self) -> None:
        self.queue_paused = False
        self.queue_pause_reason = None
        self.store.set_state(QUEUE_PAUSED_KEY, False)
        self.store.set_state(QUEUE_PAUSED_KEY + "_reason", None)
        with self.sessions.begin() as s:
            s.add(Event(kind="queue.resumed", message="resumed"))
        self.bus.publish("queue", self.queue_state())
        self.wake()

    def queue_state(self) -> dict[str, Any]:
        return {
            "paused": self.queue_paused,
            "reason": self.queue_pause_reason,
            "running": len(self._tasks),
            "max_concurrent": int(self.store.get("max_concurrent")),
            "speed_limit": int(self.store.get("speed_limit")),
            "speed": round(sum(lp.speed for lp in self._live.values())),
        }

    def apply_settings(self) -> None:
        self.limiter.set_rate(int(self.store.get("speed_limit")))
        self.wake()


# ----------------------------------------------------------------------------------------------------
# views
# ----------------------------------------------------------------------------------------------------
def _err(exc: BaseException) -> str:
    msg = str(exc).strip()
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def describe_error(exc: BaseException) -> tuple[str, str]:
    """``(kind, message)`` for the link grabber: offline | quota | unavailable | captcha | auth | unsupported
    | blocked | error."""
    msg = str(exc).strip()
    if isinstance(exc, Offline):
        return "offline", f"offline: {msg}" if msg else "offline"
    if isinstance(exc, QuotaExceeded):
        return "quota", f"quota exceeded: {msg}" if msg else "quota exceeded"
    if isinstance(exc, TemporarilyUnavailable):
        return "unavailable", f"temporarily unavailable: {msg}" if msg else "temporarily unavailable"
    if isinstance(exc, CaptchaRequired):
        return "captcha", f"unsupported: captcha ({msg})" if msg else "unsupported: captcha"
    if isinstance(exc, AuthRequired):
        return "auth", f"needs account ({msg})" if msg else "needs account"
    if isinstance(exc, Unsupported):
        return "unsupported", f"unsupported: {msg}" if msg else "unsupported"
    if isinstance(exc, BlockedDestination):
        return "blocked", msg
    return "error", _err(exc)


def _unique_name(name: str, rel: str, taken: set[tuple[str, str]]) -> str:
    if (rel, name.lower()) not in taken:
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    i = 2
    while True:
        cand = f"{stem} ({i}){dot}{ext}"
        if (rel, cand.lower()) not in taken:
            return cand
        i += 1


def file_digest(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


_POST_PRIORITY = ("wrong_password", "corrupt", "missing_volume", "failed")


def _post_state(results: list[SetResult]) -> PostState:
    """The package's post state: extracted when every set was, else the most telling failure."""
    states = {r.state for r in results} | {n.state for r in results for n in r.nested}
    if states <= {"extracted"}:
        return PostState.extracted
    for s in _POST_PRIORITY:
        if s in states:
            return PostState.corrupt if s == "missing_volume" else PostState(s)
    return PostState.failed


def derive_status(pkg: Package) -> PackageStatus:
    files = [f for f in pkg.files if f.selected]
    states = {f.state for f in files}
    links_busy = any(link.state in (LinkState.pending, LinkState.resolving) for link in pkg.links)
    if states & {FileState.downloading, FileState.resolving}:
        return PackageStatus.downloading
    if pkg.paused and (states - TERMINAL_FILE_STATES or links_busy):
        return PackageStatus.paused
    if links_busy:
        return PackageStatus.resolving
    if FileState.queued in states:
        return PackageStatus.queued
    if FileState.waiting in states:
        return PackageStatus.waiting
    if FileState.paused in states:
        return PackageStatus.paused
    if files and states == {FileState.done}:
        return PackageStatus.done
    return PackageStatus.failed


def import_summary(pkg: Package) -> dict[str, Any] | None:
    d = pkg.import_detail or {}
    if not d:
        return None
    files = [f for f in d.get("files") or [] if not f.get("excluded")]
    return {
        "files": len(files),
        "imported": sum(1 for f in files if f.get("state") == "imported"),
        "failed": sum(1 for f in files if f.get("state") == "failed"),
        "reasons": d.get("review_reasons") or [],
        "error": d.get("error"),
        "needs_replace_confirmation": bool(d.get("existing_file")) and not d.get("replace_existing"),
        "cleaned": d.get("cleaned"),
    }


def file_view(f: File, engine: Engine | None = None) -> dict[str, Any]:
    live = engine.live(f.id) if engine else None
    retry_in = None
    if f.state == FileState.waiting and f.retry_after:
        retry_in = max(0.0, (f.retry_after - datetime.now(UTC)).total_seconds())
    return {
        "id": f.id,
        "package_id": f.package_id,
        "name": f.name,
        "rel_path": f.rel_path,
        "url": f.url,
        "plugin": f.plugin,
        "host": f.host_key,
        "size": f.size,
        "bytes_done": live.bytes_done if live else f.bytes_done,
        "speed": round(live.speed) if live else 0,
        "eta": (round(live.eta) if live and live.eta is not None else None),
        "state": f.state.value,
        "selected": f.selected,
        "attempts": f.attempts,
        "retry_after": f.retry_after.isoformat() if f.retry_after else None,
        "retry_in": round(retry_in) if retry_in is not None else None,
        "wait_reason": f.wait_reason,
        "last_error": f.last_error,
        "range_restarts": f.range_restarts,
        "supports_range": f.supports_range,
        "import_state": f.import_state.value,
    }


def package_summary(pkg: Package, engine: Engine | None = None) -> dict[str, Any]:
    files = [file_view(f, engine) for f in pkg.files]
    selected = [f for f in files if f["selected"]]
    size = sum(f["size"] or 0 for f in selected)
    done = sum(min(f["bytes_done"], f["size"] or f["bytes_done"]) for f in selected)
    speed = sum(f["speed"] for f in selected)
    counts: dict[str, int] = {}
    for f in selected:
        counts[f["state"]] = counts.get(f["state"], 0) + 1
    return {
        "id": pkg.id,
        "name": pkg.name,
        "dir": pkg.dir_name,
        "priority": pkg.priority,
        "paused": pkg.paused,
        "status": pkg.status.value,
        "error": pkg.error,
        "options": pkg.options,
        "target": (
            {
                "app": pkg.target_app,
                "id": pkg.target_id,
                "title": pkg.target_title,
                "poster": (pkg.target_meta or {}).get("poster"),
                "year": (pkg.target_meta or {}).get("year"),
            }
            if pkg.target_app
            else None
        ),
        "post_state": pkg.post_state.value,
        "post_detail": pkg.post_detail or {},
        "import_state": pkg.import_state.value,
        "import_summary": import_summary(pkg),
        "size": size,
        "bytes_done": done,
        "speed": speed,
        "eta": round((size - done) / speed) if speed > 0 and size >= done else None,
        "counts": counts,
        "links": [
            {
                "id": link.id,
                "url": link.url,
                "plugin": link.plugin,
                "state": link.state.value,
                "error": link.error,
            }
            for link in pkg.links
        ],
        "files": files,
        "created_at": pkg.created_at.isoformat(),
        "finished_at": pkg.finished_at.isoformat() if pkg.finished_at else None,
    }
