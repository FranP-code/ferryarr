"""External tool versions (megadl, 7-Zip, unrar, yt-dlp)."""

from __future__ import annotations

import asyncio
import re
import shutil
from dataclasses import dataclass


@dataclass(frozen=True)
class Tool:
    key: str  # name reported in /api/system and the selftest
    binaries: tuple[str, ...]  # first one found on PATH wins
    args: tuple[str, ...]
    pattern: str


TOOLS: tuple[Tool, ...] = (
    Tool("megadl", ("megadl",), ("--version",), r"megatools\s+([\d.]+)|([\d]+\.[\d.]+)"),
    # Debian's 7zip package ships `7z`; upstream builds ship `7zz`.
    Tool("7z", ("7z", "7zz"), (), r"7-Zip(?:\s+\(\w+\))?\s+([\d.]+)"),
    Tool("unrar", ("unrar",), (), r"UNRAR\s+([\d.]+)"),
    Tool("yt_dlp", ("yt-dlp",), ("--version",), r"([\d.]+)"),
)


async def _run(argv: list[str], timeout: float = 10.0) -> str:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return ""
    return out.decode(errors="replace")


async def tool_version(tool: Tool) -> dict[str, str | None]:
    for binary in tool.binaries:
        path = shutil.which(binary)
        if not path:
            continue
        try:
            out = await _run([path, *tool.args])
        except OSError as exc:
            return {"binary": binary, "path": path, "version": None, "error": str(exc)}
        m = re.search(tool.pattern, out)
        version = next((g for g in m.groups() if g), None) if m else None
        if tool.key == "yt_dlp" and version is None:
            version = out.strip().splitlines()[0] if out.strip() else None
        return {"binary": binary, "path": path, "version": version, "error": None}
    return {"binary": None, "path": None, "version": None, "error": "not installed"}


async def tool_versions() -> dict[str, dict[str, str | None]]:
    results = await asyncio.gather(*(tool_version(t) for t in TOOLS))
    return {t.key: r for t, r in zip(TOOLS, results, strict=True)}
