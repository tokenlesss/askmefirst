"""Reading the fields of a web request, and putting what's in them into words."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any
from urllib.parse import parse_qs, unquote

from ._step import Step, clean

Fields = dict[str, Any]
Headers = Mapping[str, str]
Reader = Callable[[str, Fields, Headers], "Step | None"]
"""Gets the path, the fields and the headers of a request to a service. Returns the question, or None
when the request does nothing that is hard to take back."""
FILES = "(files)"
"""Where body_of puts the names of the files in a form."""
ZERO_DECIMAL = set("bif clp djf gnf jpy kmf krw mga pyg rwf ugx vnd vuv xaf xof xpf".split())  # noqa: SIM905
THREE_DECIMAL = {"bhd", "iqd", "jod", "kwd", "lyd", "omr", "tnd"}
SIGNS = {"usd": "$", "eur": "€", "gbp": "£", "jpy": "¥", "inr": "₹", "cad": "CA$", "aud": "A$"}


def body_of(body: object) -> dict[str, Any]:
    """The fields of a JSON, form or multipart body. Empty when it can't be read.

    When the body is a list, as for many emails at once, it is under "items".
    """
    if isinstance(body, Mapping):
        return dict(body)
    if isinstance(body, (list, tuple)):
        return {"items": list(body)}
    if hasattr(body, "_fields") and hasattr(body, "add_field"):  # aiohttp.FormData
        names = [{"name": n} for f in body._fields if (n := f[0].get("filename"))]
        named = {str(f[0].get("name")): f[2] for f in body._fields if isinstance(f[2], str)}
        return {**named, **({FILES: names} if names else {})}
    if isinstance(body, (bytes, bytearray, memoryview)):
        body = bytes(body[:5_000_000]).decode("utf-8", "replace")
    if not isinstance(body, str) or not body.strip():
        return {}
    start = body.lstrip()
    if start[:1] in "{[":
        try:
            data = json.loads(body)
        except ValueError:
            return {}
        return body_of(data)
    if start.startswith("--"):
        found = re.findall(r"""(?i)\bfilename(?:\*=utf-8''|=")([^"\r\n]*)""", start)
        names = [{"name": unquote(n)} for n in found]
        return {**dict(parts(start)), **({FILES: names} if names else {})}
    return {k: v[0] if len(v) == 1 else v for k, v in parse_qs(body).items()}


def parts(body: str) -> Iterator[tuple[str, str]]:
    """The names and values in a multipart form. Files are left out."""
    boundary = body.split("\n", 1)[0].strip()
    for part in body.split(boundary)[1:]:
        head, _, value = part.replace("\r\n", "\n").partition("\n\n")
        if (m := re.search(r'\bname="([^"]*)"', head[:1000])) and "filename=" not in head[:1000]:
            yield m[1], value.rstrip("\n")


def dig(data: Any, *path: Any) -> Any:
    for key in path:
        try:
            data = data[key]
        except (KeyError, IndexError, TypeError):
            return ""
    return data


def money(amount: object, currency: object, minor: bool = True) -> str:
    """4900, "usd" -> "$49.00". Stripe and Square count in the smallest unit."""
    code = str(currency or "").lower()
    try:
        value = float(str(amount))
    except ValueError:
        return clean(f"{amount} {code.upper()}", 40)
    places = 0 if code in ZERO_DECIMAL else 3 if code in THREE_DECIMAL else 2
    if minor:
        value /= 10**places
    text = f"{value:,.{places}f}"
    return SIGNS[code] + text if code in SIGNS else f"{text} {code.upper()}".strip()


def quoted(text: object, limit: int = 120) -> str:
    text = clean("" if text is None else text, limit)
    return f': "{text}"' if text else ""


def people(*groups: object) -> list[str]:
    """Every address in a mix of strings, lists, and {"email": ...} objects."""
    out: list[str] = []
    for g in groups:
        if isinstance(g, str):
            out += [a.strip() for a in g.split(",") if a.strip()]
        elif isinstance(g, Mapping):
            inner = g.get("email") or g.get("Email") or g.get("address") or dig(g, "emailAddress", "address")
            out += people(inner)
        elif isinstance(g, (list, tuple, set)):
            out += people(*g)
    return list(dict.fromkeys(out))
