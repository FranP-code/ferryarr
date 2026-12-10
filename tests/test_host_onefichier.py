"""1fichier: free flow (countdown, POST, one-time link), cooldown, offline, captcha, password and API key."""

from __future__ import annotations

import json
import secrets
from pathlib import Path

import httpx
import pytest

from ferryarr.hosts.base import AuthRequired, CaptchaRequired, Offline, QuotaExceeded
from ferryarr.hosts.onefichier import OneFichierPlugin, approx_size, countdown, file_id
from tests.hostfixtures import Fixture, Replay, bytes_response, collect, load

FID = "owilwri8303p58o3x72u"
URL = f"https://1fichier.com/?{FID}"
DIRECT = "http://c-1.1fichier.com/c1234567890"
NAME = "UP1004-CUSA00419_00-GTAVDIGITALDOWNL-A0100-V0100.pkg"
DATA = secrets.token_bytes(50_000)


def page(name: str, status: int = 200) -> Fixture:
    return Fixture("onefichier", name, status=status, headers={"Content-Type": "text/html; charset=utf-8"})


def file_response(request: httpx.Request) -> httpx.Response:
    return bytes_response(request, DATA, headers={"Content-Disposition": f'attachment; filename="{NAME}"'})


def plugin_for(replay: Replay, creds: dict[str, str] | None = None) -> tuple[OneFichierPlugin, list[float]]:
    plugin = OneFichierPlugin(replay.ctx(creds=creds))
    waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)

    plugin.sleep = fake_sleep  # type: ignore[method-assign]
    return plugin, waits


def test_match_and_ids() -> None:
    plugin = OneFichierPlugin(Replay().ctx())
    assert plugin.match(URL)
    assert plugin.match(f"https://1fichier.com/?{FID}&af=123")
    assert plugin.match(f"https://alterupload.com/?{FID}")
    assert plugin.match(f"https://www.dl4free.com/?{FID}")
    assert plugin.match(f"https://{FID}.1fichier.com/")
    assert not plugin.match("https://1fichier.com/")
    assert not plugin.match("https://1fichier.com/register.pl")
    assert not plugin.match("https://example.com/?owilwri8303p58o3x72u")
    assert file_id(f"https://cjoint.net/?{FID.upper()}") == FID


def test_page_parsing() -> None:
    free = load("onefichier", "free_page.html").decode()
    assert countdown(free) == 60
    assert approx_size(free) == int(44.76 * 1024**3)
    cool = load("onefichier", "cooldown_page.html").decode()
    assert countdown(cool) == 3600


async def test_resolve_from_recorded_page() -> None:
    replay = Replay([("GET", r"1fichier\.com/\?" + FID, page("free_page.html"))])
    plugin, _ = plugin_for(replay)
    (rf,) = await plugin.resolve(URL)
    assert rf.name == NAME
    assert rf.size is None  # the page only shows a rounded size
    assert rf.handle["approx_size"] == int(44.76 * 1024**3)
    assert rf.supports_range


async def test_resolve_during_cooldown_is_online() -> None:
    replay = Replay([("GET", r"1fichier\.com/\?", page("cooldown_page.html"))])
    plugin, _ = plugin_for(replay)
    (rf,) = await plugin.resolve(URL)
    assert rf.online and rf.name == NAME


async def test_offline() -> None:
    replay = Replay([("GET", r"1fichier\.com/\?", page("not_found.html", status=404))])
    plugin, _ = plugin_for(replay)
    with pytest.raises(Offline):
        await plugin.resolve("https://1fichier.com/?zzzzzzzzzzzzzzzzzzzz")


async def test_free_flow_waits_posts_and_downloads(tmp_path: Path) -> None:
    replay = Replay(
        [
            ("GET", r"1fichier\.com/\?" + FID, page("free_page.html")),
            ("POST", r"1fichier\.com/\?" + FID, page("after_wait.html")),
            ("GET", r"c-1\.1fichier\.com/c1234567890", file_response),
        ]
    )
    plugin, waits = plugin_for(replay)
    (rf,) = await plugin.resolve(URL)
    dest = tmp_path / "f.part"
    seen = await collect(plugin, rf, dest)
    assert dest.read_bytes() == DATA
    assert sum(seen) == len(DATA)
    assert waits and waits[0] >= 60  # waited out the countdown before posting
    post = next(r for r in replay.requests if r.method == "POST")
    assert b"dl_no_ssl=on" in post.content
    assert replay.urls()[-1] == DIRECT


