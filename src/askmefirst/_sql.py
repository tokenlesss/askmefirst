"""Reading SQL for the statements that wipe out more than one row at a time."""

from __future__ import annotations

import re
from collections.abc import Callable
from urllib.parse import unquote, urlsplit

from ._step import Step, clean, count, listing

NAME = r"""((?:[\w$]+|"[^"]+"|`[^`]+`|\[[^\]]+\])(?:\.(?:[\w$]+|"[^"]+"|`[^`]+`|\[[^\]]+\]))*)"""
MORE = rf"((?:\s*,\s*{NAME.replace('(', '(?:', 1)})*)"
DROP = re.compile(
    rf"^DROP\s+(TABLE|DATABASE|SCHEMA|COLLECTION)\s+(?:IF\s+EXISTS\s+)?{NAME}{MORE}", re.I | re.S
)
TRUNCATE = re.compile(rf"^TRUNCATE\s+(?:TABLE\s+)?(?:ONLY\s+)?{NAME}{MORE}", re.I | re.S)
DELETE = re.compile(rf"^DELETE\s+(?:FROM\s+)?(?:ONLY\s+)?{NAME}", re.I | re.S)
UPDATE = re.compile(rf"^UPDATE\s+(?:ONLY\s+)?{NAME}\s.*?\bSET\b", re.I | re.S)
COLUMN = re.compile(
    rf"^ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?{NAME}\s+DROP\s+(?:COLUMN\s+)?(?!CONSTRAINT\b|INDEX\b)"
    rf"(?:IF\s+EXISTS\s+)?{NAME}",
    re.I | re.S,
)
WITH = re.compile(r"^WITH\b.*?\)\s*(?=(?:DELETE|UPDATE)\b)", re.I | re.S)
WITHIN = re.compile(r"\(\s*((?:DELETE|UPDATE)\b[^()]*(?:\([^()]*\)[^()]*)*)\)", re.I)
# Conditions that every row meets. They are often there only because a tool insists on a WHERE.
ALWAYS = re.compile(
    r"\bWHERE\s+(?:TRUE|1|(['\"\w.]+)\s*=\s*\1|[\w.\"`]*\bid\"?`?\s*(?:>=?\s*0|IS\s+NOT\s+NULL))\s*(?:$|;)",
    re.I,
)
STRINGS = re.compile(r"'(?:[^']|'')*'")


def statements(sql: str) -> list[str]:
    """Split on semicolons that aren't inside quotes or comments."""
    out, current, i = [], [], 0
    for m in re.finditer(
        r"""'(?:[^']|'')*'|"[^"]*"|`[^`]*`|\$(\w*)\$.*?\$\1\$|--[^\n]*|/\*.*?\*/|;""", sql, re.S
    ):
        current.append(sql[i : m.start()])
        i = m.end()
        if m.group() == ";":
            out.append("".join(current))
            current = []
        elif not m.group().startswith(("--", "/*")):
            current.append(m.group())
        else:
            current.append(" ")
    out.append("".join(current) + sql[i:])
    return [s.strip() for s in out if s.strip()]


def place(host: object, database: object = "") -> str:
    """Which database it is. The real one and the one for testing often have the same tables."""
    host, database = (clean(v.decode() if isinstance(v, bytes) else v or "", 80) for v in (host, database))
    if host.lower() in ("127.0.0.1", "::1", ".") or host.startswith("/"):
        host = "localhost"  # not "this computer", because a tunnel to another one looks the same
    return (f" in the database {database}" if database else "") + (f" on {host}" if host else "")


def place_of(address: str) -> str:
    """The same for an address such as postgresql://me:secret@db.example.com/shop"""
    try:
        at = urlsplit(address)
        return place(at.hostname, unquote(at.path.strip("/")))
    except ValueError:
        return ""


def sql_step(
    sql: object, rows: Callable[[str], int | None] | None = None, where: Callable[[], str] | str = ""
) -> Step | None:
    """The question for this SQL, or None.

    rows: looks up how many rows a table has.
    where: the end of the question, such as " in the database shop on db.example.com".
    """
    if isinstance(sql, (bytes, bytearray)):
        sql = bytes(sql).decode("utf-8", "replace")
    if not isinstance(sql, str) or not re.search(r"drop|truncate|delete|update", sql, re.I):
        return None

    def many(*tables: str) -> str:
        found = [rows(t) for t in tables] if rows else []
        known = [n for n in found if n is not None]
        return f" ({count(sum(known), 'row')})" if known else ""

    said = []
    for s in statements(sql):
        inside = [m[1] for m in WITHIN.finditer(s)] if s[:4].upper() == "WITH" else []
        s = WITH.sub("", s)
        for part in inside:
            if (m := DELETE.match(part) or UPDATE.match(part)) and everything(part):
                verb = "Delete" if part[:6].upper() == "DELETE" else "Change"
                said.append(f"{verb} every row in {bare(m[1])}{many(m[1])}")
        if m := DROP.match(s):
            names, kind = split_names(m[2], m[3]), m[1].lower()
            size = many(*names) if kind == "table" else ""
            what = kind if len(names) == 1 else f"{kind}s"
            said.append(f"Delete the whole {what} {listing([bare(n) for n in names])}{size}")
        elif m := TRUNCATE.match(s):
            names = split_names(m[1], m[2])
            more = " and in every table that refers to it" if re.search(r"\bCASCADE\b", s, re.I) else ""
            said.append(f"Delete every row in {listing([bare(n) for n in names])}{many(*names)}{more}")
        elif m := COLUMN.match(s):
            said.append(f"Delete the column {bare(m[2])} from {bare(m[1])}{many(m[1])}")
        elif (m := DELETE.match(s) or UPDATE.match(s)) and everything(s):
            verb = "Delete" if s[:6].upper() == "DELETE" else "Change"
            said.append(f"{verb} every row in {bare(m[1])}{many(m[1])}")
    if not said:
        return None
    try:
        at = where if isinstance(where, str) else where()
    except Exception:  # the question matters more than where it is
        at = ""
    return Step("delete", clean("; ".join(said), 1_500) + at, clean(sql))


def split_names(first: str, more: str) -> list[str]:
    return [first, *(m[0] for m in re.finditer(NAME, more))]


def everything(statement: str) -> bool:
    s = STRINGS.sub("''", statement)
    return not re.search(r"\bWHERE\b|\bLIMIT\b", s, re.I) or bool(ALWAYS.search(s))


def bare(name: str) -> str:
    return re.sub(r"[\"`\[\]]", "", name)
