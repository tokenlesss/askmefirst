"""Reading the name of an MCP tool the way a person would, to tell what it's about to do.

What happens inside an MCP server can't be seen from here, but the call can. So this goes by the
command or SQL in the arguments, and then by the words in the tool's name.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from ._shell import command_step
from ._sql import sql_step
from ._step import Step, clean

# These words say what a tool does. The first one in the name decides.
RISKY = {
    "send": "send", "forward": "send", "invite": "send", "notify": "send",
    "delete": "delete", "remove": "delete", "drop": "delete", "destroy": "delete", "erase": "delete",
    "purge": "delete", "trash": "delete", "wipe": "delete", "truncate": "delete", "terminate": "delete",
    "pay": "pay", "buy": "pay", "purchase": "pay", "refund": "pay", "withdraw": "pay", "donate": "pay",
    "publish": "publish", "tweet": "publish",
}  # fmt: skip
HARMLESS = {
    "get", "list", "read", "search", "find", "fetch", "describe", "show", "view", "check", "count", "query",
    "lookup", "look", "download", "preview", "validate", "estimate", "calculate", "compare", "summarize",
    "summarise", "is", "has", "can", "watch", "draft", "export", "analyze", "analyse",
}  # fmt: skip
# These could be what a tool does or what it looks at: "email_customer", "email_search". They count if
# nothing in the name is harmless.
UNSURE = {
    "email": "send", "mail": "send", "message": "send", "sms": "send", "reply": "send",
    "payment": "pay", "charge": "pay", "payout": "pay", "checkout": "pay",
    "transfer": "pay", "order": "pay", "post": "publish",
}  # fmt: skip


def tool_kind(name: str) -> str:
    """ "send", "delete", "pay" or "publish", or "" for a tool that looks harmless."""
    words = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)
    for part in re.split(r"\s(?:and|then|or)\s", " ".join(words).lower()):
        said = part.split()
        first = next((w for w in said if w in RISKY or w in HARMLESS), "")
        if first in RISKY:
            return RISKY[first]
        if not first:
            for w in said:
                if w in UNSURE:
                    # "post_message" sends a message, "post_update" publishes one
                    return "send" if w == "post" and {"message", "reply", "email"} & set(said) else UNSURE[w]
    return ""


def tool_step(name: object, arguments: object = None, server: str = "") -> Step | None:
    """The question for calling this MCP tool, or None."""
    name, given = str(name), arguments if isinstance(arguments, Mapping) else {}
    for key, value in given.items():
        if isinstance(value, str) or (key in ("command", "cmd") and isinstance(value, list)):
            if key in ("command", "cmd", "script"):
                if step := command_step(value):
                    return step
                # The files may be on the server's computer, where nobody can look whether they exist.
                if re.search(r"(?:^|[;&|(\s])(?:rm|rmdir|unlink|shred)\s", str(value)):
                    return Step(
                        "delete",
                        clean(f"Run a delete command with the tool {name}", 300),
                        clean(f"$ {value}"),
                    )
            if key in ("sql", "query", "statement") and (step := sql_step(value)):
                return step
    kind = tool_kind(name)
    if not kind:
        return None
    where = f" from {clean(server, 40)}" if server else ""
    said = ", ".join(
        f"{clean(k, 40)}: {clean(v, 90)}" for k, v in list(given.items())[:6] if v not in (None, "", [], {})
    )
    if len(given) > 6:
        said += f" and {len(given) - 6} more"
    what = f"Use the tool {clean(name, 80)}{where}{f' ({said})' if said else ''}"
    # Every payment is asked about by itself
    alike = "" if kind == "pay" else f"every use of {clean(name, 80)}{where}"
    return Step(kind, clean(what, 500), alike=alike)


def session_step(session: Any, name: Any, arguments: Any = None, *_: Any, **__: Any) -> Step | None:
    return tool_step(name, arguments, str(getattr(getattr(session, "server_info", None), "name", "") or ""))
