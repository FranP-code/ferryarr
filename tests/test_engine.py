"""Engine + generic HTTP plugin against the local fake host."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import select

from ferryarr.db.models import Event, File, FileState, Package, PackageStatus
from ferryarr.engine.core import Engine, PackageTooLarge
from ferryarr.hosts.base import Offline, PluginContext
from ferryarr.hosts.http import GenericHttpPlugin
from tests.conftest import EngineHarness, FakeHost, make_settings, wait_for
from tests.fakehost.server import content


def files_of(h: EngineHarness, pid: int) -> list[File]:
    with h.sessions() as s:
        return list(s.scalars(select(File).where(File.package_id == pid).order_by(File.position)))


def package(h: EngineHarness, pid: int) -> Package:
    with h.sessions() as s:
        pkg = s.get(Package, pid)
        assert pkg is not None
        return pkg


def pkg_dir(h: EngineHarness, pid: int) -> Path:
    return h.engine.package_dir(package(h, pid))


async def settled(h: EngineHarness, pid: int, timeout: float = 30.0) -> Package:
    async def check() -> Package | None:
        pkg = package(h, pid)
        fs = files_of(h, pid)
        if fs and pkg.status in (PackageStatus.done, PackageStatus.failed):
            return pkg
        return None

    return await wait_for(check, timeout=timeout, what=f"package {pid} to settle")


# --- filenames, .part, size ------------------------------------------------------------------------


async def test_filename_from_content_disposition_utf8_and_part_rename(
    fh: FakeHost, settings, harness_factory
) -> None:
    h = await harness_factory(settings)
    url = fh.url(200_000, "ignored.bin", cd="1", cd_name="Película Ñandú (2024).mkv")
    url2 = fh.url(1234, "From%20The%20URL.mp4")
    pid = h.engine.create_package("Test", [url, url2])
    pkg = await settled(h, pid)
    assert pkg.status == PackageStatus.done
    fs = files_of(h, pid)
    assert [f.name for f in fs] == ["Película Ñandú (2024).mkv", "From The URL.mp4"]
    d = pkg_dir(h, pid)
    assert d.name == f"{pid}-test"
    on_disk = sorted(p.name for p in d.iterdir())
    assert on_disk == sorted(["Película Ñandú (2024).mkv", "From The URL.mp4"])  # no .part left
    assert (d / "Película Ñandú (2024).mkv").read_bytes() == content("ignored.bin", 0, 200_000)
    assert (d / "From The URL.mp4").stat().st_size == 1234
    assert all(f.state == FileState.done and f.bytes_done == f.size for f in fs)


async def test_part_file_exists_while_downloading(fh: FakeHost, settings, harness_factory) -> None:
    h = await harness_factory(settings)
    pid = h.engine.create_package("slow", [fh.url(400_000, "slow.bin", rate=200_000)])
    await wait_for(
        lambda: any(f.state == FileState.downloading for f in files_of(h, pid)), what="downloading"
    )
    d = pkg_dir(h, pid)
    await wait_for(lambda: (d / "slow.bin.part").exists(), what=".part file")
    assert not (d / "slow.bin").exists()
    await settled(h, pid)
    assert (d / "slow.bin").exists() and not (d / "slow.bin.part").exists()


async def test_size_mismatch_is_retried_then_fails(fh: FakeHost, tmp_path, harness_factory) -> None:
    # The server declares the full length but closes early, every time.
    s = make_settings(tmp_path, max_attempts=3)
    h = await harness_factory(s)
    url = fh.url(100_000, "short.bin", short="1", range="0")
    pid = h.engine.create_package("short", [url])
    pkg = await settled(h, pid)
    assert pkg.status == PackageStatus.failed
    (f,) = files_of(h, pid)
    assert f.state == FileState.failed
    assert f.attempts == 3
    assert "gave up after 3 attempts" in (f.last_error or "")
    assert not (pkg_dir(h, pid) / "short.bin").exists()


async def test_size_check_on_plugin_level(fh: FakeHost, tmp_path: Path) -> None:
    """The engine compares the final size against the resolved size (covered above); here a truncated
    body without Range support leaves a short .part."""
    from ferryarr.hosts.netguard import make_client

    async with make_client(allow_private=True, timeout=5, user_agent="t") as client:
        plugin = GenericHttpPlugin(PluginContext(client))
        (rf,) = await plugin.resolve(fh.url(50_000, "x.bin", short="1"))
        assert rf.size == 50_000
        part = tmp_path / "x.bin.part"
        with pytest.raises(Exception):  # noqa: B017 - httpx raises a protocol error for a short body
            await plugin.download(rf, part, lambda n: None)
        assert part.stat().st_size < 50_000


# --- resume --------------------------------------------------------------------------------------------


async def _interrupt_mid_download(h: EngineHarness, pid: int, min_bytes: int) -> None:
    async def far_enough() -> bool:
        lp = [h.engine.live(f.id) for f in files_of(h, pid)]
        return any(p is not None and p.bytes_done >= min_bytes for p in lp)

    await wait_for(far_enough, what=f"{min_bytes} bytes downloaded")
    await h.close()


async def test_resume_with_range_after_restart(fh: FakeHost, settings, harness_factory) -> None:
    size = 1_000_000
    url = fh.url(size, "resume.bin", rate=400_000)
    h = await harness_factory(settings)
    pid = h.engine.create_package("resume", [url])
    await _interrupt_mid_download(h, pid, 300_000)

    part = pkg_dir(h, pid) / "resume.bin.part"
    offset = part.stat().st_size
    assert 0 < offset < size
    (f,) = files_of(h, pid)
    assert f.state == FileState.queued  # graceful stop requeues

    h2 = await harness_factory(settings)  # same DB, same download dir: a restarted server
    await settled(h2, pid)
    final = pkg_dir(h2, pid) / "resume.bin"
    assert final.read_bytes() == content("resume.bin", 0, size)
    ranges = fh.stats.ranges[fh.path(url)]
    assert ranges == [f"bytes={offset}-"]
    (f,) = files_of(h2, pid)
    assert f.range_restarts == 0


async def test_server_ignoring_range_restarts_from_zero(fh: FakeHost, settings, harness_factory) -> None:
    size = 1_000_000
    url = fh.url(size, "norange.bin", rate=400_000, range="0")
    h = await harness_factory(settings)
    pid = h.engine.create_package("norange", [url])
    await _interrupt_mid_download(h, pid, 300_000)
    assert (pkg_dir(h, pid) / "norange.bin.part").stat().st_size > 0

    h2 = await harness_factory(settings)
    await settled(h2, pid)
    final = pkg_dir(h2, pid) / "norange.bin"
    assert final.read_bytes() == content("norange.bin", 0, size)  # not doubled, not corrupt
    (f,) = files_of(h2, pid)
    assert f.state == FileState.done
    assert f.range_restarts == 1
    with h2.sessions() as s:
        kinds = list(s.scalars(select(Event.kind).where(Event.package_id == pid)))
    assert "file.range_restart" in kinds


async def test_crash_recovery_requeues_interrupted_files(fh: FakeHost, settings, harness_factory) -> None:
    """A hard kill leaves files in 'downloading' in the DB; the next start puts them back in the queue."""
    size = 600_000
    url = fh.url(size, "crash.bin", rate=300_000)
    h = await harness_factory(settings)
    pid = h.engine.create_package("crash", [url])
    await wait_for(
        lambda: any(f.state == FileState.downloading for f in files_of(h, pid)), what="downloading"
    )
    await asyncio.sleep(0.4)
    # Simulate a kill: stop tasks without the graceful requeue, then force the DB state back.
    await h.close()
    with h.sessions() as s, s.begin():
        for f in s.scalars(select(File).where(File.package_id == pid)):
            f.state = FileState.downloading
    h2 = await harness_factory(settings)
    pkg = await settled(h2, pid)
    assert pkg.status == PackageStatus.done
    assert (pkg_dir(h2, pid) / "crash.bin").stat().st_size == size


# --- retries -------------------------------------------------------------------------------------------


async def test_retries_with_backoff_on_5xx(fh: FakeHost, settings, harness_factory) -> None:
    h = await harness_factory(settings)
    url = fh.url(10_000, "flaky.bin", fail="2")
    pid = h.engine.create_package("flaky", [url])
    pkg = await settled(h, pid)
    assert pkg.status == PackageStatus.done
    (f,) = files_of(h, pid)
    assert f.attempts == 2
    assert fh.stats.gets[fh.path(url)] == 3
    with h.sessions() as s:
        waits = list(s.scalars(select(Event).where(Event.kind == "file.waiting")))
    assert len(waits) == 2
    assert all(e.data["reason"] == "backoff" for e in waits)


async def test_retries_on_connection_reset(fh: FakeHost, settings, harness_factory) -> None:
    h = await harness_factory(settings)
    url = fh.url(300_000, "reset.bin", reset="2")
    pid = h.engine.create_package("reset", [url])
    pkg = await settled(h, pid)
    assert pkg.status == PackageStatus.done
    assert (pkg_dir(h, pid) / "reset.bin").read_bytes() == content("reset.bin", 0, 300_000)
    (f,) = files_of(h, pid)
    assert f.attempts == 2
    # After a reset the retry continues from the .part offset with Range.
    assert all(r.startswith("bytes=") for r in fh.stats.ranges[fh.path(url)])


def test_backoff_is_exponential(settings) -> None:
    eng = Engine.__new__(Engine)
    eng.settings = make_settings(settings.config_dir.parent, retry_base_seconds=10, retry_max_seconds=1000)
    delays = [eng._backoff(n) for n in (1, 2, 3, 4)]
    for n, d in zip((1, 2, 3, 4), delays, strict=True):
        assert 10 * 2 ** (n - 1) * 0.8 <= d <= 10 * 2 ** (n - 1) * 1.2
    assert eng._backoff(20) <= 1000 * 1.2


@pytest.mark.parametrize("status", [404, 410])
async def test_404_410_offline_without_retry(fh: FakeHost, settings, harness_factory, status: int) -> None:
    h = await harness_factory(settings)
    from ferryarr.hosts.netguard import make_client

    # Resolution sees it offline already (HEAD 404) → the link is marked offline, no files.
    url = fh.url(1000, f"gone{status}.bin", status=str(status))
    pid = h.engine.create_package("gone", [url])
    pkg = await wait_for(
        lambda: (p := package(h, pid)).status == PackageStatus.failed and p, what="failed package"
    )
    assert pkg.status == PackageStatus.failed
    assert fh.stats.heads.get(fh.path(url)) == 1
    assert fh.stats.gets.get(fh.path(url)) is None

    # A file that disappears after resolving: the download gets 404 → offline, exactly one GET.
    async with make_client(allow_private=True, timeout=5, user_agent="t") as client:
        plugin = GenericHttpPlugin(PluginContext(client))
        with pytest.raises(Offline):
            await plugin.resolve(url)


async def test_file_gone_after_resolve_is_offline_with_one_get(
    fh: FakeHost, settings, harness_factory
) -> None:
    h = await harness_factory(settings)
    good = fh.url(1000, "will-vanish.bin")
    pid = h.engine.create_package("vanish", [good], start=False)
    await wait_for(lambda: files_of(h, pid), what="resolved")
    gone = fh.url(1000, "will-vanish.bin", status="404")
    with h.sessions.begin() as s:
        for f in s.scalars(select(File).where(File.package_id == pid)):
            f.url = gone
    await h.engine.resume_package(pid)
    await settled(h, pid)
    (f,) = files_of(h, pid)
    assert f.state == FileState.offline
    assert f.attempts == 0
    assert fh.stats.gets[fh.path(gone)] == 1


# --- concurrency ---------------------------------------------------------------------------------------


async def test_concurrency_limits_global_and_per_host(fh: FakeHost, tmp_path, harness_factory) -> None:
    s = make_settings(tmp_path, max_concurrent=3, max_per_host=2)
    h = await harness_factory(s)
    # 10 files over two "hosts" (127.0.0.1 and localhost are different host keys).
    urls = [fh.url(150_000, f"a{i}.bin", rate=300_000) for i in range(5)]
    urls += [fh.url(150_000, f"b{i}.bin", host="localhost", rate=300_000) for i in range(5)]
    pid = h.engine.create_package("ten", urls)
    seen_global = 0
    seen_host: dict[str, int] = {}

    async def watch() -> bool:
        nonlocal seen_global
        seen_global = max(seen_global, len(h.engine._tasks))
        for host in set(h.engine._task_hosts.values()):
            n = sum(1 for v in h.engine._task_hosts.values() if v == host)
            seen_host[host] = max(seen_host.get(host, 0), n)
        pkg = package(h, pid)
        return pkg.status == PackageStatus.done and len(files_of(h, pid)) == 10

    await wait_for(watch, timeout=60, interval=0.02, what="10 files done")
    assert seen_global == 3
    assert h.engine.max_seen_concurrency == 3
    assert max(seen_host.values()) == 2
    # Server side: a stream counts as active until the server thread's cleanup runs, which can lag
    # behind the client starting the next file, so allow one in flight.
    assert fh.stats.max_active <= 3 + 1
    assert all(f.state == FileState.done for f in files_of(h, pid))


async def test_per_host_override(fh: FakeHost, tmp_path, harness_factory) -> None:
    s = make_settings(tmp_path, max_concurrent=5, per_host_limits={"127.0.0.1": 1})
    h = await harness_factory(s)
    urls = [fh.url(100_000, f"c{i}.bin", rate=400_000) for i in range(4)]
    pid = h.engine.create_package("one-at-a-time", urls)
    seen = 0

    async def watch() -> bool:
        nonlocal seen
        seen = max(seen, len(h.engine._tasks))
        return package(h, pid).status == PackageStatus.done and len(files_of(h, pid)) == 4

    await wait_for(watch, timeout=30, interval=0.02, what="4 files done one at a time")
    assert seen == 1
    # Server side, a finished stream stays "active" until its thread cleans up, which can lag behind the
    # client starting the next file: allow one in flight (as in the test above).
    assert 1 <= fh.stats.max_active <= 2


# --- pause / resume ------------------------------------------------------------------------------------


async def test_pause_resume_file_package_and_queue(fh: FakeHost, settings, harness_factory) -> None:
    h = await harness_factory(settings)
    url = fh.url(800_000, "p.bin", rate=400_000)
    pid = h.engine.create_package("pause", [url])
    await wait_for(
        lambda: any(f.state == FileState.downloading for f in files_of(h, pid)), what="downloading"
    )
    (f,) = files_of(h, pid)

    await h.engine.pause_file(f.id)
    (f,) = files_of(h, pid)
    assert f.state == FileState.paused
    assert package(h, pid).status == PackageStatus.paused
    await asyncio.sleep(0.3)
    assert files_of(h, pid)[0].state == FileState.paused
    await h.engine.resume_file(f.id)
    await wait_for(lambda: files_of(h, pid)[0].state == FileState.downloading, what="resumed file")

    await h.engine.pause_package(pid)
    assert all(x.state == FileState.paused for x in files_of(h, pid))
    assert package(h, pid).paused
    await h.engine.resume_package(pid)
    await wait_for(lambda: files_of(h, pid)[0].state == FileState.downloading, what="resumed package")

    await h.engine.pause_queue_and_wait()
    assert h.engine.queue_paused
    assert files_of(h, pid)[0].state == FileState.queued
    await asyncio.sleep(0.3)
    assert files_of(h, pid)[0].state == FileState.queued
    h.engine.resume_queue()
    await settled(h, pid)
    assert (pkg_dir(h, pid) / "p.bin").read_bytes() == content("p.bin", 0, 800_000)
    assert all(r.startswith("bytes=") for r in fh.stats.ranges[fh.path(url)])


async def test_queue_pause_survives_restart(fh: FakeHost, settings, harness_factory) -> None:
    h = await harness_factory(settings)
    h.engine.pause_queue()
    await h.close()
    h2 = await harness_factory(settings)
    assert h2.engine.queue_paused
    pid = h2.engine.create_package("held", [fh.url(1000, "held.bin")])
    await wait_for(lambda: files_of(h2, pid), what="resolved")
    await asyncio.sleep(0.5)
    assert files_of(h2, pid)[0].state == FileState.queued
    h2.engine.resume_queue()
    await settled(h2, pid)


# --- disk guard ----------------------------------------------------------------------------------------


async def test_disk_guard_refuses_package_bigger_than_free_space(
    fh: FakeHost, tmp_path, harness_factory, monkeypatch
) -> None:
    from ferryarr.engine import core as core_mod
    from ferryarr.engine import disk as disk_mod

    s = make_settings(tmp_path, disk_margin_bytes=1_000)
    h = await harness_factory(s)
    monkeypatch.setattr(disk_mod, "free_bytes", lambda _p: 50_000)
    monkeypatch.setattr(core_mod, "free_bytes", lambda _p: 50_000)

    # Known size (link grabber already resolved it): refused at creation.
    big = fh.url(49_500, "big.bin")
    _name, files = await h.engine.resolve_url(big)
    assert files[0].size == 49_500
    with pytest.raises(PackageTooLarge) as exc:
        h.engine.create_package("big", [big])
    assert exc.value.needed == 49_500 and exc.value.free == 50_000 and exc.value.margin == 1_000

    # It fits when the margin allows it.
    ok_url = fh.url(48_000, "fits.bin")
    await h.engine.resolve_url(ok_url)
    pid_ok = h.engine.create_package("fits", [ok_url])
    assert (await settled(h, pid_ok)).status == PackageStatus.done

    # Unknown at creation: the scheduler refuses to start it and pauses the package with the reason.
    big2 = fh.url(60_000, "big2.bin")
    pid = h.engine.create_package("big2", [big2])
    pkg = await wait_for(lambda: (p := package(h, pid)).paused and p.error and p, what="disk-paused")
    assert "not enough disk space" in (pkg.error or "")
    assert fh.stats.gets.get(fh.path(big2)) is None


async def test_files_keep_paste_order_when_links_resolve_out_of_order(
    fh: FakeHost, settings, harness_factory
) -> None:
    h = await harness_factory(settings)
    plugin = h.registry.get("http")
    assert plugin is not None
    real = plugin.resolve

    async def slow_first(url: str):  # type: ignore[no-untyped-def]
        if "first" in url:
            await asyncio.sleep(0.3)
        return await real(url)

    plugin.resolve = slow_first  # type: ignore[method-assign]
    pid = h.engine.create_package("order", [fh.url(10, "first.bin"), fh.url(10, "second.bin")])
    await settled(h, pid)
    assert [f.name for f in files_of(h, pid)] == ["first.bin", "second.bin"]
