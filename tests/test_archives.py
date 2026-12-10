"""Archive detection and extraction (needs 7-Zip: `7zz` or `7z` on PATH; the image and CI have it)."""

from __future__ import annotations

import hashlib
import io
import os
import secrets
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest

from ferryarr.archives import (
    Extractor,
    UnsafeEntry,
    find_sets,
    looks_like_archive,
    safe_member_path,
    seven_zip,
)
from ferryarr.selftest import archive_test_password

ARCHIVES = Path(__file__).parent / "fixtures" / "archives"
PASSWORD = archive_test_password()  # the fixtures' password (see tests/fixtures/archives/make.sh)


def _wrong() -> str:
    return secrets.token_hex(6)


def _can_extract_rar5() -> bool:
    """A RAR5 codec is present: 7-Zip with 7zip-rar, or unrar (probed on the compressed fixture)."""
    tool = seven_zip()
    if tool:
        res = subprocess.run(
            [tool, "t", "-p" + PASSWORD, str(ARCHIVES / "multi5.part1.rar")],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
        if res.returncode == 0:
            return True
    return shutil.which("unrar") is not None


HAVE_RAR5 = _can_extract_rar5()
if os.environ.get("FERRYARR_REQUIRE_7Z") and (seven_zip() is None or not HAVE_RAR5):
    # CI: the archive tests must run, never skip silently.
    raise RuntimeError("FERRYARR_REQUIRE_7Z is set but 7-Zip or a RAR5 codec (7zip-rar / unrar) is missing")
needs_7z = pytest.mark.skipif(seven_zip() is None, reason="7-Zip (7zz/7z) not installed")
needs_rar5 = pytest.mark.skipif(
    seven_zip() is None or not HAVE_RAR5, reason="no RAR5 codec (install 7zip-rar or unrar)"
)


def payload(name: str, size: int) -> bytes:
    """The deterministic payload make.sh generates (sha256 chain seeded by the file name)."""
    seed = hashlib.sha256(name.encode()).digest()
    out = bytearray()
    i = 0
    while len(out) < size:
        out += hashlib.sha256(seed + i.to_bytes(8, "big")).digest()
        i += 1
    return bytes(out[:size])


MOVIE = ("Pelicula.2024.LATINO.1080p.mkv", 150_000)
EXTRA = ("Featurette.mkv", 40_000)


def copy_fixtures(dest: Path, *names: str) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    out = []
    for pattern in names:
        for src in sorted(ARCHIVES.glob(pattern)):
            out.append(Path(shutil.copy2(src, dest / src.name)))
    assert out, names
    return out


def tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def assert_payload(root: Path) -> None:
    assert (root / MOVIE[0]).read_bytes() == payload(*MOVIE)
    assert (root / "Extras" / EXTRA[0]).read_bytes() == payload(*EXTRA)
    assert (root / "readme.txt").read_text() == "ferryarr test archive\n"


# --- detection -------------------------------------------------------------------------------------------
def test_find_sets_groups_volumes(tmp_path: Path) -> None:
    names = [
        "Movie.part1.rar",
        "Movie.part2.rar",
        "Movie.part10.rar",
        "Movie.part3.rar",
        "Show.rar",
        "Show.r00",
        "Show.r01",
        "Split.7z.001",
        "Split.7z.002",
        "Zipped.zip.001",
        "Zipped.zip.002",
        "Span.z01",
        "Span.zip",
        "single.7z",
        "plain.zip",
        "video.mkv",
        "notes.txt",
    ]
    paths = [tmp_path / n for n in names]
    sets = {s.first.name: s for s in find_sets(paths)}
    assert set(sets) == {"Movie.part1.rar", "Show.rar", "Split.7z.001", "Zipped.zip.001", "Span.zip"} | {
        "single.7z",
        "plain.zip",
    }
    movie = sets["Movie.part1.rar"]
    assert [v.name for v in movie.volumes][:3] == ["Movie.part1.rar", "Movie.part2.rar", "Movie.part3.rar"]
    assert movie.missing and "4" in movie.missing  # part4..part9 never arrived
    assert [v.name for v in sets["Show.rar"].volumes] == ["Show.rar", "Show.r00", "Show.r01"]
    assert sets["Show.rar"].missing is None
    assert [v.name for v in sets["Span.zip"].volumes] == ["Span.z01", "Span.zip"]
    assert sets["Split.7z.001"].missing is None


def test_find_sets_missing_first_volume(tmp_path: Path) -> None:
    (s,) = find_sets([tmp_path / "Movie.part2.rar", tmp_path / "Movie.part3.rar"])
    assert s.missing and "1" in s.missing


def test_looks_like_archive(tmp_path: Path) -> None:
    fake = tmp_path / "fake.rar"
    fake.write_bytes(b"<html>not an archive</html>")
    assert not looks_like_archive(fake)
    assert looks_like_archive(ARCHIVES / "multi5.part1.rar")
    assert looks_like_archive(ARCHIVES / "single.7z")
    assert looks_like_archive(ARCHIVES / "nested.zip")


@pytest.mark.parametrize(
    "member", ["../evil.txt", "a/../../evil.txt", "/etc/passwd", "C:/Windows/evil.txt", "..\\evil.txt"]
)
def test_safe_member_path_rejects_escapes(tmp_path: Path, member: str) -> None:
    with pytest.raises(UnsafeEntry):
        safe_member_path(tmp_path, member)
    assert safe_member_path(tmp_path, "ok/fine.txt") == (tmp_path / "ok" / "fine.txt").resolve()


# --- extraction ------------------------------------------------------------------------------------------
@needs_rar5
async def test_multipart_rar5_with_password_from_global_list(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    files = copy_fixtures(pkg, "multi5.part*.rar")
    events: list[dict[str, object]] = []
    ex = Extractor(root=pkg, passwords=[_wrong(), _wrong(), PASSWORD], progress=events.append)
    (res,) = await ex.run(files)
    assert res.state == "extracted", res
    assert res.password_used
    assert_payload(pkg)
    assert not list(pkg.glob("*.rar")), "archives are deleted after a successful extraction"
    assert not [p for p in pkg.iterdir() if p.name.startswith(".ferryarr-extract")]
    assert events[0]["percent"] == 0 and events[-1]["percent"] == 100
    assert all(e["archive"] == "multi5.part1.rar" for e in events)


@needs_7z
async def test_7z_split_keeps_archives_when_asked(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    files = copy_fixtures(pkg, "split.7z.*")
    (res,) = await Extractor(root=pkg, passwords=[], delete_archives=False).run(files)
    assert res.state == "extracted" and not res.password_used
    assert_payload(pkg)
    assert sorted(p.name for p in pkg.glob("split.7z.*")) == ["split.7z.001", "split.7z.002", "split.7z.003"]


@needs_7z
async def test_zip_split(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    files = copy_fixtures(pkg, "split.zip.*")
    (res,) = await Extractor(root=pkg, passwords=[]).run(files)
    assert res.state == "extracted"
    assert_payload(pkg)


@needs_7z
async def test_nested_archives_extracted_once(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    files = copy_fixtures(pkg, "nested.zip")
    (res,) = await Extractor(root=pkg, passwords=[]).run(files)
    assert res.state == "extracted"
    (inner,) = res.nested
    assert inner.name == "inner.7z" and inner.state == "extracted"
    # outer.zip > inner.7z > (deep.txt, innermost.zip): one level of nesting, so innermost.zip stays packed.
    assert tree(pkg) == ["deep.txt", "innermost.zip"]
    assert sorted(res.files) == ["deep.txt", "innermost.zip"]


@needs_rar5
async def test_wrong_password(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    files = copy_fixtures(pkg, "multi5.part*.rar")
    (res,) = await Extractor(root=pkg, passwords=[_wrong(), _wrong()]).run(files)
    assert res.state == "wrong_password"
    assert "tried 2 passwords" in res.detail
    assert len(list(pkg.glob("multi5.part*.rar"))) == 3, "archives are kept when extraction fails"
    assert not (pkg / MOVIE[0]).exists()


@needs_7z
async def test_password_protected_without_any_password(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    files = copy_fixtures(pkg, "single.7z")
    (res,) = await Extractor(root=pkg, passwords=[]).run(files)
    assert res.state == "wrong_password"
    assert "no password is set" in res.detail


@needs_7z
async def test_corrupt_archive(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    data = (ARCHIVES / "split.7z.001").read_bytes()
    (pkg / "broken.7z").write_bytes(data[:20_000])
    (res,) = await Extractor(root=pkg, passwords=[PASSWORD]).run([pkg / "broken.7z"])
    assert res.state == "corrupt", res
    assert (pkg / "broken.7z").exists()


@needs_7z
async def test_not_an_archive_is_corrupt_without_running_the_tool(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "page.rar").write_text("<html>quota exceeded</html>")
    (res,) = await Extractor(root=pkg, passwords=[]).run([pkg / "page.rar"])
    assert res.state == "corrupt"
    assert "not an archive" in res.detail


@needs_rar5
async def test_missing_volume(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    files = copy_fixtures(pkg, "multi5.part1.rar", "multi5.part3.rar")
    (res,) = await Extractor(root=pkg, passwords=[PASSWORD]).run(files)
    assert res.state == "missing_volume"
    assert "2" in res.detail


def _zip_with(entries: dict[str, bytes], *, symlink: tuple[str, str] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(zipfile.ZipInfo(name), data)
        if symlink:
            info = zipfile.ZipInfo(symlink[0])
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, symlink[1])
    return buf.getvalue()


@needs_7z
async def test_zip_slip_blocked(tmp_path: Path) -> None:
    pkg = tmp_path / "downloads" / "1-pkg"
    pkg.mkdir(parents=True)
    evil = pkg / "evil.zip"
    evil.write_bytes(
        _zip_with(
            {
                "../../escaped.txt": b"zip-slip",
                "/tmp/ferryarr-absolute.txt": b"absolute",
                "good/fine.txt": b"fine",
            }
        )
    )
    (res,) = await Extractor(root=pkg, passwords=[]).run([evil])
    # 7-Zip strips the ".." and "/" prefixes; whatever happens, nothing lands outside the package dir.
    assert not (tmp_path / "escaped.txt").exists()
    assert not (tmp_path / "downloads" / "escaped.txt").exists()
    for p in tmp_path.rglob("*"):
        assert pkg in p.parents or p in (pkg, evil) or p in pkg.parents, p
    if res.state == "extracted":
        assert (pkg / "good" / "fine.txt").read_bytes() == b"fine"


@needs_7z
async def test_symlink_entries_refused(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    evil = pkg / "link.zip"
    evil.write_bytes(_zip_with({"a.txt": b"a"}, symlink=("passwd", "/etc/passwd")))
    (res,) = await Extractor(root=pkg, passwords=[]).run([evil])
    assert res.state == "failed"
    assert "unsafe" in res.detail
    assert not (pkg / "passwd").exists() and not (pkg / "passwd").is_symlink()
    assert evil.exists()


@needs_7z
async def test_extracted_names_never_overwrite(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "readme.txt").write_text("downloaded separately")
    files = copy_fixtures(pkg, "split.zip.*")
    (res,) = await Extractor(root=pkg, passwords=[]).run(files)
    assert res.state == "extracted"
    assert (pkg / "readme.txt").read_text() == "downloaded separately"
    assert (pkg / "readme (2).txt").read_text() == "ferryarr test archive\n"


@needs_7z
async def test_missing_rar_codec_is_a_clear_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """7-Zip without 7zip-rar answers "Unsupported Method"; without unrar either, say what to install."""
    from ferryarr import archives

    async def fake_run(argv, on_percent, timeout):  # type: ignore[no-untyped-def]
        return 2, "ERROR: Unsupported Method : Pelicula.2024.LATINO.1080p.mkv\n"

    monkeypatch.setattr(archives, "_run", fake_run)
    monkeypatch.setattr(archives, "unrar_bin", lambda: None)
    pkg = tmp_path / "pkg"
    files = copy_fixtures(pkg, "multi5.part*.rar")
    (res,) = await Extractor(root=pkg, passwords=[PASSWORD]).run(files)
    assert res.state == "failed"
    assert "7zip-rar or unrar" in res.detail


@needs_7z
async def test_rar_falls_back_to_unrar_when_7zip_lacks_the_codec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ferryarr import archives

    calls: list[str] = []

    async def fake_run(argv, on_percent, timeout):  # type: ignore[no-untyped-def]
        calls.append(Path(argv[0]).name)
        if argv[0] == "/usr/bin/unrar":
            out = Path(argv[-1])
            (out / "movie.mkv").write_bytes(b"x")
            return 0, ""
        return 2, "ERROR: Unsupported Method : movie.mkv\n"

    monkeypatch.setattr(archives, "_run", fake_run)
    monkeypatch.setattr(archives, "unrar_bin", lambda: "/usr/bin/unrar")
    pkg = tmp_path / "pkg"
    files = copy_fixtures(pkg, "multi5.part*.rar")
    (res,) = await Extractor(root=pkg, passwords=[]).run(files)
    assert res.state == "extracted", res
    assert calls[-1] == "unrar" and calls[0] != "unrar"
    assert (pkg / "movie.mkv").exists()


async def test_7zip_dangerous_link_refusal_is_unsafe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Newer 7-Zip refuses an outside symlink itself: report that (amid progress redraws) as unsafe."""
    from ferryarr import archives

    async def fake_run(argv, on_percent, timeout):  # type: ignore[no-untyped-def]
        return (
            2,
            "0M Scan /x/pkg/\b\b\b\b  0%\b\b\b\b    \b\b\b\b"
            "ERROR: Dangerous link path was ignored : passwd : /etc/passwd\n",
        )

    monkeypatch.setattr(archives, "_run", fake_run)
    monkeypatch.setattr(archives, "seven_zip", lambda: "/usr/bin/7z")
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    evil = pkg / "link.zip"
    evil.write_bytes(_zip_with({"a.txt": b"a"}))
    (res,) = await Extractor(root=pkg, passwords=[]).run([evil])
    assert res.state == "failed"
    assert "unsafe" in res.detail and "\b" not in res.detail
    assert evil.exists()
