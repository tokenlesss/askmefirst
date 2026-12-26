"""Reading a web request: does it send, pay, or delete something?

Only deletes and the services in _services.py lead to a question. Most requests an agent makes are
harmless, and that includes every call to the AI model itself.
"""

from __future__ import annotations

import re
import socket
import weakref
from collections.abc import Mapping
from typing import Any
from urllib.parse import SplitResult, parse_qs, parse_qsl, unquote, urlsplit

from . import _files
from ._fields import Fields, body_of
from ._money import EXCHANGES, OPENED, blockchain, close_position, exchange
from ._services import BY_GET, SERVICES, amazon
from ._step import Step, clean

MODEL_HOSTS = re.compile(
    r"(^|\.)(api\.anthropic\.com|api\.openai\.com|openai\.azure\.com|"
    r"generativelanguage\.googleapis\.com|aiplatform\.googleapis\.com|api\.mistral\.ai|"
    r"api\.groq\.com|openrouter\.ai|api\.deepseek\.com|api\.x\.ai|api\.cohere\.com)$"
)
# There, an agent tidies up its own files and conversations. These others are hard to get back.
MODEL_DELETES = re.compile(
    r".*/(vector_stores|models|assistants|agents|skills|vaults|memory_stores|tunedModels|cachedContents"
    r"|fileSearchStores|organization/.+)/[^/]+$"
)
# POST /vectors/delete, POST /index/_delete_by_query, POST /v1/files:batchDelete
DELETE_PATH = re.compile(r"(\w*:)?_?(batch|bulk)?[-_]?delete([-_]?(many|all|batch|bulk|by_query))?", re.I)
MUTATION = re.compile(r"\b((?:delete|destroy|purge)[A-Z]\w*|[a-z]\w*(?:Delete|Destroy|BulkDelete))\s*\(")
PAYING = re.compile(
    r"\b((?:refund|charge|capture)[A-Z]\w*|(?:create|issue)(?:Refund|Charge|Payout)\w*|orderCapture)\s*\("
)
CALLS = re.compile(r"""["']method["']\s*:\s*["'](\w+_)?send""")


def web_step(
    method: str,
    url: str,
    body: object = None,
    headers: Mapping[str, Any] | None = None,
    params: object = None,
) -> Step | None:
    """The question for this request, or None when there's nothing to ask about."""
    method = method.upper()
    if method not in ("POST", "PUT", "PATCH", "DELETE", "GET"):
        return None
    try:
        at = urlsplit(str(url))
        host, path, query = (at.hostname or "").lower(), at.path.rstrip("/") or "/", at.query
    except ValueError:
        return None
    if host in HERE and own_server(at):
        return None
    small = {":authority": host, **{str(k).lower(): text(v) for k, v in (headers or {}).items()}}
    if method == "DELETE" or small.get("x-http-method-override", "").upper() == "DELETE":
        if MODEL_HOSTS.search(host) and not MODEL_DELETES.match(path):
            return None
        if at.scheme == "http+docker":
            return docker_step(path)
        if re.fullmatch(EXCHANGES, host):
            return close_position(path, host)
        return delete_step(host, path, query)
    if MODEL_HOSTS.search(host):
        return None
    for host_like, path_like, reader in SERVICES:
        if re.fullmatch(host_like, host) and re.match(path_like, path, re.I):
            if method == "GET" and (reader not in BY_GET or (reader is exchange and not OPENED.search(path))):
                continue
            try:
                fields = {**asked(query), **(params if isinstance(params, dict) else {}), **body_of(body)}
                if reader is amazon and method == "POST" and "delete" in fields:
                    return Step("delete", f"Delete files from the Amazon S3 bucket {bucket(host, path)}")
                if step := reader(path, fields, small):
                    return step
            except Exception:  # an odd body doesn't make it harmless
                return Step("send", f"Use {clean(host, 80)}, with details that askmefirst can't read")
    if method == "GET":
        return None
    if DELETE_PATH.fullmatch(path.rpartition("/")[2]):
        return delete_step(host, path)
    if path.endswith(("graphql", "graphql.json")):
        query = str(body_of(body).get("query") or "")
        if "mutation" in query and (m := MUTATION.search(query)):
            return Step("delete", f"{spaced(m[1])} at {clean(host, 100)}")
        if "mutation" in query and (m := PAYING.search(query)):
            return Step("pay", f"{spaced(m[1])} at {clean(host, 100)}")
    if host not in HERE and is_call(body):  # on this computer it's a pretend network
        return blockchain(body_of(body), str(url))
    return None


