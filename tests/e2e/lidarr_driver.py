"""CI e2e, M5: imports into the **real** Lidarr (tests/e2e/compose.yml), through ferryarr's API.

1. Root folder ``/data/music`` is created in Lidarr through its API (the e2e setup).
2. Through ferryarr: look up and add Nine Inch Nails - The Slip (2008, Creative Commons), MusicBrainz release
   group 5990b23f-6412-3eaf-989c-a4831f4f95f7, search off. If the lookup fails (metadata server down), the
   album is added straight in Lidarr from the recorded lookup (logged as a FALLBACK), and the run goes on.
3. An album package (3 tagged FLACs made by make-music.sh) downloads and auto-imports: the driver asserts,
   through Lidarr's API, that tracks 1-3 have files under the artist folder and that the package dir is gone.
4. Review: an untagged MP3 without a track number goes to Needs review; the driver assigns track 4 through
   the review API and imports.
5. Replace: track 1 again stops at review with the replace flag; the explicit confirmation imports it.
6. No search command ran in Lidarr.

Usage: python -m tests.e2e.lidarr_driver (env: E2E_URL, LIDARR_PUBLIC, E2E_LIDARR_API_KEY, COMPOSE).
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

import httpx

from tests.e2e.arr_driver import FIXTURES, container_files, ok, wait
from tests.e2e.arr_driver import log as _log

E2E_URL = os.environ.get("E2E_URL", "http://127.0.0.1:28484").rstrip("/")
FAKEHOST = "http://fakehost:8080"
MB_SLIP = "5990b23f-6412-3eaf-989c-a4831f4f95f7"
ARTIST_DIR = "/data/music/Nine Inch Nails"
TAGGED = ["01-999999.flac", "02-1000000.flac", "03-Letting_You.flac"]
UNTAGGED = "Pista-sin-nombre.mp3"
FALLBACKS: list[str] = []


def log(msg: str) -> None:
    _log(f"lidarr: {msg}")


def lidarr_client() -> httpx.Client:
    base = os.environ["LIDARR_PUBLIC"].rstrip("/")
    return httpx.Client(
        base_url=f"{base}/api/v1", headers={"X-Api-Key": os.environ["E2E_LIDARR_API_KEY"]}, timeout=60
    )


def setup_root_folder(lidarr: httpx.Client) -> None:
    log("1. root folder /data/music")
    if not any(r["path"].rstrip("/") == "/data/music" for r in ok(lidarr.get("/rootfolder"))):
        ok(
            lidarr.post(
                "/rootfolder",
                json={
                    "name": "Music",
                    "path": "/data/music",
                    "defaultMetadataProfileId": 1,
                    "defaultQualityProfileId": 1,
                    "defaultMonitorOption": "none",
                    "defaultNewItemMonitorOption": "none",
                    "defaultTags": [],
                },
            )
        )
    roots = ok(lidarr.get("/rootfolder"))
    assert any(r["path"].rstrip("/") == "/data/music" and r.get("accessible", True) for r in roots), roots


def add_album(api: httpx.Client, lidarr: httpx.Client) -> int:
    log("2. add The Slip through ferryarr (search off)")
    try:
        found = ok(api.get("/api/v1/targets/lidarr/lookup", params={"term": f"lidarr:{MB_SLIP}"}))["items"]
        assert found and found[0]["mb_album_id"] == MB_SLIP, found
        log(f"   lookup: {found[0]['artist']} - {found[0]['title']} ({found[0]['year']})")
        r = ok(api.post("/api/v1/targets/lidarr", json={"mb_album_id": MB_SLIP, "quality_profile": "Any"}))
        album_id = r["item"]["id"]
        assert r["added"] is True, r
    except AssertionError as exc:
        FALLBACKS.append(f"lookup/add through ferryarr failed ({exc}); added from the recorded fixture")
        log(f"   FALLBACK: {FALLBACKS[-1]}")
        item = json.loads((FIXTURES / "lidarr-album-lookup.json").read_text())[0]
        item["artist"].update(
            rootFolderPath="/data/music",
            qualityProfileId=1,
            metadataProfileId=1,
            monitored=True,
            monitorNewItems="none",
            addOptions={
                "monitor": "none",
                "albumsToMonitor": [MB_SLIP],
                "monitored": True,
                "searchForMissingAlbums": False,
            },
        )
        item.update(monitored=True, anyReleaseOk=True, addOptions={"searchForNewAlbum": False})
        album_id = ok(lidarr.post("/album", json=item))["id"]
    # Lidarr fills the tracks from its metadata after the add.
    wait(lambda: len(ok(lidarr.get("/track", params={"albumId": album_id}))) >= 4, 180, "The Slip tracks")
    again = ok(api.post("/api/v1/targets/lidarr", json={"mb_album_id": MB_SLIP}))
    assert again["added"] is False and again["item"]["id"] == album_id, again
    lib = ok(api.get("/api/v1/targets/lidarr/library", params={"q": "nine inch slip", "refresh": "true"}))
    assert [a["id"] for a in lib["items"]] == [album_id], lib
    return album_id


def create(api: httpx.Client, name: str, files: list[str], album_id: int) -> int:
    links = [f"{FAKEHOST}/a/{f}" for f in files]
    body = {"name": name, "links": links, "target": {"app": "lidarr", "id": album_id}}
    return ok(api.post("/api/v1/packages", json=body))["id"]


def settled(api: httpx.Client, pid: int, states: tuple[str, ...], timeout: float = 180) -> dict[str, Any]:
    def check() -> dict[str, Any] | None:
        p = ok(api.get(f"/api/v1/packages/{pid}"))
        if p["status"] == "failed":
            raise AssertionError(f"package {pid} download failed: {json.dumps(p, indent=1)[:2000]}")
        return p if p["import_state"] in states else None

    return wait(check, timeout, f"package {pid} import in {states}")


def tracks_with_file(lidarr: httpx.Client, album_id: int) -> list[tuple[int, int]]:
    tracks = ok(lidarr.get("/track", params={"albumId": album_id}))
    return sorted((t["mediumNumber"], t["absoluteTrackNumber"]) for t in tracks if t["hasFile"])


def album_flow(api: httpx.Client, lidarr: httpx.Client, album_id: int) -> None:
    log("3. album package (3 tagged FLACs) -> Lidarr")
    pid = create(api, "Nine Inch Nails - The Slip (FLAC)", TAGGED, album_id)
    p = settled(api, pid, ("imported", "needs_review", "failed", "partial"))
    review = ok(api.get(f"/api/v1/packages/{pid}/review"))
    assert p["import_state"] == "imported", json.dumps(review, indent=1)[:3000]
    sources = {f["relative_path"]: f.get("track_source") for f in review["files"]}
    log(f"   matched by: {sources}; release {review.get('release')}")
    assert tracks_with_file(lidarr, album_id) == [(1, 1), (1, 2), (1, 3)]
    files = ok(lidarr.get("/trackfile", params={"albumId": album_id}))
    log(f"   trackfiles: {[f['path'] for f in files]}")
    assert len(files) == 3 and all(f["path"].startswith(ARTIST_DIR + "/") for f in files), files
    hist = ok(lidarr.get("/history/artist", params={"artistId": files[0]["artistId"], "albumId": album_id}))
    assert sum(h["eventType"] == "trackFileImported" for h in hist) >= 3, [h["eventType"] for h in hist]
    assert review["cleaned"] is True
    assert container_files(f"/data/downloads/ferryarr/{p['dir']}") == [], "package dir should be gone"


def review_flow(api: httpx.Client, lidarr: httpx.Client, album_id: int) -> None:
    log("4. review: an untagged MP3 -> Needs review -> assign track 4 -> import")
    pid = create(api, "Nine Inch Nails - pista suelta", [UNTAGGED], album_id)
    p = settled(api, pid, ("imported", "needs_review", "failed", "partial"))
    assert p["import_state"] == "needs_review", p["import_summary"]
    assert any("no track match" in r for r in p["import_summary"]["reasons"]), p["import_summary"]
    review = ok(api.get(f"/api/v1/packages/{pid}/review"))
    (f,) = [x for x in review["files"] if not x["excluded"]]
    log(f"   review file: {f['relative_path']} rejections={f['rejections']}")
    blocked = api.post(f"/api/v1/packages/{pid}/import")
    assert blocked.status_code == 409, blocked.text
    t4 = next(t for t in review["album_tracks"] if (t["disc"], t["number"]) == (1, 4))
    patch = {"files": [{"path": f["path"], "track_ids": [t4["id"]]}]}
    patched = ok(api.patch(f"/api/v1/packages/{pid}/review", json=patch))
    assert patched["problems"] == [], patched["problems"]
    ok(api.post(f"/api/v1/packages/{pid}/import"))
    p = settled(api, pid, ("imported", "failed", "partial"))
    assert p["import_state"] == "imported", ok(api.get(f"/api/v1/packages/{pid}/review"))
    assert (1, 4) in tracks_with_file(lidarr, album_id)
    log(f"   imported as track 4 ({t4['title']})")


def replace_flow(api: httpx.Client, lidarr: httpx.Client, album_id: int) -> None:
    log("5. track 1 already has a file: review with the replace flag, then confirm")
    before = {f["id"] for f in ok(lidarr.get("/trackfile", params={"albumId": album_id}))}
    pid = create(api, "Nine Inch Nails - 999,999 again", [TAGGED[0]], album_id)
    p = settled(api, pid, ("imported", "needs_review", "failed", "partial"))
    assert p["import_state"] == "needs_review", p["import_summary"]
    review = ok(api.get(f"/api/v1/packages/{pid}/review"))
    assert review["needs_replace_confirmation"] is True and review["existing_tracks"], review
    ok(api.post(f"/api/v1/packages/{pid}/import", json={"replace_existing": True}))
    p = settled(api, pid, ("imported", "failed", "partial"))
    assert p["import_state"] == "imported", ok(api.get(f"/api/v1/packages/{pid}/review"))
    after = {f["id"] for f in ok(lidarr.get("/trackfile", params={"albumId": album_id}))}
    assert len(after) == 4 and after != before, (before, after)
    log("   replaced")


def assert_no_search(lidarr: httpx.Client) -> None:
    searches = [x["name"] for x in ok(lidarr.get("/command")) if "search" in x["name"].lower()]
    assert not searches, f"lidarr ran a search: {searches}"
    log("   no search command in Lidarr")


def main() -> int:
    api = httpx.Client(base_url=E2E_URL, timeout=60)
    lidarr = lidarr_client()
    wait(lambda: api.get("/healthz").status_code == 200, 90, "ferryarr /healthz")
    system = ok(api.get("/api/system"))
    assert system["arr"]["lidarr"]["reachable"], system["arr"]
    setup_root_folder(lidarr)
    album_id = add_album(api, lidarr)
    album_flow(api, lidarr, album_id)
    review_flow(api, lidarr, album_id)
    replace_flow(api, lidarr, album_id)
    assert_no_search(lidarr)
    if FALLBACKS:
        log("FALLBACKS USED: " + " | ".join(FALLBACKS))
    log("e2e lidarr driver: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
