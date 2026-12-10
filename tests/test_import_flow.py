"""M3 end to end in-process: a package with a target downloads from the fake host, then imports into the
fake *arr (recorded Radarr 6.4 / Sonarr 4.0 shapes), through the API."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from ferryarr.arr import client as client_mod
from ferryarr.arr import importer as importer_mod
from ferryarr.db.models import Event
from tests.conftest import FakeHost, app_client, make_settings, wait_for
from tests.fakearr import FakeArr
from tests.fakearr import load as load_fixture

MOVIE = "Big.Buck.Bunny.2008.1080p.WEB-DL.Latino.x264-FERRY.mkv"
EP1 = "Superman.1941.S01E01.The.Mad.Scientist.720p.WEB-DL.Latino.x264-FERRY.mkv"
EP2 = "Superman.1941.1x02.The.Mechanical.Monsters.720p.Latino.mkv"
CAP3 = "Superman Capitulo 3 Latino.mkv"
BONUS = "Superman bonus Latino.mkv"
SETTLED = {"imported", "needs_review", "failed", "partial"}


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_mod.ArrClient, "retry_delay", 0.0)
    monkeypatch.setattr(importer_mod, "CONFIRM_INTERVAL", 0.01)
    real_wait = client_mod.ArrClient.wait_command

    async def fast_wait(self, command_id, *, timeout=600.0, interval=1.0):  # type: ignore[no-untyped-def]
        return await real_wait(self, command_id, timeout=timeout, interval=0.01)

    monkeypatch.setattr(client_mod.ArrClient, "wait_command", fast_wait)


class Stack:
    def __init__(self, tmp_path: Path, fh: FakeHost) -> None:
        self.tmp = tmp_path
        self.fh = fh
        self.data = tmp_path / "data"
        self.downloads = self.data / "downloads" / "ferryarr"
        # The *arr sees /data; ferryarr's local view is <tmp>/data (ARR_PATH_MAP translates).
        self.radarr = FakeArr("radarr", secrets.token_hex(16), path_map=("/data", str(self.data)))
        self.sonarr = FakeArr("sonarr", secrets.token_hex(16), path_map=("/data", str(self.data)))

    def settings(self, **kw: Any) -> Any:
        return make_settings(
            self.tmp,
            download_dir=self.downloads,
            arr_path_map=f"{self.data}:/data",
            radarr_url="http://radarr.test",
            radarr_api_key=self.radarr.api_key,
            sonarr_url="http://sonarr.test",
            sonarr_api_key=self.sonarr.api_key,
            **kw,
        )

    def url(self, name: str, size: int = 60_000) -> str:
        from urllib.parse import quote

        return self.fh.url(size, quote(name))

    @asynccontextmanager
    async def client(self, **kw: Any) -> AsyncIterator[httpx.AsyncClient]:
        s = self.settings(**kw)
        async with app_client(s) as c:
            fakes = {"radarr": self.radarr, "sonarr": self.sonarr}
            c.app.state.ferryarr.engine.arr._transport_factory = lambda app: fakes[app].transport  # type: ignore[attr-defined]
            yield c


@pytest.fixture
def stack(tmp_path: Path, fh: FakeHost, monkeypatch: pytest.MonkeyPatch) -> Stack:
    for var in [v for v in __import__("os").environ if v.startswith("FERRYARR_")]:
        monkeypatch.delenv(var)
    return Stack(tmp_path, fh)


async def settle(c: httpx.AsyncClient, pid: int, states: set[str] = SETTLED, timeout: float = 30) -> dict:
    async def check() -> dict | None:
        p = (await c.get(f"/api/v1/packages/{pid}")).json()
        return p if p["import_state"] in states else None

    return await wait_for(check, timeout=timeout, what=f"package {pid} import in {states}")


async def create(c: httpx.AsyncClient, name: str, links: list[str], target: dict | None, **opts: Any) -> int:
    body: dict[str, Any] = {"name": name, "links": links, "options": opts}
    if target:
        body["target"] = target
    r = await c.post("/api/v1/packages", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


# --- the happy paths ----------------------------------------------------------------------------------
async def test_movie_package_auto_imports_with_forced_language(stack: Stack) -> None:
    async with stack.client() as c:
        sample = "Big.Buck.Bunny.2008.1080p.Sample.mkv"
        pid = await create(
            c,
            "Big Buck Bunny",
            [stack.url(MOVIE, 200_000), stack.url(sample, 5_000), stack.url("readme.txt", 10)],
            {"app": "radarr", "id": 1},
        )
        p = await settle(c, pid)
        assert p["import_state"] == "imported", p["import_summary"]
        assert p["target"] == {
            "app": "radarr",
            "id": 1,
            "title": "Big Buck Bunny (2008)",
            "poster": None,  # the recorded library has no images
            "year": 2008,
        }
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()

    # The ManualImport command: move, the forced language by its Radarr id (37), the movie, only the video.
    (cmd,) = [x for x in stack.radarr.posted_commands if x["name"] == "ManualImport"]
    assert cmd["importMode"] == "move"
    (f,) = cmd["files"]
    assert f["path"] == f"/data/downloads/ferryarr/{p['dir']}/{MOVIE}"
    assert f["movieId"] == 1 and f["languages"] == [{"id": 37, "name": "Spanish (Latino)"}]
    assert f["quality"]["quality"]["name"] == "WEBDL-720p"
    # Confirmed through the *arr: the movie file exists, with the language, in the movie folder.
    (record,) = stack.radarr.files.values()
    assert record["languages"] == [{"id": 37, "name": "Spanish (Latino)"}]
    assert record["path"].startswith("/data/movies/Big Buck Bunny (2008)/")
    by = {x["relative_path"]: x for x in review["files"]}
    assert by[MOVIE]["state"] == "imported" and by[MOVIE]["imported_path"] == record["path"]
    assert by[sample]["excluded"] and "sample" in by[sample]["exclude_reason"]
    assert "readme.txt" not in by  # the *arr lists videos only
    assert by[MOVIE]["rejections"] == ["Sample"]  # shown as a warning, the explicit import wins
    # The package dir is gone; no search was ever triggered.
    assert not (stack.downloads / p["dir"]).exists() and review["cleaned"] is True
    assert stack.radarr.search_commands() == []
    # Per-file result recorded on the downloaded file, and in the history.
    movie_file = next(x for x in p["files"] if x["name"] == MOVIE)
    assert movie_file["import_state"] == "imported"


async def test_series_package_matches_episodes_and_imports(stack: Stack) -> None:
    async with stack.client() as c:
        pid = await create(
            c,
            "Superman",
            [stack.url(EP1), stack.url(EP2)],
            {"app": "sonarr", "id": 1},
            language="Spanish (Latino)",
        )
        p = await settle(c, pid)
        assert p["import_state"] == "imported", p["import_summary"]
        history = (await c.get(f"/api/v1/history?package_id={pid}")).json()["items"]
    (cmd,) = stack.sonarr.posted_commands
    by = {f["path"].rsplit("/", 1)[1]: f for f in cmd["files"]}
    eps = {e["id"]: (e["seasonNumber"], e["episodeNumber"]) for e in stack.sonarr.episodes}
    assert [eps[i] for i in by[EP1]["episodeIds"]] == [(1, 1)]
    assert [eps[i] for i in by[EP2]["episodeIds"]] == [(1, 2)]
    assert all(f["languages"] == [{"id": 34, "name": "Spanish (Latino)"}] for f in cmd["files"])  # Sonarr: 34
    assert all(f["seriesId"] == 1 for f in cmd["files"])
    imported = sorted(f["relativePath"] for f in stack.sonarr.files.values())
    assert imported == [f"Season 1/{EP2}", f"Season 1/{EP1}"]
    assert not (stack.downloads / p["dir"]).exists()
    done = next(e for e in history if e["kind"] == "package.import.imported")
    assert "2 file(s) imported into sonarr: Superman (1941)" in done["message"]
    assert {f["state"] for f in done["data"]["files"]} == {"imported"}


async def test_our_own_parse_fills_in_episodes_the_arr_missed(stack: Stack) -> None:
    """The *arr parses "Capitulo 3" and "- 04 -" as Unknown Series: our parse matches them (absolute)."""
    async with stack.client() as c:
        pid = await create(
            c,
            "Superman caps",
            [stack.url(CAP3), stack.url("Superman - 04 - Latino.mkv")],
            {"app": "sonarr", "id": 1},
        )
        p = await settle(c, pid)
        assert p["import_state"] == "imported", p["import_summary"]
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
    by = {f["relative_path"]: f for f in review["files"]}
    assert by[CAP3]["episode_source"] == "Capitulo N" and by[CAP3]["rejections"] == ["Unknown Series"]
    assert [(e["season"], e["episode"]) for e in by[CAP3]["episodes"]] == [(1, 3)]
    assert by["Superman - 04 - Latino.mkv"]["episode_source"] == "absolute"


# --- review ---------------------------------------------------------------------------------------------
async def test_unmatched_episode_goes_to_review_then_imports(stack: Stack) -> None:
    async with stack.client() as c:
        pid = await create(
            c, "Superman review", [stack.url(EP1), stack.url(BONUS)], {"app": "sonarr", "id": 1}
        )
        p = await settle(c, pid)
        assert p["import_state"] == "needs_review"
        assert p["import_summary"]["reasons"] == [f"{BONUS}: no episode match"]
        assert stack.sonarr.posted_commands == []  # partial match: nothing imported automatically

        queue = (await c.get("/api/v1/review")).json()["items"]
        assert [x["id"] for x in queue] == [pid]
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        by = {f["relative_path"]: f for f in review["files"]}
        assert by[BONUS]["episodes"] == [] and by[BONUS]["rejections"] == ["Unknown Series"]
        assert by[EP1]["episode_source"] == "arr" and by[EP1]["quality_name"] == "WEBDL-720p"
        assert by[BONUS]["size"] == 60_000 and by[BONUS]["languages"][0]["name"] == "Spanish (Latino)"
        assert review["problems"] == [f"{BONUS}: no episode match"]

        # Import is refused while a file has no episode.
        r = await c.post(f"/api/v1/packages/{pid}/import")
        assert r.status_code == 409 and "no episode match" in r.json()["detail"]

        # Set the episode (S01E05) and a quality, then import.
        ep5 = next(e for e in review["series_episodes"] if (e["season"], e["episode"]) == (1, 5))
        r = await c.patch(
            f"/api/v1/packages/{pid}/review",
            json={
                "files": [{"path": by[BONUS]["path"], "episode_ids": [ep5["id"]], "quality": "WEBDL-1080p"}]
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["problems"] == []
        r = await c.post(f"/api/v1/packages/{pid}/import")
        assert r.status_code == 200, r.text
        p = await settle(c, pid, {"imported", "failed", "partial"})
        assert p["import_state"] == "imported", p["import_summary"]
    (cmd,) = stack.sonarr.posted_commands
    bonus = next(f for f in cmd["files"] if f["path"].endswith(BONUS))
    assert bonus["episodeIds"] == [ep5["id"]] and bonus["quality"]["quality"]["name"] == "WEBDL-1080p"
    assert any(f["relativePath"] == f"Season 1/{BONUS}" for f in stack.sonarr.files.values())


async def test_review_exclude_language_and_auto_import_off(stack: Stack) -> None:
    async with stack.client() as c:
        pid = await create(
            c,
            "Superman manual",
            [stack.url(EP1), stack.url(EP2)],
            {"app": "sonarr", "id": 1},
            auto_import=False,
        )
        p = await settle(c, pid)
        assert p["import_state"] == "needs_review" and p["import_summary"]["reasons"] == [
            "auto-import is off"
        ]
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        ep2 = next(f for f in review["files"] if f["relative_path"] == EP2)
        ep1 = next(f for f in review["files"] if f["relative_path"] == EP1)
        r = await c.patch(
            f"/api/v1/packages/{pid}/review",
            json={
                "files": [
                    {"path": ep2["path"], "excluded": True},
                    {"path": ep1["path"], "language": "English"},
                ]
            },
        )
        assert r.status_code == 200, r.text
        bad = await c.patch(
            f"/api/v1/packages/{pid}/review", json={"files": [{"path": ep1["path"], "language": "Klingon"}]}
        )
        assert bad.status_code == 422 and "unknown language 'Klingon'" in bad.json()["detail"]
        assert (await c.post(f"/api/v1/packages/{pid}/import")).status_code == 200
        p = await settle(c, pid, {"imported", "failed", "partial"})
        assert p["import_state"] == "imported"
    (cmd,) = stack.sonarr.posted_commands
    (only,) = cmd["files"]
    assert only["path"].endswith(EP1) and only["languages"] == [{"id": 1, "name": "English"}]
    # The excluded file stays; the dir is still cleaned because everything included was imported.
    assert not (stack.downloads / p["dir"]).exists()


async def test_existing_movie_file_needs_explicit_replace(stack: Stack) -> None:
    stack.radarr.give_movie_file(1, quality="Bluray-1080p")
    async with stack.client() as c:
        pid = await create(c, "BBB again", [stack.url(MOVIE)], {"app": "radarr", "id": 1})
        p = await settle(c, pid)
        assert p["import_state"] == "needs_review"
        assert p["import_summary"]["needs_replace_confirmation"] is True
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        assert review["needs_replace_confirmation"] is True
        assert review["existing_file"]["quality"] == "Bluray-1080p"
        assert review["existing_file"]["languages"] == ["Spanish (Latino)"]
        assert "the movie already has a file: confirm the replacement" in review["problems"]
        assert "Not an upgrade for existing movie file." in review["files"][0]["rejections"]
        assert stack.radarr.posted_commands == []

        r = await c.post(f"/api/v1/packages/{pid}/import")
        assert r.status_code == 409 and "confirm the replacement" in r.json()["detail"]
        assert stack.radarr.posted_commands == []

        r = await c.post(f"/api/v1/packages/{pid}/import", json={"replace_existing": True})
        assert r.status_code == 200, r.text
        p = await settle(c, pid, {"imported", "failed", "partial"})
        assert p["import_state"] == "imported"
    (record,) = stack.radarr.files.values()  # the old file was replaced
    assert record["path"].endswith(MOVIE)


async def test_import_failure_is_recorded_per_file(stack: Stack) -> None:
    stack.sonarr.fail_import = "System.IO.IOException: disk full"
    async with stack.client() as c:
        pid = await create(c, "Superman fail", [stack.url(EP1)], {"app": "sonarr", "id": 1})
        p = await settle(c, pid)
        assert p["import_state"] == "failed"
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        assert review["command"]["status"] == "failed"
        (f,) = [x for x in review["files"] if not x["excluded"]]
        assert f["state"] == "failed" and "disk full" in f["error"]
        assert (stack.downloads / p["dir"] / EP1).exists()  # nothing deleted on failure
        # Retry from review after the *arr is fixed.
        stack.sonarr.fail_import = None
        assert (await c.post(f"/api/v1/packages/{pid}/import")).status_code == 200
        p = await settle(c, pid, {"imported", "partial"})
        assert p["import_state"] == "imported"


async def test_movie_file_that_appeared_after_review_needs_confirmation(stack: Stack) -> None:
    """Reviewed while the movie had no file; another import gave it one before Import: ask again."""
    async with stack.client() as c:
        pid = await create(c, "BBB later", [stack.url(MOVIE)], {"app": "radarr", "id": 1}, auto_import=False)
        p = await settle(c, pid)
        assert p["import_state"] == "needs_review"
        assert p["import_summary"]["needs_replace_confirmation"] is False
        stack.radarr.give_movie_file(1, quality="Bluray-1080p")
        assert (await c.post(f"/api/v1/packages/{pid}/import")).status_code == 200
        p = await settle(c, pid)
        assert p["import_state"] == "needs_review"
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        assert review["needs_replace_confirmation"] is True
        assert "the movie already has a file: confirm the replacement" in review["problems"]
        assert stack.radarr.posted_commands == []  # the other file was never put at risk
        r = await c.post(f"/api/v1/packages/{pid}/import", json={"replace_existing": True})
        assert r.status_code == 200
        p = await settle(c, pid, {"imported", "failed", "partial"})
        assert p["import_state"] == "imported"


async def test_partial_retry_sends_only_what_is_left(stack: Stack) -> None:
    stack.sonarr.skip_import = {EP2}
    async with stack.client() as c:
        links = [stack.url(EP1), stack.url(EP2)]
        pid = await create(c, "Superman partial", links, {"app": "sonarr", "id": 1})
        p = await settle(c, pid)
        assert p["import_state"] == "partial", p["import_summary"]
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        by = {f["relative_path"]: f for f in review["files"]}
        assert by[EP1]["state"] == "imported" and by[EP2]["state"] == "failed" and by[EP2]["error"]
        assert (stack.downloads / p["dir"]).exists()  # not cleaned: something is left

        stack.sonarr.skip_import = set()
        assert (await c.post(f"/api/v1/packages/{pid}/import")).status_code == 200
        p = await settle(c, pid, {"imported", "failed", "partial"})
        assert p["import_state"] == "imported", p["import_summary"]
        assert p["import_summary"]["error"] is None
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        assert all("error" not in f for f in review["files"] if not f["excluded"])
    first, retry = [x for x in stack.sonarr.posted_commands if x["name"] == "ManualImport"]
    assert len(first["files"]) == 2
    assert [f["path"].rsplit("/", 1)[1] for f in retry["files"]] == [EP2]  # EP1 was moved already


async def test_command_id_is_stored_before_waiting(stack: Stack) -> None:
    """While the *arr runs the command, the package already knows its id (a restart would confirm it)."""
    stack.sonarr.hold_commands = True
    async with stack.client() as c:
        st = c.app.state.ferryarr  # type: ignore[attr-defined]
        pid = await create(c, "Superman held", [stack.url(EP1)], {"app": "sonarr", "id": 1})
        await settle(c, pid, {"importing"})

        def stored() -> dict | None:
            from ferryarr.db.models import Package

            with st.sessions() as s:
                cmd = (s.get(Package, pid).import_detail or {}).get("command") or {}
            return cmd if cmd.get("id") else None

        cmd = await wait_for(stored, what="command id stored")
        assert cmd["id"] in stack.sonarr.commands and stack.sonarr.commands[cmd["id"]]["status"] == "started"
        stack.sonarr.hold_commands = False
        p = await settle(c, pid)
        assert p["import_state"] == "imported"
    assert len(stack.sonarr.posted_commands) == 1


async def test_command_that_timed_out_is_confirmed_not_resent(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Polling gave up while the *arr still ran the command. Import again: that command is checked, not a
    second one sent with paths the first one may have moved."""
    monkeypatch.setattr(importer_mod, "COMMAND_TIMEOUT", 0.05)
    stack.sonarr.hold_commands = True
    async with stack.client() as c:
        pid = await create(c, "Superman slow", [stack.url(EP1)], {"app": "sonarr", "id": 1})
        p = await settle(c, pid)
        assert p["import_state"] == "failed" and "still started" in p["import_summary"]["error"]
        stack.sonarr.hold_commands = False
        monkeypatch.setattr(importer_mod, "COMMAND_TIMEOUT", 30.0)
        r = await c.post(f"/api/v1/packages/{pid}/import")
        assert r.status_code == 200, r.text
        p = await settle(c, pid, {"imported", "failed", "partial"})
        assert p["import_state"] == "imported", p["import_summary"]
    assert len(stack.sonarr.posted_commands) == 1


