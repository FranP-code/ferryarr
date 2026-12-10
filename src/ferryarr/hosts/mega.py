"""MEGA (mega.nz): files and folders, anonymous, with an optional account for a higher transfer quota.

- **resolve** is native: the public MEGA API (``POST <api>/cs``) gives sizes and encrypted attributes, which
  we decrypt with the key from the link (megatools can't list public links without an account). Folder links
  expand to every file, keeping the subfolder structure relative to the shared folder.
- **download** runs ``megatools dl`` (or ``megadl``) on one file at a time: a file link, or for a file inside
  a folder the per-node link ``https://mega.nz/folder/<h>#<key>/file/<node>``. megatools does the AES-CTR
  decryption and MAC check, and it resumes its own ``.megatmp.<node>`` file when run again in the same
  directory, so every file gets a stable work dir next to its ``.part`` (``.megadl-<node>/``). Progress is
  parsed from megatools' output. Over-quota errors become ``QuotaExceeded`` and the engine waits and retries.

Verified with megatools 1.11.5 on Debian trixie (see docs/host-research.md, section 3).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ferryarr.hosts.base import (
    AuthRequired,
    Capabilities,
    HostError,
    HostPlugin,
    Offline,
    ProgressCallback,
    QuotaExceeded,
    RangeNotSupported,
    RemoteFile,
    TemporarilyUnavailable,
    Unsupported,
)
from ferryarr.hosts.http import report

log = logging.getLogger("ferryarr.hosts.mega")

API_DEFAULT = "https://g.api.mega.co.nz"
_HANDLE = r"[A-Za-z0-9_-]{8}"
_B64 = r"[A-Za-z0-9_-]+"
_NEW = re.compile(
    rf"^/(?P<kind>file|folder|embed)/(?P<h>{_HANDLE})(?:#(?P<k>{_B64}))?"
    rf"(?:/(?P<sk>file|folder)/(?P<sh>{_HANDLE}))?/?$"
)
_LEGACY = re.compile(rf"^#(?P<f>F?)!(?P<h>{_HANDLE})(?:!(?P<k>{_B64}))?(?:!(?P<sh>{_HANDLE}))?$")

# MEGA API error codes (negative integers).
ENOENT, EACCESS, EBLOCKED, EOVERQUOTA, ERATELIMIT, EAGAIN, ETOOMANY, EARGS = -9, -11, -16, -17, -4, -3, -6, -2


# ----------------------------------------------------------------------------------------------------
# links
# ----------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class MegaLink:
    kind: str  # "file" | "folder"
    handle: str
    key: str | None  # base64url
    sub_kind: str | None = None  # inside a folder link: "file" | "folder" | None (unknown, legacy)
    sub_handle: str | None = None


def parse_link(url: str) -> MegaLink | None:
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or host.removeprefix("www.") not in ("mega.nz", "mega.co.nz"):
        return None
    if parts.path in ("", "/") and parts.fragment:
        m = _LEGACY.match("#" + parts.fragment)
        if not m:
            return None
        kind = "folder" if m.group("f") else "file"
        sub = m.group("sh") if kind == "folder" else None
        return MegaLink(kind, m.group("h"), m.group("k"), None, sub)
    path = parts.path + (f"#{parts.fragment}" if parts.fragment else "")
    m = _NEW.match(path)
    if not m:
        return None
    kind = "file" if m.group("kind") in ("file", "embed") else "folder"
    if kind == "file" and m.group("sk"):
        return None
    return MegaLink(kind, m.group("h"), m.group("k"), m.group("sk"), m.group("sh"))


def file_url(handle: str, key: str) -> str:
    return f"https://mega.nz/file/{handle}#{key}"


def folder_node_url(folder: str, key: str, node: str) -> str:
    return f"https://mega.nz/folder/{folder}#{key}/file/{node}"


# ----------------------------------------------------------------------------------------------------
# crypto
# ----------------------------------------------------------------------------------------------------
def b64url_decode(s: str) -> bytes:
    s = s.replace("-", "+").replace("_", "/").replace(",", "")
    return base64.b64decode(s + "=" * (-len(s) % 4))


def b64url_encode(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def fold_key(key: bytes) -> bytes:
    """A 256-bit file key XOR-folded to the 128-bit AES key used for attributes and content."""
    if len(key) == 16:
        return key
    w = struct.unpack(">8I", key)
    return struct.pack(">4I", w[0] ^ w[4], w[1] ^ w[5], w[2] ^ w[6], w[3] ^ w[7])


def aes_ecb_decrypt(key: bytes, data: bytes) -> bytes:
    d = Cipher(algorithms.AES(key), modes.ECB()).decryptor()  # noqa: S305 - MEGA's key wrapping is ECB
    return d.update(data) + d.finalize()


def decrypt_attrs(at: str, key: bytes) -> dict[str, Any] | None:
    """Decrypt MEGA node attributes (AES-CBC, zero IV, ``MEGA{json}``). ``None`` when the key is wrong."""
    try:
        raw = b64url_decode(at)
        if not raw or len(raw) % 16:
            return None
        d = Cipher(algorithms.AES(fold_key(key)), modes.CBC(b"\0" * 16)).decryptor()
        plain = (d.update(raw) + d.finalize()).rstrip(b"\0")
    except ValueError:
        return None
    if not plain.startswith(b"MEGA{"):
        return None
    try:
        data = json.loads(plain[4:].decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _link_key(link: MegaLink) -> bytes:
    if not link.key:
        raise Unsupported("MEGA link without a decryption key")
    try:
        key = b64url_decode(link.key)
    except ValueError:
        raise Unsupported("invalid MEGA key") from None
    expected = 32 if link.kind == "file" else 16
    if len(key) != expected:
        raise Unsupported("invalid MEGA key")
    return key


# ----------------------------------------------------------------------------------------------------
# errors
# ----------------------------------------------------------------------------------------------------
def api_error(code: int, quota_wait: float) -> HostError:
    if code == ENOENT:
        return Offline("MEGA: file or folder not found (ENOENT)")
    if code == EBLOCKED:
        return Offline("MEGA: taken down (EBLOCKED)")
    if code == EACCESS:
        return Unsupported("MEGA: access denied (EACCESS)")
    if code == EOVERQUOTA:
        return QuotaExceeded("MEGA transfer quota exceeded (EOVERQUOTA)", quota_wait)
    if code == ERATELIMIT:
        return QuotaExceeded("MEGA rate limit (ERATELIMIT)", 60.0)
    if code in (EAGAIN, ETOOMANY):
        return TemporarilyUnavailable(f"MEGA API busy ({code})", 30.0)
    if code == EARGS:
        return Unsupported("MEGA rejected the request (EARGS)")
    return HostError(f"MEGA API error {code}")


_PROGRESS = re.compile(r"^(?P<name>.+?): (?P<pct>[\d.]+)% - (?:.*?\((?P<bytes>\d+) bytes\)|0 bytes) of ")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def parse_progress(line: str) -> int | None:
    """Bytes done from a megatools progress line.

    For example ``name: 10.72% - 45.2 KiB (46336 bytes) of 422.3 KiB (45.1 KiB/s)``; megatools puts a
    no-break space between numbers and units, which the pattern ignores.
    """
    m = _PROGRESS.match(_ANSI.sub("", line).strip())
    if not m:
        return None
    return int(m.group("bytes")) if m.group("bytes") else 0


_SECONDS = re.compile(r"(\d+)\s*(?:s\b|sec|seconds)", re.IGNORECASE)


def classify_output(output: str, quota_wait: float) -> HostError:
    """Map megatools' error output to a typed error."""
    text = _ANSI.sub("", output)
    errors = [ln.strip() for ln in re.split(r"[\r\n]+", text) if ln.strip().startswith(("ERROR", "WARNING"))]
    msg = errors[-1] if errors else (text.strip().splitlines() or ["megatools failed"])[-1]
    msg = re.sub(r"'https?://mega[^']*'", "'<link>'", msg)  # never echo the link key
    low = text.lower()
    if re.search(r"over ?quota|eoverquota|\b509\b|bandwidth limit|transfer quota", low):
        m = _SECONDS.search(text)
        return QuotaExceeded(f"MEGA transfer quota exceeded: {msg}", float(m.group(1)) if m else quota_wait)
    if re.search(r"etoomanyconnections|eagain|eratelimit|etempunavail|\b429\b", low):
        return TemporarilyUnavailable(f"MEGA busy: {msg}", 60.0)
    if "eblocked" in low:
        return Offline(f"MEGA: taken down ({msg})")
    if "enoent" in low:
        return Offline(f"MEGA: not found ({msg})")
    if "invalid key" in low or "invalid mega download link" in low:
        return Unsupported("invalid MEGA key")
    if re.search(r"login|password|esid|can't open session", low):
        return AuthRequired(f"MEGA account login failed (check the account in Settings): {msg}")
    return HostError(f"megatools: {msg}")


