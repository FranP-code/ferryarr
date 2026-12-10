"""The *arr clients against the fake *arr built from recorded Radarr 6.4 / Sonarr 4.0 responses."""

from __future__ import annotations

import logging
import secrets

import httpx
import pytest

from ferryarr.arr.client import (
    ArrClient,
    ArrError,
    LanguageNotFound,
    RadarrClient,
    ReadOnlyViolation,
    SonarrClient,
)
from ferryarr.arr.service import ArrService, TargetError
from tests.conftest import make_settings
from tests.fakearr import FakeArr, load


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ArrClient, "retry_delay", 0.0)


def radarr(fake: FakeArr, **kw: object) -> RadarrClient:
    return RadarrClient("radarr", "http://arr.test:7878/", fake.api_key, transport=fake.transport, **kw)  # type: ignore[arg-type]


def sonarr(fake: FakeArr, **kw: object) -> SonarrClient:
    return SonarrClient("sonarr", "http://arr.test:8989", fake.api_key, transport=fake.transport, **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("app", "prefix"), [("radarr", "/api/v3"), ("sonarr", "/api/v3"), ("lidarr", "/api/v1")]
)
async def test_system_status_uses_the_right_api_and_key(app: str, prefix: str) -> None:
    key = secrets.token_hex(16)
    fake = FakeArr(app, key)
    async with ArrClient(app, "http://arr.test:1234/", key, transport=fake.transport) as c:  # type: ignore[arg-type]
        status = await c.system_status()
    assert status["appName"].lower() == app
    (req,) = fake.requests
    assert req.url.path == f"{prefix}/system/status"
    assert req.headers["X-Api-Key"] == key


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
async def test_readonly_client_refuses_non_get(method: str) -> None:
    key = secrets.token_hex(16)
    fake = FakeArr("radarr", key)
    async with ArrClient("radarr", "http://arr.test", key, readonly=True, transport=fake.transport) as c:
        with pytest.raises(ReadOnlyViolation):
            await c.request(method, "/command", json={"name": "RescanMovie"})
        with pytest.raises(ReadOnlyViolation):
            await c.post("/command", json={})
        with pytest.raises(ReadOnlyViolation):
            await c.put("/movie/1", json={})
        with pytest.raises(ReadOnlyViolation):
            await c.delete("/movie/1")
        assert (await c.get("/system/status"))["appName"] == "Radarr"
    # Nothing but the one GET reached the server.
    assert [r.method for r in fake.requests] == ["GET"]


async def test_readonly_typed_writes_are_refused_too() -> None:
    fake = FakeArr("radarr", secrets.token_hex(16))
    async with radarr(fake, readonly=True) as c:
        movie = load("radarr-movie-lookup-tmdb")
        with pytest.raises(ReadOnlyViolation):
            await c.add_movie(movie, root_folder="/data/movies", quality_profile_id=1)
        with pytest.raises(ReadOnlyViolation):
            await c.manual_import([{"path": "/x.mkv"}])
        assert await c.manual_import_scan("/data/downloads/none") == []
    assert {r.method for r in fake.requests} == {"GET"}


async def test_writable_client_can_post() -> None:
    fake = FakeArr("radarr", secrets.token_hex(16))
    async with radarr(fake) as c:
        cmd = await c.post("/command", json={"name": "RefreshMonitoredDownloads"})
    assert cmd["status"] == "queued"
    assert [r.method for r in fake.requests] == ["POST"]


async def test_errors_and_repr_never_contain_the_key(caplog: pytest.LogCaptureFixture) -> None:
    key = secrets.token_hex(16)
    caplog.set_level(logging.DEBUG)
    c = ArrClient("sonarr", "http://127.0.0.1:9", key, timeout=1)
    assert key not in repr(c)
    with pytest.raises(ArrError) as exc:
        await c.system_status()
    await c.aclose()
    assert key not in str(exc.value)
    assert key not in caplog.text
    wrong = FakeArr("sonarr", secrets.token_hex(16))
    async with ArrClient("sonarr", "http://arr.test", key, transport=wrong.transport) as c2:
        with pytest.raises(ArrError) as exc2:
            await c2.system_status()
    assert "401" in str(exc2.value) and key not in str(exc2.value)
    assert exc2.value.status == 401


