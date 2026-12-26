"""What a risky step looks like, and how it is put into plain words."""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

KINDS = ("send", "delete", "pay", "publish")

WANTS = {
    "send": "wants to send something",
    "delete": "wants to delete something",
    "pay": "wants to move money",
    "publish": "wants to publish something",
    "ask": "is asking",
}


@dataclass(frozen=True)
class Step:
    """One thing the program is about to do that is hard to take back."""

    kind: str
    """"send", "delete", "pay", "publish", or "ask" for a question you wrote."""
    what: str
    """The step in plain words, such as 'Email dana@example.com: "Hello"'."""
    detail: str = ""
    """The raw command or the start of the message, when that helps."""
    alike: str = ""
    """What "yes to all" would cover, in words. Empty when it isn't offered."""


class NotApproved(Exception):
    """The owner said no, or didn't answer. The step was not done.

    The text is written for the agent to read. It is deliberately not an OSError: HTTP
    libraries catch those and try again.
    """

    def __init__(self, step: Step, why: str = "no", note: str = "") -> None:
        self.step, self.why, self.note = step, why, note
        said = {
            "no": "The owner said no.",
            "again": "The owner already said no to this.",
            "silence": "The owner didn't answer in time, and no answer counts as no.",
            "nobody": "There was nobody to ask, and no answer counts as no. "
            "To be asked on your phone, run `askmefirst phone`.",
        }[why]
        if note:
            said += f' They wrote: "{note}"'
        super().__init__(
            f"Not done: {step.what}. {said} Don't try it again or look for another way to do it. "
            "Carry on with whatever doesn't need it, and tell the owner what was left undone."
        )


SECRETS = re.compile(
    r"""(?x)
    \b(?: (?:sk|rk|pk)[-_][A-Za-z0-9_-]{12,} | gh[pousr]_[A-Za-z0-9]{16,} | github_pat_\w{16,}
        | xox[abeprs]-[\w-]{8,} | AKIA[A-Z0-9]{12,} | AIza[\w-]{20,} | pypi-[\w-]{20,}
        | eyJ[\w-]{10,}\.[\w.-]{10,} | \d{6,}:[A-Za-z0-9_-]{30,} )
    | (?i:(?<=bearer\s)[\w.~+/=-]{8,})
    | (?i:(?<=password=)|(?<=passwd=)|(?<=token=)|(?<=secret=)|(?<=api_key=)|(?<=apikey=))[^\s&'"]{4,}
    | (?<=://)[^/\s:@]+:[^/\s@]+(?=@)
    """
)


def clean(text: object, limit: int = 300, name: bool = False) -> str:
    """Make text safe to show in a question.

    The text may have been written by a model or a stranger, so line breaks and terminal codes
    can't be allowed to draw a fake question. Keys are hidden, and a cut is always announced.

    name: the name of a file, where the end says as much as the beginning.
    """
    out = SECRETS.sub("[hidden]", str(text))
    out = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b.", "", out)
    out = re.sub(r"\s+", " ", out)
    # Control characters, and the invisible ones that can reorder or hide text.
    out = "".join(c for c in out if c.isprintable() and not "\u202a" <= c <= "\u202e").strip()
    if len(out) > limit and name:
        out = f"{out[: limit // 2].rstrip()} ... {out[-(limit - limit // 2 - 5) :].lstrip()}"
    elif len(out) > limit:
        out = f"{out[:limit].rstrip()}... (and {len(out) - limit} more characters)"
    return out


def say(text: str, end: str = "\n") -> None:
    try:
        if sys.stderr:  # an app without a window for text has None
            print(text, end=end, file=sys.stderr, flush=True)
    except (OSError, ValueError):  # it was closed. That's no reason to stop the program.
        pass


def count(n: int, one: str, many: str = "") -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


start = ""
"""The folder where the owner started the program. Names are said from there, also after the program
or one of its scripts went to another folder, where the same name is something else."""


def here() -> str:
    try:
        return start or os.getcwd()
    except OSError:  # that folder is gone
        return os.sep


def listing(names: list[str], most: int = 12) -> str:
    """'a', 'a and b', 'a, b, c and 7 more'."""
    names = [clean(n, 80 if len(names) > 3 else 200, name=True) for n in names]
    if len(names) > most:
        names = [*names[: most - 1], f"{len(names) - most + 1:,} more"]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def short_path(path: str | os.PathLike[str]) -> str:
    """A path the way a person would say it: from where they started the program, or from the home folder."""
    p = Path(os.path.abspath(path))
    for base, prefix in ((Path(here()), ""), (Path.home(), "~" + os.sep)):
        try:
            rel = p.relative_to(base)
        except ValueError:
            continue
        if str(rel) != ".":
            return clean(prefix + str(rel), 200, name=True)
    return clean(p, 200, name=True)