def megatools_argv() -> list[str]:
    if path := shutil.which("megatools"):
        return [path, "dl"]
    if path := shutil.which("megadl"):
        return [path]
    raise Unsupported("megatools is not installed")


# ----------------------------------------------------------------------------------------------------
# plugin
# ----------------------------------------------------------------------------------------------------
class MegaPlugin(HostPlugin):
    name = "mega"
    label = "MEGA"
    domains = ("mega.nz", "mega.co.nz")
    capabilities = Capabilities(folders=True, resume=True, account=True)
    credential_fields = ("email", "password")
    default_concurrency = 1
    quota_wait: float = 1800.0  # anonymous MEGA quota resets after a few hours; retry every 30 min
    workdir_prefix = ".megadl-"

    def __init__(self, ctx: Any) -> None:
        super().__init__(ctx)
        self._seq = secrets.randbelow(2**31)

    def match(self, url: str) -> bool:
        return parse_link(url) is not None

    # --- resolve -------------------------------------------------------------------------------------
    async def _api(self, payload: dict[str, Any], node: str | None = None) -> Any:
        self._seq += 1
        params: dict[str, Any] = {"id": self._seq}
        if node:
            params["n"] = node
        resp = await self.client.post(
            f"{self.ctx.base('mega', API_DEFAULT)}/cs",
            params=params,
            content=json.dumps([payload]),
            headers={"Content-Type": "application/json"},
        )
        if resp.status_code == 509:
            raise QuotaExceeded("MEGA transfer quota exceeded (HTTP 509)", self.quota_wait)
        if resp.status_code >= 500:
            raise TemporarilyUnavailable(f"MEGA API HTTP {resp.status_code}", 30.0)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, int):
            raise api_error(data, self.quota_wait)
        if not isinstance(data, list) or not data:
            raise HostError("MEGA API: unexpected response")
        item = data[0]
        if isinstance(item, int):
            if item < 0:
                raise api_error(item, self.quota_wait)
            raise HostError("MEGA API: unexpected response")
        if isinstance(item, dict) and isinstance(item.get("e"), int) and item["e"] < 0:
            raise api_error(item["e"], self.quota_wait)
        return item

    async def resolve(self, url: str) -> list[RemoteFile]:
        link = parse_link(url)
        if link is None:
            raise Unsupported("not a MEGA link")
        key = _link_key(link)
        if link.kind == "file":
            return [await self._resolve_file(link, key)]
        return await self._resolve_folder(link, key)

    async def _resolve_file(self, link: MegaLink, key: bytes) -> RemoteFile:
        info = await self._api({"a": "g", "p": link.handle})
        attrs = decrypt_attrs(str(info.get("at", "")), key)
        if attrs is None:
            raise Unsupported("invalid MEGA key")
        assert link.key is not None
        url = file_url(link.handle, link.key)
        return RemoteFile(
            name=str(attrs.get("n") or link.handle),
            url=url,
            size=int(info["s"]) if info.get("s") is not None else None,
            handle={"node": link.handle, "link": url},
            supports_range=False,
        )

    async def _resolve_folder(self, link: MegaLink, master: bytes) -> list[RemoteFile]:
        listing = await self._api({"a": "f", "c": 1, "r": 1, "ca": 1}, node=link.handle)
        raw_nodes = listing.get("f") or []
        nodes: dict[str, dict[str, Any]] = {}
        for n in raw_nodes:
            node_key = _node_key(n, master)
            if node_key is None:
                continue
            attrs = decrypt_attrs(str(n.get("a", "")), node_key)
            if attrs is None:
                continue
            nodes[n["h"]] = {**n, "name": str(attrs.get("n") or n["h"])}
        if raw_nodes and not nodes:
            raise Unsupported("invalid MEGA key")
        if not nodes:
            raise Offline("MEGA: empty or missing folder")

        assert link.key is not None
        folders = {h: n for h, n in nodes.items() if n.get("t") == 1}
        if link.sub_handle:
            sub = nodes.get(link.sub_handle)
            if sub is None:
                raise Offline("MEGA: file or folder not found in this folder link")
            if sub.get("t") == 0:
                return [self._folder_file(link, sub, "")]
            root = link.sub_handle
        else:
            root = next((h for h, n in folders.items() if n.get("p") not in nodes), None)
            if root is None:
                raise HostError("MEGA: folder listing has no root")

        def rel_path(parent: str) -> str | None:
            parts: list[str] = []
            cur = parent
            for _ in range(256):
                if cur == root:
                    return "/".join(reversed(parts))
                node = folders.get(cur)
                if node is None:
                    return None  # outside the requested subtree
                parts.append(node["name"])
                cur = node.get("p", "")
            return None

        out: list[RemoteFile] = []
        for n in nodes.values():
            if n.get("t") != 0:
                continue
            rel = rel_path(n.get("p", ""))
            if rel is None:
                continue
            out.append(self._folder_file(link, n, rel))
        out.sort(key=lambda f: (f.rel_path, f.name.lower()))
        return out

    def _folder_file(self, link: MegaLink, n: dict[str, Any], rel: str) -> RemoteFile:
        assert link.key is not None
        url = folder_node_url(link.handle, link.key, n["h"])
        return RemoteFile(
            name=n["name"],
            url=url,
            size=int(n["s"]) if n.get("s") is not None else None,
            rel_path=rel,
            handle={"node": n["h"], "link": url, "folder": link.handle},
            supports_range=False,
        )

    # --- download ------------------------------------------------------------------------------------
    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        if offset > 0:
            # Our .part only appears once megatools has finished; a partial one is stale.
            raise RangeNotSupported("MEGA files resume through megatools, not the .part file")
        link = str(remote_file.handle.get("link") or remote_file.url)
        node = str(remote_file.handle.get("node") or "file")
        workdir = dest_path.parent / f"{self.workdir_prefix}{node}"
        workdir.mkdir(parents=True, exist_ok=True)

        reported = 0
        done = _finished_file(workdir, remote_file.size)
        if done is None:
            # megatools resumes .megatmp.<node>; count what's already there so totals line up.
            reported = sum(p.stat().st_size for p in workdir.glob(".megatmp.*"))
            if reported:
                await report(progress, reported)
            try:
                reported = await self._run(link, workdir, progress, reported)
            except (Offline, Unsupported, AuthRequired):
                shutil.rmtree(workdir, ignore_errors=True)
                raise
            done = _finished_file(workdir, remote_file.size)
            if done is None:
                raise HostError("megatools finished without producing the file")
        size = done.stat().st_size
        if size > reported:
            await report(progress, size - reported)
        done.replace(dest_path)
        shutil.rmtree(workdir, ignore_errors=True)

    async def _run(self, link: str, workdir: Path, progress: ProgressCallback, reported: int) -> int:
        argv = [*megatools_argv(), "--no-ask-password", "--path", str(workdir)]
        creds = self.ctx.creds(self.name)
        config: Path | None = None
        if creds.get("email") and creds.get("password"):
            # Credentials go through a private config file (0600, deleted afterwards), never the argv.
            fd, name = tempfile.mkstemp(prefix="ferryarr-megarc-")
            config = Path(name)
            with os.fdopen(fd, "w") as fh:
                fh.write(f"[Login]\nUsername = {creds['email']}\nPassword = {creds['password']}\n")
            argv += ["--config", str(config)]
        else:
            argv.append("--ignore-config-file")
        argv.append(link)

        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=str(workdir)
        )
        tail: list[str] = []
        base = reported  # bytes already present before this run (megatools counts from its resume point)
        last = 0
        buf = ""
        try:
            assert proc.stdout is not None
            while True:
                chunk = await proc.stdout.read(4096)
                if not chunk:
                    break
                buf += chunk.decode("utf-8", errors="replace")
                *lines, buf = re.split(r"[\r\n]", buf)
                for line in lines:
                    n = parse_progress(line)
                    if n is None:
                        if line.strip():
                            tail = [*tail[-19:], line]
                        continue
                    if n > last:
                        await report(progress, n - last)
                        last = n
            rc = await proc.wait()
        except BaseException:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(proc.wait(), 5)
            raise
        finally:
            if config is not None:
                config.unlink(missing_ok=True)
        if buf.strip():
            tail.append(buf)
        output = "\n".join(tail)
        if rc != 0 or re.search(r"^\s*(ERROR|WARNING)", _ANSI.sub("", output), re.MULTILINE):
            if rc == 0 and _finished_file(workdir, None) is not None:
                return base + last
            raise classify_output(output, self.quota_wait)
        return base + last


def _node_key(node: dict[str, Any], master: bytes) -> bytes | None:
    """Decrypt a node key (``"<owner>:<b64>"``, possibly several separated by ``/``) with the folder key."""
    for part in str(node.get("k", "")).split("/"):
        _owner, _, enc = part.partition(":")
        if not enc:
            continue
        try:
            raw = b64url_decode(enc)
        except ValueError:
            continue
        if len(raw) not in (16, 32):
            continue
        key = aes_ecb_decrypt(master, raw)
        if decrypt_attrs(str(node.get("a", "")), key) is not None:
            return key
    return None


def _finished_file(workdir: Path, size: int | None) -> Path | None:
    """The completed download in ``workdir`` (megatools renames ``.megatmp.*`` to the real name when done)."""
    if not workdir.is_dir():
        return None
    files = [p for p in workdir.iterdir() if p.is_file() and not p.name.startswith(".megatmp.")]
    for p in files:
        if size is None or p.stat().st_size == size:
            return p
    return None
