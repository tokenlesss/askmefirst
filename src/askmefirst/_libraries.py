"""Watching the methods that mail, web and database libraries all go through."""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from . import _mcp, _services, _web
from ._step import Step, clean, count
from ._wrap import wrap, wrap_async

# --- mail ---


def _smtp(module: Any) -> None:
    def whole(self: Any, from_addr: Any, to_addrs: Any, msg: Any, *_: Any, **__: Any) -> Step | None:
        if practice(self):
            return None
        return _services.raw_email_step(msg, _services.people(to_addrs))

    wrap(module.SMTP, "sendmail", whole, "mail")

    def bare(self: Any, msg: Any) -> Step | None:
        return None if practice(self) else _services.raw_email_step(msg)

    def practice(server: Any) -> bool:
        """A mail server for tests, such as `python -m aiosmtpd`, only shows what it gets."""
        try:
            host, port = server.sock.getpeername()[:2]
        except (AttributeError, OSError, ValueError):
            return False
        return host in _web.HERE and port not in (25, 465, 587)

    wrap(module.SMTP, "data", bare, "mail")


def _imaplib(module: Any) -> None:
    def look(self: Any, name: Any, *args: Any) -> Step | None:
        """Marking emails as deleted. They are gone when the mailbox is closed, so later is too late."""
        said = [a.decode("utf-8", "replace") if isinstance(a, bytes) else str(a) for a in (name, *args)]
        if said[0].upper() == "UID":
            said = said[1:]
        verb = said[0].upper() if said else ""
        if verb == "DELETE":
            folder = " ".join(said[1:]).strip('"')
            return Step("delete", f"Delete the whole mail folder {clean(folder, 80)}")
        if verb == "STORE" and "\\deleted" in " ".join(said[2:]).lower() and not said[2].startswith("-"):
            many = "many emails" if "*" in said[1] else count(sum(map(_span, said[1].split(","))), "email")
            return Step("delete", f"Delete {many} from the mailbox")
        return None

    wrap(module.IMAP4, "_command", look, "mailbox")


def _span(ids: str) -> int:
    """How many emails these are: '4:9' -> 6."""
    first, _, last = ids.partition(":")
    return abs(int(last or first) - int(first)) + 1


def _aiosmtplib(module: Any) -> None:
    def look(self: Any, sender: Any, recipients: Any, message: Any, *_: Any, **__: Any) -> Step:
        return _services.raw_email_step(message, _services.people(recipients))

    wrap_async(module.SMTP, "sendmail", look, "mail")


# --- web ---


def _layer(url: Any) -> str:
    """One layer for each host: requests uses urllib3, which uses http.client."""
    return f"web {(urlsplit(str(url)).hostname or '').lower()}"


def address(host: Any, port: Any, path: Any) -> str:
    host = f"[{host}]" if ":" in str(host) and "[" not in str(host) else host
    return f"https://{host}{f':{port}' if port else ''}{path}"


def _http_client(module: Any) -> None:
    def url(conn: Any, path: Any) -> str:
        path = _web.text(path)
        if "://" in path:
            return path
        host, port = getattr(conn, "_tunnel_host", None), getattr(conn, "_tunnel_port", None)
        return address(*((host, port) if host else (conn.host, conn.port)), path)

    def layer(self: Any, method: Any, path: Any, *_: Any, **__: Any) -> str:
        return _layer(url(self, path))

    def whole(self: Any, method: Any, path: Any, body: Any, headers: Any, *_: Any) -> Step | None:
        return _web.web_step(method, url(self, path), body, dict(headers))

    def bare(self: Any, method: Any, path: Any, *_: Any, **__: Any) -> Step | None:
        return _web.web_step(method, url(self, path))

    wrap(module.HTTPConnection, "_send_request", whole, layer)
    wrap(module.HTTPConnection, "putrequest", bare, layer)


def _urllib3(module: Any) -> None:
    def full(pool: Any, url: Any) -> str:
        return str(url) if "://" in str(url) else address(pool.host, pool.port, url)

    def layer(self: Any, method: Any, url: Any, *_: Any, **__: Any) -> str:
        return _layer(full(self, url))

    def look(
        self: Any, method: Any, url: Any, body: Any = None, headers: Any = None, *_: Any, **__: Any
    ) -> Any:
        return _web.web_step(method, full(self, url), body, headers or getattr(self, "headers", None))

    wrap(module.HTTPConnectionPool, "urlopen", look, layer)


def pretend(*functions: Any) -> bool:
    """Whether a test has put its own answers in the place of these methods of requests or httpx."""
    names = [str(getattr(f, "__module__", "")).partition(".")[0] for f in functions]
    return not {"responses", "requests_mock", "respx", "pytest_httpx", "unittest", "mock"}.isdisjoint(names)


def _requests(module: Any) -> None:
    def look(self: Any, request: Any, **_: Any) -> Step | None:
        try:
            adapter = self.get_adapter(request.url)
        except Exception:  # an address that it can't open
            return None
        if pretend(type(adapter), type(adapter).send):
            return None  # what does go out after all is seen again in urllib3
        return _web.web_step(request.method, request.url, request.body, request.headers)

    wrap(module.Session, "send", look, lambda self, request, **_: _layer(request.url))


def _httpx(module: Any) -> None:
    inside = ("MockTransport", "ASGITransport", "WSGITransport", "_TestClientTransport")

    def look(self: Any, request: Any, **_: Any) -> Step | None:
        kind = type(self._transport_for_url(request.url))
        core = sys.modules.get("httpcore")
        if kind.__name__ in inside or pretend(
            getattr(kind, "handle_request", None),
            getattr(kind, "handle_async_request", None),
            core and core.ConnectionPool.handle_request,
            core and core.AsyncConnectionPool.handle_async_request,
        ):
            return None
        try:
            body = request.content
        except Exception:  # a streamed body can only be read once
            body = None
        return _web.web_step(request.method, str(request.url), body, request.headers)

    def layer(self: Any, request: Any, **_: Any) -> str:
        return _layer(request.url)

    wrap(module.Client, "send", look, layer)
    wrap_async(module.AsyncClient, "send", look, layer)


def _aiohttp(module: Any) -> None:
    def full(session: Any, url: Any) -> str:
        base = getattr(session, "_base_url", None)
        return str(base.join(type(base)(str(url)))) if base else str(url)

    def look(self: Any, method: Any, url: Any, **kw: Any) -> Step | None:
        body = kw.get("json") if kw.get("json") is not None else kw.get("data")
        return _web.web_step(method, full(self, url), body, dict(kw.get("headers") or {}), kw.get("params"))

    wrap_async(module.ClientSession, "_request", look, lambda self, method, url, **_: _layer(full(self, url)))


def _mcp_session(module: Any) -> None:
    wrap_async(module.ClientSession, "call_tool", _mcp.session_step, "mcp")


PATCHES: dict[str, Callable[[Any], None]] = {
    "smtplib": _smtp,
    "aiosmtplib": _aiosmtplib,
    "imaplib": _imaplib,
    "http.client": _http_client,
    "urllib3.connectionpool": _urllib3,
    "requests": _requests,
    "httpx": _httpx,
    "httpx2": _httpx,
    "aiohttp": _aiohttp,
    "mcp.client.session": _mcp_session,
}
