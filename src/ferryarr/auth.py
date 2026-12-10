"""Authentication (``FERRYARR_AUTH=none|basic|form``) and the API key.

- ``none``: everything is open (meant for a reverse proxy with its own access control).
- ``basic``: HTTP Basic with ``FERRYARR_AUTH_USERNAME`` / ``FERRYARR_AUTH_PASSWORD`` for everything: the UI,
  the API and the SSE stream.
- ``form``: a login page (``/login``) that sets a signed session cookie (HttpOnly, SameSite=Lax, 30 days).
  Browsers without a session are redirected to the login page; API and SSE requests get 401.
- In ``basic`` and ``form`` mode the API key (``X-Api-Key`` header or ``?apikey=``) works on every route
  too, for external tools, bookmarklets and phone shortcuts.
- ``/healthz`` is always open. So are the login page and the favicon.
- Requests authenticated by a browser credential (cookie or Basic) that a browser marks as cross-site
  (``Sec-Fetch-Site: cross-site``) are refused unless they are safe (GET/HEAD): no CSRF through a session.

It is a plain ASGI middleware, so streamed responses (SSE) pass through untouched.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import secrets
import time
from collections import deque
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, quote, urlsplit

from starlette.types import ASGIApp, Message, Receive, Scope, Send

if TYPE_CHECKING:
    from ferryarr.app import AppState

COOKIE = "ferryarr_session"
SESSION_DAYS = 30
OPEN_PATHS = frozenset({"/healthz", "/login", "/favicon.svg"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
LOGIN_WINDOW = 300.0
LOGIN_MAX_FAILURES = 10


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


class Authenticator:
    """Checks credentials. ``secret`` signs session cookies; it is mixed with the password, so changing the
    password signs everyone out."""

    def __init__(self, mode: str, username: str, password: str, secret: str, api_key: Any) -> None:
        self.mode = mode
        self.username = username
        self.password = password
        self._api_key = api_key  # () -> str: the current key (it can be regenerated)
        self._signing = hashlib.sha256(f"{secret}\0{username}\0{password}".encode()).digest()
        self._failures: deque[float] = deque()

    def api_key_ok(self, given: str | None) -> bool:
        key = self._api_key()
        return bool(given and key and _eq(given, key))

    def password_ok(self, username: str, password: str) -> bool:
        # Both compared every time (no early exit that would tell which one was wrong).
        user_ok = _eq(username, self.username)
        pass_ok = _eq(password, self.password)
        return user_ok and pass_ok

    def basic_ok(self, header: str | None) -> bool:
        if not header or not header.lower().startswith("basic "):
            return False
        try:
            user, _, password = base64.b64decode(header[6:].strip()).decode().partition(":")
        except ValueError:
            return False
        return self.password_ok(user, password)

    def make_session(self, now: float | None = None) -> str:
        expires = int((now or time.time()) + SESSION_DAYS * 86400)
        body = _b64(json.dumps({"u": self.username, "e": expires}, separators=(",", ":")).encode())
        sig = _b64(hmac.new(self._signing, body.encode(), hashlib.sha256).digest())
        return f"{body}.{sig}"

    def session_ok(self, value: str | None) -> bool:
        if not value or "." not in value:
            return False
        body, sig = value.rsplit(".", 1)
        want = _b64(hmac.new(self._signing, body.encode(), hashlib.sha256).digest())
        if not _eq(sig, want):
            return False
        try:
            data = json.loads(_unb64(body))
        except ValueError:
            return False
        return data.get("u") == self.username and int(data.get("e", 0)) > time.time()

    # --- login throttling ---------------------------------------------------------------------------
    def login_blocked(self) -> bool:
        now = time.monotonic()
        while self._failures and now - self._failures[0] > LOGIN_WINDOW:
            self._failures.popleft()
        return len(self._failures) >= LOGIN_MAX_FAILURES

    def login_failed(self) -> None:
        self._failures.append(time.monotonic())


def _headers(scope: Scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}


def _cookies(header: str) -> dict[str, str]:
    out = {}
    for part in header.split(";"):
        k, _, v = part.strip().partition("=")
        if k:
            out[k] = v
    return out


class AuthMiddleware:
    """Runs inside ``UrlBaseMiddleware``: paths are compared without the base path."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        st: AppState | None = getattr(scope["app"].state, "ferryarr", None)
        auth = st.auth if st is not None else None
        root = (scope.get("root_path") or "").rstrip("/")
        path = scope["path"][len(root) :] if root and scope["path"].startswith(root) else scope["path"]
        if path == "/healthz" or auth is None or auth.mode == "none":
            await self.app(scope, receive, send)
            return
        if path == "/login":
            await self._login(scope, receive, send, auth, root)
            return
        if path == "/logout":
            await _respond(send, 303, b"", [(b"location", f"{root}/login".encode()), _clear_cookie(root)])
            return
        if path in OPEN_PATHS:
            await self.app(scope, receive, send)
            return

        headers = _headers(scope)
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        given_key = headers.get("x-api-key") or (query.get("apikey") or [None])[0]
        if auth.api_key_ok(given_key):
            await self.app(scope, receive, send)
            return

        browser_ok = (
            auth.basic_ok(headers.get("authorization"))
            if auth.mode == "basic"
            else auth.session_ok(_cookies(headers.get("cookie", "")).get(COOKIE))
        )
        if browser_ok:
            if scope["method"] not in SAFE_METHODS and headers.get("sec-fetch-site") == "cross-site":
                await _json(send, 403, {"detail": "cross-site request refused"})
                return
            await self.app(scope, receive, send)
            return

        is_api = path == "/api" or path.startswith("/api/")
        if auth.mode == "basic":
            await _respond(
                send,
                401,
                b'{"detail":"authentication required"}',
                [
                    (b"www-authenticate", b'Basic realm="ferryarr", charset="UTF-8"'),
                    (b"content-type", b"application/json"),
                ],
            )
        elif is_api or scope["method"] not in SAFE_METHODS:
            await _json(send, 401, {"detail": "authentication required"})
        else:
            qs = scope.get("query_string", b"").decode("latin-1")
            target = path + (f"?{qs}" if qs else "")
            location = f"{root}/login?next={quote(target, safe='')}"
            await _respond(send, 302, b"", [(b"location", location.encode())])

    async def _login(
        self, scope: Scope, receive: Receive, send: Send, auth: Authenticator, root: str
    ) -> None:
        if auth.mode != "form":
            await _json(send, 404, {"detail": "Not Found"})
            return
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        nxt = _safe_next((query.get("next") or ["/"])[0])
        if scope["method"] == "GET":
            await _html(send, 200, login_page(root, nxt))
            return
        if scope["method"] != "POST":
            await _json(send, 405, {"detail": "Method Not Allowed"})
            return
        body = await _read_body(receive)
        form = parse_qs(body.decode("utf-8", "replace"))
        user = (form.get("username") or [""])[0]
        password = (form.get("password") or [""])[0]
        nxt = _safe_next((form.get("next") or [nxt])[0])
        if auth.login_blocked():
            msg = "Too many failed attempts. Try again in a few minutes."
            await _html(send, 429, login_page(root, nxt, msg))
            return
        if not auth.password_ok(user, password):
            auth.login_failed()
            await _html(send, 401, login_page(root, nxt, "Wrong user name or password."))
            return
        secure = _is_https(scope)
        cookie = (
            f"{COOKIE}={auth.make_session()}; Path={root or '/'}; Max-Age={SESSION_DAYS * 86400}; "
            f"HttpOnly; SameSite=Lax{'; Secure' if secure else ''}"
        )
        await _respond(
            send, 303, b"", [(b"location", f"{root}{nxt}".encode()), (b"set-cookie", cookie.encode())]
        )


