"""MEGA plugin: link parsing, native resolve (recorded API fixtures), megatools download (fake on PATH)."""

from __future__ import annotations

import json
import os
import re
import secrets
import struct
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from sqlalchemy import select

from ferryarr.db.models import File, FileState, PackageStatus
from ferryarr.engine.core import file_view
from ferryarr.hosts.base import (
    AuthRequired,
    Offline,
    QuotaExceeded,
    RangeNotSupported,
    RemoteFile,
    TemporarilyUnavailable,
    Unsupported,
)
from ferryarr.hosts.mega import (
    MegaPlugin,
    b64url_encode,
    classify_output,
    decrypt_attrs,
    fold_key,
    parse_link,
    parse_progress,
)
from tests.conftest import EngineHarness, wait_for
from tests.hostfixtures import Fixture, Replay, load

FAKEBIN = Path(__file__).parent / "fakebin"
FILE_URL = "https://mega.nz/file/2wAmAbBA#g1HRR40jT7FiKqeol5_-cLNrF4uIbNiAa9Jp5jKs2WM"
FOLDER_URL = "https://mega.nz/folder/D1wjTIbB#vLzTnfKrN4IXpA7KO_dbpg"
FOLDER_FILES = {
    "MDCAT 2017.pdf": 2470010,
    "MDCAT 2017 Reconduct.pdf": 1458626,
    "MDCAT 2018.pdf": 1536975,
    "MDCAT Unit Wise (2011-16).pdf": 2895354,
    "Paper MDCaT 2019 .pdf": 8798043,
}
API = r"g\.api\.mega\.co\.nz/cs"


def api_body(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content)[0]


def plugin_with(replay: Replay, **kw: Any) -> MegaPlugin:
    return MegaPlugin(replay.ctx(**kw))


