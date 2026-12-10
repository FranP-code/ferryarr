"""Archive post-processing: detect archive sets, extract them with 7-Zip (or unrar), nested once.

A package's archives are grouped into **sets** (one logical archive, possibly split into volumes):

======================== =============================== =====================================
format                   first volume                    other volumes
======================== =============================== =====================================
rar / rar5 (new naming)  ``name.part1.rar`` (any zeros)  ``name.part2.rar`` ...
rar (old naming)         ``name.rar``                    ``name.r00``, ``name.r01`` ... ``.s00``
7z split                 ``name.7z.001``                 ``name.7z.002`` ...
zip split                ``name.zip.001``                ``name.zip.002`` ...
zip (WinZip/Info-ZIP)    ``name.zip``                    ``name.z01``, ``name.z02`` ...
single                   ``name.zip`` / ``.7z`` / ``.rar``
======================== =============================== =====================================

Extraction tries, in order: no password, the package passwords, then the global list. Each set is extracted
into a private staging dir inside the package dir; every entry is checked (no absolute paths, no ``..``, no
symlinks pointing outside) before it is moved into place, so a malicious archive can't write outside the
package dir (zip-slip). Archives found inside the extracted files are extracted once more (one nesting
level), with the same passwords. Archives are deleted after a successful extraction when the setting says
so.

Results are reported per set: ``extracted``, ``wrong_password``, ``corrupt``, ``missing_volume`` or
``failed``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import stat
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("ferryarr.archives")

STAGING_PREFIX = ".ferryarr-extract-"
EXTRACT_TIMEOUT = 6 * 3600.0

_PART_RAR = re.compile(r"^(?P<base>.+)\.part(?P<n>\d+)\.rar$", re.IGNORECASE)
_OLD_RAR_VOL = re.compile(r"^(?P<base>.+)\.(?P<l>[rs])(?P<n>\d{2})$", re.IGNORECASE)
_SPLIT = re.compile(r"^(?P<base>.+)\.(?P<ext>7z|zip|rar)\.(?P<n>\d{3})$", re.IGNORECASE)
_ZIP_VOL = re.compile(r"^(?P<base>.+)\.z(?P<n>\d{2})$", re.IGNORECASE)
_SINGLE = re.compile(r"^(?P<base>.+)\.(?P<ext>zip|7z|rar)$", re.IGNORECASE)
ZIP_LAST = 10_000  # volume index of name.zip in a name.z01 ... name.zip set

# Magic numbers, to tell real archives from files that merely end in .rar/.zip/.7z.
_MAGIC: tuple[bytes, ...] = (
    b"Rar!\x1a\x07\x00",  # rar 1.5-4
    b"Rar!\x1a\x07\x01\x00",  # rar 5
    b"7z\xbc\xaf\x27\x1c",
    b"PK\x03\x04",
    b"PK\x05\x06",  # empty zip
    b"PK\x07\x08",  # spanned zip
)


@dataclass
class ArchiveSet:
    """One logical archive: its first volume and every volume (first included), in order."""

    kind: str  # rar | 7z | zip
    first: Path  # the volume the extractor opens
    volumes: list[Path]  # every volume, in order
    missing: Any = None  # a message when the naming shows a gap (a volume that never arrived)

    @property
    def name(self) -> str:
        return self.first.name

    @property
    def size(self) -> int:
        return sum(p.stat().st_size for p in self.volumes if p.exists())


@dataclass
class SetResult:
    name: str
    state: str  # extracted | wrong_password | corrupt | missing_volume | failed
    detail: str = ""
    files: list[str] = field(default_factory=list)
    password_used: bool = False
    nested: list[SetResult] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state,
            "detail": self.detail,
            "files": self.files[:200],
            "file_count": len(self.files),
            "password_used": self.password_used,
            "nested": [n.as_dict() for n in self.nested],
        }


class ArchiveError(Exception):
    def __init__(self, state: str, detail: str) -> None:
        super().__init__(detail)
        self.state = state
        self.detail = detail


class UnsafeEntry(ArchiveError):
    def __init__(self, entry: str) -> None:
        super().__init__("failed", f"unsafe path in archive, refused: {entry!r}")


# --------------------------------------------------------------------------------------------------------
# detection
# --------------------------------------------------------------------------------------------------------
def looks_like_archive(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(8)
    except OSError:
        return False
    return any(head.startswith(m) for m in _MAGIC)


def _volume_key(name: str) -> tuple[str, str, int] | None:
    """``(set key, kind, volume index)`` for a file name, or None when it isn't an archive volume."""
    if m := _PART_RAR.match(name):
        return (f"rar:{m['base'].lower()}", "rar", int(m["n"]))
    if m := _SPLIT.match(name):
        return (f"{m['ext'].lower()}split:{m['base'].lower()}", m["ext"].lower(), int(m["n"]))
    if m := _OLD_RAR_VOL.match(name):
        # .r00 is volume 2 (after name.rar), .s00 follows .r99.
        letter = ord(m["l"].lower()) - ord("r")
        return (f"rar:{m['base'].lower()}", "rar", 2 + letter * 100 + int(m["n"]))
    if m := _ZIP_VOL.match(name):
        # name.z01, name.z02 ... come before the final name.zip.
        return (f"zip:{m['base'].lower()}", "zip", int(m["n"]))
    if m := _SINGLE.match(name):
        kind = m["ext"].lower()
        if kind == "rar":
            return (f"rar:{m['base'].lower()}", "rar", 1)
        if kind == "zip":
            return (f"zip:{m['base'].lower()}", "zip", ZIP_LAST)  # after any .zNN volumes
        return (f"7z:{m['base'].lower()}", "7z", 1)
    return None


