"""Apprise notifications (optional): package finished, failed, needs review, or waiting on quota too long.

- Endpoint: an Apprise API server. With ``FERRYARR_APPRISE_KEY`` ferryarr posts to
  ``<FERRYARR_APPRISE_URL>/notify/<key>`` (a stored Apprise config); without one it posts to the URL as is
  (for example ``http://apprise:8000/notify/ferryarr`` or a stateless ``/notify`` endpoint with ``urls`` set
  server-side). Optional basic auth (``FERRYARR_APPRISE_USERNAME`` / ``_PASSWORD``). Nothing is sent when the
  URL is unset.
- States: ``finished`` (downloaded, extracted, and imported when it has a target), ``failed`` (download,
  extraction or import), ``needs_review`` and ``quota`` (a file waits on a host quota for longer than
  ``FERRYARR_NOTIFY_QUOTA_SECONDS``, default one hour).
- Deduplicated per package and state: each notification claims an ``Event`` row (``notify.<state>``) before
  it is sent, so restarts and repeated package updates never send it twice.
- Triggers: every ``package`` event on the bus, plus a sweep each ``SWEEP_INTERVAL`` (catches quota waits and
  anything a slow subscriber dropped).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from ferryarr.config import Settings
from ferryarr.db.models import (
    Event,
    File,
    FileState,
    ImportState,
    Package,
    PackageStatus,
    PostState,
)
from ferryarr.engine.events import EventBus

log = logging.getLogger("ferryarr.notify")

STATES = ("finished", "failed", "needs_review", "quota")
APPRISE_TYPE = {"finished": "success", "failed": "failure", "needs_review": "warning", "quota": "warning"}
SWEEP_INTERVAL = 60.0
SWEEP_WINDOW = timedelta(days=2)  # packages changed this recently are re-checked by the sweep
SEND_ATTEMPTS = 3
FAILED_POST = frozenset({PostState.wrong_password, PostState.corrupt, PostState.failed})
DONE_POST = frozenset({PostState.extracted, PostState.skipped})


def apprise_endpoint(settings: Settings) -> str | None:
    if not settings.apprise_url:
        return None
    url = settings.apprise_url.get_secret_value().strip()
    if not url:
        return None
    key = settings.apprise_key.strip().strip("/")
    return f"{url.rstrip('/')}/notify/{key}" if key else url


def package_state(pkg: Package) -> str | None:
    """The notification state a package is in right now (None: nothing to say)."""
    if pkg.status == PackageStatus.failed or pkg.post_state in FAILED_POST:
        return "failed"
    if pkg.import_state in (ImportState.failed, ImportState.partial):
        return "failed"
    if pkg.import_state == ImportState.needs_review:
        return "needs_review"
    if pkg.status == PackageStatus.done and pkg.post_state in DONE_POST:
        if pkg.import_state == ImportState.imported:
            return "finished"
        if not pkg.target_app and pkg.import_state == ImportState.none:
            return "finished"
    return None


def message(pkg: Package, state: str, files: list[File] | None = None) -> tuple[str, str]:
    """``(title, body)``. Never carries a secret: names, targets and reasons only."""
    target = f"{pkg.target_app}: {pkg.target_title}" if pkg.target_app else None
    detail = pkg.import_detail or {}
    selected = [f for f in pkg.files if f.selected]
    size = sum(f.size or 0 for f in selected)
    lines: list[str] = []
    if state == "finished":
        title = f"ferryarr: {pkg.name} finished"
        lines.append(f"{len(selected)} file(s), {_human(size)}.")
        if pkg.import_state == ImportState.imported:
            n = sum(1 for f in detail.get("files", []) if f.get("state") == "imported")
            lines.append(f"Imported {n} file(s) into {target}.")
    elif state == "failed":
        title = f"ferryarr: {pkg.name} failed"
        if pkg.status == PackageStatus.failed:
            bad = [f for f in selected if f.state in (FileState.failed, FileState.offline)]
            lines.append(f"{len(bad)} of {len(selected)} file(s) failed to download.")
            lines += [f"- {f.name}: {f.last_error or f.state.value}" for f in bad[:5]]
        elif pkg.post_state in FAILED_POST:
            lines.append(f"Extraction: {pkg.post_state.value.replace('_', ' ')}.")
        else:
            what = "partly imported" if pkg.import_state == ImportState.partial else "import failed"
            lines.append(f"{target}: {what}.")
            if detail.get("error"):
                lines.append(str(detail["error"]))
    elif state == "needs_review":
        title = f"ferryarr: {pkg.name} needs review"
        lines.append(f"Target: {target}.")
        lines += [f"- {r}" for r in (detail.get("review_reasons") or [])[:5]]
    else:
        title = f"ferryarr: {pkg.name} is waiting on a host quota"
        for f in files or []:
            since = f.quota_since.astimezone(UTC).strftime("%H:%M UTC") if f.quota_since else "?"
            lines.append(f"- {f.name} ({f.host_key}): waiting since {since}")
    return title, "\n".join(lines) or pkg.name


def _human(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"  # pragma: no cover


class Notifier:
    def __init__(
        self,
        settings: Settings,
        sessions: sessionmaker[Session],
        bus: EventBus,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sweep_interval: float = SWEEP_INTERVAL,
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.bus = bus
        self.endpoint = apprise_endpoint(settings)
        self.enabled_states = _parse_states(settings.notify_on)
        self.quota_after = timedelta(seconds=settings.notify_quota_seconds)
        self.sweep_interval = sweep_interval
        self.retry_delay = 2.0
        auth = None
        if settings.apprise_username:
            password = settings.apprise_password.get_secret_value() if settings.apprise_password else ""
            auth = httpx.BasicAuth(settings.apprise_username, password)
        self._client = httpx.AsyncClient(timeout=15.0, auth=auth, transport=transport, trust_env=False)
        self._tasks: list[asyncio.Task[None]] = []
        self._kick = asyncio.Event()
        self._pending: set[int] = set()
        self._lock = asyncio.Lock()  # one evaluation at a time: the dedup check-and-claim must not race

    @property
    def configured(self) -> bool:
        return self.endpoint is not None

    async def start(self) -> None:
        if not self.configured:
            return
        ready = asyncio.Event()
        self._tasks = [
            asyncio.create_task(self._listen(ready), name="notify-listen"),
            asyncio.create_task(self._worker(), name="notify-worker"),
            asyncio.create_task(self._sweeper(), name="notify-sweep"),
        ]
        await ready.wait()

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        await self._client.aclose()

    # --- triggers -----------------------------------------------------------------------------------
    async def _listen(self, ready: asyncio.Event) -> None:
        async with self.bus.subscribe() as q:
            ready.set()
            while True:
                ev = await q.get()
                if ev.type == "package" and isinstance(ev.data.get("id"), int):
                    self._pending.add(ev.data["id"])
                    self._kick.set()

    async def _worker(self) -> None:
        while True:
            await self._kick.wait()
            self._kick.clear()
            ids, self._pending = self._pending, set()
            for pid in sorted(ids):
                try:
                    await self.check_package(pid)
                except Exception:  # keep notifying other packages
                    log.exception("notification check for package %s failed", pid)

    async def _sweeper(self) -> None:
        while True:
            await asyncio.sleep(self.sweep_interval)
            try:
                await self.sweep()
            except Exception:
                log.exception("notification sweep failed")

    async def sweep(self) -> None:
        since = datetime.now(UTC) - SWEEP_WINDOW
        with self.sessions() as s:
            ids = list(s.scalars(select(Package.id).where(Package.updated_at >= since)))
            ids += list(
                s.scalars(
                    select(File.package_id).where(
                        File.state == FileState.waiting, File.quota_since.is_not(None)
                    )
                )
            )
        for pid in sorted(set(ids)):
            await self.check_package(pid)

    # --- decide and send ----------------------------------------------------------------------------
    async def check_package(self, package_id: int) -> list[str]:
        """Send what this package's state calls for (at most once per state). Returns the states sent."""
        async with self._lock:
            with self.sessions() as s:
                pkg = s.get(Package, package_id, options=[selectinload(Package.files)])
                if pkg is None:
                    return []
                wanted: list[tuple[str, list[File]]] = []
                state = package_state(pkg)
                if state:
                    wanted.append((state, []))
                waiting = self._long_quota_waits(pkg)
                if waiting:
                    wanted.append(("quota", waiting))
                todo = []
                for st, files in wanted:
                    if st not in self.enabled_states or self._already(s, package_id, st):
                        continue
                    todo.append((st, *message(pkg, st, files)))
            sent = []
            for st, title, body in todo:
                if self._claim(package_id, st, title):
                    ok, error = await self.send(title, body, APPRISE_TYPE[st])
                    self._record(package_id, st, ok, error)
                    sent.append(st)
            return sent

    def _long_quota_waits(self, pkg: Package) -> list[File]:
        cutoff = datetime.now(UTC) - self.quota_after
        return [
            f
            for f in pkg.files
            if f.selected
            and f.state == FileState.waiting
            and f.wait_reason == "quota"
            and f.quota_since is not None
            and f.quota_since <= cutoff
        ]

    @staticmethod
    def _already(s: Session, package_id: int, state: str) -> bool:
        q = select(Event.id).where(Event.package_id == package_id, Event.kind == f"notify.{state}").limit(1)
        return s.scalar(q) is not None

    def _claim(self, package_id: int, state: str, title: str) -> bool:
        with self.sessions.begin() as s:
            if self._already(s, package_id, state):
                return False
            s.add(
                Event(
                    kind=f"notify.{state}",
                    package_id=package_id,
                    message=title,
                    data={"state": state, "sent": None},
                )
            )
        return True

    def _record(self, package_id: int, state: str, ok: bool, error: str | None) -> None:
        with self.sessions.begin() as s:
            ev = s.scalar(
                select(Event)
                .where(Event.package_id == package_id, Event.kind == f"notify.{state}")
                .order_by(Event.id.desc())
                .limit(1)
            )
            if ev is not None:
                ev.data = {"state": state, "sent": ok, "error": error}
                if not ok:
                    ev.level = "warning"

    async def send(self, title: str, body: str, kind: str = "info") -> tuple[bool, str | None]:
        """POST one notification. Retries transport errors and 5xx a few times. Never raises."""
        if self.endpoint is None:
            return False, "FERRYARR_APPRISE_URL is not set"
        payload = {"title": title, "body": body, "type": kind, "format": "text"}
        error = None
        for attempt in range(SEND_ATTEMPTS):
            try:
                resp = await self._client.post(self.endpoint, json=payload)
            except httpx.HTTPError as exc:
                error = f"{type(exc).__name__}"
            else:
                if resp.status_code < 300:
                    return True, None
                error = f"Apprise answered HTTP {resp.status_code}"
                if resp.status_code < 500:
                    break
            if attempt < SEND_ATTEMPTS - 1:
                await asyncio.sleep(self.retry_delay * (2**attempt))
        log.warning("notification %r not sent: %s", title, error)
        return False, error


def _parse_states(raw: str) -> frozenset[str]:
    wanted = {x.strip() for x in raw.split(",") if x.strip()}
    unknown = wanted - set(STATES)
    if unknown:
        raise ValueError(f"FERRYARR_NOTIFY_ON: unknown states {', '.join(sorted(unknown))}")
    return frozenset(wanted)
