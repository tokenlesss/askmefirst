"""Reading PowerShell commands, which have their own names and options for everything."""

from __future__ import annotations

import base64
import functools
import re
from typing import TYPE_CHECKING

from . import _sql, _web
from ._step import Step, clean, listing

if TYPE_CHECKING:
    from ._shell import Here

REMOVE = {"remove-item", "ri", "rm", "rmdir", "rd", "del", "erase"}
WEB = {"invoke-restmethod", "irm", "invoke-webrequest", "iwr", "curl", "wget"}
# Options without a value. Anything else that starts with - takes the word after it.
SWITCHES = {"recurse", "force", "confirm", "whatif", "verbose", "debug", "asjob", "usebasicparsing", "usessl",
            "wait", "nonewwindow", "passthru"}  # fmt: skip
# `Remove-` something that is only in PowerShell's memory.
HARMLESS = {"variable", "module", "alias", "psdrive", "pssession", "job", "event", "typedata", "psbreakpoint",
            "psreadlinekeyhandler", "cimsession", "formatdata", "pssnapin"}  # fmt: skip
WITH_VALUE = {"executionpolicy", "ep", "ex", "windowstyle", "w", "version", "outputformat", "inputformat"}
STRING = r""""(?:[^"`]|`.)*"|'(?:[^']|'')*'"""


def script(args: list[str]) -> str:
    """The commands in `powershell -NoProfile -Command "..."`."""
    for i, a in enumerate(args):
        flag, rest = a.lower().lstrip("-/"), " ".join(args[i + 1 :])
        if a[:1] not in "-/":
            return " ".join(args[i:])
        if "command".startswith(flag):
            return rest
        if flag in ("e", "ec") or (len(flag) > 1 and "encodedcommand".startswith(flag)):
            try:
                return base64.b64decode(rest).decode("utf-16-le")
            except ValueError:
                return ""
        if "file".startswith(flag):
            return "& '" + "".join(args[i + 1 : i + 2]).replace("'", "''") + "'"
        if flag in WITH_VALUE:
            return script(args[i + 2 :])
    return ""


def listens(args: list[str]) -> bool:
    """Whether PowerShell runs what it gets on its input: without -Command, or with -."""
    asked = [a for a in args if a[:1] not in "-/" or a == "-"]
    return not asked or asked == ["-"]


COMMENT = re.compile(r"<#.*?(?:#>|\Z)|#[^\n]*", re.S)
WORD = re.compile(
    r"""((?:\s|`\r?\n)+)|(&&|\|\||[;|{}()\n&])|"((?:[^"`]|`.)*)"|'((?:[^']|'')*)'"""
    r"""|((?:\$\{[^}\n]{1,99}\}|[^\s;|{}()"'&])+)|(.)""",
    re.S,
)


def split(text: str) -> list[list[str]]:
    """Cut a script into commands. A backslash is part of a name."""
    runs: list[list[str]] = [[]]
    joined = False
    place = 0
    while place < len(text):
        if not joined and (m := COMMENT.match(text, place)):
            place = m.end()
            continue
        m = WORD.match(text, place)
        assert m
        place = m.end()
        if m[1] is not None:
            joined = False
            if "\n" in re.sub(r"`\r?\n", "", m[1]):
                runs.append([])
        elif m[2] is not None:
            runs.append([])
            joined = False
        else:
            word = next(g for g in m.groups()[2:] if g is not None)
            if joined and runs[-1]:
                runs[-1][-1] += word
            else:
                runs[-1].append(word)
            joined = True
    return [r for r in runs if r]


# --- variables ---


def variables(text: str) -> list[tuple[str, list[str] | None]]:
    """What a script puts in its variables, if that is written out. None: only PowerShell can tell."""
    found: dict[str, list[str] | None] = {}

    def note(name: str, values: list[str] | None) -> None:
        name = name.lower()
        found[name] = None if name in found and found[name] != values else values

    for m in re.finditer(r"\$(?:\w+:)?(\w+)\s*([-+*/]?=)(?!=)[ \t]*([^\n;]*)", text):
        note(m[1], written_out(m[3]) if m[2] == "=" else None)
    for m in re.finditer(r"\bforeach\s*\(\s*\$(\w+)\s+in\s+([^\n{]*)", text, re.I):
        other = re.fullmatch(r"\$(\w+)\s*\)\s*", m[2])
        note(m[1], found.get(other[1].lower()) if other else written_out(m[2]))
    if m := re.search(r"\bparam\s*\(", text, re.I):
        end = re.compile(r"\n[ \t]*\)|\)\s*(?:;|\n|\Z)").search(text, m.end())
        for name in re.findall(r"\$(\w+)", text[m.end() : end.start() if end else None]):
            found[name.lower()] = None  # whoever starts the script can give another value
    return list(found.items())


def written_out(text: str) -> list[str] | None:
    """The strings in `'a.txt', 'b.txt'` or `@("a.txt")`."""
    if not re.fullmatch(rf"@?\(?\s*(?:{STRING})(?:\s*,\s*(?:{STRING}))*[\s)}}]*(?:#.*)?", text):
        return None
    return [s[1:-1] for s in re.findall(STRING, text)]


