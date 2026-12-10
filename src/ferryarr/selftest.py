"""``ferryarr selftest``: the live check run on a real deployment.

It (a) reports tool versions, (b) downloads each sample into ``<DOWNLOAD_DIR>/.selftest/<run-id>/`` and
checks name and size, (c) [M2: extracts the archive samples], (d) does a write/rename test in the download
dir, (e) calls read-only GET endpoints on each configured *arr app, (f) deletes its run dir and (g) prints
``{ok, checks: [{name, ok, detail, seconds, required}], ...}``. ``ok`` is true only when every required check
passed.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ferryarr.arr.client import ArrClient, ArrError
from ferryarr.buildinfo import build_info
from ferryarr.config import ARR_APPS, ArrApp, Settings
from ferryarr.engine.disk import free_bytes
from ferryarr.hosts.base import RemoteFile
from ferryarr.hosts.netguard import make_client
from ferryarr.hosts.registry import build_registry
from ferryarr.tools import TOOLS, tool_versions


class Sample(BaseModel):
    name: str
    url: str
    size: int
    filename: str | None = None
    required: bool = True
    host: str | None = None
    notes: str | None = None
    kind: str = "file"  # "archive" samples are extracted in M2


class SampleList(BaseModel):
    samples: list[Sample] = Field(default_factory=list)


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    seconds: float
    required: bool = True


@dataclass
class Report:
    ok: bool
    version: str
    commit: str
    run_id: str
    checks: list[Check] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "version": self.version,
            "commit": self.commit,
            "run_id": self.run_id,
            "checks": [asdict(c) for c in self.checks],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), separators=(",", ":"))

    def to_text(self) -> str:
        lines = [f"ferryarr selftest {self.version} ({self.commit[:12]}): {'OK' if self.ok else 'FAILED'}"]
        for c in self.checks:
            mark = "ok  " if c.ok else ("FAIL" if c.required else "warn")
            lines.append(f"  [{mark}] {c.name} ({c.seconds:.2f}s): {c.detail}")
        return "\n".join(lines)


async def _timed(
    name: str, fn: Callable[[], Awaitable[tuple[bool, str]]], required: bool = True, timeout: float = 300.0
) -> Check:
    t0 = time.monotonic()
    try:
        ok, detail = await asyncio.wait_for(fn(), timeout)
    except TimeoutError:
        ok, detail = False, f"timed out after {timeout:.0f}s"
    except Exception as exc:
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    return Check(name=name, ok=ok, detail=detail, seconds=round(time.monotonic() - t0, 3), required=required)


def load_samples(path: Path) -> list[Sample]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        data = {"samples": data}
    return SampleList.model_validate(data).samples


async def run_selftest(settings: Settings, samples: Path | None = None) -> Report:
    info = build_info()
    run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    checks: list[Check] = []
    run_dir = settings.download_dir / ".selftest" / run_id

    # (a) tools
    shipped = settings.shipped_tool_names()
    versions = await tool_versions()
    for tool in TOOLS:
        v = versions[tool.key]
        required = tool.key in shipped

        async def tool_check(v: dict[str, str | None] = v) -> tuple[bool, str]:
            if v["version"]:
                return True, f"{v['binary']} {v['version']}"
            return False, v.get("error") or "version not detected"

        checks.append(await _timed(f"tool:{tool.key}", tool_check, required=required, timeout=15))

    # (d) download dir: write + rename
    async def dir_check() -> tuple[bool, str]:
        run_dir.mkdir(parents=True, exist_ok=True)
        probe = run_dir / "write-test.part"
        payload = secrets.token_bytes(64 * 1024)
        probe.write_bytes(payload)
        final = probe.with_suffix("")
        probe.replace(final)
        if final.read_bytes() != payload:
            return False, "read back differs"
        final.unlink()
        free_gib = free_bytes(settings.download_dir) / 1024**3
        return True, f"{settings.download_dir} writable, rename ok, {free_gib:.1f} GiB free"

    checks.append(await _timed("download_dir", dir_check))

    # (b) samples
    sample_path = samples or settings.selftest_samples
    try:
        sample_list = load_samples(sample_path)
        checks.append(Check("samples:load", True, f"{len(sample_list)} sample(s) from {sample_path}", 0.0))
    except (OSError, ValueError) as exc:
        sample_list = []
        checks.append(Check("samples:load", False, f"{sample_path}: {type(exc).__name__}: {exc}", 0.0))

    if sample_list and run_dir.exists():
        client = make_client(
            allow_private=settings.allow_private_urls,
            timeout=settings.http_timeout,
            user_agent=settings.user_agent,
        )
        registry = build_registry(client)
        try:
            for sample in sample_list:

                async def sample_check(sample: Sample = sample) -> tuple[bool, str]:
                    plugin = registry.find(sample.url)
                    if plugin is None:
                        return False, "no plugin matches"
                    files = await plugin.resolve(sample.url)
                    if len(files) != 1:
                        return False, f"resolved to {len(files)} files, expected 1"
                    rf: RemoteFile = files[0]
                    expected_name = sample.filename
                    if expected_name and rf.name != expected_name:
                        return False, f"name {rf.name!r} != expected {expected_name!r}"
                    dest = run_dir / plugin.name / rf.name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    part = dest.with_name(dest.name + ".part")
                    await plugin.download(rf, part, lambda _n: None)
                    part.replace(dest)
                    size = dest.stat().st_size
                    if size != sample.size:
                        return False, f"size {size} != expected {sample.size}"
                    return True, f"{plugin.name}: {rf.name}, {size} bytes, range={rf.supports_range}"

                checks.append(await _timed(f"sample:{sample.name}", sample_check, required=sample.required))
        finally:
            await client.aclose()

    # (e) *arr apps: read-only
    for app in ARR_APPS:
        if not settings.arr_configured(app):
            checks.append(Check(f"arr:{app}", True, "not configured (skipped)", 0.0, required=False))
            continue

        async def arr_check(app: ArrApp = app) -> tuple[bool, str]:
            async with ArrClient.from_settings(app, settings, readonly=True) as client:
                status = await client.system_status()
                return True, f"{status.get('appName') or app} {status.get('version')}"

        checks.append(await _timed(f"arr:{app}", arr_check, timeout=60))

    # cleanup
    async def cleanup() -> tuple[bool, str]:
        if run_dir.exists():
            shutil.rmtree(run_dir)
        parent = run_dir.parent
        if parent.exists() and not any(parent.iterdir()):
            parent.rmdir()
        return (not run_dir.exists()), f"removed {run_dir}"

    checks.append(await _timed("cleanup", cleanup))

    ok = all(c.ok for c in checks if c.required)
    return Report(ok=ok, version=info.version, commit=info.commit, run_id=run_id, checks=checks)


__all__ = ["ArrError", "Report", "Sample", "load_samples", "run_selftest"]
