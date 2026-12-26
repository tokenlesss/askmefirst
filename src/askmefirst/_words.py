"""Cutting a command line into the separate commands it runs, the way the shell does."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

OPERATOR = re.compile(r"&&|\|\||;;&?|;&|\|&|[;&|()\n]")
REDIRECT = re.compile(r"&>>?|<<<|<<-?|<>|>>|>\||[<>]&?")
VARIABLE = re.compile(r"\$\w+|\$[@*#?$!-]")
HERE = re.compile(r"(?<!<)<<-?\s*(['\"]?)([\w.-]+)\1(?!<)")


@dataclass
class Run:
    """One command: its words, and what it gets to read."""

    words: list[str] = field(default_factory=list)
    then: str = ""
    """What comes after it: "&&", ";", "|" and so on."""
    fed: str = ""
    """Text it reads from its input, as in `psql <<EOF`."""
    reads: list[str] = field(default_factory=list)
    """Files it reads as input, as in `psql < drop.sql`."""
    writes: list[str] = field(default_factory=list)
    """Files that its output goes to, as in `cat > clean.sh <<EOF`."""
    source: Run | None = None
    """The command whose output it reads, as in `echo ... | sh`."""
    loose: set[str] = field(default_factory=set)
    """Words with a variable outside quotes, which can stand for more than one word."""
    lists: list[tuple[str, list[str] | None]] = field(default_factory=list)
    """Lists it makes, as in `files=(a b)`. None: only the shell knows what's in one."""
    depth: int = 0
    """How many $(...) it's inside."""


def split(text: str, depth: int = 0) -> list[Run]:
    """The commands in a line for sh, bash or zsh, in order. Those inside $(...) come first."""
    return _Cutter(text, depth).cut()


