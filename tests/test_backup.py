"""Backups: the online backup, pruning to 7, the daily task, and the backup → change → restore round trip
(CLI and API), including the refusal while the server runs."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ferryarr import backup
from ferryarr.cli import main
from ferryarr.config import get_settings
from tests.conftest import FakeHost, app_client, make_settings, wait_for


def _package_names(db: Path) -> list[str]:
    con = sqlite3.connect(db)
    try:
        return [r[0] for r in con.execute("SELECT name FROM packages ORDER BY id")]
    finally:
        con.close()


@pytest.fixture
def cli_env(settings, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """The CLI reads env settings: point them at the test's dirs."""
    monkeypatch.setenv("FERRYARR_CONFIG_DIR", str(settings.config_dir))
    monkeypatch.setenv("FERRYARR_DOWNLOAD_DIR", str(settings.download_dir))
    get_settings.cache_clear()
    yield settings
    get_settings.cache_clear()


async def _make_package(c, fh: FakeHost, name: str) -> int:  # type: ignore[no-untyped-def]
    r = await c.post("/api/v1/packages", json={"name": name, "links": [fh.url(1000, f"{name}.bin")]})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]

    async def done() -> bool:
        return (await c.get(f"/api/v1/packages/{pid}")).json()["status"] == "done"

    await wait_for(done, what=f"package {name} done")
    return pid


async def test_round_trip_cli(fh: FakeHost, cli_env, capsys: pytest.CaptureFixture[str]) -> None:  # type: ignore[no-untyped-def]
    settings = cli_env
    db = settings.database_path
    async with app_client(settings) as c:
        await _make_package(c, fh, "before-backup")
        # `ferryarr backup` while the server runs: the online backup is consistent.
        assert await asyncio.to_thread(main, ["backup"]) == 0
        (b,) = backup.list_backups(settings.backups_path)
        assert _package_names(b.path) == ["before-backup"]
        await _make_package(c, fh, "after-backup")
        # restore refuses while the server holds the lock, and changes nothing
        assert await asyncio.to_thread(main, ["restore", str(b.path)]) == 1
        assert "running" in capsys.readouterr().err
    assert _package_names(db) == ["before-backup", "after-backup"]

    # the server is stopped: restore works and keeps a copy of what it replaced
    assert main(["restore", str(b.path)]) == 0
    out = capsys.readouterr().out
    assert "restored" in out and "pre-restore" in out
    assert _package_names(db) == ["before-backup"]
    (safety,) = settings.backups_path.glob("ferryarr-pre-restore-*.db")
    assert _package_names(safety) == ["before-backup", "after-backup"]

    # the restored database starts and serves its data
    async with app_client(settings) as c:
        items = (await c.get("/api/v1/packages")).json()["items"]
        assert [p["name"] for p in items] == ["before-backup"]


async def test_api_backup_and_list(fh: FakeHost, settings) -> None:  # type: ignore[no-untyped-def]
    async with app_client(settings) as c:
        await _make_package(c, fh, "pkg")
        r = await c.post("/api/v1/system/backups")
        assert r.status_code == 201, r.text
        name = r.json()["name"]
        assert name == backup.backup_name(datetime.now(UTC))
        listing = (await c.get("/api/v1/system/backups")).json()
        assert listing["keep"] == 7 and [b["name"] for b in listing["items"]] == [name]
        assert _package_names(settings.backups_path / name) == ["pkg"]


def test_keeps_seven(tmp_path: Path) -> None:
    db = tmp_path / "ferryarr.db"
    sqlite3.connect(db).execute("CREATE TABLE t (x)").connection.commit()
    dest = tmp_path / "backups"
    start = datetime(2026, 1, 1, 12, tzinfo=UTC)
    for day in range(10):
        backup.backup(db, dest, keep=7, now=start + timedelta(days=day))
    dates = [b.date for b in backup.list_backups(dest)]
    assert dates == [f"2026-01-{d:02d}" for d in range(10, 3, -1)]
    # a pre-restore copy and unrelated files are never pruned
    (dest / "ferryarr-pre-restore-20260101-000000.db").write_bytes(b"x")
    (dest / "notes.txt").write_text("keep me")
    backup.backup(db, dest, keep=7, now=start + timedelta(days=10))
    assert len(backup.list_backups(dest)) == 7
    assert (dest / "notes.txt").exists() and (dest / "ferryarr-pre-restore-20260101-000000.db").exists()