def _is_https(scope: Scope) -> bool:
    if scope.get("scheme") == "https":
        return True
    return _headers(scope).get("x-forwarded-proto", "").split(",")[0].strip() == "https"


def _safe_next(value: str) -> str:
    """Only local paths: never an open redirect."""
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    if value.startswith(("/login", "/logout")):
        return "/"
    return value


def _clear_cookie(root: str) -> tuple[bytes, bytes]:
    return (b"set-cookie", f"{COOKIE}=; Path={root or '/'}; Max-Age=0; HttpOnly; SameSite=Lax".encode())


async def _read_body(receive: Receive, limit: int = 64 * 1024) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while True:
        msg: Message = await receive()
        if msg["type"] != "http.request":
            break
        chunk = msg.get("body", b"")
        size += len(chunk)
        if size > limit:
            break
        chunks.append(chunk)
        if not msg.get("more_body"):
            break
    return b"".join(chunks)


async def _respond(send: Send, status: int, body: bytes, headers: list[tuple[bytes, bytes]]) -> None:
    hdrs = [*headers, (b"content-length", str(len(body)).encode()), (b"cache-control", b"no-store")]
    await send({"type": "http.response.start", "status": status, "headers": hdrs})
    await send({"type": "http.response.body", "body": body})


async def _json(send: Send, status: int, data: dict[str, Any]) -> None:
    await _respond(send, status, json.dumps(data).encode(), [(b"content-type", b"application/json")])