def table(name: str, text: str) -> dict[str, str]:
    """The options in `$name = @{ Uri = '...'; Method = 'Delete' }`, for commands that get @name."""
    m = re.search(rf"\${re.escape(name)}\s*=\s*@\{{(.*?)\n?\s*\}}", text, re.I | re.S)
    pairs = re.findall(rf"(\w+)\s*=\s*({STRING}|[^\s;]+)", m[1]) if m else []
    return {k.lower(): v.strip("\"'") for k, v in pairs}


# In a word: $env:NAME, ${name}, $script:name, or something that can't be followed.
VARIABLE = re.compile(
    r"\$(?:\{?env:(\w+)\}?|\{(\w+)\}|(?:(?:script|global|local|private|using):)?(\w+)|)", re.I
)
# What comes after a variable that holds more than text: $file.FullName, $files[0]
PART = re.compile(
    r"\[|\.(?:fullname|name|path|pspath|basename|directory\w*|parent|extension|tostring)\b", re.I
)


# --- commands ---


def options(args: list[str]) -> tuple[list[str], dict[str, str]]:
    """The plain words, and the options by their full or shortened name in lower case."""
    words, given, i = [], {}, 0
    while i < len(args):
        a = args[i]
        if re.match(r"-[A-Za-z]", a):
            name, colon, value = a[1:].lower().partition(":")
            if colon or any(s.startswith(name) for s in SWITCHES):
                given[name] = value or "true"
            else:
                given[name] = args[i + 1] if i + 1 < len(args) else ""
                i += 1
        else:
            words.append(a)
        i += 1
    return words, given


def bare(run: list[str]) -> list[str]:
    """The command without what is around it: `$answer = irm ...` -> `irm ...`"""
    run = list(run)
    while run:
        if re.fullmatch(r"\$[\w:.]+", run[0]) and run[1:2] == ["="]:
            del run[:2]
        elif m := re.fullmatch(r"\$[\w:.]+=(.*)", run[0], re.S):
            run[:1] = [m[1]] if m[1] else []
        elif run[0].lower() in (".", "return", "!", "-not", "[void]"):
            del run[0]
        else:
            break
    return run


def read(run: list[str], after: list[str], before: list[str], text: str, here: Here) -> Step | None:
    """The question for one command. after, before: the ones next to it, for `(Get-Item x).Delete()`."""
    from ._shell import LISTED, rm

    name, (words, given) = run[0].lower(), options(run[1:])
    for w in [w for w in words if re.fullmatch(r"@\w+", w)]:
        words.remove(w)
        given = {**table(w[1:], text), **given}
    if "whatif" in given:
        return None
    if name in REMOVE:
        named = [given[k] for k in ("path", "literalpath", "lp") if given.get(k)] or words
        paths = [p for n in named for p in n.split(",") if p]
        if held := [p for p in paths if re.match(r"(?:hk\w+|cert|registry)::?", p, re.I)]:
            return Step("delete", f"Delete {listing(held)} on this computer")
        return rm(["--", *paths], here)
    if name.endswith("::delete") or name.endswith("::deletefile") or name.endswith("::deletedirectory"):
        first = [w.rstrip(",") for w in " ".join(after).split(", ")[:1] if w]
        return rm(["--", *first], here) if first else Step("delete", LISTED)
    if re.search(r"\.delete$", name):
        of = [
            w
            for w in options(before[1:])[0]
            if before[0].lower() in ("get-item", "gi", "get-childitem", "gci", "ls", "dir")
        ]
        return rm(["--", *(of or [name.partition(".")[0] or "{}"])], here)
    if name == "clear-recyclebin":
        return Step("delete", "Empty the Recycle Bin")
    if name in WEB and given.get("method"):
        url = given.get("uri") or next(iter(words), "")
        return _web.web_step(
            given["method"].upper(), filled(url, here), filled(given.get("body", ""), here), {}
        )
    if name in ("invoke-sqlcmd", "invoke-dbaquery"):
        return _sql.sql_step(filled(given.get("query") or given.get("q") or " ".join(words), here))
    if name == "send-mailmessage":
        to = listing(filled(given.get("to", "someone"), here).split(","))
        subject = f': "{clean(filled(given["subject"], here), 120)}"' if given.get("subject") else ""
        return Step("send", f"Email {to}{subject}", alike="every email")
    if re.search(r"\.send(?:async|mailasync)?$", name) and sends_mail(text):
        return Step("send", "Send an email", alike="every email")
    if name in ("format-volume", "clear-disk", "initialize-disk", "remove-partition"):
        disk = given.get("driveletter") or given.get("number") or " ".join(words) or "(not named)"
        return Step("delete", f"Erase the disk {clean(disk, 160)}")
    if m := re.fullmatch(r"(remove|send|publish)-(\w+)", name):
        if (m[1] == "remove" and m[2] in HARMLESS) or name in functions(text):
            return None
        kind = {"remove": "delete"}.get(m[1], m[1])
        return Step(kind, f'Run "{clean(" ".join(run), 160)}"')
    return None


@functools.lru_cache(maxsize=4)
def sends_mail(text: str) -> bool:
    return bool(re.search(r"smtpclient|mailkit", text, re.I))


@functools.lru_cache(maxsize=4)
def functions(text: str) -> set[str]:
    """The names of a script's own functions. What they do is read with the rest."""
    return {n.lower() for n in re.findall(r"\bfunction\s+([\w-]+)", text, re.I)}


def filled(word: str, here: Here) -> str:
    """The word with its variables filled in where they are known."""
    from ._shell import expand

    values = expand(word, here)
    return values[0] if values and len(values) == 1 else word