async def test_free_flow_resumes_with_range(tmp_path: Path) -> None:
    replay = Replay(
        [
            ("GET", r"1fichier\.com/\?" + FID, page("free_page.html")),
            ("POST", r"1fichier\.com/\?" + FID, page("after_wait.html")),
            ("GET", r"c-1\.1fichier\.com/", file_response),
        ]
    )
    plugin, _ = plugin_for(replay)
    dest = tmp_path / "f.part"
    dest.write_bytes(DATA[:1000])
    (rf,) = await plugin.resolve(URL)
    await collect(plugin, rf, dest, offset=1000)
    assert dest.read_bytes() == DATA
    assert replay.requests[-1].headers["range"] == "bytes=1000-"


async def test_cooldown_is_quota_exceeded(tmp_path: Path) -> None:
    replay = Replay([("GET", r"1fichier\.com/\?", page("cooldown_page.html"))])
    plugin, waits = plugin_for(replay)
    (rf,) = await plugin.resolve(URL)
    with pytest.raises(QuotaExceeded) as exc:
        await collect(plugin, rf, tmp_path / "f.part")
    assert exc.value.retry_after == 60 * 60
    assert not waits  # never sleeps through an hour-long countdown
    assert not any(r.method == "POST" for r in replay.requests)


async def test_captcha(tmp_path: Path) -> None:
    html = (
        load("onefichier", "free_page.html")
        .decode()
        .replace("</form>", '<div class="g-recaptcha" data-sitekey="x"></div></form>')
    )
    replay = Replay([("GET", r"1fichier\.com/\?", lambda r: httpx.Response(200, html=html, request=r))])
    plugin, _ = plugin_for(replay)
    with pytest.raises(CaptchaRequired):
        await plugin.resolve(URL)


async def test_password_protected() -> None:
    html = (
        load("onefichier", "free_page.html")
        .decode()
        .replace("</form>", '<input type="password" name="pass" /></form>')
    )
    replay = Replay([("GET", r"1fichier\.com/\?", lambda r: httpx.Response(200, html=html, request=r))])
    plugin, _ = plugin_for(replay)
    with pytest.raises(AuthRequired, match="password"):
        await plugin.resolve(URL)


async def test_api_key_skips_the_wait(tmp_path: Path) -> None:
    key = secrets.token_hex(12)

    def token(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {key}"
        assert json.loads(request.content)["url"].endswith(FID)
        return httpx.Response(200, json={"status": "OK", "url": DIRECT}, request=request)

    replay = Replay(
        [
            ("GET", r"1fichier\.com/\?" + FID, page("free_page.html")),
            ("POST", r"api\.1fichier\.com/v1/download/get_token\.cgi", token),
            ("GET", r"c-1\.1fichier\.com/", file_response),
        ]
    )
    plugin, waits = plugin_for(replay, creds={"api_key": key})
    (rf,) = await plugin.resolve(URL)
    await collect(plugin, rf, tmp_path / "f.part")
    assert (tmp_path / "f.part").read_bytes() == DATA
    assert not waits


async def test_api_key_rejected(tmp_path: Path) -> None:
    replay = Replay(
        [
            ("GET", r"1fichier\.com/\?", page("free_page.html")),
            ("POST", r"get_token", Fixture("onefichier", "api_not_authenticated.json", status=401)),
        ]
    )
    plugin, _ = plugin_for(replay, creds={"api_key": secrets.token_hex(12)})
    (rf,) = await plugin.resolve(URL)
    with pytest.raises(AuthRequired):
        await collect(plugin, rf, tmp_path / "f.part")


async def test_base_url_override() -> None:
    replay = Replay([("GET", r"^http://fake\.test/1f/\?" + FID, page("free_page.html"))])
    plugin = OneFichierPlugin(replay.ctx(base_urls={"1fichier": "http://fake.test/1f"}))
    (rf,) = await plugin.resolve(URL)
    assert rf.name == NAME
