from __future__ import annotations

import json
import secrets
from pathlib import Path

import httpx
import pytest

from ferryarr import selftest as selftest_mod
from ferryarr.arr import client as client_mod
from ferryarr.cli import main
from tests.conftest import FakeHost, make_settings
from tests.fakearr import FakeArr


def write_samples(
    path: Path, fh: FakeHost, *, bad_required: bool = False, bad_optional: bool = False
) -> Path:
    samples = [
        {
            "name": "cd",
            "url": fh.url(2048, "x", cd="1", cd_name="Named File.bin"),
            "filename": "Named File.bin",
            "size": 2048,
        },
        {"name": "range", "url": fh.url(300_000, "range.bin"), "size": 300_000},
    ]
    if bad_required:
        samples.append({"name": "wrong-size", "url": fh.url(10, "w.bin"), "size": 11})
    if bad_optional:
        samples.append(
            {"name": "flaky", "url": fh.url(10, "f.bin", status="404"), "size": 10, "required": False}
        )
    path.write_text(json.dumps({"samples": samples}))
    return path


@pytest.fixture
def fake_arrs(monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeArr]:
    """Route ArrClient through in-process fakes and record every request."""
    keys = {app: secrets.token_hex(16) for app in ("radarr", "sonarr", "lidarr")}
    fakes = {app: FakeArr(app, key) for app, key in keys.items()}
    real_init = client_mod.ArrClient.__init__

    def init(self, app, base_url, api_key, **kw):  # type: ignore[no-untyped-def]
        kw["transport"] = fakes[app].transport
        real_init(self, app, base_url, api_key, **kw)

    monkeypatch.setattr(client_mod.ArrClient, "__init__", init)
    return fakes


def _arr_settings(tmp_path: Path, fakes: dict[str, FakeArr], **kw):  # type: ignore[no-untyped-def]
    extra = {}
    for app, fake in fakes.items():
        extra[f"{app}_url"] = f"http://{app}.test"
        extra[f"{app}_api_key"] = fake.api_key
    return make_settings(tmp_path, **extra, **kw)


async def test_selftest_ok(fh: FakeHost, tmp_path: Path, fake_arrs: dict[str, FakeArr]) -> None:
    s = _arr_settings(tmp_path, fake_arrs)
    report = await selftest_mod.run_selftest(
        s, samples=write_samples(tmp_path / "s.json", fh, bad_optional=True)
    )
    by = {c.name: c for c in report.checks}
    assert report.ok, report.to_text()
    assert by["sample:cd"].ok and "Named File.bin" in by["sample:cd"].detail
    assert by["sample:range"].ok
    assert not by["sample:flaky"].ok and not by["sample:flaky"].required
    assert by["download_dir"].ok
    assert by["arr:radarr"].ok and "5.26.2.10099" in by["arr:radarr"].detail
    assert by["arr:sonarr"].ok and by["arr:lidarr"].ok
    assert by["cleanup"].ok
    # Tools: not shipped in this test env → reported, not required.
    assert all(not c.required for n, c in by.items() if n.startswith("tool:"))
    # Run dir cleaned up.
    assert not (s.download_dir / ".selftest").exists()
    # Only GETs reached the *arr apps.
    for fake in fake_arrs.values():
        assert fake.requests and all(r.method == "GET" for r in fake.requests)
    assert [r.url.path for r in fake_arrs["lidarr"].requests] == ["/api/v1/system/status"]


async def test_selftest_arr_client_is_readonly(fh: FakeHost, tmp_path: Path, fake_arrs, monkeypatch) -> None:
    """Even if selftest code tried a write, the client it uses would refuse it."""
    made: list[client_mod.ArrClient] = []
    real = client_mod.ArrClient.from_settings.__func__  # type: ignore[attr-defined]

    def spy(cls, app, settings, *, readonly=False):  # type: ignore[no-untyped-def]
        c = real(cls, app, settings, readonly=readonly)
        made.append(c)
        return c

    monkeypatch.setattr(client_mod.ArrClient, "from_settings", classmethod(spy))
    s = _arr_settings(tmp_path, fake_arrs)
    await selftest_mod.run_selftest(s, samples=write_samples(tmp_path / "s.json", fh))
    assert len(made) == 3 and all(c.readonly for c in made)
    with pytest.raises(client_mod.ReadOnlyViolation):
        await made[0].post("/command", json={"name": "MoviesSearch"})


