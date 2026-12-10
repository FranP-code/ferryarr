"""Engine-level M2 behaviour: extraction after download, hash checks, host buckets and the hosts API."""

from __future__ import annotations

import hashlib
import secrets
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from ferryarr.db.models import Event, File, FileState, Package, PackageStatus, PostState
from ferryarr.hosts.base import Capabilities, HostPlugin, PluginContext, ProgressCallback, RemoteFile
from ferryarr.hosts.http import stream_download
from tests.conftest import EngineHarness, FakeHost, app_client, make_settings, wait_for
from tests.test_archives import MOVIE, PASSWORD, needs_7z, needs_rar5, payload


def package(h: EngineHarness, pid: int) -> Package:
    with h.sessions() as s:
        pkg = s.get(Package, pid)
        assert pkg is not None
        return pkg


def files_of(h: EngineHarness, pid: int) -> list[File]:
    with h.sessions() as s:
        return list(s.scalars(select(File).where(File.package_id == pid).order_by(File.position)))


async def post_settled(h: EngineHarness, pid: int, timeout: float = 40.0) -> Package:
    def check() -> Package | None:
        pkg = package(h, pid)
        if pkg.status == PackageStatus.failed:
            return pkg
        if pkg.status == PackageStatus.done and pkg.post_state not in (
            PostState.none,
            PostState.pending,
            PostState.extracting,
        ):
            return pkg
        return None

    return await wait_for(check, timeout=timeout, what=f"package {pid} downloaded and post-processed")


def asset_url(fh: FakeHost, name: str) -> str:
    return f"http://127.0.0.1:{fh.port}/a/{name}"


# --- extraction after download ---------------------------------------------------------------------------
@needs_rar5
async def test_package_extracts_multipart_rar5_with_global_password(
    fh: FakeHost, tmp_path: Path, harness_factory
) -> None:
    settings = make_settings(tmp_path, archive_passwords=[secrets.token_hex(6), PASSWORD])
    h = await harness_factory(settings)
    events: list[tuple[str, dict]] = []
    unsubscribe = h.bus.subscribe()
    q = await unsubscribe.__aenter__()
    urls = [asset_url(fh, f"multi5.part{i}.rar") for i in (1, 2, 3)]
    pid = h.engine.create_package("Pelicula 2024", urls)
    pkg = await post_settled(h, pid)
    assert pkg.status == PackageStatus.done
    assert pkg.post_state == PostState.extracted, pkg.post_detail
    (arch,) = pkg.post_detail["archives"]
    assert arch["name"] == "multi5.part1.rar" and arch["password_used"] is True
    d = h.engine.package_dir(pkg)
    assert (d / MOVIE[0]).read_bytes() == payload(*MOVIE)
    assert not list(d.glob("*.rar")), "archives deleted after success (default setting)"
    while not q.empty():
        ev = q.get_nowait()
        events.append((ev.type, ev.data))
    await unsubscribe.__aexit__(None, None, None)
    extract = [data for kind, data in events if kind == "extract"]
    assert extract and extract[0]["percent"] == 0 and extract[-1]["percent"] == 100
    assert all(e["package_id"] == pid for e in extract)
    post_states = [data["post_state"] for kind, data in events if kind == "package"]
    assert "extracting" in post_states and post_states[-1] == "extracted"


@needs_7z
async def test_package_password_option_and_keep_archives(fh: FakeHost, settings, harness_factory) -> None:
    h = await harness_factory(settings)
    pid = h.engine.create_package(
        "single", [asset_url(fh, "single.7z")], options={"passwords": [PASSWORD], "delete_archives": False}
    )
    pkg = await post_settled(h, pid)
    assert pkg.post_state == PostState.extracted, pkg.post_detail
    d = h.engine.package_dir(pkg)
    assert (d / "single.7z").exists()
    assert (d / "Extras" / "Featurette.mkv").exists()


@needs_rar5
async def test_wrong_password_state_then_reextract_with_new_password(
    fh: FakeHost, settings, harness_factory
) -> None:
    h = await harness_factory(settings)
    pid = h.engine.create_package("x", [asset_url(fh, f"multi5.part{i}.rar") for i in (1, 2, 3)])
    pkg = await post_settled(h, pid)
    assert pkg.post_state == PostState.wrong_password
    with h.sessions() as s:
        ev = s.scalars(select(Event).where(Event.kind == "package.post.wrong_password")).one()
        assert ev.level == "error" and "multi5.part1.rar" in ev.message

    async with app_client(settings, start_engine=False) as _c:
        pass  # (the API path is covered below; here the engine method is used directly)
    with h.sessions.begin() as s:
        p = s.get(Package, pid)
        assert p is not None
        p.options = {"passwords": [PASSWORD]}
    await h.engine.reextract(pid)
    pkg = await wait_for(
        lambda: (p := package(h, pid)).post_state == PostState.extracted and p, what="re-extract"
    )
    assert (h.engine.package_dir(pkg) / MOVIE[0]).exists()