NOON = datetime(2026, 1, 1, 12, tzinfo=UTC)

# A backup in its own process. With "hold" it stops after the copy, before the file gets its final name,
# until <dir>/go exists (or it is killed).
_BACKUP_SCRIPT = """
import sys, time
from datetime import datetime
from pathlib import Path
from ferryarr import backup

root, day, role = Path(sys.argv[1]), datetime.fromisoformat(sys.argv[2]), sys.argv[3]
if role == "hold":
    rename = Path.replace
    def held(self, target):
        (root / "held").touch()
        while not (root / "go").exists():
            time.sleep(0.01)
        return rename(self, target)
    Path.replace = held
(root / (role + "-started")).touch()
backup.backup(root / "ferryarr.db", root / "backups", now=day)
"""


def _database(root: Path) -> Path:
    db = root / "ferryarr.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (x)")
    con.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(100)])
    con.commit()
    con.close()
    return db


def _assert_whole(path: Path) -> None:
    con = sqlite3.connect(path)
    try:
        assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert con.execute("SELECT count(*) FROM t").fetchone() == (100,)
    finally:
        con.close()


def _spawn(root: Path, role: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", _BACKUP_SCRIPT, str(root), NOON.isoformat(), role],
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_for_file(path: Path) -> None:
    deadline = time.monotonic() + 20
    while not path.exists():
        assert time.monotonic() < deadline, f"timed out waiting for {path.name}"
        time.sleep(0.01)


def test_two_backups_at_the_same_moment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db, dest = _database(tmp_path), tmp_path / "backups"
    held, go = threading.Event(), threading.Event()
    rename = Path.replace

    def hold_the_first(self: Path, target: Path) -> Path:
        if not held.is_set():
            held.set()
            assert go.wait(20)
        return rename(self, target)

    monkeypatch.setattr(Path, "replace", hold_the_first)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(backup.backup, db, dest, now=NOON)
        assert held.wait(20)
        second = pool.submit(backup.backup, db, dest, now=NOON)
        wait([second], timeout=1)  # the second gets its chance while the first is halfway
        go.set()
        paths = {first.result(20), second.result(20)}
    assert paths == {dest / "ferryarr-2026-01-01.db"}
    _assert_whole(dest / "ferryarr-2026-01-01.db")
    assert [p.name for p in dest.iterdir()] == ["ferryarr-2026-01-01.db"]


def test_two_processes_back_up_at_the_same_moment(tmp_path: Path) -> None:
    _database(tmp_path)
    procs = [_spawn(tmp_path, "hold")]
    try:
        _wait_for_file(tmp_path / "held")
        procs.append(_spawn(tmp_path, "other"))
        _wait_for_file(tmp_path / "other-started")
        with contextlib.suppress(subprocess.TimeoutExpired):
            procs[1].wait(timeout=1)  # the second gets its chance while the first is halfway
        (tmp_path / "go").touch()
        for proc in procs:
            _, err = proc.communicate(timeout=20)
            assert proc.returncode == 0, err
    finally:
        for proc in procs:
            proc.kill()
            proc.wait()
    dest = tmp_path / "backups"
    _assert_whole(dest / "ferryarr-2026-01-01.db")
    assert [p.name for p in dest.iterdir()] == ["ferryarr-2026-01-01.db"]


def test_failed_backup_leaves_nothing_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db, dest = _database(tmp_path), tmp_path / "backups"
    good = backup.backup(db, dest, now=NOON)
    before = good.read_bytes()

    def full_disk(self: Path, target: Path) -> Path:
        raise OSError("no space left on device")

    monkeypatch.setattr(Path, "replace", full_disk)
    for day in (NOON, NOON + timedelta(days=1)):
        with pytest.raises(OSError, match="no space"):
            backup.backup(db, dest, now=day)
    assert [p.name for p in dest.iterdir()] == [good.name]
    assert good.read_bytes() == before


def test_killed_backup_is_not_listed_and_is_cleaned_up(tmp_path: Path) -> None:
    db, dest = _database(tmp_path), tmp_path / "backups"
    proc = _spawn(tmp_path, "hold")
    try:
        _wait_for_file(tmp_path / "held")
    finally:
        proc.kill()
        proc.communicate()
    assert backup.list_backups(dest) == []
    (leftover,) = dest.iterdir()
    # SQLite's own files, as left by a kill in the middle of the copy
    for suffix in ("-journal", "-wal", "-shm"):
        Path(f"{leftover}{suffix}").write_bytes(b"x")
    # the next day's backup isn't blocked by the dead one, and removes what it left
    out = backup.backup(db, dest, now=NOON + timedelta(days=1))
    _assert_whole(out)
    assert [p.name for p in dest.iterdir()] == [out.name]


def test_backup_is_self_contained(tmp_path: Path) -> None:
    """A WAL-mode source still gives one file with every committed row (no -wal needed)."""
    db = tmp_path / "live.db"
    con = sqlite3.connect(db)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t (x)")
    con.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(100)])
    con.commit()  # rows sit in the -wal file; the connection stays open
    out = backup.backup(db, tmp_path / "b", keep=7)
    con.close()
    assert not Path(f"{out}-wal").exists()
    check = sqlite3.connect(out)
    assert check.execute("SELECT count(*) FROM t").fetchone() == (100,)
    assert check.execute("PRAGMA journal_mode").fetchone() == ("delete",)
    check.close()


