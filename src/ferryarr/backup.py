"""SQLite backups: a daily online backup while the server runs, ``ferryarr backup`` and ``ferryarr restore``.

- Backups use SQLite's online backup API, so they are consistent while the server writes (WAL mode).
- Files are ``<backups dir>/ferryarr-<YYYY-MM-DD>.db`` (UTC date). The newest ``keep`` are kept; a manual
  backup on a day that already has one replaces it.
- Backups take turns (a lock next to the database), so the daily one and a manual one can't write the same
  file. Each is written to ``<name>.tmp`` and renamed when whole. A failed one removes its ``.tmp``; the next
  backup removes what a killed one left.
- The server holds an exclusive lock on ``<config dir>/ferryarr.lock`` while it runs. ``restore`` takes the
  same lock without waiting and refuses when it can't: restoring under a running server would corrupt it.
- Before a restore, the current database is copied to ``ferryarr-pre-restore-<timestamp>.db`` in the
  backups dir (never pruned), so a wrong restore can be undone.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

log = logging.getLogger("ferryarr.backup")

BACKUP_RE = re.compile(r"^ferryarr-(\d{4}-\d{2}-\d{2})\.db$")
CHECK_INTERVAL = 3600.0  # the daily task looks every hour whether today's backup exists
REQUIRED_TABLES = frozenset({"alembic_version", "packages", "files", "settings", "events"})


class BackupError(Exception):
    """A backup or restore that can't run (the message is shown to the user)."""


class ServerRunning(BackupError):
    """``restore`` while the server holds the lock."""


@dataclass(frozen=True)
class BackupInfo:
    path: Path
    date: str
    size: int

    def as_dict(self) -> dict[str, object]:
        return {"name": self.path.name, "date": self.date, "size": self.size}


def lock_path(config_dir: Path) -> Path:
    return config_dir / "ferryarr.lock"


def backup_name(day: datetime) -> str:
    return f"ferryarr-{day.astimezone(UTC).strftime('%Y-%m-%d')}.db"


def list_backups(dest_dir: Path) -> list[BackupInfo]:
    """Daily backups, newest first (pre-restore copies are not listed)."""
    if not dest_dir.is_dir():
        return []
    out = []
    for p in dest_dir.iterdir():
        m = BACKUP_RE.match(p.name)
        if m and p.is_file():
            out.append(BackupInfo(p, m.group(1), p.stat().st_size))
    return sorted(out, key=lambda b: b.date, reverse=True)


def backup(db_path: Path, dest_dir: Path, *, keep: int = 7, now: datetime | None = None) -> Path:
    """Copy the live database into ``dest_dir`` with the online backup API, then prune to ``keep``."""
    if not db_path.exists():
        raise BackupError(f"no database at {db_path}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    with _backup_lock(db_path):
        _remove_partial(dest_dir)  # left by a killed backup: nothing else is writing while we hold the lock
        final = dest_dir / backup_name(now or datetime.now(UTC))
        tmp = final.with_name(final.name + ".tmp")
        try:
            src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
            try:
                dst = sqlite3.connect(tmp)
                try:
                    src.backup(dst)
                    dst.execute("PRAGMA journal_mode=DELETE")  # a self-contained file, no -wal next to it
                finally:
                    dst.close()
            finally:
                src.close()
            tmp.replace(final)
        finally:
            _remove_partial(dest_dir)
        prune(dest_dir, keep)
    log.info("database backed up to %s", final)
    return final


@contextlib.contextmanager
def _backup_lock(db_path: Path) -> Iterator[None]:
    """One backup of ``db_path`` at a time, across threads and processes. Waits for its turn."""
    # Next to the database, which is on a local disk (the backups dir may be a network share). Opened
    # read-only, so a lock file that another user created (``docker exec -u root``) can still be locked.
    fd = os.open(db_path.with_name(db_path.name + ".backup-lock"), os.O_RDONLY | os.O_CREAT, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # releases the lock


def _remove_partial(dest_dir: Path) -> None:
    """Delete unfinished backups (``.tmp``) and SQLite's journal files for them."""
    for p in dest_dir.glob("ferryarr-*.db.tmp*"):
        p.unlink(missing_ok=True)


def prune(dest_dir: Path, keep: int) -> list[Path]:
    """Delete all but the newest ``keep`` daily backups. Returns what was deleted."""
    removed = []
    for b in list_backups(dest_dir)[max(keep, 1) :]:
        b.path.unlink(missing_ok=True)
        removed.append(b.path)
    return removed


def check_database(path: Path) -> None:
    """Refuse anything that isn't an intact ferryarr database."""
    if not path.is_file():
        raise BackupError(f"{path}: no such file")
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            ok = con.execute("PRAGMA integrity_check").fetchone()
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            con.close()
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"{path}: not a SQLite database ({exc})") from None
    if not ok or ok[0] != "ok":
        raise BackupError(f"{path}: integrity check failed ({ok[0] if ok else 'no answer'})")
    missing = REQUIRED_TABLES - tables
    if missing:
        raise BackupError(f"{path}: not a ferryarr database (missing tables: {', '.join(sorted(missing))})")


@contextlib.contextmanager
def server_lock(config_dir: Path, *, wait: bool = False) -> Iterator[IO[str]]:
    """The lock the server holds while it runs. Raises ServerRunning when it's taken (and ``wait`` is off)."""
    config_dir.mkdir(parents=True, exist_ok=True)
    fh = lock_path(config_dir).open("a+")
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise ServerRunning(
                "ferryarr is running (it holds "
                f"{lock_path(config_dir)}): stop the server or container first, then restore"
            ) from None
        yield fh
    finally:
        fh.close()  # releases the lock


def restore(file: Path, db_path: Path, config_dir: Path, backups_dir: Path) -> Path | None:
    """Replace the database with ``file``. Refuses while the server runs. Returns the safety copy of the
    database it replaced (None when there was none). Migrations run on the next start."""
    file = file.resolve()
    check_database(file)
    with server_lock(config_dir):
        safety: Path | None = None
        if db_path.exists():
            backups_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
            safety = backups_dir / f"ferryarr-pre-restore-{stamp}.db"
            src = sqlite3.connect(db_path)
            try:
                dst = sqlite3.connect(safety)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            finally:
                src.close()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = db_path.with_name(db_path.name + ".restore")
        src = sqlite3.connect(f"file:{file}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)
                dst.execute("PRAGMA journal_mode=DELETE")
            finally:
                dst.close()
        finally:
            src.close()
        for suffix in ("-wal", "-shm"):
            Path(f"{db_path}{suffix}").unlink(missing_ok=True)
        tmp.replace(db_path)
        log.info("database restored from %s (previous copy: %s)", file, safety)
        return safety


async def daily_backups(db_path: Path, dest_dir: Path, keep: int, interval: float = CHECK_INTERVAL) -> None:
    """Run forever: make today's backup when it doesn't exist yet. ``keep == 0`` turns it off."""
    if keep <= 0:
        return
    while True:
        today = dest_dir / backup_name(datetime.now(UTC))
        if not today.exists():
            try:
                await asyncio.to_thread(backup, db_path, dest_dir, keep=keep)
            except Exception:  # never take the server down over a backup
                log.exception("daily backup failed")
        await asyncio.sleep(interval)