async def test_selftest_fails_on_required_check(fh: FakeHost, tmp_path: Path) -> None:
    s = make_settings(tmp_path)
    report = await selftest_mod.run_selftest(
        s, samples=write_samples(tmp_path / "s.json", fh, bad_required=True)
    )
    assert not report.ok
    bad = next(c for c in report.checks if c.name == "sample:wrong-size")
    assert not bad.ok and "size 10 != expected 11" in bad.detail


async def test_selftest_unreachable_arr_fails(fh: FakeHost, tmp_path: Path) -> None:
    s = make_settings(
        tmp_path, radarr_url="http://127.0.0.1:9", radarr_api_key=secrets.token_hex(16), arr_timeout=1
    )
    report = await selftest_mod.run_selftest(s, samples=write_samples(tmp_path / "s.json", fh))
    assert not report.ok
    assert not next(c for c in report.checks if c.name == "arr:radarr").ok
    skipped = next(c for c in report.checks if c.name == "arr:sonarr")
    assert skipped.ok and not skipped.required and "not configured" in skipped.detail


async def test_shipped_tools_are_required(fh: FakeHost, tmp_path: Path) -> None:
    s = make_settings(tmp_path, shipped_tools="yt_dlp,megadl")
    report = await selftest_mod.run_selftest(s, samples=write_samples(tmp_path / "s.json", fh))
    by = {c.name: c for c in report.checks}
    assert by["tool:yt_dlp"].required and by["tool:yt_dlp"].ok  # yt-dlp is a Python dependency
    assert by["tool:megadl"].required
    assert not by["tool:unrar"].required
    assert report.ok == by["tool:megadl"].ok


def test_cli_prints_one_json_line_and_exit_code(
    fh: FakeHost, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ferryarr import config

    for var in [v for v in __import__("os").environ if v.startswith("FERRYARR_")]:
        monkeypatch.delenv(var)
    monkeypatch.setenv("FERRYARR_DOWNLOAD_DIR", str(tmp_path / "dl"))
    monkeypatch.setenv("FERRYARR_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("FERRYARR_ALLOW_PRIVATE_URLS", "true")
    config.get_settings.cache_clear()
    try:
        ok_file = write_samples(tmp_path / "ok.json", fh)
        assert main(["selftest", "--json", "--samples", str(ok_file)]) == 0
        out = capsys.readouterr().out
        assert out.count("\n") == 1
        body = json.loads(out)
        assert body["ok"] is True
        assert {"name", "ok", "detail", "seconds"} <= set(body["checks"][0])

        bad_file = write_samples(tmp_path / "bad.json", fh, bad_required=True)
        assert main(["selftest", "--json", "--samples", str(bad_file)]) == 1
        assert json.loads(capsys.readouterr().out)["ok"] is False

        assert main(["selftest", "--json", "--samples", str(tmp_path / "missing.json")]) == 1
        capsys.readouterr()
    finally:
        config.get_settings.cache_clear()


def test_baked_sample_list_is_valid() -> None:
    from ferryarr.hosts.base import PluginContext
    from ferryarr.hosts.registry import Registry, build_plugins

    samples = selftest_mod.load_samples(Path(__file__).parent / "live" / "sample-links.json")
    registry = Registry(build_plugins(PluginContext(httpx.AsyncClient())))
    names = [s.name for s in samples]
    assert len(names) == len(set(names))
    for s in samples:
        assert s.all_urls and all(u.startswith("https://") for u in s.all_urls), s.name
        assert s.size is None or s.size <= 20 * 1024 * 1024, s.name  # keep the live check quick
        plugin = registry.find(s.all_urls[0])
        assert plugin is not None and plugin.name == s.host, (s.name, plugin and plugin.name)
        if s.kind == "folder":
            assert s.count is not None and s.size is not None, s.name
        if s.kind == "archive":
            assert s.expect_files, s.name
    hosts = {s.host for s in samples}
    # every required M2 host has a sample; folder-capable hosts have a folder sample
    assert {"http", "mediafire", "gdrive", "mega", "pixeldrain", "dropbox", "ytdlp"} <= hosts
    folders = {s.host for s in samples if s.kind == "folder"}
    assert {"mediafire", "gdrive", "mega", "pixeldrain"} <= folders
    archives = [s for s in samples if s.kind == "archive"]
    assert any(len(s.all_urls) > 1 and any(".part" in u for u in s.all_urls) for s in archives)
    assert any(s.all_urls[0].endswith(".7z") for s in archives)
    assert all(s.required for s in archives)


def test_httpx_mock_transport_types() -> None:
    assert isinstance(FakeArr("radarr", "k").transport, httpx.MockTransport)