def test_restore_refuses_bad_files(tmp_path: Path) -> None:
    config = tmp_path / "config"
    db = config / "ferryarr.db"
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database at all" * 100)
    with pytest.raises(backup.BackupError, match="not a SQLite database"):
        backup.restore(junk, db, config, config / "backups")
    other = tmp_path / "other.db"
    sqlite3.connect(other).execute("CREATE TABLE t (x)").connection.commit()
    with pytest.raises(backup.BackupError, match="not a ferryarr database"):
        backup.restore(other, db, config, config / "backups")
    with pytest.raises(backup.BackupError, match="no such file"):
        backup.restore(tmp_path / "missing.db", db, config, config / "backups")
    assert not db.exists()


def test_server_lock_is_exclusive(tmp_path: Path) -> None:
    with backup.server_lock(tmp_path), pytest.raises(backup.ServerRunning):  # noqa: SIM117
        with backup.server_lock(tmp_path):
            pass
    with backup.server_lock(tmp_path):  # released again
        pass


async def test_daily_task(tmp_path: Path) -> None:
    db = tmp_path / "ferryarr.db"
    sqlite3.connect(db).execute("CREATE TABLE t (x)").connection.commit()
    dest = tmp_path / "backups"
    task = asyncio.create_task(backup.daily_backups(db, dest, keep=7, interval=0.05))
    try:
        await wait_for(lambda: backup.list_backups(dest), what="today's backup")
        first = backup.list_backups(dest)[0].path.stat().st_mtime_ns
        await asyncio.sleep(0.2)
        # the same day: not redone
        assert backup.list_backups(dest)[0].path.stat().st_mtime_ns == first
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    # keep=0 turns it off
    await asyncio.wait_for(backup.daily_backups(db, tmp_path / "off", keep=0), 1)
    assert not (tmp_path / "off").exists()


async def test_server_makes_the_daily_backup(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with app_client(settings):
        await wait_for(lambda: backup.list_backups(settings.backups_path), what="startup backup")