def is_call(body: object) -> bool:
    """Whether this may be a message to a crypto network, without reading all of it."""
    if isinstance(body, (bytes, bytearray)):
        body = bytes(body[:3000] + body[-300:]).decode("latin-1")
    if isinstance(body, str):
        return bool(CALLS.search(body[:3000]) or CALLS.search(body[-300:]))
    calls = body[:20] if isinstance(body, list) else [body]
    return any(isinstance(c, Mapping) and "method" in c for c in calls)


HERE = ("localhost", "127.0.0.1", "::1", "0.0.0.0")
_servers: weakref.WeakSet[socket.socket] = weakref.WeakSet()


def note_server(sock: socket.socket, address: object) -> None:
    if sock.family in (socket.AF_INET, socket.AF_INET6):
        _servers.add(sock)
        if _files.link and isinstance(address, tuple) and address[1]:
            _files.link.note_port(address[1])


def own_server(at: SplitResult) -> bool:
    try:
        port = at.port or (443 if at.scheme == "https" else 80)
    except ValueError:
        return False
    return is_own_port(port)


def is_own_port(port: int) -> bool:
    for sock in list(_servers):
        try:
            if sock.getsockname()[1] == port:
                return True
        except OSError:  # closed
            pass
    return port in _files.ports or bool(_files.link and _files.link.own_port(port))


def asked(query: str) -> Fields:
    """The fields after the ? in an address."""
    return {k: v[0] if len(v) == 1 else v for k, v in parse_qs(query, keep_blank_values=True).items()}


def bucket(host: str, path: str) -> str:
    name = host.partition(".s3")[0] if ".s3" in host else path.strip("/").partition("/")[0]
    return clean(name or "?", 80)


def spaced(name: str) -> str:
    """'deleteRepository' -> 'Delete repository'"""
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).capitalize()


def text(value: object) -> str:
    return value.decode("latin-1") if isinstance(value, bytes) else str(value)


def docker_step(path: str) -> Step | None:
    """The docker package. Images and networks are easy to make again."""
    m = re.fullmatch(r"(?:/v[\d.]+)?/(container|volume)s/([^/]+)", path)
    return Step("delete", f"Delete the Docker {m[1]} {clean(m[2], 80)}") if m else None


def delete_step(host: str, path: str, query: str = "") -> Step:
    path = unquote(path)
    if host == "api.github.com" and (m := re.fullmatch(r"/repos/([^/]+/[^/]+)/?", path)):
        return Step("delete", f"Delete the GitHub repository {clean(m[1])}")
    if host == "discord.com" and "/messages/" in path:
        path = "a message"
    where = clean(host, 100) or "a web address"
    # Long random parts are often keys, so only the start of each is shown.
    path = "/".join(p if len(p) < 40 else p[:8] + "..." for p in path.split("/"))
    # A yes to all comments isn't a yes to the project they are in.
    like = "/".join(
        "*" if re.fullmatch(r"\d+|(?=\D*\d)[0-9a-f-]{8,}|[a-z]+_\w*\d\w*|.*\.\.\.", p) else p
        for p in path.split("/")[:-1]
    )
    alike = f"every delete in {clean(like, 160)} at {where}" if like.strip("/") else ""
    asks = [
        f"{k}={v}" for k, v in parse_qsl(query) if not re.search("key|tok|secret|auth|sig|pass|cred", k, re.I)
    ]
    more = f"?{clean('&'.join(asks), 80)}" if asks else ""
    return Step("delete", f"Delete {clean(path, 160)}{more} at {where}", alike=alike)
