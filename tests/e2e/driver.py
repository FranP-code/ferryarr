"""CI e2e driver: works through the public API of a running stack (tests/e2e/compose.yml).

1. /healthz is 200 (ferryarr runs as 1000:1000 + group 10000 with an empty /config bind mount).
2. /api/system reports the expected commit.
3. The link grabber resolves a multi-file package (with and without Range / Content-Disposition).
4. The package starts; mid-download the ferryarr container is killed (SIGKILL) and started again.
5. The queue continues: Range resumes where the server supports it, a restart from zero where it doesn't.
6. Final files and sizes are checked inside the container (sha256 against the generator).
7. M2: a package whose files come through the fake MediaFire (a folder) and the fake Google Drive (a file
   behind the large-file confirm step) holds a password-protected multi-part RAR5. The link grabber shows
   the folder expansion and the hosts; after the download the archive is extracted with the password from
   the global list, the archives are deleted, and the payload is checked inside the container.

Usage: python -m tests.e2e.driver (env: E2E_URL, FAKEHOST_PUBLIC, COMPOSE, EXPECT_COMMIT).
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any

import httpx

from ferryarr.selftest import archive_test_password
from tests.fakehost.server import content

E2E_URL = os.environ.get("E2E_URL", "http://127.0.0.1:28484").rstrip("/")
FAKEHOST_PUBLIC = os.environ.get("FAKEHOST_PUBLIC", "http://127.0.0.1:28080").rstrip("/")
FAKEHOST_INTERNAL = "http://fakehost:8080"
COMPOSE = shlex.split(os.environ.get("COMPOSE", "docker compose -f tests/e2e/compose.yml"))
EXPECT_COMMIT = os.environ.get("EXPECT_COMMIT", "")

MB = 1_000_000
# name, size, query: two Range-capable files (one named by Content-Disposition), one without Range.
FILES = [
    ("Pelicula.2024.LATINO.1080p.part1.rar", 12 * MB, "rate=1500000"),
    ("cd-source.bin", 8 * MB, "rate=1500000&cd=1&cd_name=Pel%C3%ADcula.2024.LATINO.1080p.part2.rar"),
    ("Pelicula.2024.LATINO.1080p.part3.rar", 10 * MB, "rate=1500000&range=0"),
]
EXPECTED_NAMES = [
    "Pelicula.2024.LATINO.1080p.part1.rar",
    "Película.2024.LATINO.1080p.part2.rar",
    "Pelicula.2024.LATINO.1080p.part3.rar",
]


def log(msg: str) -> None:
    print(f"[e2e {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def compose(*args: str, check: bool = True, capture: bool = False) -> str:
    res = subprocess.run([*COMPOSE, *args], check=check, capture_output=capture, text=True)
    return res.stdout if capture else ""


def wait(pred: Callable[[], Any], timeout: float, what: str, interval: float = 0.5) -> Any:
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


def healthy(client: httpx.Client) -> bool:
    return client.get("/healthz").status_code == 200


def main() -> int:
    client = httpx.Client(base_url=E2E_URL, timeout=20)
    fake = httpx.Client(base_url=FAKEHOST_PUBLIC, timeout=10)
    fake.post("/reset")

    log("1. /healthz")
    wait(lambda: healthy(client), 90, "/healthz 200")
    assert client.get("/healthz").json() == {"status": "ok"}

    log("2. /api/system")
    system = client.get("/api/system").json()
    log(f"   version={system['version']} commit={system['commit']} tools={system['tools']}")
    if EXPECT_COMMIT:
        assert system["commit"] == EXPECT_COMMIT, (system["commit"], EXPECT_COMMIT)
    assert all(system["tools"][t] for t in ("megadl", "7z", "unrar", "yt_dlp")), system["tools"]

    log("3. link grabber")
    urls = [f"{FAKEHOST_INTERNAL}/f/{size}/{name}?{q}" for name, size, q in FILES]
    anchor = f'<a href="{urls[1]}">parte 2</a>'
    text = f"Pelicula (Latino):\n- [parte 1]({urls[0]})\n- {anchor}\n{urls[2]}.\n{urls[0]}"
    resolved = client.post("/api/v1/linkgrabber/resolve", json={"text": text}).json()
    assert resolved["urls"] == urls, resolved["urls"]
    names = [link["files"][0]["name"] for link in resolved["links"]]
    assert names == EXPECTED_NAMES, names
    assert [link["files"][0]["size"] for link in resolved["links"]] == [s for _, s, _ in FILES]
    assert [link["files"][0]["supports_range"] for link in resolved["links"]] == [True, True, False]

    log("4. start the package, kill ferryarr mid-download")
    pkg = client.post("/api/v1/packages", json={"name": "Pelicula 2024 Latino", "links": urls}).json()
    pid = pkg["id"]

    def progressed() -> dict[str, Any] | None:
        p = client.get(f"/api/v1/packages/{pid}").json()
        files = p["files"]
        active = [f for f in files if f["state"] == "downloading"]
        if len(files) == 3 and len(active) == 3 and all(f["bytes_done"] >= 2 * MB for f in active):
            return p
        return None

    before = wait(progressed, 60, "three files past 2 MB")
    log("   before kill: " + ", ".join(f"{f['name']}={f['bytes_done']}" for f in before["files"]))
    time.sleep(2.5)  # let bytes_done get persisted at least once
    compose("kill", "-s", "SIGKILL", "ferryarr")
    compose("start", "ferryarr")
    wait(lambda: healthy(client), 90, "/healthz after restart")
    log("   restarted")

    log("5. the queue continues")

    def finished() -> dict[str, Any] | None:
        p = client.get(f"/api/v1/packages/{pid}").json()
        return p if p["status"] in ("done", "failed") else None

    final = wait(finished, 180, "package done", interval=1)
    assert final["status"] == "done", json.dumps(final, indent=1)
    by_name = {f["name"]: f for f in final["files"]}
    assert sorted(by_name) == sorted(EXPECTED_NAMES)
    stats = fake.get("/stats").json()
    ranges = stats["ranges"]
    resumed = [path for path, rs in ranges.items() if any(not r.startswith("bytes=0-") for r in rs)]
    log(f"   range requests after restart: {ranges}")
    assert any("part1" in p or "cd-source" in p for p in resumed), "no Range resume after the restart"
    no_range = by_name["Pelicula.2024.LATINO.1080p.part3.rar"]
    log(f"   no-range file range_restarts={no_range['range_restarts']}")
    assert no_range["range_restarts"] >= 1, "the server without Range should have forced a restart from zero"
    # ferryarr asked for a Range, the server ignored it (200), ferryarr restarted that file from zero:
    # the content check below proves the result isn't the old .part with a full body appended.

    log("6. final files and sizes inside the container")
    folder = f"/data/downloads/ferryarr/{final['dir']}"
    script = (
        "import hashlib,json,os,sys;d=sys.argv[1];"
        "print(json.dumps({n:[os.path.getsize(os.path.join(d,n)),"
        "hashlib.sha256(open(os.path.join(d,n),'rb').read()).hexdigest()] for n in sorted(os.listdir(d))}))"
    )
    out = compose("exec", "-T", "ferryarr", "python", "-c", script, folder, capture=True)
    on_disk = json.loads(out)
    assert sorted(on_disk) == sorted(EXPECTED_NAMES), on_disk  # no .part left behind
    for (src, size, _q), name in zip(FILES, EXPECTED_NAMES, strict=True):
        got_size, got_hash = on_disk[name]
        assert got_size == size, (name, got_size, size)
        assert got_hash == hashlib.sha256(content(src, 0, size)).hexdigest(), f"{name}: content differs"
    perms = compose(
        "exec", "-T", "ferryarr", "stat", "-c", "%u:%g %a", f"{folder}/{EXPECTED_NAMES[0]}", capture=True
    )
    log(f"   owner/mode: {perms.strip()}")
    assert perms.split()[0].startswith("1000:"), perms
    assert perms.split()[1] == "664", perms  # UMASK=002

    hosts_flow(client, fake)

    log("e2e driver: all checks passed")
    return 0


# --- 7. M2: MediaFire + Google Drive + password-protected multi-part archive --------------------------------
ARCHIVE_PASSWORD = archive_test_password()  # the test archives' password (tests/fixtures/archives)
MF_FOLDER = "mfE2Efolder01"
MF_KEYS = {"mfE2Epart0001": "multi5.part1.rar", "mfE2Epart0002": "multi5.part2.rar"}
GD_FILE = "gdE2Epart3-confirm"
PAYLOAD = {"Pelicula.2024.LATINO.1080p.mkv": 150_000, "Extras/Featurette.mkv": 40_000, "readme.txt": 22}


def payload_sha256(name: str, size: int) -> str:
    seed = hashlib.sha256(name.encode()).digest()
    out = bytearray()
    i = 0
    while len(out) < size:
        out += hashlib.sha256(seed + i.to_bytes(8, "big")).digest()
        i += 1
    return hashlib.sha256(bytes(out[:size])).hexdigest()


def hosts_flow(client: httpx.Client, fake: httpx.Client) -> None:
    log("7. MediaFire folder + Google Drive confirm file -> password-protected multi-part RAR5")
    decoy = secrets.token_hex(6)  # a wrong password, tried before the right one
    fake.post(
        "/_catalog/mediafire",
        json={
            "files": {k: {"name": n, "asset": n} for k, n in MF_KEYS.items()},
            "folders": {MF_FOLDER: {"name": "Pelicula 2024 LATINO", "files": list(MF_KEYS), "folders": []}},
        },
    ).raise_for_status()
    fake.post(
        "/_catalog/gdrive",
        json={"files": {GD_FILE: {"name": "multi5.part3.rar", "asset": "multi5.part3.rar", "confirm": True}}},
    ).raise_for_status()
    # The global password list (wrong guesses first) and a decoy package password.
    r = client.patch("/api/v1/settings", json={"archive_passwords": [decoy, ARCHIVE_PASSWORD]})
    r.raise_for_status()

    hosts = {h["name"]: h for h in client.get("/api/v1/hosts").json()["items"]}
    assert hosts["mediafire"]["capabilities"]["folders"] and hosts["gdrive"]["capabilities"]["folders"]

    links = [
        f"https://www.mediafire.com/folder/{MF_FOLDER}/Pelicula",
        f"https://drive.google.com/file/d/{GD_FILE}/view?usp=sharing",
    ]
    text = "Pelicula 2024 (Latino) parte 1 y 2: " + links[0] + "\nparte 3: " + links[1]
    resolved = client.post("/api/v1/linkgrabber/resolve", json={"text": text}).json()
    by_plugin = {link["plugin"]: link for link in resolved["links"]}
    assert set(by_plugin) == {"mediafire", "gdrive"}, resolved
    mf, gd = by_plugin["mediafire"], by_plugin["gdrive"]
    assert mf["folder"] is True and [f["name"] for f in mf["files"]] == [
        "multi5.part1.rar",
        "multi5.part2.rar",
    ]
    assert mf["host_label"] == "MediaFire" and gd["host_label"] == "Google Drive"
    assert [f["name"] for f in gd["files"]] == ["multi5.part3.rar"]
    assert all(f["online"] for link in resolved["links"] for f in link["files"]), resolved
    log(f"   link grabber: {resolved['counts']}")

    pkg = client.post(
        "/api/v1/packages",
        json={
            "name": "Pelicula 2024 LATINO (hosts)",
            "links": links,
            "options": {"passwords": [decoy]},
        },
    ).json()
    pid = pkg["id"]

    def extracted() -> dict[str, Any] | None:
        p = client.get(f"/api/v1/packages/{pid}").json()
        if p["status"] == "failed" or p["post_state"] not in ("none", "pending", "extracting"):
            return p
        return None

    final = wait(extracted, 120, "hosts package downloaded and extracted", interval=1)
    assert final["status"] == "done", json.dumps(final, indent=1)
    assert final["post_state"] == "extracted", json.dumps(final["post_detail"], indent=1)
    assert sorted(f["plugin"] for f in final["files"]) == ["gdrive", "mediafire", "mediafire"]
    (arch,) = final["post_detail"]["archives"]
    assert arch["name"] == "multi5.part1.rar" and arch["password_used"] is True, arch
    log(f"   extracted: {arch['detail']}")

    folder = f"/data/downloads/ferryarr/{final['dir']}"
    script = (
        "import hashlib,json,os,sys;d=sys.argv[1];out={}\n"
        "for r,_,fs in os.walk(d):\n"
        " for n in fs:\n"
        "  p=os.path.join(r,n);out[os.path.relpath(p,d)]=[os.path.getsize(p),"
        "hashlib.sha256(open(p,'rb').read()).hexdigest()]\n"
        "print(json.dumps(out))"
    )
    on_disk = json.loads(compose("exec", "-T", "ferryarr", "python", "-c", script, folder, capture=True))
    assert sorted(on_disk) == sorted(PAYLOAD), on_disk  # archives deleted, payload in place
    for rel, size in PAYLOAD.items():
        got_size, got_hash = on_disk[rel]
        assert got_size == size, (rel, got_size)
        if rel.endswith(".mkv"):
            assert got_hash == payload_sha256(rel.rsplit("/", 1)[-1], size), f"{rel}: content differs"
    stats = fake.get("/stats").json()
    confirm_hits = [k for k in stats["gets"] if "/gdrive/" in k and "uuid=" in k]
    assert confirm_hits, "the Google Drive download should have gone through the confirm form"
    log("   hosts flow: ok")


if __name__ == "__main__":
    sys.exit(main())
