"""The host-plugin interface (see docs/SPEC.md, "Host plugin").

A plugin implements ``match(url)``, ``resolve(url) -> list[RemoteFile]`` and
``download(remote_file, dest_path, progress, offset)``, and raises the typed errors below. The engine maps
them to file states and retry behaviour:

====================== =========================================== ======================
error                  file state                                  counts as an attempt
====================== =========================================== ======================
Offline                offline (no retry)                          -
QuotaExceeded          waiting until retry_after                   no
TemporarilyUnavailable waiting until retry_after                   no
CaptchaRequired        failed ("unsupported: captcha")             -
AuthRequired           failed ("needs account")                    -
Unsupported            failed                                      -
RangeNotSupported      (handled by the engine: restart from zero)  no
any other exception    waiting with exponential backoff, then failed yes
====================== =========================================== ======================
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx


class HostError(Exception):
    """Base class for typed plugin errors."""


class Offline(HostError):
    """The file was deleted or never existed (404/410)."""


class _RetryAfter(HostError):
    def __init__(self, message: str = "", retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class QuotaExceeded(_RetryAfter):
    """The host's transfer quota is used up; wait ``retry_after`` seconds."""


class TemporarilyUnavailable(_RetryAfter):
    """The host is busy or down for a while; wait ``retry_after`` seconds."""


class CaptchaRequired(HostError):
    """The host demands a captcha. Unsupported, never a silent hang."""


class AuthRequired(HostError):
    """The host needs an account for this file."""


class Unsupported(HostError):
    """The plugin can't handle this URL or file."""


class RangeNotSupported(HostError):
    """The server ignored a Range request (answered 200 to a ranged GET)."""


class SizeMismatch(HostError):
    """The downloaded size doesn't match the expected size."""


class HashMismatch(HostError):
    """The downloaded file doesn't match the hash the host published."""


@dataclass
class RemoteFile:
    """One downloadable file, as a plugin resolved it."""

    name: str
    url: str
    size: int | None = None
    rel_path: str = ""
    handle: dict[str, Any] = field(default_factory=dict)
    supports_range: bool = False
    hash_type: str | None = None
    hash_value: str | None = None
    online: bool = True
    error: str | None = None

    @property
    def key(self) -> str:
        return f"{self.rel_path}/{self.name}" if self.rel_path else self.name


ProgressCallback = Callable[[int], Awaitable[None] | None]
"""Called with the number of bytes just written. May be sync or async."""


@dataclass(frozen=True)
class Capabilities:
    folders: bool = False
    resume: bool = False
    needs_account: bool = (
        False  # an account is required for every link (no plugin may need one for public links)
    )
    account: bool = False  # an optional account / API key slot (higher quota, premium speed)
    captcha: bool = False  # the free flow may hit a captcha (reported as CaptchaRequired, never a hang)


def _no_credentials(_plugin: str) -> dict[str, str]:
    return {}


@dataclass
class PluginContext:
    """What a plugin gets from the app: the guarded HTTP client, base URL overrides and credentials.

    ``base_urls`` comes from ``FERRYARR_HOST_BASE_URLS`` (JSON). Keys are ``<plugin>`` or ``<plugin>.<name>``;
    tests and the CI e2e stack point them at fake hosts. Pasted links still use the real domains: only the
    requests a plugin makes go to the override.
    """

    client: httpx.AsyncClient
    base_urls: Mapping[str, str] = field(default_factory=dict)
    credentials: Callable[[str], dict[str, str]] = _no_credentials

    def base(self, plugin: str, default: str, key: str | None = None) -> str:
        """The base URL for ``plugin`` (or its endpoint ``key``), without a trailing slash.

        Lookup order: ``<plugin>.<key>``, ``<plugin>``, then ``default``.
        """
        names = [f"{plugin}.{key}", plugin] if key else [plugin]
        for n in names:
            if self.base_urls.get(n):
                return self.base_urls[n].rstrip("/")
        return default.rstrip("/")

    def creds(self, plugin: str) -> dict[str, str]:
        """Credentials stored for ``plugin`` in Settings (empty when none). Never log them."""
        return {k: v for k, v in (self.credentials(plugin) or {}).items() if v}


class HostPlugin(ABC):
    name: str = ""
    label: str = ""  # display name
    domains: tuple[str, ...] = ()
    capabilities: Capabilities = Capabilities()
    default_concurrency: int | None = None  # None: use the global per-host default
    credential_fields: tuple[str, ...] = ()  # names of the optional credential slot's fields

    def __init__(self, ctx: PluginContext) -> None:
        self.ctx = ctx

    @property
    def client(self) -> httpx.AsyncClient:
        return self.ctx.client

    @abstractmethod
    def match(self, url: str) -> bool: ...

    @abstractmethod
    async def resolve(self, url: str) -> list[RemoteFile]: ...

    @abstractmethod
    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        """Write ``remote_file`` to ``dest_path``.

        With ``offset > 0`` the plugin appends from that byte (Range). If the server ignores the range the
        plugin raises ``RangeNotSupported`` before writing anything, and the engine restarts from zero.
        """

    per_hostname: bool = False  # True: one concurrency bucket per hostname (generic plugins)

    def host_key(self, url: str) -> str:
        """The bucket used for per-host concurrency limits: the plugin name, or the hostname for generic
        plugins."""
        if self.per_hostname:
            return (urlsplit(url).hostname or self.name).lower()
        return self.name

    def host_key_for(self, remote_file: RemoteFile) -> str:
        """The concurrency bucket of a resolved file (plugins may split buckets, e.g. folder files)."""
        return self.host_key(remote_file.url)

    def default_limit(self, host_key: str) -> int | None:
        """Default concurrency for a bucket of this plugin (None: the global per-host default)."""
        return self.default_concurrency

    async def aclose(self) -> None:  # pragma: no cover - default no-op
        return None