@needs_7z
async def test_corrupt_archive_state(fh: FakeHost, settings, harness_factory) -> None:
    h = await harness_factory(settings)
    # Generated bytes named like an archive: not an archive at all.
    pid = h.engine.create_package("bad", [fh.url(5000, "Movie.part1.rar")])
    pkg = await post_settled(h, pid)
    assert pkg.post_state == PostState.corrupt, pkg.post_detail


async def test_no_archives_means_skipped(fh: FakeHost, settings, harness_factory) -> None:
    h = await harness_factory(settings)
    pid = h.engine.create_package("plain", [fh.url(1000, "video.mkv")])
    pkg = await post_settled(h, pid)
    assert pkg.post_state == PostState.skipped


@needs_7z
async def test_extraction_waits_for_every_selected_file(fh: FakeHost, settings, harness_factory) -> None:
    h = await harness_factory(settings)
    slow = asset_url(fh, "split.7z.003") + "?rate=20000"
    # The fake host's /a/ route ignores rate; use two links where the last is slow through /f/ throttling.
    urls = [asset_url(fh, "split.7z.001"), asset_url(fh, "split.7z.002"), slow]
    pid = h.engine.create_package("split", urls, start=False)
    await wait_for(lambda: len(files_of(h, pid)) == 3, what="resolved")
    assert package(h, pid).post_state == PostState.none
    await h.engine.resume_package(pid)
    pkg = await post_settled(h, pid)
    assert pkg.post_state == PostState.extracted, pkg.post_detail


async def test_interrupted_extraction_restarts_after_restart(fh: FakeHost, settings, harness_factory) -> None:
    h = await harness_factory(settings)
    pid = h.engine.create_package("plain", [fh.url(10, "a.bin")])
    await post_settled(h, pid)
    await h.close()
    with h.sessions.begin() as s:
        p = s.get(Package, pid)
        assert p is not None
        p.post_state = PostState.extracting
    h2 = await harness_factory(settings)
    pkg = await wait_for(
        lambda: (p := package(h2, pid)).post_state == PostState.skipped and p, what="post rerun after restart"
    )
    assert pkg.post_state == PostState.skipped


# --- hash verification -----------------------------------------------------------------------------------
class HashedPlugin(HostPlugin):
    """Serves fake-host URLs but claims a published hash (right or wrong)."""

    name = "hashed"
    label = "Hashed"
    capabilities = Capabilities(resume=True)
    expected: str = ""

    def match(self, url: str) -> bool:
        return "/hashed/" in url

    async def resolve(self, url: str) -> list[RemoteFile]:
        real = url.replace("/hashed/", "/f/")
        size = int(real.split("/f/")[1].split("/")[0])
        return [
            RemoteFile(
                name="h.bin",
                url=real,
                size=size,
                supports_range=True,
                hash_type="sha256",
                hash_value=self.expected,
            )
        ]

    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        await stream_download(self.client, remote_file.url, dest_path, progress, offset)


@pytest.mark.parametrize("good", [True, False])
async def test_host_hash_is_verified(fh: FakeHost, tmp_path: Path, harness_factory, good: bool) -> None:
    from tests.fakehost.server import content

    h = await harness_factory(make_settings(tmp_path, max_attempts=2))
    plugin = HashedPlugin(PluginContext(h.client))
    real = hashlib.sha256(content("h.bin", 0, 3000)).hexdigest()
    plugin.expected = real if good else hashlib.sha256(secrets.token_bytes(8)).hexdigest()
    h.registry.plugins.insert(0, plugin)
    h.registry.stats["hashed"] = h.registry.stats["http"].__class__()
    url = f"http://127.0.0.1:{fh.port}/hashed/3000/h.bin"
    pid = h.engine.create_package("hash", [url])
    pkg = await wait_for(
        lambda: (p := package(h, pid)).status in (PackageStatus.done, PackageStatus.failed) and p,
        what="hash package settled",
    )
    (f,) = files_of(h, pid)
    if good:
        assert pkg.status == PackageStatus.done and f.state == FileState.done
    else:
        assert f.state == FileState.failed
        assert "sha256 mismatch" in (f.last_error or "")
        assert not list(h.engine.package_dir(pkg).glob("*.part"))


# --- host buckets, limits and the enable switch ----------------------------------------------------------
async def test_disabled_host_is_not_downloaded_and_link_grabber_says_so(fh: FakeHost, settings) -> None:
    async with app_client(settings) as c:
        r = await c.patch("/api/v1/hosts/http", json={"enabled": False})
        assert r.status_code == 200 and r.json()["enabled"] is False
        res = (await c.post("/api/v1/linkgrabber/resolve", json={"text": fh.url(10, "a.bin")})).json()
        (link,) = res["links"]
        assert link["error_kind"] == "unsupported" and "disabled" in link["error"]
        r = await c.patch("/api/v1/hosts/http", json={"enabled": True})
        assert r.json()["enabled"] is True