async def _html(send: Send, status: int, page: str) -> None:
    await _respond(send, status, page.encode(), [(b"content-type", b"text/html; charset=utf-8")])


# The login page's styles, in the app's colour tokens (dark first, light on request).
LOGIN_CSS = """
:root{--bg:#0e1b22;--panel:#14252e;--rope:#24404d;--foam:#e8f1f2;--mist:#9fb5bb;--tide:#3fb6a8;
  --flare:#ff8a65}
@media (prefers-color-scheme: light){:root{--bg:#f3f6f6;--panel:#fff;--rope:#d5e0e2;--foam:#10232b;
  --mist:#4d6670;--tide:#1f8a7e;--flare:#c2410c}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:16px;background:var(--bg);
  color:var(--foam);font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{width:100%;max-width:360px;background:var(--panel);border:1px solid var(--rope);
  border-radius:14px;padding:28px}
h1{margin:0 0 4px;font-size:1.4rem;letter-spacing:-.01em}
p.lede{margin:0 0 20px;color:var(--mist);font-size:.9rem}
label{display:block;font-size:.85rem;color:var(--mist);margin:14px 0 6px}
input{width:100%;padding:10px 12px;border-radius:8px;border:1px solid var(--rope);
  background:var(--bg);color:var(--foam);font:inherit}
input:focus{outline:2px solid var(--tide);outline-offset:1px}
button{margin-top:22px;width:100%;padding:11px;border:0;border-radius:8px;background:var(--tide);
  color:#04140f;font:600 1rem system-ui,sans-serif;cursor:pointer}
button:focus-visible{outline:2px solid var(--foam);outline-offset:2px}
.err{margin:0 0 8px;color:var(--flare);font-size:.9rem}
"""


def login_page(root: str, nxt: str, error: str | None = None) -> str:
    """A self-contained login page in the app's colours (no JS, no external assets)."""
    err = f'<p class="err" role="alert">{html.escape(error)}</p>' if error else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark light"><title>Sign in · ferryarr</title>
<link rel="icon" type="image/svg+xml" href="{html.escape(root)}/favicon.svg">
<style>
{LOGIN_CSS}</style></head>
<body><main>
<h1>ferryarr</h1><p class="lede">Sign in to continue.</p>{err}
<form method="post" action="{html.escape(root)}/login">
<input type="hidden" name="next" value="{html.escape(nxt)}">
<label for="username">User name</label>
<input id="username" name="username" autocomplete="username" required autofocus>
<label for="password">Password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required>
<button type="submit">Sign in</button>
</form></main></body></html>"""


def new_api_key() -> str:
    return secrets.token_hex(16)
