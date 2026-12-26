"""Where a line of shell can be, and what its variables can hold, when it can go more than one way.

`if [ -d a ]; then cd a; fi; rm -rf dist` deletes one of two folders. The question has to name both.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._shell import Here
    from ._words import Run

MANY = 5000
OPENS = {"if", "while", "until", "for", "select", "case"}
CLOSES = {"fi", "done", "esac"}
SKIP = {"then", "do", "!", "time"}
STOPS = {"exit", "return", "break", "continue", "die", "fail", "abort", "bail"}
TESTS = {"[", "[[", "test", "grep", "egrep", "rg", "which", "command", "type", "hash", "false", "diff", "cmp"}


@dataclass
class State:
    cwd: str | None
    also: tuple[str, ...]
    names: dict[str, list[str] | None]


@dataclass
class Block:
    """What is between `if` and `fi`, `{` and `}` and so on."""

    kind: str
    start: State
    chain: State
    maybe: list[State]
    """The chain that this block is a part of."""
    ends: list[State] = field(default_factory=list)
    covered: bool = False
    """Has an `else`, so one of its parts always runs."""


class Flow:
    def __init__(self, here: Here) -> None:
        self.here = here
        self.last: State | None = None
        self.blocks: list[Block] = []
        self.then = ""  # what came after the command before this one
        self.closed = False  # that one was a ")"
        self.inside: list[tuple[int, str]] = []
        """How many $(...) deep it is, and what came before that."""
        self.stopped = False
        """After `exit`: what follows in this block never runs."""
        self.chain = self.now()  # at the start of `a && b || c`
        self.maybe: list[State] = []
        """Where the line may already be when it skips the rest of the chain."""
        self.old = self.chain

    def now(self) -> State:
        here, last = self.here, self.last
        if not last or (last.cwd, last.also) != (here.cwd, here.also) or last.names != here.names:
            self.last = last = State(here.cwd, here.also, dict(here.names))  # a copy only when it changed
        return last

    def be(self, *states: State) -> None:
        """Carry on in one of these. The first is the likeliest."""
        if all(s is self.last for s in states) and states[0] is self.now():
            return
        folders: dict[str, None] = {}
        for s in states:
            folders.update(dict.fromkeys([*([s.cwd] if s.cwd else []), *s.also]))
        self.here.cwd, *also = folders if folders and all(s.cwd for s in states) else [None]
        self.here.also = tuple(also) if self.here.cwd else ()  # type: ignore[arg-type]
        first = states[0].names
        self.here.names = names = dict(first)
        for s in states[1:]:
            if s.names is not first:
                other = {n for n, v in s.names.items() if first.get(n, 0) is not v} | (
                    first.keys() - s.names.keys()
                )
                names.update({n: self.either(n, states) for n in other})

    def either(self, name: str, states: Iterable[State]) -> list[str] | None:
        out: dict[str, None] = {}
        for s in states:
            before = self.here.env.get(name)
            values = s.names.get(name, [] if before is None else [before])
            if values is None:
                return None
            out.update(dict.fromkeys(values))
        return list(out) if len(out) <= MANY else None

    def before(self, run: Run) -> None:
        """Before a command: what the operator and the words like `then` in front of it mean."""
        while self.inside and self.inside[-1][0] > run.depth:
            while self.blocks and self.blocks[-1].kind != "$(":
                self.close()
            self.close()
            _, self.then = self.inside.pop()
        if run.depth > (self.inside[-1][0] if self.inside else 0):
            self.open("$(")  # its commands come before the one that it's a part of
            self.inside.append((run.depth, self.then))
            self.then = ""
        if self.then == "||":  # something before it failed, and nobody knows what
            self.be(self.now(), self.chain)
        elif self.then != "&&":
            self.chain, self.maybe = self.now(), []
        self.old = self.now()
        if run.words == ["("]:
            self.open("(")
        elif run.words == [")"]:
            if self.blocks and self.blocks[-1].kind == "(":  # or it ends a pattern in `case`
                self.close()
        elif not self.here.cmd:
            self.words(run.words)

    def words(self, words: list[str]) -> None:
        own = self.closed  # `name()` comes before the { of a function
        if words[:1] == ["function"]:
            words, own = words[2:], True
        for w in words:
            if w in OPENS or w == "{":
                self.open("()" if own and w == "{" else w)
                if w in ("for", "select", "case"):
                    return
            elif w in ("else", "elif") and self.blocks and self.blocks[-1].kind == "if":
                self.part()
                self.blocks[-1].covered = w == "else"
            elif w in CLOSES or w == "}":
                if self.blocks and self.blocks[-1].kind not in ("(", "$("):
                    self.close()
                return
            elif w not in SKIP:
                return

    def open(self, kind: str) -> None:
        self.blocks.append(Block(kind, self.now(), self.chain, self.maybe))
        self.chain, self.maybe = self.now(), []

    def part(self) -> None:
        """The end of one way through a block. The next one starts where the block started."""
        block = self.blocks[-1]
        if not self.stopped:
            block.ends.append(self.now())
        self.be(block.start)
        self.chain, self.maybe, self.stopped = self.now(), [], False

    def close(self) -> None:
        stopped, end = self.stopped, self.now()
        block = self.blocks.pop()
        self.chain, self.maybe, self.stopped = block.chain, block.maybe, False
        if block.kind == "$(" or (block.kind == "(" and not self.here.cmd):
            self.be(block.start)  # what happened in there ends with it
            return
        if block.kind == "{":
            self.stopped = stopped
            return
        ends = [*([] if stopped else [end]), *block.ends]
        if not block.covered or block.kind != "if":
            ends.append(block.start)
        self.stopped = not ends
        self.be(*ends or [block.start])

    def after(self, run: Run, name: str) -> None:
        """After a command, with the operator that follows it."""
        here, last = self.here, self.then
        self.then, self.closed = run.then, run.words == [")"] and not run.then
        if run.words == ["("]:
            return
        if here.cmd:
            if run.words[:1] in (["if"], ["IF"]):
                self.be(self.now(), self.old)
        elif run.then == "&":
            self.be(self.chain)  # it runs in the background, on its own
            return
        elif run.then in ("|", "|&"):
            self.be(self.old)
            return
        elif last in ("|", "|&"):  # bash runs this on its own as well, zsh doesn't
            self.be(self.now(), self.old)
        if run.then[:2] in (";;", ";&") and self.blocks and self.blocks[-1].kind == "case":
            self.end_chain(name)
            self.part()
        elif run.then == "&&":
            if name in TESTS or run.words[:1] == ["!"]:
                self.maybe.append(self.old)
        elif run.then == "||":
            self.maybe.append(self.now())
        else:
            self.end_chain(name)

    def end_chain(self, name: str) -> None:
        if name in STOPS:
            self.stopped = True
        if self.maybe:
            self.be(*([] if self.stopped else [self.now()]), *self.maybe)
            self.maybe, self.stopped = [], False


def folders(here: Here) -> list[str]:
    """All the folders it can be in. None of them when that can't be told."""
    return [here.cwd, *here.also] if here.cwd else []


def trim(value: str, how: str, pattern: str) -> str:
    """${value%pattern} and the like."""
    fits = re.compile(fnmatch.translate(pattern)).match
    cuts = range(len(value) + 1)
    if how in ("%", "##"):
        cuts = cuts[::-1]
    for i in cuts:
        start, end = value[:i], value[i:]
        if fits(end if how[0] == "%" else start):
            return start if how[0] == "%" else end
    return value


def top_of_repository(folder: str) -> str | None:
    while not os.path.lexists(os.path.join(folder, ".git")):
        if folder == (folder := os.path.dirname(folder)):
            return None
    return folder