async def test_target_change_is_refused_while_importing_without_stopping_it(stack: Stack) -> None:
    stack.radarr.hold_commands = True
    async with stack.client() as c:
        pid = await create(c, "BBB busy", [stack.url(MOVIE)], {"app": "radarr", "id": 1})
        await settle(c, pid, {"importing"})
        r = await c.put(f"/api/v1/packages/{pid}/target", json={"app": None})
        assert r.status_code == 409 and "importing" in r.json()["detail"]
        stack.radarr.hold_commands = False
        p = await settle(c, pid)
        assert p["import_state"] == "imported"  # the import kept going
        assert p["target"]["id"] == 1


async def test_rescan_supersedes_a_queued_import(stack: Stack) -> None:
    async with stack.client() as c:
        st = c.app.state.ferryarr  # type: ignore[attr-defined]
        pid = await create(c, "BBB rescan", [stack.url(MOVIE)], {"app": "radarr", "id": 1}, auto_import=False)
        await settle(c, pid)
        # Hold the import lock so the import queued by POST /import can't run before the rescan.
        async with st.engine.imports._lock:
            assert (await c.post(f"/api/v1/packages/{pid}/import")).status_code == 200
            assert (await c.post(f"/api/v1/packages/{pid}/rescan")).status_code == 200
        p = await settle(c, pid)
        assert p["import_state"] == "needs_review"  # a fresh scan ended in review: the queued import is gone
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        assert review["files"] and review["command"] is None
    assert stack.radarr.posted_commands == []