def find_sets(paths: Iterable[Path]) -> list[ArchiveSet]:
    """Group ``paths`` (files in one directory or many) into archive sets."""
    groups: dict[tuple[Path, str], list[tuple[int, Path, str]]] = {}
    for p in sorted(paths):
        key = _volume_key(p.name)
        if key is None:
            continue
        set_key, kind, idx = key
        groups.setdefault((p.parent, set_key), []).append((idx, p, kind))
    sets: list[ArchiveSet] = []
    for (_parent, set_key), vols in sorted(groups.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])):
        vols.sort(key=lambda v: v[0])
        idxs = [v[0] for v in vols]
        ordered = [v[1] for v in vols]
        s = ArchiveSet(kind=vols[0][2], first=ordered[0], volumes=ordered)
        if set_key.startswith("zip:") and idxs[-1] == ZIP_LAST:
            # name.z01 ... name.zNN + name.zip: 7-Zip opens the set from the .zip (the last volume).
            s.first = ordered[-1]
            s.missing = _gaps([i for i in idxs if i != ZIP_LAST], start=1)
        elif set_key.startswith("zip:"):
            s.missing = f"{ordered[0].name}: the final .zip volume is missing"
        else:
            s.missing = _gaps(idxs, start=1)
        if isinstance(s.missing, list):
            s.missing = (
                f"{s.first.name}: volume(s) {', '.join(map(str, s.missing))} missing" if s.missing else None
            )
        sets.append(s)
    return sets


def _gaps(idxs: list[int], start: int) -> list[int]:
    have = set(idxs)
    return [i for i in range(start, max(idxs, default=start - 1) + 1) if i not in have]


# --------------------------------------------------------------------------------------------------------
# tools
# --------------------------------------------------------------------------------------------------------
def seven_zip() -> str | None:
    """Debian's 7zip package ships ``7z``; upstream builds ship ``7zz``."""
    return shutil.which("7zz") or shutil.which("7z")


def unrar_bin() -> str | None:
    return shutil.which("unrar")


_PCT = re.compile(rb"(\d{1,3})%")