@pytest.fixture
def fake_mega(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put the fake megatools first on PATH; returns its state dir."""
    state = tmp_path / "fake-mega-state"
    monkeypatch.setenv("PATH", f"{FAKEBIN}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_MEGA_STATE", str(state))
    monkeypatch.delenv("FAKE_MEGA_PLAN", raising=False)
    return state


def runs(state: Path) -> int:
    f = state / "runs"
    return int(f.read_text()) if f.exists() else 0


# --- links --------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("url", "kind", "handle", "sub"),
    [
        (FILE_URL, "file", "2wAmAbBA", None),
        (FOLDER_URL, "folder", "D1wjTIbB", None),
        (FOLDER_URL + "/file/2xYiERYJ", "folder", "D1wjTIbB", ("file", "2xYiERYJ")),
        (FOLDER_URL + "/folder/m9I00RqY", "folder", "D1wjTIbB", ("folder", "m9I00RqY")),
        ("https://mega.nz/#!2wAmAbBA!g1HRR40jT7FiKqeol5_-cLNrF4uIbNiAa9Jp5jKs2WM", "file", "2wAmAbBA", None),
        ("https://mega.nz/#F!D1wjTIbB!vLzTnfKrN4IXpA7KO_dbpg", "folder", "D1wjTIbB", None),
        (
            "https://mega.co.nz/#!2wAmAbBA!g1HRR40jT7FiKqeol5_-cLNrF4uIbNiAa9Jp5jKs2WM",
            "file",
            "2wAmAbBA",
            None,
        ),
        (
            "https://www.mega.nz/file/2wAmAbBA#g1HRR40jT7FiKqeol5_-cLNrF4uIbNiAa9Jp5jKs2WM",
            "file",
            "2wAmAbBA",
            None,
        ),
        (
            "https://mega.nz/embed/2wAmAbBA#g1HRR40jT7FiKqeol5_-cLNrF4uIbNiAa9Jp5jKs2WM",
            "file",
            "2wAmAbBA",
            None,
        ),
        ("https://mega.nz/file/2wAmAbBA", "file", "2wAmAbBA", None),
    ],
)
def test_parse_link(url: str, kind: str, handle: str, sub: tuple[str, str] | None) -> None:
    link = parse_link(url)
    assert link is not None
    assert (link.kind, link.handle) == (kind, handle)
    if sub:
        assert (link.sub_kind, link.sub_handle) == sub


@pytest.mark.parametrize(
    "url",
    [
        "https://mega.nz/",
        "https://mega.nz/aff=xyz",
        "https://example.com/file/2wAmAbBA#abc",
        "https://notmega.nz/file/2wAmAbBA#abc",
        "ftp://mega.nz/file/2wAmAbBA#abc",
        "https://mega.nz/file/short#abc",
    ],
)
def test_does_not_match(url: str) -> None:
    assert parse_link(url) is None
    assert not MegaPlugin(Replay().ctx()).match(url)


async def test_link_without_key_is_unsupported() -> None:
    with pytest.raises(Unsupported, match="without a decryption key"):
        await plugin_with(Replay()).resolve("https://mega.nz/file/2wAmAbBA")


# --- resolve (recorded fixtures) ----------------------------------------------------------------------
async def test_resolve_file_from_recorded_api() -> None:
    replay = Replay([("POST", API, Fixture("mega", "file-g.json"))])
    (rf,) = await plugin_with(replay).resolve(FILE_URL)
    assert rf.name == "MDCAT 2017 Reconduct.pdf"
    assert rf.size == 1458626
    assert rf.rel_path == ""
    assert rf.handle["link"] == FILE_URL and rf.handle["node"] == "2wAmAbBA"
    assert api_body(replay.requests[0]) == {"a": "g", "p": "2wAmAbBA"}


async def test_resolve_legacy_file_link() -> None:
    replay = Replay([("POST", API, Fixture("mega", "file-g.json"))])
    (rf,) = await plugin_with(replay).resolve(
        "https://mega.nz/#!2wAmAbBA!g1HRR40jT7FiKqeol5_-cLNrF4uIbNiAa9Jp5jKs2WM"
    )
    assert rf.name == "MDCAT 2017 Reconduct.pdf"
    assert rf.url == FILE_URL  # normalised to the form megatools takes


async def test_resolve_folder_from_recorded_api() -> None:
    replay = Replay([("POST", API, Fixture("mega", "folder-f.json"))])
    files = await plugin_with(replay).resolve(FOLDER_URL)
    assert {f.name: f.size for f in files} == FOLDER_FILES
    assert (
        sum(f.size or 0 for f in files) == 17159008
    )  # docs/host-research.md said 17158008: the listed sizes sum to this
    assert all(f.rel_path == "" for f in files)  # relative to the shared folder, root name excluded
    by_name = {f.name: f for f in files}
    assert by_name["MDCAT 2018.pdf"].url == FOLDER_URL + "/file/2xYiERYJ"
    req = replay.requests[0]
    assert req.url.params["n"] == "D1wjTIbB"
    assert api_body(req) == {"a": "f", "c": 1, "r": 1, "ca": 1}


async def test_resolve_single_file_inside_folder_link() -> None:
    replay = Replay([("POST", API, Fixture("mega", "folder-f.json"))])
    (rf,) = await plugin_with(replay).resolve(FOLDER_URL + "/file/2xYiERYJ")
    assert (rf.name, rf.size) == ("MDCAT 2018.pdf", 1536975)


async def test_wrong_key_is_unsupported() -> None:
    bad = "https://mega.nz/file/2wAmAbBA#" + b64url_encode(secrets.token_bytes(32))
    replay = Replay([("POST", API, Fixture("mega", "file-g.json"))])
    with pytest.raises(Unsupported, match="invalid MEGA key"):
        await plugin_with(replay).resolve(bad)
    bad_folder = "https://mega.nz/folder/D1wjTIbB#" + b64url_encode(secrets.token_bytes(16))
    replay = Replay([("POST", API, Fixture("mega", "folder-f.json"))])
    with pytest.raises(Unsupported, match="invalid MEGA key"):
        await plugin_with(replay).resolve(bad_folder)


@pytest.mark.parametrize(
    ("fixture", "url"), [("file-enoent.json", FILE_URL), ("folder-enoent.json", FOLDER_URL)]
)
async def test_missing_is_offline(fixture: str, url: str) -> None:
    replay = Replay([("POST", API, Fixture("mega", fixture))])
    with pytest.raises(Offline):
        await plugin_with(replay).resolve(url)


@pytest.mark.parametrize(
    ("code", "error"),
    [
        (-17, QuotaExceeded),
        (-4, QuotaExceeded),
        (-3, TemporarilyUnavailable),
        (-6, TemporarilyUnavailable),
        (-16, Offline),
        (-11, Unsupported),
    ],
)
async def test_api_error_codes(code: int, error: type[Exception]) -> None:
    replay = Replay([("POST", API, lambda r: httpx.Response(200, json=[code], request=r))])
    with pytest.raises(error):
        await plugin_with(replay).resolve(FILE_URL)


async def test_api_base_url_override() -> None:
    replay = Replay([("POST", r"^http://fake\.test/mega/cs", Fixture("mega", "file-g.json"))])
    (rf,) = await plugin_with(replay, base_urls={"mega": "http://fake.test/mega/"}).resolve(FILE_URL)
    assert rf.size == 1458626


# --- synthetic nested folder (built with random keys at runtime) --------------------------------------
def _enc_attrs(attrs: dict[str, Any], key: bytes) -> str:
    raw = b"MEGA" + json.dumps(attrs).encode()
    raw += b"\0" * (-len(raw) % 16)
    e = Cipher(algorithms.AES(fold_key(key)), modes.CBC(b"\0" * 16)).encryptor()
    return b64url_encode(e.update(raw) + e.finalize())


def _wrap(master: bytes, key: bytes) -> str:
    e = Cipher(algorithms.AES(master), modes.ECB()).encryptor()  # noqa: S305 - MEGA's key wrapping
    return b64url_encode(e.update(key) + e.finalize())


def nested_listing() -> tuple[str, dict[str, Any]]:
    master = secrets.token_bytes(16)
    nodes: list[dict[str, Any]] = []

    def folder(h: str, parent: str, name: str) -> None:
        k = secrets.token_bytes(16)
        nodes.append(
            {"h": h, "p": parent, "t": 1, "a": _enc_attrs({"n": name}, k), "k": f"{h}:{_wrap(master, k)}"}
        )

    def file(h: str, parent: str, name: str, size: int) -> None:
        k = secrets.token_bytes(32)
        a = _enc_attrs({"n": name}, k)
        nodes.append({"h": h, "p": parent, "t": 0, "a": a, "k": f"RootAAAA:{_wrap(master, k)}", "s": size})

    folder("RootAAAA", "OwnerAAA", "Show S01")
    folder("SubBBBBB", "RootAAAA", "Extras")
    folder("DeepCCCC", "SubBBBBB", "Deep")
    file("FileAAAA", "RootAAAA", "Show.S01E01.mkv", 1000)
    file("FileBBBB", "SubBBBBB", "Making of.mkv", 200)
    file("FileCCCC", "DeepCCCC", "notes.txt", 7)
    # a node whose key belongs to someone else (not decryptable with the folder key) is skipped
    nodes.append(
        {"h": "ForeignA", "p": "RootAAAA", "t": 0, "a": "AAAA", "k": "Other000:" + b64url_encode(b"x" * 16)}
    )
    return b64url_encode(master), {"f": nodes}


async def test_folder_tree_keeps_relative_paths() -> None:
    key, listing = nested_listing()
    replay = Replay([("POST", API, lambda r: httpx.Response(200, json=[listing], request=r))])
    url = f"https://mega.nz/folder/RootAAAA#{key}"
    files = await plugin_with(replay).resolve(url)
    assert [(f.rel_path, f.name, f.size) for f in files] == [
        ("", "Show.S01E01.mkv", 1000),
        ("Extras", "Making of.mkv", 200),
        ("Extras/Deep", "notes.txt", 7),
    ]
    assert files[2].url == f"https://mega.nz/folder/RootAAAA#{key}/file/FileCCCC"
    # a subfolder link expands only that subtree, relative to the subfolder
    sub = await plugin_with(replay).resolve(f"{url}/folder/SubBBBBB")
    assert [(f.rel_path, f.name) for f in sub] == [("", "Making of.mkv"), ("Deep", "notes.txt")]


def test_decrypt_attrs_rejects_garbage() -> None:
    assert decrypt_attrs("", secrets.token_bytes(16)) is None
    assert decrypt_attrs("not-base64!!", secrets.token_bytes(16)) is None
    assert decrypt_attrs(_enc_attrs({"n": "x"}, k := secrets.token_bytes(32)), k) == {"n": "x"}


# --- megatools output ---------------------------------------------------------------------------------
def test_parse_progress_recorded_output() -> None:
    raw = load("mega", "megatools-progress.txt").decode()
    assert "\u00a0" in raw  # megatools puts a no-break space before units
    values = [v for line in re.split(r"[\r\n]", raw) if (v := parse_progress(line)) is not None]
    assert values == [0, 14480, 311320]
    assert parse_progress("Downloaded ECAT Past Paper 2012.pdf") is None
    assert parse_progress("F /t/a/MDCAT 2018.pdf") is None


@pytest.mark.parametrize(
    ("output", "error"),
    [
        (
            "ERROR: Download failed for 'https://mega.nz/file/x#y': Server returned 509 (over quota)",
            QuotaExceeded,
        ),
        (
            "ERROR: Download failed for 'u': API call 'g' failed: Server returned error EOVERQUOTA",
            QuotaExceeded,
        ),
        (
            "ERROR: Download failed for 'u': API call 'g' failed: Server returned error ETOOMANYCONNECTIONS",
            TemporarilyUnavailable,
        ),
        (
            "ERROR: Download failed for 'u': API call 'g' failed: Server returned error EAGAIN",
            TemporarilyUnavailable,
        ),
        ("WARNING: Skipping invalid Mega download link: https://mega.nz/file/x#y", Unsupported),
        ("ERROR: Download failed for 'u': Invalid key", Unsupported),
        ("ERROR: Can't login to mega.nz: API call 'us' failed: Server returned error ENOENT", Offline),
        ("ERROR: Can't open session: wrong password", AuthRequired),
    ],
)
def test_classify_output(output: str, error: type[Exception]) -> None:
    assert isinstance(classify_output(output, 1800.0), error)


def test_classify_recorded_enoent_and_hides_key() -> None:
    raw = load("mega", "megatools-enoent.txt").decode()
    exc = classify_output(raw, 1800.0)
    assert isinstance(exc, Offline)
    secret = "https://mega.nz/file/abcdefgh#" + b64url_encode(secrets.token_bytes(32))
    exc = classify_output(f"ERROR: Download failed for '{secret}': boom", 1800.0)
    assert secret not in str(exc)


def test_quota_default_wait_and_parsed_wait() -> None:
    exc = classify_output("ERROR: Server returned 509 (over quota)", 1800.0)
    assert isinstance(exc, QuotaExceeded) and exc.retry_after == 1800.0
    exc = classify_output("ERROR: bandwidth limit exceeded, retry in 1200 seconds", 1800.0)
    assert isinstance(exc, QuotaExceeded) and exc.retry_after == 1200.0


# --- download with the fake megatools -----------------------------------------------------------------
def _remote(size: int, name: str = "file.bin") -> RemoteFile:
    return RemoteFile(name=name, url=FILE_URL, size=size, handle={"node": "2wAmAbBA", "link": FILE_URL})


async def test_download_reports_progress_and_moves_file(
    fake_mega: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_MEGA_SIZE", "50000")
    dest = tmp_path / "pkg" / "file.bin.part"
    dest.parent.mkdir()
    seen: list[int] = []
    await MegaPlugin(Replay().ctx()).download(_remote(50000), dest, seen.append)
    assert dest.stat().st_size == 50000
    assert sum(seen) == 50000 and len(seen) >= 3
    assert sorted(p.name for p in dest.parent.iterdir()) == ["file.bin.part"]  # work dir cleaned
    argv = json.loads((fake_mega / "argv.jsonl").read_text().splitlines()[0])
    assert argv[0] == "dl" and argv[-1] == FILE_URL
    assert "--ignore-config-file" in argv and "--no-ask-password" in argv


async def test_megadl_fallback_when_megatools_missing(
    fake_mega: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    only = tmp_path / "bin"
    only.mkdir()
    (only / "megadl").symlink_to(FAKEBIN / "megatools")
    # Only the fake megadl and a python3 for its shebang: a real megatools in /usr/bin must not win.
    (only / "python3").symlink_to(sys.executable)
    monkeypatch.setenv("PATH", str(only))
    monkeypatch.setenv("FAKE_MEGA_SIZE", "1000")
    dest = tmp_path / "f.part"
    await MegaPlugin(Replay().ctx()).download(_remote(1000), dest, lambda _n: None)
    assert dest.stat().st_size == 1000
    argv = json.loads((fake_mega / "argv.jsonl").read_text().splitlines()[0])
    assert argv[0] != "dl"


async def test_missing_megatools_is_unsupported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(Unsupported, match="megatools is not installed"):
        await MegaPlugin(Replay().ctx()).download(_remote(10), tmp_path / "x.part", lambda _n: None)


@pytest.mark.parametrize(
    ("plan", "error"),
    [
        ("quota", QuotaExceeded),
        ("enoent", Offline),
        ("badkey", Unsupported),
        ("busy", TemporarilyUnavailable),
    ],
)
async def test_download_errors_are_typed(
    fake_mega: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: str, error: type[Exception]
) -> None:
    monkeypatch.setenv("FAKE_MEGA_PLAN", plan)
    plugin = MegaPlugin(Replay().ctx())
    plugin.quota_wait = 42.0
    with pytest.raises(error) as info:
        await plugin.download(_remote(100), tmp_path / "f.part", lambda _n: None)
    if plan == "quota":
        assert isinstance(info.value, QuotaExceeded) and info.value.retry_after == 42.0


async def test_partial_download_resumes_in_work_dir(
    fake_mega: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_MEGA_PLAN", "partial,ok")
    monkeypatch.setenv("FAKE_MEGA_SIZE", "10000")
    plugin = MegaPlugin(Replay().ctx())
    dest = tmp_path / "file.bin.part"
    with pytest.raises(Exception, match="megatools"):
        await plugin.download(_remote(10000), dest, lambda _n: None)
    work = tmp_path / ".megadl-2wAmAbBA"
    assert (work / ".megatmp.fake0001").stat().st_size == 5000
    seen: list[int] = []
    await plugin.download(_remote(10000), dest, seen.append)
    assert dest.stat().st_size == 10000
    assert not work.exists()
    assert sum(seen) == 10000  # the resumed bytes are counted once


async def test_offset_is_not_resumable(tmp_path: Path) -> None:
    with pytest.raises(RangeNotSupported):
        await MegaPlugin(Replay().ctx()).download(_remote(10), tmp_path / "x.part", lambda _n: None, offset=5)


async def test_account_credentials_go_through_a_private_config(
    fake_mega: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_MEGA_SIZE", "10")
    password = secrets.token_hex(8)
    plugin = MegaPlugin(Replay().ctx(creds={"email": "someone@example.invalid", "password": password}))
    await plugin.download(_remote(10), tmp_path / "x.part", lambda _n: None)
    argv = json.loads((fake_mega / "argv.jsonl").read_text().splitlines()[0])
    assert password not in " ".join(argv)
    cfg = Path(argv[argv.index("--config") + 1])
    assert not cfg.exists()  # deleted after the run


# --- engine: quota → waiting with a countdown → automatic retry -----------------------------------------
async def test_engine_waits_on_quota_then_retries_automatically(
    fake_mega: Path, settings, harness_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_MEGA_PLAN", "quota,ok")
    monkeypatch.setenv("FAKE_MEGA_NAME", "MDCAT 2017 Reconduct.pdf")
    monkeypatch.setenv("FAKE_MEGA_SIZE", "1458626")
    h: EngineHarness = await harness_factory(settings)
    plugin = h.registry.get("mega")
    assert isinstance(plugin, MegaPlugin)
    replay = Replay([("POST", API, Fixture("mega", "file-g.json"))])
    plugin.ctx = replay.ctx()
    plugin.quota_wait = 2.0

    pid = h.engine.create_package("MEGA quota", [FILE_URL])

    def mega_file() -> File | None:
        with h.sessions() as s:
            return s.scalars(select(File).where(File.package_id == pid)).first()

    waiting = await wait_for(
        lambda: (f := mega_file()) is not None and f.state == FileState.waiting and f,
        what="file waiting on quota",
    )
    assert waiting.wait_reason == "quota"
    assert waiting.attempts == 0  # quota waits don't count as attempts
    view = file_view(waiting, h.engine)
    assert view["retry_in"] is not None and view["retry_in"] > 0  # the countdown the UI shows
    assert waiting.retry_after is not None and waiting.retry_after > datetime.now(UTC)
    assert "quota" in (waiting.last_error or "")

    done = await wait_for(
        lambda: (f := mega_file()) is not None and f.state == FileState.done and f,
        timeout=30,
        what="automatic retry after the quota wait",
    )
    assert runs(fake_mega) == 2
    assert done.attempts == 0
    with h.sessions() as s:
        from ferryarr.db.models import Package

        pkg = s.get(Package, pid)
        assert pkg is not None and pkg.status == PackageStatus.done
        final = h.engine.package_dir(pkg) / "MDCAT 2017 Reconduct.pdf"
    assert final.stat().st_size == 1458626


def test_plugin_metadata() -> None:
    p = MegaPlugin(Replay().ctx())
    assert p.name == "mega" and p.label == "MEGA"
    assert p.default_concurrency == 1
    assert p.capabilities.folders and p.capabilities.account and not p.capabilities.needs_account
    assert p.credential_fields == ("email", "password")
    assert p.host_key(FILE_URL) == "mega"
    assert struct.calcsize(">4I") == 16