class _Cutter:
    def __init__(self, text: str, depth: int) -> None:
        self.text, self.depth, self.at = text, depth, 0
        self.runs: list[Run] = []
        self.run = Run(depth=depth)
        self.word: str | None = None
        self.quoted = self.loose = False
        self.target = ""  # the redirect whose file name comes next
        self.waiting: list[tuple[Run, str, bool]] = []  # here-documents that start on the next line

    def cut(self) -> list[Run]:
        text = self.text
        while self.at < len(text):
            c = text[self.at]
            if c == "\\":
                if text[self.at + 1 : self.at + 2] != "\n":
                    self.add(text[self.at + 1 : self.at + 2], quoted=True)
                self.at += 2
            elif c == "'":
                end = text.find("'", self.at + 1)
                self.quote(text[self.at + 1 : end], end)
            elif c == '"':
                self.double()
            elif text.startswith("$'", self.at):
                m = re.compile(r"\$'((?:[^'\\]|\\.)*)'", re.S).match(text, self.at)
                self.quote(re.sub(r"\\(.)", r"\1", m[1], flags=re.S) if m else "", m.end() - 1 if m else -1)
            elif c in "$`" or text.startswith(("<(", ">("), self.at):
                self.add(self.expansion())
                self.loose = True
            elif c == "(" and self.word and re.fullmatch(r"\w+\+?=", self.word) and not self.quoted:
                self.items()
            elif c == "#" and self.word is None:
                end = text.find("\n", self.at)
                self.at = end if end >= 0 else len(text)
            elif c in " \t\r":
                self.end_word()
                self.at += 1
            elif m := REDIRECT.match(text, self.at):
                if self.word and self.word.isdigit() and not self.quoted:
                    self.word = None  # the 2 in 2>&1
                self.end_word()
                self.target = m[0]
                self.at = m.end()
            elif m := OPERATOR.match(text, self.at):
                self.end_run(m[0])
                self.at = m.end()
                if m[0] == "\n":
                    self.here_documents()
            else:
                self.add(c)
                self.at += 1
        self.end_run("")
        return self.runs

    def items(self) -> None:
        """Step over the (...) of files=(a b "c d")."""
        end = closing(self.text, self.at + 1)
        inside = _Cutter(self.text[self.at + 1 : end], self.depth).cut() if self.depth < 20 else []
        self.runs += [r for r in inside if r.depth > self.depth]
        unsure = any(r.depth > self.depth for r in inside)
        words = [w for r in inside if r.depth == self.depth for w in r.words]
        self.run.lists.append((self.word or "", None if unsure else words))
        self.word, self.at = None, min(end + 1, len(self.text))

    def add(self, text: str, quoted: bool = False) -> None:
        self.word = (self.word or "") + text
        self.quoted = self.quoted or quoted

    def quote(self, inside: str, end: int) -> None:
        """Add quoted text. Without a closing quote, read the rest as loosely as possible."""
        if end < 0:
            rest = re.sub(r"['\"\\]", " ", self.text[self.at :])
            self.at = len(self.text)
            if rest.strip() and self.depth < 20:
                self.end_word()
                self.runs += split(rest, self.depth + 1)
            return
        self.add(inside, quoted=True)
        self.at = end + 1

    def double(self) -> None:
        text, i, out = self.text, self.at + 1, ""
        start = self.at
        while i < len(text) and text[i] != '"':
            if text[i] == "\\" and i + 1 < len(text):
                out += (
                    "" if text[i + 1] == "\n" else text[i + 1] if text[i + 1] in '"\\$`' else text[i : i + 2]
                )
                i += 2
            elif text[i] in "$`":
                self.at = i
                out += self.expansion()
                i = self.at
            else:
                out += text[i]
                i += 1
        self.at = start
        self.quote(out, i if i < len(text) else -1)

    def expansion(self) -> str:
        """Step over $NAME, ${...}, $(...) or `...`. Commands inside are read as well."""
        text, at = self.text, self.at
        if text.startswith("$((", at) and (end := text.find("))", at)) > 0:
            self.at = end + 2
            return text[at : end + 2]
        if text.startswith(("$(", "<(", ">("), at):
            end = closing(text, at + 2)
            inside = text[at + 2 : end]
        elif text[at] == "`":
            end = at + 1
            while end < len(text) and text[end] != "`":
                end += 2 if text[end] == "\\" else 1
            inside = re.sub(r"\\([`$\\])", r"\1", text[at + 1 : end])
        elif text.startswith("${", at):
            self.at = min(closing(text, at + 2, "{}") + 1, len(text))
            self.runs += self.embedded(text[at + 2 : self.at - 1])
            return text[at : self.at]
        else:
            m = VARIABLE.match(text, at)
            self.at = m.end() if m else at + 1
            return m[0] if m else text[at]
        self.at = min(end + 1, len(text))
        if self.depth < 20:
            self.runs += split(inside, self.depth + 1)
        return text[at : self.at] if text[at] != "`" else f"$({inside})"

    def embedded(self, text: str) -> list[Run]:
        """The commands that run inside a piece of text."""
        if self.depth >= 20 or not ("$(" in text or "`" in text):
            return []
        return split('"' + text.replace('"', '\\"') + '"', self.depth + 1)[:-1]

    def end_word(self) -> None:
        word, self.word = self.word, None
        quoted, self.quoted = self.quoted, False
        loose, self.loose = self.loose, False
        if word is None:
            return
        target, self.target = self.target, ""
        if not target:
            self.run.words.append(word)
            if loose:
                self.run.loose.add(word)
        elif target in ("<<", "<<-"):
            self.waiting.append((self.run, word, quoted))
        elif target == "<<<":
            self.run.fed += word + "\n"
        elif target == "<" and not word.startswith("<("):
            self.run.reads.append(word)
        elif target in (">", ">|", ">>"):
            self.run.writes.append(word)

    def end_run(self, operator: str) -> None:
        self.end_word()
        self.target = ""
        run, self.run = self.run, Run(depth=self.depth)
        if run.words or run.fed or run.reads or run.lists:
            run.then = operator
            self.runs.append(run)
            if operator in ("|", "|&"):
                self.run.source = run
        elif operator == "\n" and self.runs and self.runs[-1].then in ("|", "|&"):
            self.run.source = run.source  # a pipe may end the line
        elif self.runs and (
            operator[:2] in (";;", ";&")
            or (self.runs[-1].words == [")"] and not self.runs[-1].then and operator not in ("(", ")", "\n"))
        ):
            self.runs[-1].then = operator
        if operator in ("(", ")"):
            self.runs.append(Run([operator], "", depth=self.depth))

    def here_documents(self) -> None:
        for run, end, quoted in self.waiting:
            m = re.compile(rf"^[ \t]*{re.escape(end)}[ \t]*$", re.M).search(self.text, self.at)
            stop = m.start() if m else len(self.text)
            body = self.text[self.at : stop]
            run.fed += body
            if not quoted:
                self.runs += self.embedded(body)
            self.at = min((m.end() if m else stop) + 1, len(self.text))
        self.waiting.clear()