async def _run(
    argv: list[str], on_percent: Callable[[int], Awaitable[None] | None] | None, timeout: float
) -> tuple[int, str]:
    """Run a tool with no stdin (so it can never prompt), report ``NN%`` progress, return (rc, output)."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, "LC_ALL": "C"},
    )
    assert proc.stdout is not None
    out = bytearray()
    last = -1

    async def pump() -> None:
        nonlocal last
        assert proc.stdout is not None
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                return
            out.extend(chunk)
            if len(out) > 256 * 1024:
                del out[: len(out) - 128 * 1024]
            if on_percent is not None:
                for m in _PCT.finditer(chunk):
                    pct = min(100, int(m.group(1)))
                    if pct != last:
                        last = pct
                        res = on_percent(pct)
                        if asyncio.iscoroutine(res):
                            await res

    try:
        await asyncio.wait_for(pump(), timeout)
        rc = await proc.wait()
    except (TimeoutError, asyncio.CancelledError):
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    return rc, out.decode(errors="replace")


_WRONG_PW = re.compile(
    r"wrong password|incorrect password|can ?not open encrypted archive|data error in encrypted|"
    r"crc failed in encrypted|the specified password is incorrect",
    re.IGNORECASE,
)
_MISSING_VOL = re.compile(r"missing volume|unexpected end of archive.*volume|cannot find volume", re.I)
_CORRUPT = re.compile(
    r"unexpected end of (archive|data)|data error|crc failed|headers error|is not archive|"
    r"cannot open the file as|can not open the file as|is corrupt|checksum error|"
    r"there are some data after the end of the payload",
    re.IGNORECASE,
)
_UNSUPPORTED_METHOD = re.compile(r"unsupported method", re.IGNORECASE)
# 7-Zip (newer builds) refuses symlinks pointing outside the output dir itself, with this message.
_DANGEROUS = re.compile(r"dangerous link path was ignored\s*:\s*([^\n]+)", re.IGNORECASE)


def classify_failure(rc: int, output: str, *, with_password: bool) -> str:
    """Map 7-Zip / unrar output to ``wrong_password`` | ``missing_volume`` | ``corrupt`` | ``failed``."""
    if _WRONG_PW.search(output) or (rc == 11 and "unrar" in output.lower()):
        return "wrong_password"
    if _MISSING_VOL.search(output):
        return "missing_volume"
    if _CORRUPT.search(output):
        # 7-Zip reports a wrong password on non-header-encrypted archives as a data/CRC error.
        if with_password and re.search(r"encrypted|wrong password", output, re.IGNORECASE):
            return "wrong_password"
        return "corrupt"
    return "failed"


# --------------------------------------------------------------------------------------------------------
# extraction
# --------------------------------------------------------------------------------------------------------
ProgressFn = Callable[[dict[str, Any]], Awaitable[None] | None]


@dataclass
class Extractor:
    """Extracts the archive sets of one package directory."""

    root: Path  # the package dir: nothing may be written outside it
    passwords: list[str]
    delete_archives: bool = True
    progress: ProgressFn | None = None
    timeout: float = EXTRACT_TIMEOUT

    async def _emit(self, data: dict[str, Any]) -> None:
        if self.progress is None:
            return
        res = self.progress(data)
        if asyncio.iscoroutine(res):
            await res

    async def run(self, files: list[Path]) -> list[SetResult]:
        sets = find_sets(p for p in files if p.exists())
        results: list[SetResult] = []
        for i, s in enumerate(sets):
            res = await self._extract_set(s, index=i, total=len(sets), nested=True)
            results.append(res)
        return results

    async def _extract_set(self, s: ArchiveSet, *, index: int, total: int, nested: bool) -> SetResult:
        if s.missing:
            return SetResult(s.name, "missing_volume", s.missing)
        if not looks_like_archive(s.volumes[0]) and not looks_like_archive(s.first):
            return SetResult(s.name, "corrupt", f"{s.name} is not an archive (unknown file signature)")
        dest = s.first.parent
        staging = dest / f"{STAGING_PREFIX}{os.getpid()}-{index}"

        async def pct(p: int) -> None:
            await self._emit({"archive": s.name, "index": index, "total": total, "percent": p})

        await pct(0)
        try:
            password_used = await self._extract_with_passwords(s, staging, pct)
        except ArchiveError as exc:
            _rmtree(staging)
            return SetResult(s.name, exc.state, exc.detail)
        except asyncio.CancelledError:
            _rmtree(staging)
            raise
        try:
            moved = _move_into(staging, dest, self.root)
        except ArchiveError as exc:
            return SetResult(s.name, exc.state, exc.detail)
        finally:
            _rmtree(staging)
        await pct(100)
        result = SetResult(
            s.name, "extracted", f"{len(moved)} file(s)", files=[_rel(p, self.root) for p in moved]
        )
        result.password_used = password_used
        if self.delete_archives:
            for v in s.volumes:
                with contextlib.suppress(OSError):
                    v.unlink()
        if nested:
            inner = [p for p in moved if p.exists()]
            inner_sets = find_sets(inner)
            for j, inner_set in enumerate(inner_sets):
                sub = await self._extract_set(
                    inner_set, index=index * 1000 + j + 1, total=total, nested=False
                )
                result.nested.append(sub)
                if sub.state == "extracted":
                    gone = {_rel(v, self.root) for v in inner_set.volumes} if self.delete_archives else set()
                    result.files = [f for f in result.files if f not in gone] + sub.files
        return result

    async def _extract_with_passwords(
        self, s: ArchiveSet, staging: Path, pct: Callable[[int], Awaitable[None]]
    ) -> bool:
        """Extract ``s`` into ``staging``; returns whether a password was needed.

        7-Zip is tried first. RAR sets fall back to ``unrar`` when 7-Zip has no RAR codec (``7zip-rar`` not
        installed: "Unsupported Method") or isn't installed at all.
        """
        tools: list[str] = []
        if seven_zip():
            tools.append("7z")
        if s.kind == "rar" and unrar_bin():
            tools.append("unrar")
        if not tools:
            raise ArchiveError("failed", "7-Zip is not installed (7zz or 7z)")
        last = ArchiveError("failed", "extraction failed")
        for tool in tools:
            try:
                return await self._try_passwords(s, staging, pct, tool)
            except ArchiveError as exc:
                last = exc
                if exc.state != "unsupported_method":
                    raise
        if last.state == "unsupported_method":
            raise ArchiveError(
                "failed",
                f"{s.name}: 7-Zip can't decode this archive's compression method "
                "(for RAR, install the 7zip-rar or unrar package)",
            )
        raise last

    async def _try_passwords(
        self, s: ArchiveSet, staging: Path, pct: Callable[[int], Awaitable[None]], tool: str
    ) -> bool:
        candidates: list[str | None] = [None]
        for pw in self.passwords:
            if pw and pw not in candidates:
                candidates.append(pw)
        last_state, last_detail = "failed", "extraction failed"
        for pw in candidates:
            _rmtree(staging)
            staging.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 - a cheap local mkdir
            if tool == "unrar":
                # -p- means "no password" (never prompt); unrar has no percent output with -idq.
                pw_arg = f"-p{pw}" if pw else "-p-"
                argv = [
                    unrar_bin() or "unrar",
                    "x",
                    "-y",
                    "-idq",
                    "-o+",
                    pw_arg,
                    str(s.first),
                    f"{staging}{os.sep}",
                ]
            else:
                # `-p` with an empty value means "no password" and stops 7-Zip from prompting.
                argv = [seven_zip() or "7z", "x", "-y", "-bb0", "-bso0", "-bsp1", "-snl", f"-p{pw or ''}"]
                argv += [f"-o{staging}", str(s.first)]
            rc, output = await _run(argv, pct, self.timeout)
            if rc == 0:
                _check_tree(staging)
                return pw is not None
            if _UNSUPPORTED_METHOD.search(output):
                raise ArchiveError("unsupported_method", _summarize(output))
            if m := _DANGEROUS.search(_clean(output)):
                raise UnsafeEntry(m.group(1).strip())
            state = classify_failure(rc, output, with_password=pw is not None)
            last_state, last_detail = state, _summarize(output) or f"exit code {rc}"
            if state != "wrong_password":
                if pw is None and state in ("corrupt", "failed") and _looks_encrypted(output):
                    continue
                break
        if last_state == "wrong_password":
            n = len(candidates) - 1
            last_detail = (
                f"{s.name}: no password matched (tried {n} password{'s' if n != 1 else ''})"
                if n
                else f"{s.name} is password-protected and no password is set"
            )
        raise ArchiveError(last_state, last_detail)


def _looks_encrypted(output: str) -> bool:
    return bool(re.search(r"encrypted|password", output, re.IGNORECASE))


def _clean(output: str) -> str:
    """Drop 7-Zip's progress redraws (backspaces / carriage returns) so each message is on its own line."""
    return re.sub(r"[\b\r]+", "\n", output)