async def test_host_settings_and_credentials_never_returned(settings) -> None:
    secret = secrets.token_hex(12)
    async with app_client(settings) as c:
        r = await c.patch("/api/v1/hosts/mega", json={"concurrency": 3, "credentials": {"password": secret}})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["concurrency"] == 3 and body["effective_concurrency"] == 3
        assert body["has_credentials"] is True and body["credential_fields_set"] == ["password"]
        hosts = (await c.get("/api/v1/hosts")).text
        assert secret not in hosts
        assert secret not in (await c.get("/api/v1/settings")).text
        st = c.app.state.ferryarr  # type: ignore[attr-defined]
        assert st.store.host_credentials("mega") == {"password": secret}
        assert st.registry.get("mega").ctx.creds("mega") == {"password": secret}
        # unknown fields, hosts and values are refused
        assert (await c.patch("/api/v1/hosts/mega", json={"credentials": {"token": "x"}})).status_code == 422
        assert (await c.patch("/api/v1/hosts/nope", json={"enabled": False})).status_code == 404
        assert (await c.patch("/api/v1/hosts/mega", json={"concurrency": 0})).status_code == 422
        assert (await c.patch("/api/v1/hosts/http", json={"credentials": {"a": "b"}})).status_code == 422
        # clearing
        r = await c.patch("/api/v1/hosts/mega", json={"credentials": None, "concurrency": None})
        assert r.json()["has_credentials"] is False and r.json()["concurrency"] is None
        assert r.json()["effective_concurrency"] == 1  # MEGA's default


async def test_hosts_list_capabilities_and_stats(settings) -> None:
    async with app_client(settings) as c:
        items = {h["name"]: h for h in (await c.get("/api/v1/hosts")).json()["items"]}
    for name in ("mediafire", "gdrive", "mega", "pixeldrain", "dropbox", "onedrive", "gofile", "1fichier"):
        assert name in items, name
    assert list(items)[-2:] == ["ytdlp", "http"], "yt-dlp then generic HTTP come last"
    assert items["mediafire"]["capabilities"]["folders"] is True
    assert items["mega"]["default_concurrency"] == 1
    assert items["mega"]["credential_fields"]
    assert items["http"]["stats"] == {"success": 0, "failure": 0, "last_error": None, "last_at": None}
    for h in items.values():
        assert {"enabled", "concurrency", "has_credentials", "effective_concurrency", "label"} <= set(h)
        assert "credentials" not in h


async def test_host_stats_count_success_and_failure(fh: FakeHost, settings) -> None:
    async with app_client(settings) as c:
        r = await c.post(
            "/api/v1/packages", json={"links": [fh.url(100, "ok.bin"), fh.url(5, "x", status="404")]}
        )
        pid = r.json()["id"]
        await wait_for(
            lambda: _status(c, pid),
            what="package settled",
        )
        items = {h["name"]: h for h in (await c.get("/api/v1/hosts")).json()["items"]}
    assert items["http"]["stats"]["success"] == 1
    assert items["http"]["stats"]["failure"] == 1


async def _status(c: httpx.AsyncClient, pid: int) -> bool:
    p = (await c.get(f"/api/v1/packages/{pid}")).json()
    links_done = all(link["state"] not in ("pending", "resolving") for link in p["links"])
    return links_done and p["status"] in ("done", "failed") and len(p["files"]) == 1


async def test_concurrency_from_host_settings(fh: FakeHost, tmp_path: Path, harness_factory) -> None:
    h = await harness_factory(make_settings(tmp_path, max_concurrent=5, max_per_host=5))
    h.store.update_host("http", {"concurrency": 1}, ())
    urls = [fh.url(400_000, f"c{i}.bin", rate="2000000") for i in range(3)]
    pid = h.engine.create_package("c", urls)
    await wait_for(lambda: package(h, pid).status == PackageStatus.done, timeout=30, what="done")
    assert fh.stats.as_dict()["max_by_host"][f"127.0.0.1:{fh.port}"] == 1


async def test_reextract_api(fh: FakeHost, settings) -> None:
    async with app_client(settings) as c:
        r = await c.post("/api/v1/packages", json={"links": [fh.url(10, "a.bin")]})
        pid = r.json()["id"]
        await wait_for(lambda: _done_skipped(c, pid), what="skipped")
        r = await c.post(f"/api/v1/packages/{pid}/extract", json={"passwords": ["pw1"]})
        assert r.status_code == 200
        assert r.json()["options"]["passwords"] == ["pw1"]
        await wait_for(lambda: _done_skipped(c, pid), what="skipped again")
        assert (await c.post("/api/v1/packages/999/extract")).status_code == 404


async def _done_skipped(c: httpx.AsyncClient, pid: int) -> bool:
    p = (await c.get(f"/api/v1/packages/{pid}")).json()
    return p["status"] == "done" and p["post_state"] == "skipped"
