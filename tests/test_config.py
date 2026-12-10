from __future__ import annotations

import os
from pathlib import Path

import pytest

from ferryarr.cli import apply_umask
from ferryarr.config import UI_SETTINGS, Settings
from ferryarr.pathmap import parse_path_map, to_arr_path


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in list(os.environ):
        if var.startswith("FERRYARR_") or var == "UMASK":
            monkeypatch.delenv(var)


def test_defaults() -> None:
    s = Settings()
    assert s.port == 8484
    assert s.url_base == ""
    assert s.download_dir == Path("/data/downloads/ferryarr")
    assert s.database_path == Path("/config/ferryarr.db")
    assert s.umask == "002"
    assert s.auth == "none"
    assert s.allow_private_urls is False
    assert s.max_concurrent == 3 and s.max_per_host == 2 and s.speed_limit == 0
    assert s.max_attempts == 5
    assert s.disk_margin_bytes == 5 * 1024**3
    assert s.default_language == "Spanish (Latino)"
    assert not any(s.arr_configured(a) for a in ("radarr", "sonarr", "lidarr"))


def test_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FERRYARR_RADARR_URL", "http://radarr:7878/")
    monkeypatch.setenv("FERRYARR_RADARR_API_KEY", "k" * 8)
    monkeypatch.setenv("FERRYARR_URL_BASE", "ferryarr")
    monkeypatch.setenv("FERRYARR_ALLOW_PRIVATE_URLS", "true")
    monkeypatch.setenv("FERRYARR_PER_HOST_LIMITS", '{"mega.nz": 1}')
    monkeypatch.setenv("UMASK", "022")
    s = Settings()
    assert s.arr_url("radarr") == "http://radarr:7878"
    assert s.arr_configured("radarr")
    assert "k" * 8 not in repr(s)
    assert s.url_base == "/ferryarr"
    assert s.allow_private_urls is True
    assert s.per_host_limits == {"mega.nz": 1}
    assert s.umask == "022"
    monkeypatch.setenv("FERRYARR_UMASK", "027")
    assert Settings().umask == "027"


def test_invalid_umask(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMASK", "9z")
    with pytest.raises(ValueError):
        Settings()


def test_umask_applied(tmp_path: Path) -> None:
    old = os.umask(0)
    try:
        apply_umask("002")
        f = tmp_path / "f"
        f.write_text("x")
        assert f.stat().st_mode & 0o777 == 0o664
    finally:
        os.umask(old)


def test_documented() -> None:
    """Every setting is in docs/configuration.md."""
    doc = (Path(__file__).parent.parent / "docs" / "configuration.md").read_text()
    for name in Settings.model_fields:
        assert f"FERRYARR_{name.upper()}" in doc, name
    assert set(UI_SETTINGS) <= set(Settings.model_fields)


def test_path_map() -> None:
    spec = "/data/downloads:/downloads;/data:/media"
    assert to_arr_path("/data/downloads/ferryarr/1-x/a.mkv", spec) == "/downloads/ferryarr/1-x/a.mkv"
    assert to_arr_path("/data/other/a.mkv", spec) == "/media/other/a.mkv"
    assert to_arr_path("/elsewhere/a.mkv", spec) == "/elsewhere/a.mkv"
    assert to_arr_path("/data/x", "") == "/data/x"
    assert len(parse_path_map(spec)) == 2
    with pytest.raises(ValueError):
        parse_path_map("relative:/x")