async def test_review_save_is_refused_when_the_target_changed_meanwhile(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with stack.client() as c:
        st = c.app.state.ferryarr  # type: ignore[attr-defined]
        target = {"app": "sonarr", "id": 1}
        pid = await create(c, "Superman race", [stack.url(EP1)], target, auto_import=False)
        await settle(c, pid)
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        real_languages = client_mod.ArrClient.languages
        fired: list[bool] = []

        async def languages_then_retarget(self):  # type: ignore[no-untyped-def]
            out = await real_languages(self)
            if not fired:  # once: the scan for the new target reads languages too
                fired.append(True)
                await st.engine.imports.assign_target(pid, "radarr", 1)  # the target changes mid-save
            return out

        monkeypatch.setattr(client_mod.ArrClient, "languages", languages_then_retarget)
        r = await c.patch(
            f"/api/v1/packages/{pid}/review",
            json={"files": [{"path": review["files"][0]["path"], "language": "English"}]},
        )
        assert r.status_code == 409 and "changed while saving" in r.json()["detail"]
        p = (await c.get(f"/api/v1/packages/{pid}")).json()
        assert p["target"]["app"] == "radarr"


async def test_manual_edits_on_an_unlisted_video_survive_a_rescan(stack: Stack) -> None:
    # A "-other" suffix makes the *arr drop the file from its scan; the user includes it by hand.
    other = "Superman.1941.S01E04.Latino-other.mkv"
    async with stack.client() as c:
        pid = await create(c, "Superman other", [stack.url(other)], {"app": "sonarr", "id": 1})
        p = await settle(c, pid)
        assert p["import_state"] == "needs_review"
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        (f,) = review["files"]
        assert f["excluded"] and f["rejections"] == ["sonarr did not list this file"]
        ep4 = next(e for e in review["series_episodes"] if (e["season"], e["episode"]) == (1, 4))
        r = await c.patch(
            f"/api/v1/packages/{pid}/review",
            json={
                "files": [
                    {
                        "path": f["path"],
                        "excluded": False,
                        "episode_ids": [ep4["id"]],
                        "quality": "WEBDL-720p",
                    }
                ]
            },
        )
        assert r.status_code == 200 and r.json()["problems"] == []
        assert (await c.post(f"/api/v1/packages/{pid}/rescan")).status_code == 200
        await settle(c, pid)
        (f,) = (await c.get(f"/api/v1/packages/{pid}/review")).json()["files"]
        assert f["excluded"] is False and f["manual"] is True
        assert [e["id"] for e in f["episodes"]] == [ep4["id"]] and f["quality_name"] == "WEBDL-720p"


async def test_unknown_language_fails_with_a_clear_error(stack: Stack) -> None:
    async with stack.client() as c:
        pid = await create(
            c, "Superman klingon", [stack.url(EP1)], {"app": "sonarr", "id": 1}, language="Klingon"
        )
        p = await settle(c, pid)
        assert p["import_state"] == "failed"
        assert "unknown language 'Klingon'" in p["import_summary"]["error"]
        assert "Spanish (Latino)" in p["import_summary"]["error"]
    assert stack.sonarr.posted_commands == []


# --- targets --------------------------------------------------------------------------------------------
async def test_assign_target_after_download_then_import(stack: Stack) -> None:
    async with stack.client() as c:
        pid = await create(c, "No target yet", [stack.url(MOVIE)], None)

        async def downloaded() -> dict | None:
            p = (await c.get(f"/api/v1/packages/{pid}")).json()
            return p if p["status"] == "done" and p["post_state"] == "skipped" else None

        p = await wait_for(downloaded, what="download-only package done")
        assert p["import_state"] == "none" and p["target"] is None
        # Change the target twice: the last one wins.
        r = await c.put(f"/api/v1/packages/{pid}/target", json={"app": "sonarr", "id": 1})
        assert r.status_code == 200
        r = await c.put(f"/api/v1/packages/{pid}/target", json={"app": "radarr", "id": 1})
        assert r.json()["target"]["title"] == "Big Buck Bunny (2008)"
        p = await settle(c, pid)
        assert p["import_state"] == "imported"
        # Once imported the target is frozen.
        r = await c.put(f"/api/v1/packages/{pid}/target", json={"app": None})
        assert r.status_code == 409


async def test_target_endpoints_search_lookup_add(stack: Stack) -> None:
    stack.radarr = FakeArr(
        "radarr", stack.radarr.api_key, empty_library=True, path_map=("/data", str(stack.data))
    )
    stack.sonarr = FakeArr(
        "sonarr", stack.sonarr.api_key, empty_library=True, path_map=("/data", str(stack.data))
    )
    async with stack.client(default_quality_profile="HD-1080p") as c:
        assert (await c.get("/api/v1/targets/radarr/library")).json()["items"] == []
        found = (await c.get("/api/v1/targets/radarr/lookup", params={"term": "tmdb:10378"})).json()["items"]
        assert found[0]["title"] == "Big Buck Bunny" and found[0]["in_library"] is False
        opts = (await c.get("/api/v1/targets/sonarr/options")).json()
        assert opts["root_folders"] == [{"id": 1, "path": "/data/tv"}]
        assert "Spanish (Latino)" in [x["name"] for x in opts["languages"]]
        assert opts["defaults"]["language"] == "Spanish (Latino)"

        bad = await c.post("/api/v1/targets/radarr", json={"tmdb_id": 10378, "root_folder": "/nope"})
        assert bad.status_code == 422
        r = await c.post("/api/v1/targets/radarr", json={"tmdb_id": 10378})
        assert r.status_code == 201 and r.json()["added"] is True
        movie = r.json()["item"]
        r = await c.post("/api/v1/targets/sonarr", json={"tvdb_id": 102621, "root_folder": "/data/tv"})
        series = r.json()["item"]
        assert series["title"] == "Superman (1941)"
        lib = (await c.get("/api/v1/targets/radarr/library", params={"q": "bunny"})).json()["items"]
        assert [m["id"] for m in lib] == [movie["id"]]
        again = await c.post("/api/v1/targets/radarr", json={"tmdb_id": 10378, "root_folder": "/nope"})
        assert again.json()["added"] is False and again.json()["item"]["id"] == movie["id"]
        missing = await c.post(
            "/api/v1/packages", json={"links": [stack.url(MOVIE)], "target": {"app": "radarr", "id": 9999}}
        )
        assert missing.status_code == 404

    assert stack.radarr.added[0]["addOptions"] == {"searchForMovie": False, "monitor": "movieOnly"}
    assert stack.radarr.added[0]["qualityProfileId"] == 4  # the HD-1080p default
    sonarr_opts = stack.sonarr.added[0]["addOptions"]
    assert (
        sonarr_opts["searchForMissingEpisodes"] is False
        and sonarr_opts["searchForCutoffUnmetEpisodes"] is False
    )
    assert stack.radarr.search_commands() == [] and stack.sonarr.search_commands() == []


async def test_unconfigured_arr_is_a_clear_api_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in [v for v in __import__("os").environ if v.startswith("FERRYARR_")]:
        monkeypatch.delenv(var)
    async with app_client(make_settings(tmp_path)) as c:
        r = await c.get("/api/v1/targets/radarr/library")
        assert r.status_code == 409 and "radarr is not configured" in r.json()["detail"]
        r = await c.get("/api/v1/targets/lidarr/library")
        assert r.status_code == 409 and "lidarr is not configured" in r.json()["detail"]
        r = await c.get("/api/v1/targets/readarr/library")
        assert r.status_code == 422


async def test_restart_mid_import_confirms_instead_of_reimporting(stack: Stack) -> None:
    """A restart while the command runs: on start the import is re-checked through the *arr."""
    async with stack.client() as c:
        st = c.app.state.ferryarr  # type: ignore[attr-defined]
        pid = await create(
            c, "Superman restart", [stack.url(EP1)], {"app": "sonarr", "id": 1}, auto_import=False
        )
        await settle(c, pid)
        # Simulate an interrupted import: the command was posted and ran, ferryarr died before confirming.
        review = (await c.get(f"/api/v1/packages/{pid}/review")).json()
        files = importer_mod.command_files({**review, "app": "sonarr", "target_id": 1})
        async with st.engine.arr.client("sonarr") as arr:
            cmd = await arr.manual_import(files)
            await arr.wait_command(cmd["id"])
        from ferryarr.db.models import ImportState, Package

        with st.sessions.begin() as s:
            pkg = s.get(Package, pid)
            detail = dict(pkg.import_detail)
            detail["command"] = {"id": cmd["id"], "status": "started"}
            pkg.import_detail = detail
            pkg.import_state = ImportState.importing
    async with stack.client() as c:
        p = await settle(c, pid, {"imported", "failed", "partial"})
        assert p["import_state"] == "imported"
        with c.app.state.ferryarr.sessions() as s:  # type: ignore[attr-defined]
            kinds = [e.kind for e in s.scalars(select(Event).where(Event.package_id == pid))]
    assert len(stack.sonarr.posted_commands) == 1  # confirmed, not imported twice
    assert "package.import.imported" in kinds


# --- M4 API additions -----------------------------------------------------------------------------------
async def test_arr_connection_set_in_ui_is_used_and_never_returned(stack: Stack) -> None:
    from ferryarr.db.models import Setting

    # No *arr env settings: everything comes from the UI. The fake transport answers whatever the URL.
    s = make_settings(stack.tmp, download_dir=stack.downloads, arr_path_map=f"{stack.data}:/data")
    async with app_client(s) as c:
        st = c.app.state.ferryarr  # type: ignore[attr-defined]
        st.engine.arr._transport_factory = lambda app: stack.radarr.transport
        body = (await c.get("/api/v1/settings")).json()
        assert body["radarr_api_key"] == {"value": {"set": False}, "locked": False}
        assert body["radarr_url"] == {"value": "", "locked": False}
        assert (await c.get("/api/v1/targets/radarr/library")).status_code == 409

        r = await c.patch(
            "/api/v1/settings",
            json={"radarr_url": "http://127.0.0.1:9", "radarr_api_key": stack.radarr.api_key},
        )
        assert r.status_code == 200, r.text
        assert stack.radarr.api_key not in r.text
        assert r.json()["radarr_api_key"] == {"value": {"set": True}, "locked": False}
        assert r.json()["radarr_url"]["value"] == "http://127.0.0.1:9"
        with st.sessions() as db:
            row = db.get(Setting, "radarr_api_key")
            assert row is not None and row.value == stack.radarr.api_key  # the raw string
        lib = (await c.get("/api/v1/targets/radarr/library")).json()["items"]
        assert [m["title"] for m in lib] == ["Big Buck Bunny"]
        assert "radarr" in st.engine.arr._library
        system = (await c.get("/api/v1/system")).json()
        assert system["arr"]["radarr"]["configured"] is True
        for path in ("/api/v1/settings", "/api/v1/system", "/api/system"):
            assert stack.radarr.api_key not in (await c.get(path)).text, path

        # Clearing the key: unconfigured again, and the cached library is gone.
        r = await c.patch("/api/v1/settings", json={"radarr_api_key": ""})
        assert r.json()["radarr_api_key"]["value"] == {"set": False}
        assert st.engine.arr._library == {}
        assert (await c.get("/api/v1/targets/radarr/library")).status_code == 409
        assert (await c.patch("/api/v1/settings", json={"radarr_api_key": 12})).status_code == 422

    # Env wins and locks.
    async with stack.client() as c:
        body = (await c.get("/api/v1/settings")).json()
        assert body["radarr_api_key"] == {"value": {"set": True}, "locked": True}
        assert body["radarr_url"] == {"value": "http://radarr.test", "locked": True}
        assert (await c.patch("/api/v1/settings", json={"radarr_url": "http://x"})).status_code == 409


async def test_arr_test_endpoint(stack: Stack) -> None:
    lidarr = FakeArr("lidarr", secrets.token_hex(16))
    async with stack.client() as c:
        fakes = {"radarr": stack.radarr, "sonarr": stack.sonarr, "lidarr": lidarr}
        c.app.state.ferryarr.engine.arr._transport_factory = lambda app: fakes[app].transport  # type: ignore[attr-defined]

        r = await c.post("/api/v1/arr/radarr/test")
        assert r.status_code == 200
        version = load_fixture("radarr-system-status")["version"]
        assert r.json() == {"ok": True, "version": version, "error": None}

        wrong = secrets.token_hex(16)
        r = await c.post("/api/v1/arr/sonarr/test", json={"api_key": wrong})
        body = r.json()
        assert r.status_code == 200 and body["ok"] is False and body["version"] is None
        assert "401" in body["error"] and wrong not in r.text and stack.sonarr.api_key not in r.text
        # Empty fields fall back to the stored ones.
        assert (await c.post("/api/v1/arr/sonarr/test", json={"url": "", "api_key": ""})).json()["ok"] is True

        r = await c.post("/api/v1/arr/lidarr/test", json={})
        assert r.json() == {"ok": False, "version": None, "error": "not configured"}
        r = await c.post(
            "/api/v1/arr/lidarr/test", json={"url": "http://lidarr.test", "api_key": lidarr.api_key}
        )
        assert r.json()["ok"] is True and r.json()["error"] is None
        r = await c.post("/api/v1/arr/radarr/test", json={"url": "ftp://radarr.test"})
        assert r.json()["ok"] is False and "http" in r.json()["error"]
        assert (await c.post("/api/v1/arr/nope/test")).status_code == 404

    # Only GET system/status, through the right API version.
    assert [(q.method, q.url.path) for q in lidarr.requests] == [("GET", "/api/v1/system/status")]
    assert {(q.method, q.url.path) for q in stack.sonarr.requests} == {("GET", "/api/v3/system/status")}


async def test_per_app_defaults_and_qualities(stack: Stack) -> None:
    import json as _json

    stack.radarr = FakeArr(
        "radarr", stack.radarr.api_key, empty_library=True, path_map=("/data", str(stack.data))
    )
    async with stack.client(default_quality_profile="HD-1080p", default_root_folder="/nope") as c:
        r = await c.patch(
            "/api/v1/settings",
            json={
                "default_root_folders": {"radarr": "/data/movies"},
                "default_quality_profiles": {"radarr": "HD-720p"},
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["default_root_folders"] == {"value": {"radarr": "/data/movies"}, "locked": False}
        bad = await c.patch("/api/v1/settings", json={"default_root_folders": {"plex": "/x"}})
        assert bad.status_code == 422

        radarr = (await c.get("/api/v1/targets/radarr/options")).json()
        assert radarr["defaults"]["root_folder"] == "/data/movies"
        assert radarr["defaults"]["quality_profile"] == "HD-720p"
        sonarr = (await c.get("/api/v1/targets/sonarr/options")).json()
        assert sonarr["defaults"]["root_folder"] == "/nope"  # no per-app value: the global one
        assert sonarr["defaults"]["quality_profile"] == "HD-1080p"
        defs = _json.loads((Path(__file__).parent / "fixtures/arr/radarr-qualitydefinition.json").read_text())
        assert radarr["qualities"] == [{"id": d["quality"]["id"], "name": d["quality"]["name"]} for d in defs]
        assert radarr["qualities"][0] == {"id": 0, "name": "Unknown"}

        r = await c.post("/api/v1/targets/radarr", json={"tmdb_id": 10378})
        assert r.status_code == 201, r.text
    assert stack.radarr.added[0]["qualityProfileId"] == 3  # HD-720p, the per-app default
    assert stack.radarr.added[0]["rootFolderPath"] == "/data/movies"


async def test_package_target_keeps_poster_and_year(stack: Stack) -> None:
    poster = "https://image.tmdb.org/t/p/original/poster.jpg"
    stack.radarr.items[1]["images"] = [{"coverType": "poster", "remoteUrl": poster}]
    async with stack.client() as c:
        r = await c.post(
            "/api/v1/packages",
            json={"links": [stack.url(MOVIE)], "start": False, "target": {"app": "radarr", "id": 1}},
        )
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        assert r.json()["target"] == {
            "app": "radarr",
            "id": 1,
            "title": "Big Buck Bunny (2008)",
            "poster": poster,
            "year": 2008,
        }
        r = await c.put(f"/api/v1/packages/{pid}/target", json={"app": "sonarr", "id": 1})
        assert r.json()["target"] == {
            "app": "sonarr",
            "id": 1,
            "title": "Superman (1941)",
            "poster": None,
            "year": 1941,
        }
        listed = (await c.get("/api/v1/packages")).json()["items"][0]
        assert listed["target"]["year"] == 1941
        r = await c.put(f"/api/v1/packages/{pid}/target", json={"app": None})
        assert r.json()["target"] is None
        from ferryarr.db.models import Package

        with c.app.state.ferryarr.sessions() as s:  # type: ignore[attr-defined]
            pkg = s.get(Package, pid)
            assert pkg is not None and pkg.target_meta == {}


async def test_history_packages(stack: Stack) -> None:
    async with stack.client() as c:
        imported = await create(c, "Movie pkg", [stack.url(MOVIE)], {"app": "radarr", "id": 1})
        await settle(c, imported)
        review = await create(
            c, "Superman review", [stack.url(EP1), stack.url(BONUS)], {"app": "sonarr", "id": 1}
        )
        assert (await settle(c, review))["import_state"] == "needs_review"
        plain = await create(c, "Just a download", [stack.url("notes.bin", 1000)], None)
        failed = await create(c, "Broken", [stack.fh.url(10, "gone.bin", status="404")], None)

        async def finished() -> bool:
            ps = {p["id"]: p for p in (await c.get("/api/v1/packages")).json()["items"]}
            return ps[plain]["status"] == "done" and ps[failed]["status"] == "failed"

        await wait_for(finished, what="plain done and broken failed")

        r = await c.get("/api/v1/history/packages")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["counts"] == {"all": 3, "imported": 1, "downloaded": 1, "failed": 1}
        ids = [i["id"] for i in body["items"]]
        assert set(ids) == {imported, plain, failed} and review not in ids
        stamps = [(i["finished_at"], i["id"]) for i in body["items"]]
        assert stamps == sorted(stamps, reverse=True)

        (item,) = (await c.get("/api/v1/history/packages", params={"filter": "imported"})).json()["items"]
        assert item["id"] == imported and item["import_state"] == "imported"
        assert "files" not in item and "links" not in item
        assert item["file_count"] == 1 and item["imported_at"]
        assert item["target"]["title"] == "Big Buck Bunny (2008)"
        assert item["import_summary"]["imported"] == 1
        (f,) = item["import_files"]
        assert f["path"] == MOVIE and f["state"] == "imported" and f["error"] is None
        assert f["imported_path"].endswith(MOVIE)

        def ids_for(**params: str) -> Any:
            return c.get("/api/v1/history/packages", params=params)

        assert [i["id"] for i in (await ids_for(filter="downloaded")).json()["items"]] == [plain]
        failed_items = (await ids_for(filter="failed")).json()["items"]
        assert [i["id"] for i in failed_items] == [failed]
        assert failed_items[0]["imported_at"] is None and failed_items[0]["import_files"] == []
        # q matches the target title too, case-insensitively; counts ignore filter and q.
        r = await ids_for(q="BUCK bunny")
        assert [i["id"] for i in r.json()["items"]] == [imported]
        assert r.json()["counts"]["all"] == 3
        assert (await ids_for(q="just a")).json()["items"][0]["id"] == plain
        assert len((await c.get("/api/v1/history/packages", params={"limit": 1})).json()["items"]) == 1
        assert (await ids_for(filter="bogus")).status_code == 422