def closing(text: str, at: int, pair: str = "()") -> int:
    """Where the bracket that was opened just before `at` is closed."""
    depth, ends = 1, []
    while at < len(text):
        c = text[at]
        if c == "\\":
            at += 1
        elif c == "'":
            at = _after(text, "'", at)
        elif c == '"':
            at += 1
            while at < len(text) and text[at] != '"':
                if text.startswith("$(", at):
                    at = closing(text, at + 2)
                at += 2 if text[at : at + 1] == "\\" else 1
        elif c == "<" and (m := HERE.match(text, at)):
            ends.append(m[2])
            at = m.end() - 1
        elif c == "\n" and ends:  # what follows is text, where quotes and brackets mean nothing
            for end in ends:
                m = re.compile(rf"\n[ \t]*{re.escape(end)}[ \t]*(?=[\n)]|$)").search(text, at)
                at = m.end() if m else len(text)
            ends = []
            continue
        elif c == pair[0]:
            depth += 1
        elif c == pair[1]:
            depth -= 1
            if not depth:
                return at
        at += 1
    return len(text)


def _after(text: str, mark: str, at: int) -> int:
    end = text.find(mark, at + 1)
    return end if end >= 0 else len(text)


# --- Windows ---


def windows_words(text: str) -> list[str]:
    """Cut a command line the way Windows does: a backslash is part of a name, and only " quotes."""
    return [w for w, _ in _windows(text, shell=False)]


def split_windows(text: str) -> list[Run]:
    """The commands in a line for cmd."""
    runs, run, target = [], Run(), ""
    for word, operator in _windows(re.sub(r"(?<=\s)\d(?=[<>])", "", text), shell=True):
        if operator and word in "<>":
            target = word
        elif operator:
            run.then = word
            runs.append(run)
            run = Run(source=run if word == "|" else None)
            target = ""
        elif target:
            if target == "<":
                run.reads.append(word)
            target = ""
        elif word.lower() in ("do", "else"):
            runs.append(run)
            run = Run()
        else:
            run.words.append(word)
    return [r for r in [*runs, run] if r.words or r.reads]


FOLDER_END = re.compile(r"""\\"(?=[\s&|()<>]|\Z)""")


def _windows(text: str, shell: bool) -> list[tuple[str, bool]]:
    """The words, and in a shell line also its operators, marked True."""
    words: list[tuple[str, bool]] = []
    word: str | None = None
    quoted, i, first = False, 0, 0
    while i < len(text):
        c = text[i]
        if word is None:
            first = i
        if shell and quoted and FOLDER_END.match(text, i) and text.count('"', first, i) % 2:
            word = (word or "") + c  # the end of "C:\old files\"
            i += 1
            continue
        if c == "\\" and (m := re.compile(r'(\\+)"').match(text, i)):  # before a quote they come in pairs
            n = len(m[1])
            word = (word or "") + "\\" * (n // 2)
            i += n
            if n % 2:
                word += '"'
                i += 1
            continue
        if c == '"':
            quoted, word = not quoted, word or ""
        elif shell and not quoted and c == "^" and i + 1 < len(text):
            i += 1
            word = (word or "") + ("" if text[i] == "\n" else text[i])
        elif not quoted and (c.isspace() or (shell and c in "&|()<>")):
            if word is not None:
                words.append((word, False))
                word = None
            if shell and (m := re.compile(r"&&|\|\||[&|()<>\n]").match(text, i)):
                words.append((m[0], True))
                i += len(m[0]) - 1
        else:
            word = (word or "") + c
        i += 1
    return words if word is None else [*words, (word, False)]
