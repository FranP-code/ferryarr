"""M5 Lidarr: client, targets (artist/album picker, add without a search), the album import flow end to end
through the API against the fake Lidarr (recorded Lidarr 3.1 shapes), the review case, and our own track
match (tags via mutagen, file names)."""

from __future__ import annotations

import secrets
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import mutagen
import pytest

from ferryarr.arr import client as client_mod
from ferryarr.arr import importer as importer_mod
from ferryarr.arr.client import LidarrClient, ReadOnlyViolation
from ferryarr.arr.naming import TrackGuess, is_audio, match_track, parse_track_name, read_track_tags
from ferryarr.arr.service import ArrService, TargetError
from tests.conftest import FakeHost, app_client, make_settings, wait_for
from tests.fakearr import FakeArr
from tests.fakearr import load as load_fixture
from tests.fakehost import server as fakehost_server

AUDIO = Path(__file__).parent / "fixtures" / "audio"
SETTLED = {"imported", "needs_review", "failed", "partial"}
SLIP = 3  # The Slip, in the recorded library
SLIP_MBID = "5990b23f-6412-3eaf-989c-a4831f4f95f7"
SINGLES_MBID = "e589f120-acb0-346b-af7f-e7f766288ce8"  # in the lookup, not in the library


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_mod.ArrClient, "retry_delay", 0.0)
    monkeypatch.setattr(importer_mod, "CONFIRM_INTERVAL", 0.01)
    real_wait = client_mod.ArrClient.wait_command

    async def fast_wait(self, command_id, *, timeout=600.0, interval=1.0):  # type: ignore[no-untyped-def]
        return await real_wait(self, command_id, timeout=timeout, interval=0.01)

    monkeypatch.setattr(client_mod.ArrClient, "wait_command", fast_wait)


def tagged(dest: Path, *, ext: str = "flac", **tags: str) -> Path:
    """A real (tiny) audio file with the given tags."""
    shutil.copy(AUDIO / f"tone.{ext}", dest)
    if tags:
        audio = mutagen.File(dest, easy=True)  # pyright: ignore[reportPrivateImportUsage]
        assert audio is not None
        if audio.tags is None:
            audio.add_tags()
        for k, v in tags.items():
            audio[k] = v
        audio.save()
    return dest


class Stack:
    def __init__(self, tmp_path: Path, fh: FakeHost, assets: Path) -> None:
        self.tmp = tmp_path
        self.fh = fh
        self.assets = assets
        self.data = tmp_path / "data"
        self.downloads = self.data / "downloads" / "ferryarr"
        self.lidarr = FakeArr("lidarr", secrets.token_hex(16), path_map=("/data", str(self.data)))

    def settings(self, **kw: Any) -> Any:
        return make_settings(
            self.tmp,
            download_dir=self.downloads,
            arr_path_map=f"{self.data}:/data",
            lidarr_url="http://lidarr.test",
            lidarr_api_key=self.lidarr.api_key,
            **kw,
        )

    def asset(self, name: str, *, ext: str = "flac", **tags: str) -> str:
        tagged(self.assets / name, ext=ext, **tags)
        return f"http://127.0.0.1:{self.fh.port}/a/{name}"

    @asynccontextmanager
    async def client(self, **kw: Any) -> AsyncIterator[httpx.AsyncClient]:
        async with app_client(self.settings(**kw)) as c:
            c.app.state.ferryarr.engine.arr._transport_factory = lambda app: self.lidarr.transport  # type: ignore[attr-defined]
            yield c


@pytest.fixture
def stack(tmp_path: Path, fh: FakeHost, monkeypatch: pytest.MonkeyPatch) -> Stack:
    for var in [v for v in __import__("os").environ if v.startswith("FERRYARR_")]:
        monkeypatch.delenv(var)
    assets = tmp_path / "assets"
    assets.mkdir()
    monkeypatch.setattr(fakehost_server, "ASSETS", assets)
    return Stack(tmp_path, fh, assets)