def _summarize(output: str) -> str:
    lines = [ln.strip() for ln in _clean(output).splitlines() if ln.strip()]
    interesting = [
        ln
        for ln in lines
        if re.search(r"error|wrong|cannot|can not|unexpected|missing|unsupported", ln, re.I)
    ]
    text = "; ".join(dict.fromkeys(interesting or lines[-3:]))
    return text[:500]


def _rel(p: Path, root: Path) -> str:
    try:
        return str(p.relative_to(root))
    except ValueError:
        return p.name


def _rmtree(p: Path) -> None:
    if p.exists():
        shutil.rmtree(p, ignore_errors=True)


def _check_tree(staging: Path) -> list[str]:
    """Every entry the tool wrote must stay inside ``staging``: no symlinks, no device files.

    7-Zip already refuses ``..`` and absolute paths on extraction (it strips them), and ``-snl`` keeps
    symlinks as links instead of following them; links and special files are rejected here so nothing can
    point outside the package dir afterwards.
    """
    base = staging.resolve()
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(staging, followlinks=False):
        for name in [*dirnames, *filenames]:
            p = Path(dirpath) / name
            st = p.lstat()
            rel = str(p.relative_to(staging))
            if stat.S_ISLNK(st.st_mode):
                raise UnsafeEntry(rel)
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                raise UnsafeEntry(rel)
            if base not in p.resolve().parents:
                raise UnsafeEntry(rel)
            if stat.S_ISREG(st.st_mode):
                out.append(rel)
    return out


