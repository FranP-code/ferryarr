# Contributing to ferryarr

Thanks for helping. This file covers the dev setup, the rules every change follows, and how to add a host
plugin. [`docs/development.md`](docs/development.md) has the layout, migrations, the CI jobs and the live
check; [`docs/SPEC.md`](docs/SPEC.md) is the spec (its "Overrides" section wins over the rest).

## Dev setup

You need [uv](https://docs.astral.sh/uv/), Node 22 and pnpm (the version in `web/package.json`).
7-Zip (`7zz` or `7z` with the RAR codec) is optional locally: the archive tests skip without it.

```sh
uv sync                                   # Python 3.13 + exact pins from uv.lock
(cd web && pnpm install)
./scripts/verify.sh                       # the one gate, see below
```

Run the app:

```sh
(cd web && pnpm build)
FERRYARR_CONFIG_DIR=.dev/config FERRYARR_DOWNLOAD_DIR=.dev/data FERRYARR_WEB_DIR=web/dist \
  uv run ferryarr serve                   # http://127.0.0.1:8484
(cd web && pnpm dev)                      # optional: Vite on :5173, proxies /api to :8484
```

### The gate

`./scripts/verify.sh` is the only gate. It runs ruff (lint and format check), pyright and pytest, then
biome, tsc, vitest and the Vite build. CI's `verify` job runs exactly this script, so if it passes
locally it should pass there. Run it before every push.

The other CI jobs are `secrets` (gitleaks over the full history), `e2e` (the image with the real
Radarr/Sonarr/Lidarr and a fake file host) and `image` (builds and pushes the image).

## Rules

- **Tests never hit real file hosts or real *arr instances.** Use recorded fixtures
  (`tests/fixtures/<host>/`), the local fake file host (`tests/fakehost/`) and the fake *arr
  (`tests/fakearr.py`). The only exceptions are the opt-in `pytest -m live` marker and the CI `e2e` job.
- **Async work in tests: poll until a settled state, with a timeout** (`tests.conftest.wait_for`). Never
  assert right after you enqueue something.
- **No credential-shaped literals anywhere**, not even fake ones: no `scheme://user:pass@host`, no
  `sk-…`, no 32-hex "API keys" written inline. Generate them at runtime (`secrets.token_hex(16)`) or
  build them from parts. gitleaks scans every commit.
- **No personal data.** No personal hostnames, IPs, keys or paths in code, tests or docs. Anything
  deployment-specific is an env setting with a documented default (add it to
  [`docs/configuration.md`](docs/configuration.md); a test fails when a setting is missing there).
- **Never trigger an *arr search.** Adding a movie, series or artist always turns search off.
- **The selftest is read-only.** In selftest mode the *arr clients refuse anything but GET.
- **Conventional Commits** (`feat:`, `fix:`, `docs:`, `test:`, `ci:`, `chore:`…). One pull request per
  change; never push to `main`. In the PR description, say what changed, why, and how you verified it.
- Docs are in English. Keep sentences short and plain.

## Adding a host plugin

Read [`docs/host-research.md`](docs/host-research.md) first. It records, per host, the download method
that was verified from a residential connection, and that's the bar for a new host: probe it for real,
then write down what you found.

### 1. Research and record

- Probe the host with `curl` from a normal (non-VPN) connection: the share page, any API it calls, the
  final download URL, whether Range works, quota and error answers, and what a deleted file looks like.
- Add a section to `docs/host-research.md`: URL shapes, the method, headers that matter, limits, errors.
- Record the responses you need, trimmed, into `tests/fixtures/<host>/`. Remove personal data, cookies and
  anything that looks like a credential.

### 2. Write the plugin

Create `src/ferryarr/hosts/<host>.py`. The interface is in
[`src/ferryarr/hosts/base.py`](src/ferryarr/hosts/base.py). Rules:

- Build every request URL from `self.ctx.base(self.name, DEFAULT_BASE)`, so tests and the e2e stack can
  point the plugin at a fake server (`FERRYARR_HOST_BASE_URLS`). Pasted links keep their real domains.
- Use `self.client` (the shared client with the SSRF guard). Never create your own.
- Map host answers to the typed errors: `Offline`, `QuotaExceeded(retry_after)`,
  `TemporarilyUnavailable(retry_after)`, `CaptchaRequired`, `AuthRequired`, `Unsupported`. Never wait
  without a bound.
- Resume with `offset` (Range), or raise `RangeNotSupported` before writing anything.
- Set `hash_type` / `hash_value` on the `RemoteFile` when the host publishes a hash.

A template:

```python
"""Example host (``examplehost.test``).

Verified (docs/host-research.md, section N): ``GET /api/file/<id>`` returns JSON with the name, size and
sha256; ``GET /dl/<id>`` serves the file with Range support. A deleted file answers 404.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

from ferryarr.hosts.base import (
    Capabilities,
    HostPlugin,
    Offline,
    ProgressCallback,
    RemoteFile,
    TemporarilyUnavailable,
)
from ferryarr.hosts.filenames import sanitize_filename
from ferryarr.hosts.http import raise_for_status, stream_download

DEFAULT_BASE = "https://examplehost.test"
_FILE_PATH = re.compile(r"^/f/(?P<id>[A-Za-z0-9]+)/?$")


class ExampleHostPlugin(HostPlugin):
    name = "examplehost"
    label = "Example Host"
    domains = ("examplehost.test",)
    capabilities = Capabilities(folders=False, resume=True)
    default_concurrency = None  # None: the global per-host default
    credential_fields = ()  # e.g. ("api_key",) for an optional account slot

    def match(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        return host in self.domains and bool(_FILE_PATH.match(parts.path))

    def _id(self, url: str) -> str:
        m = _FILE_PATH.match(urlsplit(url).path)
        if not m:
            raise Offline("not an Example Host file link")
        return m.group("id")

    async def resolve(self, url: str) -> list[RemoteFile]:
        file_id = self._id(url)
        base = self.ctx.base(self.name, DEFAULT_BASE)
        resp = await self.client.get(f"{base}/api/file/{file_id}")
        raise_for_status(resp)  # 404/410 -> Offline, 429 -> QuotaExceeded, ...
        info = resp.json()
        if info.get("status") == "busy":
            raise TemporarilyUnavailable("Example Host is busy", 300.0)
        return [
            RemoteFile(
                name=sanitize_filename(info["name"], fallback=f"examplehost-{file_id}"),
                url=url,
                size=int(info["size"]),
                supports_range=True,
                handle={"id": file_id},
                hash_type="sha256",
                hash_value=info.get("sha256"),
            )
        ]

    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        base = self.ctx.base(self.name, DEFAULT_BASE)
        # stream_download appends from `offset` with a Range request and raises RangeNotSupported
        # (before writing) when the server ignores it.
        await stream_download(
            self.client, f"{base}/dl/{remote_file.handle['id']}", dest_path, progress, offset
        )
```

If the plugin has an optional account, read it with `self.ctx.creds(self.name)` (a dict of the
`credential_fields`). Never log it. No host may require an account for public links.

### 3. Register it

Add the class to `build_plugins` in [`src/ferryarr/hosts/registry.py`](src/ferryarr/hosts/registry.py),
**before** `YtDlpPlugin` and `GenericHttpPlugin` (the first plugin whose `match` claims a URL wins).

### 4. Test it against the recordings

Create `tests/test_host_<host>.py`. `tests/hostfixtures.py` replays recorded responses through an
`httpx.MockTransport`; an unmatched request fails the test, so nothing reaches the network.

```python
"""Example Host plugin: responses recorded from the real host, replayed (no network)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ferryarr.hosts.base import Offline, RangeNotSupported
from ferryarr.hosts.examplehost import ExampleHostPlugin
from tests.hostfixtures import Fixture, Replay, bytes_response, collect

LINK = "https://examplehost.test/f/abc123"
DATA = b"x" * 100_000  # the size in tests/fixtures/examplehost/file.json


def _replay(*, ranges: bool = True) -> Replay:
    return Replay(
        [
            ("GET", r"/api/file/abc123$", Fixture("examplehost", "file.json")),
            ("GET", r"/api/file/gone$", Fixture("examplehost", "not_found.json", status=404)),
            ("GET", r"/dl/abc123$", lambda req: bytes_response(req, DATA, ranges=ranges)),
        ]
    )


def test_match() -> None:
    p = ExampleHostPlugin(Replay().ctx())
    assert p.match(LINK)
    assert not p.match("https://examplehost.test/")
    assert not p.match("https://example.com/f/abc123")


async def test_resolve() -> None:
    p = ExampleHostPlugin(_replay().ctx())
    (rf,) = await p.resolve(LINK)
    assert rf.name and rf.size == len(DATA) and rf.supports_range


async def test_offline() -> None:
    p = ExampleHostPlugin(_replay().ctx())
    with pytest.raises(Offline):
        await p.resolve("https://examplehost.test/f/gone")


async def test_download_resumes(tmp_path: Path) -> None:
    p = ExampleHostPlugin(_replay().ctx())
    (rf,) = await p.resolve(LINK)
    dest = tmp_path / "file.part"
    dest.write_bytes(DATA[:1000])
    await collect(p, rf, dest, offset=1000)
    assert dest.read_bytes() == DATA


async def test_download_without_range(tmp_path: Path) -> None:
    p = ExampleHostPlugin(_replay(ranges=False).ctx())
    (rf,) = await p.resolve(LINK)
    dest = tmp_path / "file.part"
    dest.write_bytes(DATA[:1000])
    with pytest.raises(RangeNotSupported):
        await collect(p, rf, dest, offset=1000)


async def test_base_url_override() -> None:
    replay = _replay()
    p = ExampleHostPlugin(replay.ctx(base_urls={"examplehost": "http://fake.test/eh"}))
    await p.resolve(LINK)
    assert replay.urls("GET")[0].startswith("http://fake.test/eh/api/file/")
```

`Replay.ctx(creds={...})` gives the plugin credentials for account tests. Build any credential value at
runtime (`secrets.token_hex(16)`), never as a literal.

### 5. Add a live sample and update the docs

- Add a public sample to [`tests/live/sample-links.json`](tests/live/sample-links.json): a small file
  (10 MB or less, preferably immutable) with its exact size (`curl -sIL <url>`) and expected name. Mark it
  `"required": false` if the host is known to be flaky. `uv run pytest -m live` runs it; the maintainer's
  live check runs the same list through `ferryarr selftest`.
- Add the host to the README's hosts table and, for any new setting, to `docs/configuration.md`.
- Update the Map in `AGENTS.md` if you added files.

## Reporting bugs and asking for hosts

Use the issue templates. For a bug, include the version from the System page and the relevant log lines
(remove API keys, passwords and private links first). For a host request, include a link to a **public**
test file, never a private one.
