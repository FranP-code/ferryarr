"""The CI e2e hosts flow in-process: fake MediaFire + Google Drive -> password-protected multi-part RAR5.

Same steps as ``tests/e2e/driver.py`` step 7, against the app (ASGI) and the stdlib fake host with its
emulators. The CI e2e job runs the real image against the same fake host.
"""

from __future__ import annotations

import hashlib
import json
import secrets

import httpx

from tests.conftest import FakeHost, app_client, make_settings, wait_for
from tests.e2e.driver import ARCHIVE_PASSWORD, GD_FILE, MF_FOLDER, MF_KEYS, PAYLOAD, payload_sha256
from tests.test_archives import needs_rar5


@needs_rar5
async def test_mediafire_and_gdrive_package_with_password_protected_multipart(fh: FakeHost, tmp_path) -> None:
    base = f"http://127.0.0.1:{fh.port}"
    decoy = secrets.token_hex(6)  # a wrong password, tried before the right one
    async with httpx.AsyncClient(base_url=base) as fake:
        r = await fake.post(
            "/_catalog/mediafire",
            json={
                "files": {k: {"name": n, "asset": n} for k, n in MF_KEYS.items()},
                "folders": {MF_FOLDER: {"name": "Pelicula", "files": list(MF_KEYS), "folders": []}},
            },
        )
        r.raise_for_status()
        r = await fake.post(
            "/_catalog/gdrive",
            json={
                "files": {GD_FILE: {"name": "multi5.part3.rar", "asset": "multi5.part3.rar", "confirm": True}}
            },
        )
        r.raise_for_status()

    settings = make_settings(
        tmp_path, host_base_urls={"mediafire": f"{base}/mediafire", "gdrive": f"{base}/gdrive"}
    )
    links = [
        f"https://www.mediafire.com/folder/{MF_FOLDER}/Pelicula",
        f"https://drive.google.com/file/d/{GD_FILE}/view?usp=sharing",
    ]
    async with app_client(settings) as c:
        assert (
            await c.patch("/api/v1/settings", json={"archive_passwords": [decoy, ARCHIVE_PASSWORD]})
        ).is_success
        res = (await c.post("/api/v1/linkgrabber/resolve", json={"text": "\n".join(links)})).json()
        by_plugin = {link["plugin"]: link for link in res["links"]}
        assert by_plugin["mediafire"]["folder"] is True
        assert [f["name"] for f in by_plugin["mediafire"]["files"]] == [
            "multi5.part1.rar",
            "multi5.part2.rar",
        ]
        assert [f["name"] for f in by_plugin["gdrive"]["files"]] == ["multi5.part3.rar"]
        assert res["counts"] == {"links": 2, "files": 3, "online": 3, "offline": 0, "failed_links": 0}

        r = await c.post(
            "/api/v1/packages",
            json={"name": "hosts", "links": links, "options": {"passwords": [decoy]}},
        )
        pid = r.json()["id"]

        async def extracted() -> dict | None:
            p = (await c.get(f"/api/v1/packages/{pid}")).json()
            if p["status"] == "failed" or p["post_state"] not in ("none", "pending", "extracting"):
                return p
            return None

        final = await wait_for(extracted, timeout=40, what="hosts package extracted")
        assert final["status"] == "done", json.dumps(final, indent=1)
        assert final["post_state"] == "extracted", final["post_detail"]
        assert sorted(f["plugin"] for f in final["files"]) == ["gdrive", "mediafire", "mediafire"]
        (arch,) = final["post_detail"]["archives"]
        assert arch["password_used"] is True

    folder = settings.download_dir / final["dir"]
    on_disk = sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())
    assert on_disk == sorted(PAYLOAD)
    movie = "Pelicula.2024.LATINO.1080p.mkv"
    assert hashlib.sha256((folder / movie).read_bytes()).hexdigest() == payload_sha256(movie, PAYLOAD[movie])
    stats = fh.stats.as_dict()
    assert any("/gdrive/" in k and "uuid=" in k for k in stats["gets"]), "confirm form was followed"