async def settle(c: httpx.AsyncClient, pid: int, states: set[str] = SETTLED) -> dict[str, Any]:
    async def check() -> dict[str, Any] | None:
        p = (await c.get(f"/api/v1/packages/{pid}")).json()
        return p if p["import_state"] in states else None

    return await wait_for(check, timeout=30, what=f"package {pid} import in {states}")


async def create(c: httpx.AsyncClient, name: str, links: list[str], **opts: Any) -> int:
    body = {"name": name, "links": links, "options": opts, "target": {"app": "lidarr", "id": SLIP}}
    r = await c.post("/api/v1/packages", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def slip_tags(n: int, title: str) -> dict[str, str]:
    return {
        "artist": "Nine Inch Nails",
        "album": "The Slip",
        "title": title,
        "tracknumber": f"{n}/10",
        "discnumber": "1/1",
    }


# --- the album import, end to end ------------------------------------------------------------------------
async def test_album_package_auto_imports_tracks(stack: Stack) -> None:
    """Tagged FLACs -> ManualImport with artist/album/release/track ids -> confirmed via history."""
    links = [
        stack.asset("01.flac", **slip_tags(1, "999,999")),
        stack.asset("02.flac", **slip_tags(2, "1,000,000")),
        # Tagged with the title only: matched by title.
        stack.asset("Track-x.mp3", ext="mp3", title="Letting You"),
        # Untagged, numbered in its name: matched by the file name.
        stack.asset("04.Discipline.flac"),
    ]
    links.append(f"http://127.0.0.1:{stack.fh.port}/f/40/folder.jpg")
    async with stack.client() as c:
        pid = await create(c, "NIN - The Slip", links)
        p = await settle(c, pid)
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        assert p["import_state"] == "imported", review
        assert p["target"]["title"] == "Nine Inch Nails - The Slip (2008)"

    (cmd,) = [x for x in stack.lidarr.posted_commands if x["name"] == "ManualImport"]
    assert cmd["importMode"] == "move"
    by_path = {f["path"].rsplit("/", 1)[1]: f for f in cmd["files"]}
    assert set(by_path) == {"01.flac", "02.flac", "Track-x.mp3", "04.Discipline.flac"}
    tracks = {t["id"]: t for t in load_fixture("lidarr-track-list")}
    expected = (
        ("01.flac", "999,999"),
        ("02.flac", "1,000,000"),
        ("Track-x.mp3", "Letting You"),
        ("04.Discipline.flac", "Discipline"),
    )
    for name, title in expected:
        f = by_path[name]
        assert f["artistId"] == 1 and f["albumId"] == SLIP
        # The album's monitored release (51), not the one Lidarr's own matcher picked (48).
        assert f["albumReleaseId"] == 51 and f["disableReleaseSwitching"] is True
        (tid,) = f["trackIds"]
        assert tracks[tid]["title"] == title and tracks[tid]["mediumNumber"] == 1
        assert "languages" not in f  # nothing forced for music
    assert by_path["01.flac"]["quality"]["quality"]["name"] == "FLAC"

    files = {x["relative_path"]: x for x in review["files"]}
    assert files["01.flac"]["track_source"] == "tags"
    assert files["Track-x.mp3"]["track_source"] == "tags"
    assert files["04.Discipline.flac"]["track_source"] == "filename"
    assert all(x["state"] == "imported" for x in files.values() if not x["excluded"])
    assert files["01.flac"]["imported_path"].startswith("/data/music/Nine Inch Nails/")
    assert review["release"]["id"] == 51 and len(review["album_tracks"]) == 15
    assert review["language"] is None
    # Rejections are warnings: the explicit import won.
    assert any("Album match is not close enough" in r for r in files["01.flac"]["rejections"])
    assert not (stack.downloads / p["dir"]).exists() and review["cleaned"] is True
    assert stack.lidarr.search_commands() == []
    assert {h["eventType"] for h in stack.lidarr.history} == {"trackFileImported"}


async def test_unmatched_track_goes_to_review_then_imports(stack: Stack) -> None:
    """A file with no tags and no track number in its name stops at review; the user picks the track."""
    links = [
        stack.asset("01.flac", **slip_tags(1, "999,999")),
        stack.asset("Pista-desconocida.mp3", ext="mp3"),
    ]
    async with stack.client() as c:
        pid = await create(c, "NIN review", links)
        p = await settle(c, pid)
        assert p["import_state"] == "needs_review", p["import_summary"]
        assert any("no track match" in r for r in p["import_summary"]["reasons"])
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        (unknown,) = [f for f in review["files"] if f["relative_path"] == "Pista-desconocida.mp3"]
        assert unknown["tracks"] == [] and any("similar album" in r for r in unknown["rejections"])
        assert (await c.post(f"/api/v1/packages/{pid}/import")).status_code == 409

        # Two files on one track is a problem too.
        first = next(t for t in review["album_tracks"] if t["number"] == 1 and t["disc"] == 1)
        r = await c.patch(
            f"/api/v1/packages/{pid}/review",
            json={"files": [{"path": unknown["path"], "track_ids": [first["id"]]}]},
        )
        assert any("is assigned to" in x for x in r.json()["problems"]), r.json()
        # Episodes and languages don't apply to music.
        r = await c.patch(
            f"/api/v1/packages/{pid}/review", json={"files": [{"path": unknown["path"], "episode_ids": [1]}]}
        )
        assert r.status_code == 422
        r = await c.patch(
            f"/api/v1/packages/{pid}/review",
            json={"files": [{"path": unknown["path"], "track_ids": [999_999]}]},
        )
        assert r.status_code == 422

        discipline = next(t for t in review["album_tracks"] if t["title"] == "Discipline")
        r = await c.patch(
            f"/api/v1/packages/{pid}/review",
            json={
                "files": [{"path": unknown["path"], "track_ids": [discipline["id"]], "quality": "MP3-320"}]
            },
        )
        assert r.status_code == 200 and r.json()["problems"] == [], r.json()
        assert (await c.post(f"/api/v1/packages/{pid}/import")).status_code == 200
        p = await settle(c, pid, {"imported", "failed", "partial"})
        assert p["import_state"] == "imported"

    cmd = [x for x in stack.lidarr.posted_commands if x["name"] == "ManualImport"][-1]
    sent = {f["path"].rsplit("/", 1)[1]: f for f in cmd["files"]}
    assert sent["Pista-desconocida.mp3"]["trackIds"] == [discipline["id"]]
    assert sent["Pista-desconocida.mp3"]["quality"]["quality"]["name"] == "MP3-320"
    assert (
        stack.lidarr.tracks and next(t for t in stack.lidarr.tracks if t["id"] == discipline["id"])["hasFile"]
    )


async def test_tracks_with_a_file_need_the_replace_confirmation(stack: Stack) -> None:
    async with stack.client() as c:
        pid = await create(c, "first", [stack.asset("01.flac", **slip_tags(1, "999,999"))])
        assert (await settle(c, pid))["import_state"] == "imported"
        # The same track again: Lidarr would replace the file (verified: "trackFileDeleted", reason Upgrade).
        pid2 = await create(c, "again", [stack.asset("01b.flac", **slip_tags(1, "999,999"))])
        p = await settle(c, pid2)
        assert p["import_state"] == "needs_review"
        review = (await c.get(f"/api/v1/packages/{pid2}/review")).json()
        assert review["needs_replace_confirmation"] is True
        assert [t["title"] for t in review["existing_tracks"]] == ["999,999"]
        assert any("already have a file" in x for x in review["problems"])
        r = await c.post(f"/api/v1/packages/{pid2}/import", json={"replace_existing": True})
        assert r.status_code == 200, r.text
        assert (await settle(c, pid2, {"imported", "failed", "partial"}))["import_state"] == "imported"
    assert [h["eventType"] for h in stack.lidarr.history].count("trackFileImported") == 2


# --- targets: picker and add ---------------------------------------------------------------------------
async def test_album_targets_search_lookup_and_add_never_search(stack: Stack) -> None:
    async with stack.client() as c:
        r = await c.get("/api/v1/targets/lidarr/library", params={"q": "nine slip"})
        (item,) = r.json()["items"]
        assert item == {
            "app": "lidarr",
            "id": SLIP,
            "title": "The Slip",
            "year": 2008,
            "artist": "Nine Inch Nails",
            "artist_id": 1,
            "mb_album_id": SLIP_MBID,
            "mb_artist_id": "b7ffd2af-418f-4be2-bdd1-22f8b48613da",
            "album_type": "Album",
            "in_library": True,
            "monitored": item["monitored"],
            "tracks": 15,
            "track_files": 0,
            "has_file": False,
            "path": "/data/music/Nine Inch Nails",
            "poster": item["poster"],
        }
        found = (await c.get("/api/v1/targets/lidarr/lookup", params={"term": "nine inch nails"})).json()
        by = {i["mb_album_id"]: i for i in found["items"]}
        assert by[SLIP_MBID]["in_library"] and by[SLIP_MBID]["id"] == SLIP
        assert not by[SINGLES_MBID]["in_library"] and by[SINGLES_MBID]["id"] is None

        opts = (await c.get("/api/v1/targets/lidarr/options")).json()
        assert opts["languages"] == [] and opts["defaults"]["language"] is None
        assert [p["name"] for p in opts["metadata_profiles"]] == ["Standard", "None"]
        assert "FLAC" in [q["name"] for q in opts["qualities"]]

        again = (await c.post("/api/v1/targets/lidarr", json={"mb_album_id": SLIP_MBID})).json()
        assert again["added"] is False and again["item"]["id"] == SLIP
        r = await c.post(
            "/api/v1/targets/lidarr", json={"mb_album_id": SINGLES_MBID, "quality_profile": "Lossless"}
        )
        assert r.status_code == 201, r.text
        added = r.json()
        assert added["added"] is True and added["item"]["artist_id"] == 1
        assert (await c.post("/api/v1/targets/lidarr", json={})).status_code == 422

    (body,) = stack.lidarr.added
    assert body["addOptions"] == {"searchForNewAlbum": False}
    assert body["artist"]["addOptions"]["searchForMissingAlbums"] is False
    assert body["artist"]["addOptions"]["monitor"] == "none"
    assert body["artist"]["addOptions"]["albumsToMonitor"] == [SINGLES_MBID]
    assert stack.lidarr.search_commands() == []


async def test_add_album_of_a_new_artist_uses_defaults_and_never_searches(tmp_path: Path) -> None:
    lidarr = FakeArr("lidarr", secrets.token_hex(16), empty_library=True)
    settings = make_settings(tmp_path, lidarr_url="http://lidarr.test", lidarr_api_key=lidarr.api_key)
    svc = ArrService(settings, transport_factory=lambda app: lidarr.transport)
    got = await svc.add("lidarr", mb_album_id=SLIP_MBID, metadata_profile="None")
    assert got["added"] is True and got["item"]["title"] == "The Slip"
    (body,) = lidarr.added
    art = body["artist"]
    assert art["rootFolderPath"] == "/data/music" and art["qualityProfileId"] == 1
    assert art["metadataProfileId"] == 2 and art["monitorNewItems"] == "none"
    assert art["addOptions"]["searchForMissingAlbums"] is False
    # A second album of that artist: the artist's own root folder and profiles, no new artist.
    got = await svc.add("lidarr", mb_album_id=SINGLES_MBID, metadata_profile="Nope")
    assert got["added"] is True and len(lidarr.artists) == 1
    second = lidarr.added[1]["artist"]
    assert second["id"] == art_id(lidarr) and second["metadataProfileId"] == 2
    fresh = FakeArr("lidarr", secrets.token_hex(16), empty_library=True)
    svc2 = ArrService(
        make_settings(tmp_path, lidarr_url="http://lidarr.test", lidarr_api_key=fresh.api_key),
        transport_factory=lambda app: fresh.transport,
    )
    with pytest.raises(TargetError, match="metadata profile 'Nope' not found"):
        await svc2.add("lidarr", mb_album_id=SINGLES_MBID, metadata_profile="Nope")
    assert fresh.added == []
    with pytest.raises(TargetError, match="no album with MusicBrainz id"):
        await svc.add("lidarr", mb_album_id="00000000-0000-0000-0000-000000000000")


def art_id(fake: FakeArr) -> int:
    (aid,) = fake.artists
    return aid


async def test_fake_lidarr_refuses_an_add_that_would_search(tmp_path: Path) -> None:
    lidarr = FakeArr("lidarr", secrets.token_hex(16), empty_library=True)
    album = load_fixture("lidarr-album-lookup")[0]
    async with LidarrClient("lidarr", "http://lidarr.test", lidarr.api_key, transport=lidarr.transport) as c:
        with pytest.raises(client_mod.ArrError, match="searchForNewAlbum"):
            await c.post("/album", {**album, "addOptions": {"searchForNewAlbum": True}})


async def test_lidarr_client_is_readonly_in_selftest_mode() -> None:
    lidarr = FakeArr("lidarr", secrets.token_hex(16))
    async with LidarrClient(
        "lidarr", "http://lidarr.test", lidarr.api_key, readonly=True, transport=lidarr.transport
    ) as c:
        assert (await c.album(SLIP))["title"] == "The Slip"
        with pytest.raises(ReadOnlyViolation):
            await c.add_album(
                load_fixture("lidarr-album-lookup")[0],
                root_folder="/x",
                quality_profile_id=1,
                metadata_profile_id=1,
            )
        with pytest.raises(ReadOnlyViolation):
            await c.manual_import([])
    assert all(r.method == "GET" for r in lidarr.requests)


# --- our own track match ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "number", "disc", "title"),
    [
        ("01 - 999,999.flac", 1, None, "999,999"),
        ("04. Discipline.mp3", 4, None, "Discipline"),
        ("1-03 Letting You.flac", 3, 1, "Letting You"),
        ("2-03 - Head Down.flac", 3, 2, "Head Down"),
        ("Nine Inch Nails - The Slip - 05 - Echoplex.flac", 5, None, "Echoplex"),
        ("Track 07.mp3", 7, None, None),
        ("Pista 08.mp3", 8, None, None),
    ],
)
def test_parse_track_name(name: str, number: int, disc: int | None, title: str | None) -> None:
    got = parse_track_name(name)
    assert got is not None and (got.number, got.disc, got.title) == (number, disc, title)


