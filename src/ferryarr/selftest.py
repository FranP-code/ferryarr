"""``ferryarr selftest``: the live check run on a real deployment.

It (a) reports tool versions, (b) downloads each sample into ``<DOWNLOAD_DIR>/.selftest/<run-id>/`` and
checks name and size (folders: file count and total size), (c) extracts the archive samples and checks the
extracted files, (d) does a write/rename test in the download dir, (e) calls read-only GET endpoints on each
configured *arr app (system/status; then rootfolder, qualityprofile, language with the configured import
language (Lidarr: metadataprofile) and manualimport on a run-dir folder holding one generated release file),
(f) deletes its run dir and (g) prints ``{ok, checks: [{name, ok, detail, seconds,
required}], ...}``. ``ok`` is true only when every required check passed.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, Field

from ferryarr.archives import Extractor
from ferryarr.arr.client import ArrClient, ArrError
from ferryarr.buildinfo import build_info
from ferryarr.config import ARR_APPS, ArrApp, Settings
from ferryarr.engine.disk import free_bytes
from ferryarr.hosts.base import RemoteFile
from ferryarr.hosts.netguard import make_client
from ferryarr.hosts.registry import Registry, build_registry
from ferryarr.tools import TOOLS, tool_versions


class Sample(BaseModel):
    """One live sample.

    - ``kind: file``: ``url`` resolves to one file named ``filename`` (optional) of ``size`` bytes.
    - ``kind: folder``: ``url`` resolves to ``count`` files totalling ``size`` bytes; all are downloaded.
    - ``kind: archive``: ``urls`` (the volumes, or ``url`` for one) are downloaded, extracted with
      ``passwords`` and the result must contain ``expect_files`` (``{relative path: size}``).
      ``archive_set: "test-assets"`` marks this repo's test archives: their password
      (``archive_test_password()``, derived at runtime so the sample list holds none) is tried after
      ``decoy_passwords`` random wrong ones.
    """

    name: str
    url: str = ""
    urls: list[str] = Field(default_factory=list)
    size: int | None = None
    count: int | None = None
    filename: str | None = None
    required: bool = True
    host: str | None = None
    notes: str | None = None
    kind: Literal["file", "folder", "archive"] = "file"
    passwords: list[str] = Field(default_factory=list)
    archive_set: Literal["test-assets"] | None = None
    decoy_passwords: int = 0
    expect_files: dict[str, int] = Field(default_factory=dict)
    timeout: float = 300.0

    @property
    def all_urls(self) -> list[str]:
        return self.urls or ([self.url] if self.url else [])

    @property
    def all_passwords(self) -> list[str]:
        out = [secrets.token_hex(6) for _ in range(self.decoy_passwords)] + list(self.passwords)
        if self.archive_set is not None:
            out.append(archive_test_password())
        return out


def archive_test_password() -> str:
    """The password of the repo's test archives (`tests/fixtures/archives`, the `test-assets` release).

    It is public on purpose (the project's own name); it is derived here so no file holds it as a literal.
    """
    return __name__.split(".", 1)[0]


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
        registry = build_registry(client, base_urls=settings.host_base_urls)
        try:
            for sample in sample_list:

                async def sample_check(sample: Sample = sample) -> tuple[bool, str]:
                    return await run_sample(registry, sample, run_dir / _slug(sample.name))

                checks.append(
                    await _timed(
                        f"sample:{sample.name}",
                        sample_check,
                        required=sample.required,
                        timeout=sample.timeout,
                    )
                )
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

        status_check = await _timed(f"arr:{app}", arr_check, timeout=60)
        checks.append(status_check)
        if app in IMPORT_APPS:
            checks.extend(await arr_import_checks(app, settings, run_dir, reachable=status_check.ok))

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


IMPORT_APPS: tuple[ArrApp, ...] = ("radarr", "sonarr", "lidarr")
# One tiny stand-in file per app, named like a real release. The *arr lists and parses it by name (it
# reads no media info for this): verified against Radarr 6.4, Sonarr 4.0 and Lidarr 3.1 (Lidarr lists random
# bytes named `.flac` with quality FLAC and the rejection "Couldn't find similar album").
SELFTEST_RELEASES: dict[str, str] = {
    "radarr": "Ferryarr.Selftest.2024.1080p.WEB-DL.Latino.x264-FERRYARR.mkv",
    "sonarr": "Ferryarr.Selftest.S01E02.1080p.WEB-DL.Latino.x264-FERRYARR.mkv",
    "lidarr": "Ferryarr Selftest - 2024 - Ferryarr Selftest Album - 01 - Ferryarr Selftest Track.flac",
}
# Lidarr has no per-file language: it checks its metadata profiles instead.
IMPORT_CHECKS: dict[str, tuple[str, ...]] = {
    "radarr": ("rootfolder", "qualityprofile", "language", "manualimport"),
    "sonarr": ("rootfolder", "qualityprofile", "language", "manualimport"),
    "lidarr": ("rootfolder", "qualityprofile", "metadataprofile", "manualimport"),
}


async def arr_import_checks(
    app: ArrApp, settings: Settings, run_dir: Path, *, reachable: bool
) -> list[Check]:
    """``rootfolder``, ``qualityprofile``, ``language`` (the configured import language must exist, by name;
    Lidarr: ``metadataprofile`` instead) and ``manualimport`` (a GET on a folder holding one generated
    release file: it must be listed and parsed). Read-only: nothing is imported."""
    names = IMPORT_CHECKS[app]
    if not reachable:
        return [Check(f"arr:{app}:{n}", False, f"{app} is not reachable", 0.0) for n in names]
    language = settings.default_language
    folder = run_dir / f"manualimport-{app}"

    async def with_client(fn: Callable[[Any], Awaitable[tuple[bool, str]]]) -> tuple[bool, str]:
        async with ArrClient.from_settings(app, settings, readonly=True) as client:
            return await fn(client)

    async def rootfolder(c: Any) -> tuple[bool, str]:
        roots = await c.root_folders()
        paths = [f"{r.get('path')}{'' if r.get('accessible', True) else ' (not accessible)'}" for r in roots]
        return bool(roots), (f"{len(roots)}: {', '.join(paths)}" if roots else "no root folder configured")

    async def qualityprofile(c: Any) -> tuple[bool, str]:
        profiles = await c.quality_profiles()
        names_ = [str(p.get("name")) for p in profiles]
        return bool(profiles), f"{len(profiles)}: {', '.join(names_)}" if profiles else "no quality profile"

    async def lang(c: Any) -> tuple[bool, str]:
        found = await c.language_by_name(language)
        return True, f"{found['name']} (id {found['id']})"

    async def metadataprofile(c: Any) -> tuple[bool, str]:
        profiles = await c.metadata_profiles()
        names_ = [str(p.get("name")) for p in profiles]
        return bool(profiles), f"{len(profiles)}: {', '.join(names_)}" if profiles else "no metadata profile"

    async def manualimport(c: Any) -> tuple[bool, str]:
        name = SELFTEST_RELEASES[app]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(secrets.token_bytes(4096))
        arr_folder = c.arr_path(str(folder))
        items = await c.manual_import_scan(arr_folder)
        item = next((i for i in items if PurePosixPath(str(i.get("path", ""))).name == name), None)
        if item is None:
            return False, (
                f"{app} listed {len(items)} file(s) in {arr_folder}, not {name}: does {app} see the download "
                "dir at the same path? (FERRYARR_ARR_PATH_MAP)"
            )
        quality = ((item.get("quality") or {}).get("quality") or {}).get("name")
        langs = ", ".join(str(x.get("name")) for x in item.get("languages") or []) or "none"
        rejections = ", ".join(str(r.get("reason")) for r in item.get("rejections") or []) or "none"
        ok = bool(quality) and quality != "Unknown"
        return ok, f"parsed {name}: quality {quality}, languages {langs}, rejections {rejections}"

    fns = {
        "rootfolder": rootfolder,
        "qualityprofile": qualityprofile,
        "language": lang,
        "metadataprofile": metadataprofile,
        "manualimport": manualimport,
    }
    out = []
    for n in names:
        fn = fns[n]

        async def run(fn: Callable[[Any], Awaitable[tuple[bool, str]]] = fn) -> tuple[bool, str]:
            return await with_client(fn)

        out.append(await _timed(f"arr:{app}:{n}", run, timeout=60))
    return out


def _slug(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name)[:80] or "sample"


async def _download(registry: Registry, rf: RemoteFile, plugin_name: str, dest_dir: Path) -> Path:
    plugin = registry.get(plugin_name)
    assert plugin is not None
    folder = dest_dir / rf.rel_path if rf.rel_path else dest_dir
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / rf.name
    part = dest.with_name(dest.name + ".part")
    await plugin.download(rf, part, lambda _n: None)
    part.replace(dest)
    if rf.size is not None and dest.stat().st_size != rf.size:
        raise ValueError(f"{rf.name}: size {dest.stat().st_size} != resolved {rf.size}")
    return dest


async def run_sample(registry: Registry, sample: Sample, dest_dir: Path) -> tuple[bool, str]:
    """Resolve and download one sample with the real plugins and check it. Used by the selftest and
    ``pytest -m live``."""
    urls = sample.all_urls
    if not urls:
        return False, "sample has no url"
    resolved: list[tuple[str, RemoteFile]] = []
    for url in urls:
        plugin = registry.find(url)
        if plugin is None:
            return False, f"no plugin matches {url}"
        files = [f for f in await plugin.resolve(url) if f.online]
        if sample.kind == "file" and len(files) != 1:
            return False, f"resolved to {len(files)} files, expected 1"
        resolved.extend((plugin.name, f) for f in files)
    plugins = sorted({name for name, _ in resolved})

    if sample.kind == "file":
        name, rf = resolved[0]
        if sample.filename and rf.name != sample.filename:
            return False, f"name {rf.name!r} != expected {sample.filename!r}"
        dest = await _download(registry, rf, name, dest_dir)
        size = dest.stat().st_size
        if sample.size is not None and size != sample.size:
            return False, f"size {size} != expected {sample.size}"
        return True, f"{name}: {rf.name}, {size} bytes, range={rf.supports_range}"

    if sample.kind == "folder":
        if sample.count is not None and len(resolved) != sample.count:
            return False, f"folder resolved to {len(resolved)} files, expected {sample.count}"
        total = 0
        for name, rf in resolved:
            total += (await _download(registry, rf, name, dest_dir)).stat().st_size
        if sample.size is not None and total != sample.size:
            return False, f"folder total {total} bytes != expected {sample.size}"
        subdirs = len({rf.rel_path for _, rf in resolved if rf.rel_path})
        return True, f"{'+'.join(plugins)}: {len(resolved)} files, {total} bytes, {subdirs} subfolder(s)"

    # archive
    paths = [await _download(registry, rf, name, dest_dir) for name, rf in resolved]
    results = await Extractor(root=dest_dir, passwords=sample.all_passwords).run(paths)
    bad = [r for r in results if r.state != "extracted"]
    if not results or bad:
        detail = "; ".join(f"{r.name}: {r.state} ({r.detail})" for r in bad) or "no archive found"
        return False, detail
    for rel, size in sample.expect_files.items():
        p = dest_dir / rel
        if not p.is_file():
            return False, f"extracted file missing: {rel}"
        if p.stat().st_size != size:
            return False, f"{rel}: size {p.stat().st_size} != expected {size}"
    leftover = [p.name for p in paths if p.exists()]
    if leftover:
        return False, f"archives not deleted after extraction: {leftover}"
    names = ", ".join(r.name for r in results)
    checked = len(sample.expect_files)
    return True, f"{'+'.join(plugins)}: {len(paths)} volume(s) extracted ({names}), {checked} file(s) ok"


__all__ = ["ArrError", "Report", "Sample", "load_samples", "run_sample", "run_selftest"]