def _move_into(staging: Path, dest: Path, root: Path) -> list[Path]:
    """Move the staged tree into ``dest`` (inside ``root``), never overwriting: clashes get ``name (2)``."""
    root_r = root.resolve()
    moved: list[Path] = []
    for dirpath, _dirnames, filenames in os.walk(staging):
        for name in sorted(filenames):
            src = Path(dirpath) / name
            rel = src.relative_to(staging)
            target = dest / rel
            if root_r not in target.resolve().parents:
                raise UnsafeEntry(str(rel))
            target.parent.mkdir(parents=True, exist_ok=True)
            target = _free_name(target)
            src.replace(target)
            moved.append(target)
    return moved


def safe_member_path(root: Path, member: str) -> Path:
    """Where ``member`` (an archive entry name) would land under ``root``; raises ``UnsafeEntry`` for
    absolute paths, drive letters and ``..`` escapes."""
    name = member.replace("\\", "/")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name) or name.startswith("//"):
        raise UnsafeEntry(member)
    target = (root / name).resolve()
    if root.resolve() not in target.parents:
        raise UnsafeEntry(member)
    return target


def _free_name(target: Path) -> Path:
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    i = 2
    while True:
        cand = target.with_name(f"{stem} ({i}){suffix}")
        if not cand.exists():
            return cand
        i += 1


def is_staging_dir(p: Path) -> bool:
    return p.name.startswith(STAGING_PREFIX)