async def test_get_retries_5xx_then_succeeds(caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeArr("radarr", secrets.token_hex(16))
    fake.server_errors["/movie"] = 2
    caplog.set_level(logging.INFO)
    async with radarr(fake) as c:
        movies = await c.movies()
    assert movies[0]["title"] == "Big Buck Bunny"
    assert [r.url.path for r in fake.requests] == ["/api/v3/movie"] * 3
    assert fake.api_key not in caplog.text


async def test_get_gives_up_after_retries() -> None:
    fake = FakeArr("radarr", secrets.token_hex(16))
    fake.server_errors["/movie"] = 10
    async with radarr(fake) as c:
        with pytest.raises(ArrError) as exc:
            await c.movies()
    assert exc.value.status == 503 and "Service Unavailable" in str(exc.value)
    assert len(fake.requests) == 1 + ArrClient.retries


async def test_post_is_never_retried() -> None:
    fake = FakeArr("radarr", secrets.token_hex(16))
    fake.server_errors["/command"] = 1
    async with radarr(fake) as c:
        with pytest.raises(ArrError) as exc:
            await c.manual_import([])
    assert exc.value.status == 503
    assert [r.method for r in fake.requests] == ["POST"]


async def test_transport_errors_are_retried_on_get() -> None:
    calls = {"n": 0}
    key = secrets.token_hex(16)
    fake = FakeArr("sonarr", key)

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("connection refused", request=request)
        return fake.handler(request)

    async with SonarrClient("sonarr", "http://arr.test", key, transport=httpx.MockTransport(flaky)) as c:
        assert (await c.system_status())["version"].startswith("4.")
    assert calls["n"] == 2


async def test_error_message_carries_the_arr_validation_text() -> None:
    fake = FakeArr("radarr", secrets.token_hex(16))
    async with radarr(fake) as c:
        existing = (await c.movies())[0]
        with pytest.raises(ArrError) as exc:
            await c.add_movie(existing, root_folder="/data/movies", quality_profile_id=1)
    assert exc.value.status == 400 and "already been added" in str(exc.value)


# --- typed calls ----------------------------------------------------------------------------------------
async def test_radarr_typed_calls_parse_recorded_shapes() -> None:
    fake = FakeArr("radarr", secrets.token_hex(16))
    async with radarr(fake) as c:
        roots = await c.root_folders()
        profiles = await c.quality_profiles()
        lookup = await c.lookup("Big Buck Bunny")
        bbb = await c.lookup_tmdb(10378)
        movie = await c.movie(1)
    assert roots[0]["path"] == "/data/movies"
    assert [p["name"] for p in profiles][:4] == ["Any", "SD", "HD-720p", "HD-1080p"]
    assert any(m["tmdbId"] == 10378 for m in lookup)
    assert bbb["title"] == "Big Buck Bunny" and bbb["year"] == 2008
    assert movie["id"] == 1 and movie["path"] == "/data/movies/Big Buck Bunny (2008)"
    lookup_req = next(r for r in fake.requests if r.url.path.endswith("/movie/lookup"))
    assert lookup_req.url.params["term"] == "Big Buck Bunny"


async def test_sonarr_typed_calls_parse_recorded_shapes() -> None:
    fake = FakeArr("sonarr", secrets.token_hex(16))
    async with sonarr(fake) as c:
        found = await c.lookup("tvdb:102621")
        episodes = await c.episodes(1)
        series = await c.series(1)
    assert found[0]["tvdbId"] == 102621 and found[0]["title"] == "Superman (1941)"
    assert series["title"] == "Superman (1941)"
    s1 = [e for e in episodes if e["seasonNumber"] == 1]
    assert len(s1) == 17 and s1[0]["absoluteEpisodeNumber"] == 1
    assert {e["seriesId"] for e in episodes} == {1}


async def test_add_movie_never_searches() -> None:
    fake = FakeArr("radarr", secrets.token_hex(16), empty_library=True)
    async with radarr(fake) as c:
        found = await c.lookup_tmdb(10378)
        added = await c.add_movie(found, root_folder="/data/movies", quality_profile_id=4)
    (body,) = fake.added
    assert body["addOptions"] == {"searchForMovie": False, "monitor": "movieOnly"}
    assert body["monitored"] is True and body["qualityProfileId"] == 4
    assert body["rootFolderPath"] == "/data/movies" and body["tmdbId"] == 10378
    assert added["id"] and added["hasFile"] is False
    assert fake.search_commands() == []


async def test_add_series_never_searches() -> None:
    fake = FakeArr("sonarr", secrets.token_hex(16), empty_library=True)
    async with sonarr(fake) as c:
        found = (await c.lookup("tvdb:102621"))[0]
        await c.add_series(found, root_folder="/data/tv", quality_profile_id=1)
    (body,) = fake.added
    assert body["addOptions"]["searchForMissingEpisodes"] is False
    assert body["addOptions"]["searchForCutoffUnmetEpisodes"] is False
    assert body["monitored"] is True and body["seasonFolder"] is True
    assert fake.search_commands() == []


async def test_fake_refuses_an_add_that_would_search() -> None:
    """The fake itself guards the rule, so a regression can't slip through a test."""
    fake = FakeArr("radarr", secrets.token_hex(16), empty_library=True)
    async with radarr(fake) as c:
        found = await c.lookup_tmdb(10378)
        with pytest.raises(ArrError) as exc:
            await c.post("/movie", {**found, "addOptions": {"searchForMovie": True}})
    assert "searchForMovie must be false" in str(exc.value)


@pytest.mark.parametrize("app", ["radarr", "sonarr"])
async def test_language_resolved_by_name_not_id(app: str) -> None:
    fake = FakeArr(app, secrets.token_hex(16))
    client = radarr(fake) if app == "radarr" else sonarr(fake)
    async with client as c:
        lang = await c.language_by_name("spanish (latino)")
    expected = next(x["id"] for x in load(f"{app}-language") if x["name"] == "Spanish (Latino)")
    assert lang == {"id": expected, "name": "Spanish (Latino)"}
    # The ids differ between the apps (37 in Radarr, 34 in Sonarr): never hard-code them.
    assert {"radarr": 37, "sonarr": 34}[app] == expected


async def test_unknown_language_is_a_clear_error() -> None:
    fake = FakeArr("sonarr", secrets.token_hex(16))
    async with sonarr(fake) as c:
        with pytest.raises(LanguageNotFound) as exc:
            await c.language_by_name("Spanish (Neutral)")
    msg = str(exc.value)
    assert "unknown language 'Spanish (Neutral)'" in msg and "Spanish (Latino)" in msg


async def test_manual_import_scan_sends_folder_only_and_maps_the_path(tmp_path) -> None:  # type: ignore[no-untyped-def]
    pkg = tmp_path / "dl" / "1-bbb"
    pkg.mkdir(parents=True)
    (pkg / "Big.Buck.Bunny.2008.1080p.WEB-DL.Latino.x264-FERRY.mkv").write_bytes(b"x" * 1000)
    fake = FakeArr("radarr", secrets.token_hex(16), path_map=("/data/downloads", str(tmp_path / "dl")))
    async with radarr(fake, path_map=f"{tmp_path / 'dl'}:/data/downloads") as c:
        folder = c.arr_path(str(pkg))
        items = await c.manual_import_scan(folder)
    assert folder == "/data/downloads/1-bbb"
    (req,) = fake.requests
    assert dict(req.url.params) == {"folder": "/data/downloads/1-bbb", "filterExistingFiles": "false"}
    assert items[0]["path"] == "/data/downloads/1-bbb/Big.Buck.Bunny.2008.1080p.WEB-DL.Latino.x264-FERRY.mkv"
    assert items[0]["movie"]["id"] == 1


async def test_wait_command_polls_until_done() -> None:
    fake = FakeArr("radarr", secrets.token_hex(16))
    async with radarr(fake) as c:
        cmd = await c.post("/command", {"name": "RefreshMonitoredDownloads"})
        done = await c.wait_command(cmd["id"], interval=0)
    assert done["status"] == "completed"
    polls = [r for r in fake.requests if r.url.path == f"/api/v3/command/{cmd['id']}"]
    assert len(polls) >= 2


async def test_wait_command_times_out() -> None:
    fake = FakeArr("radarr", secrets.token_hex(16))
    async with radarr(fake) as c:
        cmd = await c.post("/command", {"name": "X"})
        fake.commands[cmd["id"]]["status"] = "started"
        fake.poll_command = lambda cid: {"id": cid, "status": "started"}  # type: ignore[method-assign]
        with pytest.raises(ArrError) as exc:
            await c.wait_command(cmd["id"], timeout=0.05, interval=0.01)
    assert "still started" in str(exc.value)


# --- service --------------------------------------------------------------------------------------------
def _service(tmp_path, fakes: dict[str, FakeArr], **kw) -> ArrService:  # type: ignore[no-untyped-def]
    extra = {}
    for app, fake in fakes.items():
        extra[f"{app}_url"] = f"http://{app}.test"
        extra[f"{app}_api_key"] = fake.api_key
    s = make_settings(tmp_path, **extra, **kw)
    return ArrService(s, transport_factory=lambda app: fakes[app].transport)


async def test_library_is_cached_and_refreshable(tmp_path) -> None:  # type: ignore[no-untyped-def]
    fake = FakeArr("radarr", secrets.token_hex(16))
    svc = _service(tmp_path, {"radarr": fake})
    first = await svc.search("radarr", "buck bunny")
    again = await svc.search("radarr", "2008")
    assert first[0]["title"] == "Big Buck Bunny" and first[0]["has_file"] is False
    assert again == first
    assert len([r for r in fake.requests if r.url.path == "/api/v3/movie"]) == 1
    fake.give_movie_file(1)
    refreshed = await svc.search("radarr", "bunny", refresh=True)
    assert refreshed[0]["has_file"] is True and refreshed[0]["file"]["quality"] == "WEBDL-1080p"
    assert refreshed[0]["file"]["languages"] == ["Spanish (Latino)"]
    assert await svc.search("radarr", "no such movie") == []


async def test_service_add_uses_defaults_and_never_searches(tmp_path) -> None:  # type: ignore[no-untyped-def]
    r = FakeArr("radarr", secrets.token_hex(16), empty_library=True)
    s = FakeArr("sonarr", secrets.token_hex(16), empty_library=True)
    svc = _service(tmp_path, {"radarr": r, "sonarr": s}, default_quality_profile="HD-1080p")
    movie = await svc.add("radarr", tmdb_id=10378)
    series = await svc.add("sonarr", tvdb_id=102621, quality_profile="SD")
    assert movie["added"] and movie["item"]["in_library"] and movie["item"]["title"] == "Big Buck Bunny"
    assert series["added"] and series["item"]["title"] == "Superman (1941)"
    assert r.added[0]["qualityProfileId"] == 4 and r.added[0]["rootFolderPath"] == "/data/movies"
    assert s.added[0]["qualityProfileId"] == 2 and s.added[0]["rootFolderPath"] == "/data/tv"
    assert r.added[0]["addOptions"]["searchForMovie"] is False
    assert s.added[0]["addOptions"]["searchForMissingEpisodes"] is False
    # Adding again returns the existing item instead of failing.
    again = await svc.add("radarr", tmdb_id=10378)
    assert again["added"] is False and again["item"]["id"] == movie["item"]["id"]
    assert len(r.added) == 1
    assert r.search_commands() == [] and s.search_commands() == []


async def test_service_add_validates_root_and_profile(tmp_path) -> None:  # type: ignore[no-untyped-def]
    r = FakeArr("radarr", secrets.token_hex(16), empty_library=True)
    svc = _service(tmp_path, {"radarr": r})
    with pytest.raises(TargetError, match="root folder '/nope' is not configured"):
        await svc.add("radarr", tmdb_id=10378, root_folder="/nope")
    with pytest.raises(TargetError, match="quality profile 'Gold' not found"):
        await svc.add("radarr", tmdb_id=10378, quality_profile="Gold")
    with pytest.raises(TargetError, match="tmdb_id is required"):
        await svc.add("radarr")
    assert r.added == []


async def test_service_add_existing_item_skips_creation_options(tmp_path) -> None:  # type: ignore[no-untyped-def]
    # Already in the library: returned as is, even with a stale default profile and an unknown root folder.
    r = FakeArr("radarr", secrets.token_hex(16))
    s = FakeArr("sonarr", secrets.token_hex(16))
    svc = _service(tmp_path, {"radarr": r, "sonarr": s}, default_quality_profile="Gone")
    got = await svc.add("radarr", tmdb_id=10378, root_folder="/nope")
    assert got["added"] is False and got["item"]["id"] == 1
    got = await svc.add("sonarr", tvdb_id=102621, root_folder="/nope")
    assert got["added"] is False and got["item"]["id"] == 1
    assert r.added == [] and s.added == []


async def test_service_unconfigured_app(tmp_path) -> None:  # type: ignore[no-untyped-def]
    svc = ArrService(make_settings(tmp_path))
    with pytest.raises(TargetError) as exc:
        await svc.library("sonarr")
    assert exc.value.status == 409 and "not configured" in str(exc.value)
    with pytest.raises(TargetError, match="unknown app"):
        svc.client("readarr")
    with pytest.raises(TargetError, match="lidarr is not configured"):
        svc.client("lidarr")


async def test_lookup_marks_items_already_in_the_library(tmp_path) -> None:  # type: ignore[no-untyped-def]
    r = FakeArr("radarr", secrets.token_hex(16))
    svc = _service(tmp_path, {"radarr": r})
    found = await svc.lookup("radarr", "tmdb:10378")
    assert found[0]["in_library"] is True and found[0]["id"] == 1
    fresh = FakeArr("radarr", secrets.token_hex(16), empty_library=True)
    svc2 = _service(tmp_path, {"radarr": fresh})
    found2 = await svc2.lookup("radarr", "tmdb:10378")
    assert found2[0]["in_library"] is False and found2[0]["id"] is None