def test_parse_track_name_without_a_number() -> None:
    assert parse_track_name("Pista Desconocida.mp3") is None


def test_match_track_by_title_then_number() -> None:
    tracks = load_fixture("lidarr-track-list")
    # Title wins, accents and punctuation folded; "1,000,000" exists on disc 1 and as a live version.
    assert match_track(TrackGuess("tags", title="1.000.000"), tracks)["id"] == 580  # type: ignore[index]
    # Number on disc 1 by default; disc 2 when given.
    assert match_track(TrackGuess("filename", number=4), tracks)["title"] == "Discipline"  # type: ignore[index]
    assert match_track(TrackGuess("filename", number=4, disc=2), tracks)["title"].startswith("Echoplex")  # type: ignore[index]
    assert match_track(TrackGuess("filename", title="Nope", number=99), tracks) is None


def test_read_track_tags(tmp_path: Path) -> None:
    f = tagged(tmp_path / "a.flac", title="Letting You", tracknumber="3/10", discnumber="1")
    assert read_track_tags(str(f)) == TrackGuess("tags", title="Letting You", number=3, disc=1)
    m = tagged(tmp_path / "b.mp3", ext="mp3", tracknumber="7")
    assert read_track_tags(str(m)) == TrackGuess("tags", title=None, number=7, disc=None)
    assert read_track_tags(str(tagged(tmp_path / "c.flac"))) is None  # no tags
    (tmp_path / "broken.flac").write_bytes(b"not audio")
    assert read_track_tags(str(tmp_path / "broken.flac")) is None
    assert is_audio("x.FLAC") and not is_audio("x.mkv")
