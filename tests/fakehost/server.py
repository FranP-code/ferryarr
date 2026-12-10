"""A tiny fake file host for tests and the CI e2e stack. Standard library only.

Files are generated deterministically from their name, so any size can be served without storing it:
``GET /f/<size>/<name>`` serves ``<size>`` bytes. Query options:

- ``cd=1``        send ``Content-Disposition: attachment; filename*=UTF-8''<cd_name>`` (``cd_name`` param or
                  the path name)
- ``range=0``     ignore Range requests (always 200 with the full body)
- ``rate=<B/s>``  throttle the body
- ``fail=<n>``    the first n GETs for this URL answer 503 (per-server counter)
- ``reset=<n>``   the first n GETs drop the connection mid-body
- ``status=<c>``  always answer with that status (404, 410, ...)
- ``nohead=1``    answer 405 to HEAD
- ``short=1``     declare the full Content-Length but send fewer bytes then close

``GET /stats`` returns per-path counters and the current/max concurrent body streams.
``POST /reset`` clears the counters.

Run: ``python tests/fakehost/server.py --port 8080``.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

BLOCK = 64 * 1024


def content(name: str, start: int, end: int) -> bytes:
    """Bytes [start, end) of the deterministic file for ``name``."""
    out = bytearray()
    seed = hashlib.sha256(name.encode()).digest()
    block_no = start // 32
    pos = block_no * 32
    while pos < end:
        chunk = hashlib.sha256(seed + block_no.to_bytes(8, "big")).digest()
        lo = max(start - pos, 0)
        hi = min(end - pos, 32)
        out += chunk[lo:hi]
        pos += 32
        block_no += 1
    return bytes(out)


class Stats:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.gets: dict[str, int] = {}
        self.heads: dict[str, int] = {}
        self.ranges: dict[str, list[str]] = {}
        self.active = 0
        self.max_active = 0
        self.active_by_host: dict[str, int] = {}
        self.max_by_host: dict[str, int] = {}

    def as_dict(self) -> dict[str, Any]:
        with self.lock:
            return {
                "gets": self.gets,
                "heads": self.heads,
                "ranges": self.ranges,
                "active": self.active,
                "max_active": self.max_active,
                "max_by_host": self.max_by_host,
            }


STATS = Stats()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "fakehost/1"

    def log_message(self, format: str, *args: Any) -> None:  # quiet
        return

    # -- helpers --
    def _send_json(self, code: int, data: Any) -> None:
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _parse(self) -> tuple[int, str, dict[str, str]] | None:
        parts = urlsplit(self.path)
        m = re.fullmatch(r"/f/(\d+)/(.+)", parts.path)
        if not m:
            return None
        q = {k: v[-1] for k, v in parse_qs(parts.query).items()}
        return int(m.group(1)), unquote(m.group(2)), q

    def _host_key(self) -> str:
        return (self.headers.get("Host") or "").lower()

    def do_POST(self) -> None:
        if urlsplit(self.path).path == "/reset":
            STATS.reset()
            self._send_json(200, {"ok": True})
            return
        self._send_json(404, {"error": "not found"})

    def do_HEAD(self) -> None:
        self._serve(head=True)

    def do_GET(self) -> None:
        if urlsplit(self.path).path == "/stats":
            self._send_json(200, STATS.as_dict())
            return
        if urlsplit(self.path).path == "/healthz":
            self._send_json(200, {"status": "ok"})
            return
        self._serve(head=False)

    def _serve(self, head: bool) -> None:
        parsed = self._parse()
        if parsed is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        size, name, q = parsed
        key = self.path
        with STATS.lock:
            counter = STATS.heads if head else STATS.gets
            counter[key] = counter.get(key, 0) + 1
            n = counter[key]
            if not head and self.headers.get("Range"):
                STATS.ranges.setdefault(key, []).append(self.headers["Range"])

        if "status" in q:
            self.send_response(int(q["status"]))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if head and q.get("nohead") == "1":
            self.send_response(405)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if not head and n <= int(q.get("fail", "0")):
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        start, end, code = 0, size, 200
        rng = self.headers.get("Range")
        if rng and q.get("range", "1") != "0":
            m = re.fullmatch(r"bytes=(\d+)-(\d*)", rng.strip())
            if m:
                start = int(m.group(1))
                end = min(size, int(m.group(2)) + 1) if m.group(2) else size
                if start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                code = 206

        self.send_response(code)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(end - start))
        if q.get("range", "1") != "0":
            self.send_header("Accept-Ranges", "bytes")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end - 1}/{size}")
        if q.get("cd") == "1":
            cd_name = q.get("cd_name", name)
            ascii_name = cd_name.encode("ascii", "replace").decode().replace('"', "")
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(cd_name)}",
            )
        self.end_headers()
        if head:
            return

        rate = int(q.get("rate", "0"))
        reset = not head and n <= int(q.get("reset", "0"))
        short = q.get("short") == "1"
        stop_at = end
        if reset or short:
            stop_at = start + max(1, (end - start) // 2)
        host = self._host_key()
        with STATS.lock:
            STATS.active += 1
            STATS.max_active = max(STATS.max_active, STATS.active)
            STATS.active_by_host[host] = STATS.active_by_host.get(host, 0) + 1
            STATS.max_by_host[host] = max(STATS.max_by_host.get(host, 0), STATS.active_by_host[host])
        try:
            pos = start
            t0 = time.monotonic()
            while pos < stop_at:
                step = min(BLOCK if not rate else max(1024, rate // 10), stop_at - pos)
                self.wfile.write(content(name, pos, pos + step))
                pos += step
                if rate:
                    ahead = (pos - start) / rate - (time.monotonic() - t0)
                    if ahead > 0:
                        time.sleep(ahead)
            self.wfile.flush()
            if reset or short:
                self.close_connection = True
                with contextlib.suppress(OSError):
                    self.connection.shutdown(2)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with STATS.lock:
                STATS.active -= 1
                STATS.active_by_host[host] -= 1


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(host: str = "127.0.0.1", port: int = 0) -> Server:
    return Server((host, port), Handler)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8080)
    a = p.parse_args()
    srv = serve(a.host, a.port)
    print(f"fakehost listening on {a.host}:{a.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
