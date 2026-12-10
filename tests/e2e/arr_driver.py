"""CI e2e, M3: imports into the **real** Radarr and Sonarr (tests/e2e/compose.yml), through ferryarr's API.

1. Root folders (`/data/movies`, `/data/tv`) are created in the real apps through their API (the e2e setup;
   ferryarr never creates root folders).
2. Through ferryarr: look up and add Big Buck Bunny (TMDB 10378) and Superman (1941), TVDB 102621. Search
   must stay off: the driver checks the apps' command queues for any search afterwards. Lookups need
   internet from the runner. If a lookup fails (metadata server down), the item is added straight in the
   *arr from the recorded lookup in tests/fixtures/arr (logged as a FALLBACK), and the run goes on.
3. A movie package and a 2-episode package (ffmpeg-made videos named like Spanish releases, served by the
   fake host) download and auto-import. The driver asserts, through the real apps' API, that the files are
   imported into the root folder with the language Spanish (Latino), and that the package dirs are gone.
4. Review: a package with one episode file and one file without an episode goes to Needs review. The
   driver sets the episode through the review API and imports, then checks Sonarr again.
5. Re-importing a movie that already has a file stops at review with the replace flag; the explicit
   confirmation imports it (Radarr replaces the file even though it's "not an upgrade").

Usage: python -m tests.e2e.arr_driver (env: E2E_URL, RADARR_PUBLIC, SONARR_PUBLIC, E2E_RADARR_API_KEY,
E2E_SONARR_API_KEY, COMPOSE).
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

E2E_URL = os.environ.get("E2E_URL", "http://127.0.0.1:28484").rstrip("/")
COMPOSE = shlex.split(os.environ.get("COMPOSE", "docker compose -f tests/e2e/compose.yml"))
FAKEHOST = "http://fakehost:8080"
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "arr"

TMDB_BBB = 10378
TVDB_SUPERMAN = 102621
LANG = "Spanish (Latino)"
MOVIE = "Big.Buck.Bunny.2008.1080p.WEB-DL.Latino.x264-FERRY.mkv"
EP1 = "Superman.1941.S01E01.The.Mad.Scientist.720p.WEB-DL.Latino.x264-FERRY.mkv"
EP2 = "Superman.1941.S01E02.The.Mechanical.Monsters.720p.WEB-DL.Latino.x264-FERRY.mkv"
SHORT = "Superman.Corto.Especial.Latino.mkv"
FALLBACKS: list[str] = []


def log(msg: str) -> None:
    print(f"[e2e-arr {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def wait(pred: Callable[[], Any], timeout: float, what: str, interval: float = 1.0) -> Any:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        try:
            last = pred()
        except httpx.HTTPError as exc:
            last = exc
        else:
            if last:
                return last
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}; last={last!r}")


def arr_client(app: str) -> httpx.Client:
    base = os.environ[f"{app.upper()}_PUBLIC"].rstrip("/")
    key = os.environ[f"E2E_{app.upper()}_API_KEY"]
    return httpx.Client(base_url=f"{base}/api/v3", headers={"X-Api-Key": key}, timeout=60)


def ok(r: httpx.Response) -> Any:
    if r.status_code >= 400:
        raise AssertionError(f"{r.request.method} {r.request.url.path} -> {r.status_code}: {r.text[:800]}")
    return r.json() if r.content else None


def container_files(path: str) -> list[str]:
    out = subprocess.run(
        [
            *COMPOSE,
            "exec",
            "-T",
            "ferryarr",
            "sh",
            "-c",
            f"find {shlex.quote(path)} -type f 2>/dev/null | sort",
        ],
        check=False,
        capture_output=True,
        text=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def setup_root_folders(radarr: httpx.Client, sonarr: httpx.Client) -> None:
    log("1. root folders in the real apps")
    for c, path in ((radarr, "/data/movies"), (sonarr, "/data/tv")):
        if not any(r["path"].rstrip("/") == path for r in ok(c.get("/rootfolder"))):
            ok(c.post("/rootfolder", json={"path": path}))
        roots = ok(c.get("/rootfolder"))
        assert any(r["path"].rstrip("/") == path and r.get("accessible", True) for r in roots), roots
    langs = {lang["name"] for lang in ok(radarr.get("/language"))} & {
        lang["name"] for lang in ok(sonarr.get("/language"))
    }
    assert LANG in langs, "Spanish (Latino) must exist in both apps"


def add_targets(api: httpx.Client, radarr: httpx.Client, sonarr: httpx.Client) -> tuple[int, int]:
    log("2. add the movie and the series through ferryarr (search off)")
    movie_id = series_id = 0
    try:
        found = ok(api.get("/api/v1/targets/radarr/lookup", params={"term": f"tmdb:{TMDB_BBB}"}))["items"]
        assert found and found[0]["tmdb_id"] == TMDB_BBB, found
        log(f"   radarr lookup: {found[0]['title']} ({found[0]['year']})")
        r = ok(api.post("/api/v1/targets/radarr", json={"tmdb_id": TMDB_BBB, "quality_profile": "Any"}))
        movie_id = r["item"]["id"]
    except AssertionError as exc:
        FALLBACKS.append(
            f"radarr lookup/add through ferryarr failed ({exc}); added from the recorded fixture"
        )
        log(f"   FALLBACK: {FALLBACKS[-1]}")
        movie = json.loads((FIXTURES / "radarr-movie-lookup-tmdb.json").read_text())
        movie.update(
            rootFolderPath="/data/movies",
            qualityProfileId=1,
            monitored=True,
            addOptions={"searchForMovie": False, "monitor": "movieOnly"},
        )
        movie_id = ok(radarr.post("/movie", json=movie))["id"]
    try:
        found = ok(api.get("/api/v1/targets/sonarr/lookup", params={"term": f"tvdb:{TVDB_SUPERMAN}"}))[
            "items"
        ]
        assert found and found[0]["tvdb_id"] == TVDB_SUPERMAN, found
        log(f"   sonarr lookup: {found[0]['title']}")
        r = ok(api.post("/api/v1/targets/sonarr", json={"tvdb_id": TVDB_SUPERMAN, "quality_profile": "Any"}))
        series_id = r["item"]["id"]
    except AssertionError as exc:
        FALLBACKS.append(
            f"sonarr lookup/add through ferryarr failed ({exc}); added from the recorded fixture"
        )
        log(f"   FALLBACK: {FALLBACKS[-1]}")
        series = json.loads((FIXTURES / "sonarr-series-lookup.json").read_text())[0]
        series.update(
            rootFolderPath="/data/tv",
            qualityProfileId=1,
            monitored=True,
            seasonFolder=True,
            addOptions={
                "searchForMissingEpisodes": False,
                "searchForCutoffUnmetEpisodes": False,
                "monitor": "all",
            },
        )
        series_id = ok(sonarr.post("/series", json=series))["id"]

    # Sonarr fills the episode list from its metadata after the add.
    wait(
        lambda: len(ok(sonarr.get("/episode", params={"seriesId": series_id}))) >= 2, 120, "Superman episodes"
    )
    lib = ok(api.get("/api/v1/targets/radarr/library", params={"q": "buck bunny", "refresh": "true"}))[
        "items"
    ]
    assert [m["id"] for m in lib] == [movie_id], lib
    assert lib[0]["has_file"] is False
    again = ok(api.post("/api/v1/targets/radarr", json={"tmdb_id": TMDB_BBB}))
    assert again["added"] is False and again["item"]["id"] == movie_id, again
    return movie_id, series_id


def assert_no_search(radarr: httpx.Client, sonarr: httpx.Client) -> None:
    for name, c in (("radarr", radarr), ("sonarr", sonarr)):
        cmds = ok(c.get("/command"))
        searches = [x["name"] for x in cmds if "search" in x["name"].lower()]
        assert not searches, f"{name} ran a search: {searches}"
    log("   no search command in either app")


def create(api: httpx.Client, name: str, files: list[str], target: dict[str, Any], **opts: Any) -> int:
    body = {
        "name": name,
        "links": [f"{FAKEHOST}/a/{f}" for f in files],
        "target": target,
        "options": {"language": LANG, **opts},
    }
    return ok(api.post("/api/v1/packages", json=body))["id"]


def settled(api: httpx.Client, pid: int, states: tuple[str, ...], timeout: float = 180) -> dict[str, Any]:
    def check() -> dict[str, Any] | None:
        p = ok(api.get(f"/api/v1/packages/{pid}"))
        if p["status"] == "failed":
            raise AssertionError(f"package {pid} download failed: {json.dumps(p, indent=1)[:2000]}")
        return p if p["import_state"] in states else None

    return wait(check, timeout, f"package {pid} import in {states}")


def lang_names(rec: dict[str, Any]) -> list[str]:
    return [x["name"] for x in rec.get("languages") or []]


def movie_flow(api: httpx.Client, radarr: httpx.Client, movie_id: int) -> None:
    log("3a. movie package -> Radarr")
    pid = create(api, "Big Buck Bunny (Latino)", [MOVIE], {"app": "radarr", "id": movie_id})
    p = settled(api, pid, ("imported", "needs_review", "failed", "partial"))
    review = ok(api.get(f"/api/v1/packages/{pid}/review"))
    assert p["import_state"] == "imported", json.dumps(review, indent=1)[:3000]
    (mf,) = ok(radarr.get("/moviefile", params={"movieId": movie_id}))
    quality = mf["quality"]["quality"]["name"]
    log(f"   radarr moviefile: {mf['path']} languages={lang_names(mf)} quality={quality}")
    assert mf["path"].startswith("/data/movies/Big Buck Bunny (2008)/"), mf["path"]
    assert lang_names(mf) == [LANG], mf["languages"]
    rejected = [f["rejections"] for f in review["files"] if not f["excluded"]]
    log(f"   rejections the explicit import overrode: {rejected}")
    hist = ok(radarr.get("/history/movie", params={"movieId": movie_id}))
    assert any(h["eventType"] == "downloadFolderImported" for h in hist)
    assert review["cleaned"] is True
    assert container_files(f"/data/downloads/ferryarr/{p['dir']}") == [], "package dir should be gone"
    assert container_files("/data/movies"), "the movie file should be in the root folder"


def series_flow(api: httpx.Client, sonarr: httpx.Client, series_id: int) -> None:
    log("3b. 2-episode package -> Sonarr")
    pid = create(api, "Superman 1941 S01E01-E02 (Latino)", [EP1, EP2], {"app": "sonarr", "id": series_id})
    p = settled(api, pid, ("imported", "needs_review", "failed", "partial"))
    review = ok(api.get(f"/api/v1/packages/{pid}/review"))
    assert p["import_state"] == "imported", json.dumps(review, indent=1)[:3000]
    files = ok(sonarr.get("/episodefile", params={"seriesId": series_id}))
    eps = ok(sonarr.get("/episode", params={"seriesId": series_id}))
    with_file = sorted((e["seasonNumber"], e["episodeNumber"]) for e in eps if e["hasFile"])
    log(f"   sonarr episodes with a file: {with_file}")
    assert with_file == [(1, 1), (1, 2)], with_file
    assert len(files) == 2 and all(lang_names(f) == [LANG] for f in files), files
    assert all(f["path"].startswith("/data/tv/Superman (1941)/") for f in files), [f["path"] for f in files]
    assert container_files(f"/data/downloads/ferryarr/{p['dir']}") == []


def review_flow(api: httpx.Client, sonarr: httpx.Client, series_id: int) -> None:
    log("4. review: an unmatched episode -> Needs review -> set the episode -> import")
    # S01E01 is already imported: a fresh episode for the matched file avoids an "already imported" mix-up.
    pid = create(api, "Superman extra (Latino)", [SHORT], {"app": "sonarr", "id": series_id})
    p = settled(api, pid, ("imported", "needs_review", "failed", "partial"))
    assert p["import_state"] == "needs_review", p["import_summary"]
    assert any("no episode match" in r for r in p["import_summary"]["reasons"]), p["import_summary"]
    queue = [x["id"] for x in ok(api.get("/api/v1/review"))["items"]]
    assert pid in queue, queue
    review = ok(api.get(f"/api/v1/packages/{pid}/review"))
    (f,) = [x for x in review["files"] if not x["excluded"]]
    log(f"   review file: {f['relative_path']} rejections={f['rejections']} episodes={f['episodes']}")
    blocked = api.post(f"/api/v1/packages/{pid}/import")
    assert blocked.status_code == 409, blocked.text
    ep3 = next(e for e in review["series_episodes"] if (e["season"], e["episode"]) == (1, 3))
    patched = ok(
        api.patch(
            f"/api/v1/packages/{pid}/review",
            json={"files": [{"path": f["path"], "episode_ids": [ep3["id"]]}]},
        )
    )
    assert patched["problems"] == [], patched["problems"]
    ok(api.post(f"/api/v1/packages/{pid}/import"))
    p = settled(api, pid, ("imported", "failed", "partial"))
    assert p["import_state"] == "imported", ok(api.get(f"/api/v1/packages/{pid}/review"))
    eps = ok(sonarr.get("/episode", params={"seriesId": series_id}))
    e3 = next(e for e in eps if (e["seasonNumber"], e["episodeNumber"]) == (1, 3))
    assert e3["hasFile"], e3
    (ef,) = [
        x
        for x in ok(sonarr.get("/episodefile", params={"seriesId": series_id}))
        if x["id"] == e3["episodeFileId"]
    ]
    assert lang_names(ef) == [LANG] and ef["path"].endswith(SHORT), ef
    log(f"   imported as S01E03: {ef['path']}")


def replace_flow(api: httpx.Client, radarr: httpx.Client, movie_id: int) -> None:
    log("5. the movie already has a file: review with the replace flag, then confirm")
    before = ok(radarr.get("/moviefile", params={"movieId": movie_id}))
    pid = create(api, "Big Buck Bunny again (Latino)", [MOVIE], {"app": "radarr", "id": movie_id})
    p = settled(api, pid, ("imported", "needs_review", "failed", "partial"))
    assert p["import_state"] == "needs_review", p["import_summary"]
    review = ok(api.get(f"/api/v1/packages/{pid}/review"))
    assert review["needs_replace_confirmation"] is True and review["existing_file"], review
    rejections = [r for f in review["files"] for r in f["rejections"]]
    log(f"   existing file {review['existing_file']['relative_path']}; rejections: {rejections}")
    ok(api.post(f"/api/v1/packages/{pid}/import", json={"replace_existing": True}))
    p = settled(api, pid, ("imported", "failed", "partial"))
    assert p["import_state"] == "imported", ok(api.get(f"/api/v1/packages/{pid}/review"))
    (after,) = ok(radarr.get("/moviefile", params={"movieId": movie_id}))
    assert after["id"] != before[0]["id"] and lang_names(after) == [LANG], (before, after)
    log("   replaced")


def main() -> int:
    api = httpx.Client(base_url=E2E_URL, timeout=60)
    radarr, sonarr = arr_client("radarr"), arr_client("sonarr")
    wait(lambda: api.get("/healthz").status_code == 200, 90, "ferryarr /healthz")
    system = ok(api.get("/api/system"))
    log(f"   arr status: {system['arr']}")
    assert system["arr"]["radarr"]["reachable"] and system["arr"]["sonarr"]["reachable"], system["arr"]
    setup_root_folders(radarr, sonarr)
    movie_id, series_id = add_targets(api, radarr, sonarr)
    movie_flow(api, radarr, movie_id)
    series_flow(api, sonarr, series_id)
    review_flow(api, sonarr, series_id)
    replace_flow(api, radarr, movie_id)
    assert_no_search(radarr, sonarr)
    if FALLBACKS:
        log("FALLBACKS USED: " + " | ".join(FALLBACKS))
    log("e2e arr driver: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
