"""Reading a shell command for the parts that are hard to take back."""

from __future__ import annotations

import fnmatch
import json
import ntpath
import os
import re
import shlex
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace

from . import _files, _inline, _powershell, _python, _tools
from ._flow import Flow, folders, top_of_repository, trim
from ._step import Step, clean, count, listing
from ._words import Run, closing, split, split_windows, windows_words

WINDOWS = os.name == "nt"
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "ash", "fish"}
KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "coproc", "!", "{", "}"}
# Words that only start another command: how many plain words belong to them, and their options
# that take a value.
WRAPPERS: dict[str, list[tuple[tuple[str, ...], int, str]]] = {
    "sudo": [((), 0, "-u -g -h -p -C -T -D -R -r -t -U --user --group --host --prompt --chdir --chroot")],
    "doas": [((), 0, "-u -C")],
    "env": [((), 0, "-u -C --unset --chdir")],
    "nice": [((), 0, "-n --adjustment")],
    "ionice": [((), 0, "-c -n -p --class --classdata")],
    "timeout": [((), 1, "-s -k --signal --kill-after")],
    "gtimeout": [((), 1, "-s -k --signal --kill-after")],
    "stdbuf": [((), 0, "-i -o -e --input --output --error")],
    "time": [((), 0, "-f -o --format --output")],
    "strace": [((), 0, "-o -e -p -s -u -P")],
    "systemd-run": [((), 0, "-u -p -t --unit --property --description")],
    "chroot": [((), 1, "")],
    "xargs": [((), 0, "-n -I -P -L -d -E -s -a --max-args --max-procs --max-lines --delimiter --arg-file")],
    "parallel": [((), 0, "-j --jobs -a --arg-file --colsep -N -n")],
    "uvx": [((), 0, "--from --with -p --python --index")],
    "npx": [((), 0, "-p --package")],
    "bunx": [((), 0, "-p --package")],
    "uv": [
        (("run",), 0, "--with -p --python --extra --group --project --directory --env-file --index"),
        (("tool", "run"), 0, "--from --with -p --python --index"),
    ],
    "npm": [(("exec",), 0, "-p --package"), (("x",), 0, "-p --package")],
    "pnpm": [(("dlx",), 0, "--package"), (("exec",), 0, "")],
    "yarn": [(("dlx",), 0, "-p --package"), (("exec",), 0, "")],
    "conda": [(("run",), 0, "-n -p --name --prefix")],
    "aws-vault": [(("exec",), 1, "-d --duration")],
    **{w: [((), 0, "")] for w in ("command", "exec", "nohup", "builtin", "setsid", "chronic", "unbuffer",
                                  "busybox", "toybox", "caffeinate", "winpty")},
    **{w: [(("run",), 0, "")] for w in ("pipx", "poetry", "pdm", "hatch", "rye", "pipenv", "mise", "op",
                                        "doppler", "infisical", "dotenv")},
    "bundle": [(("exec",), 0, "")],
}  # fmt: skip
# Names that stand for what another command found: xargs and find put {} in their place.
# PowerShell calls it $_.
LATER = re.compile(r"\{\}|:::|@(?:rel)?(?:path|file)|\$\{?[\d@*]\}?|\$(?:_|psitem)(?!\w)(?:\.\w+)*", re.I)
LISTED = "Delete the files that another command lists"
reads_python = False
"""Whether to read Python code. In your own program it's watched while it runs, and that's better."""
READS_INPUT = (
    SHELLS | _tools.READS_INPUT | {"cmd", "powershell", "pwsh", "ssh", "docker", "podman", "kubectl"}
)


@dataclass
class Here:
    """Where a command runs, as far as the commands before it tell."""

    cwd: str | None
    """None when it can't be told."""
    also: tuple[str, ...] = ()
    """Other folders where it may be, as in `for d in a b; do cd $d`."""
    env: Mapping[str, str] = field(default_factory=dict)
    names: dict[str, list[str] | None] = field(default_factory=dict)
    """Variables set earlier in the same line. None: only the shell knows."""
    made: set[str] = field(default_factory=set)
    written: dict[str, str] = field(default_factory=dict)
    """The text of files that the same line writes, and maybe runs."""
    new: set[str] = field(default_factory=set)
    """Files that it writes and that aren't there yet."""
    moved: dict[str, str] = field(default_factory=dict)
    """New place -> old place, for files that the same line moves."""
    place: str = ""
    """ "on me@host", for commands whose files can't be seen from here."""
    cmd: bool = False
    """Read by cmd, where a variable is %NAME%."""
    ps: bool = False
    """Read by PowerShell, where it is $name or $env:NAME."""
    given: dict[str, list[str] | None] = field(default_factory=dict)
    """Variables for one command only, as in `AWS_PROFILE=prod aws ...`."""
    typed: str = ""
    level: int = 0
    scripts: tuple[str, ...] = ()
    """The scripts that called each other to get here."""

    def copy(self) -> Here:
        return replace(self, names=dict(self.names))


def command_step(
    command: object, cwd: object = None, env: object = None, program: bool = False
) -> Step | None:
    """The question for this command (a string, or a list of words), or None.

    program: the string starts one program directly, so no shell reads it. Only Windows does that.
    """
    text = ""
    try:
        text, runs = cut(command, program)
        return question(read(runs, here_for(cwd, env)), text)
    except Exception:  # better one question too many than a delete nobody was asked about
        return unread(text or repr(command))


def typed_step(text: str, cwd: str, ps: bool = False, new: set[str] | None = None) -> Step | None:
    """The question for a line that a coding agent gives to sh (Git Bash on Windows), or to PowerShell.

    new: gets the files that this line will make.
    """
    try:
        here = replace(here_for(cwd, None), cmd=False, new=set() if new is None else new)
        return question(powershell(text, here) if ps else read(split(text), here), text)
    except Exception:
        return unread(text)


def unread(text: str) -> Step:
    return Step("delete", "Run a command that askmefirst can't make sense of", "$ " + clean(text))


def cut(command: object, program: bool = False) -> tuple[str, list[Run]]:
    if isinstance(command, (bytes, bytearray, os.PathLike)):
        command = os.fsdecode(command if isinstance(command, os.PathLike) else bytes(command))
    if isinstance(command, str):
        if not WINDOWS:
            return command, split(command)
        if program and not (inner := cmd_line(command)):
            return command, [Run(windows_words(command))]
        text = inner if program else command
        return text, split_windows(text)
    try:
        words = [os.fsdecode(w) for w in command]  # type: ignore[attr-defined]
    except TypeError:
        return "", []
    if len(words) == 3 and words[1] == "-c" and program_name(words[0]) in SHELLS:
        return words[2], [Run(words)]  # Python added the shell, not the person who wrote the command
    return shlex.join(words), [Run(words)]


def here_for(cwd: object, env: object) -> Here:
    try:
        folder = os.path.abspath(os.fsdecode(cwd)) if cwd else os.getcwd()  # type: ignore[arg-type]
    except (OSError, TypeError):
        folder = None
    given = env if isinstance(env, Mapping) else os.environ
    if given is not os.environ:
        given = {os.fsdecode(k): os.fsdecode(v) for k, v in given.items()}
    return Here(folder, env=given, cmd=WINDOWS)


def question(steps: list[Step], text: str) -> Step | None:
    from . import _core

    if not steps:
        return None
    first = min(steps, key=lambda s: s.kind not in _core.state.kinds)  # one that gets asked about
    parts = list(dict.fromkeys(s.what for s in steps))
    if sum(map(len, parts)) > 1_500:  # then what can't be a file of its own comes first
        parts = list(dict.fromkeys(s.what for s in sorted(steps, key=lambda s: s.kind == "delete")))
        fits = next((i for i in range(1, len(parts)) if sum(map(len, parts[: i + 1])) > 1_500), len(parts))
        parts = [
            *parts[:fits],
            *([f"and {count(len(parts) - fits, 'more step')}"] if fits < len(parts) else []),
        ]
    same = len(steps) == 1
    return Step(first.kind, clean("; ".join(parts), 1_700), "$ " + clean(text), first.alike if same else "")


class Typing:
    """A program that is started once and then told what to do, such as a shell that stays open."""

    def __init__(self, command: object, cwd: object = None, env: object = None) -> None:
        self.listens, self.line, self.asked = False, "", ""
        self.here = here_for(cwd, env)
        try:
            _, runs = cut(command, program=True)
            for _ in range(3):  # `sh -c "bash"` is a bash
                words = unwrap(runs[0].words, self.here) if len(runs) == 1 else []
                inner = script_of(words[1:]) if words and program_name(words[0]) in SHELLS else None
                if inner is None:
                    break
                runs = split(inner)
        except Exception:
            return
        self.words = words
        self.listens = bool(words) and program_name(words[0]) in READS_INPUT

    def tell(self, data: object, ask: Callable[[Step | None], None]) -> None:
        """Ask about the line so far with this added. `ask` raises on a no, and then nothing changes."""
        more = bytes(data).decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
        text = self.line + more
        here = self.here.copy()
        try:
            step = question(read([Run(self.words, fed=text)], here), text)
        except Exception:
            step = unread(text)
        if text.strip() != self.asked:  # the Enter after a line isn't a new question
            ask(step)
        self.asked = text.strip() if step else ""
        enter = max(text.rfind("\n"), text.rfind("\r"))
        if enter >= 0:
            self.here = here
        self.line = text[enter + 1 :]


def remote_step(command: object, place: str) -> Step | None:
    """The question for a command that another computer runs. place: "on shop.example.com"."""
    if isinstance(command, (bytes, bytearray)):
        command = bytes(command).decode("utf-8", "replace")
    text = str(command)
    try:
        step = question(read(split(text), Here(None, place=place)), text)
    except Exception:
        step = unread(text)
    return replace(step, what=f"{step.what} {place}", alike="") if step else None


def cmd_line(text: str) -> str:
    """What cmd is asked to run in `C:\\Windows\\system32\\cmd.exe /c "del a.txt"`, or ""."""
    m = CMD.match(text)
    if not m:
        return ""
    line = m[1].strip()
    return line[1:-1] if len(line) > 1 and line[0] == line[-1] == '"' else line


# cmd.exe with its options, however its name is written, and then the line it should run.
CMD = re.compile(
    r"""\s*(?:"[^"]*?\bcmd(?:\.exe)?"|\S*?\bcmd(?:\.exe)?)\s+(?:/[^\s/]+\s+)*?/[ck]\s*(.*)$""", re.I | re.S
)


def program_name(word: str) -> str:
    """'/bin/rm' -> 'rm', 'C:\\Git\\bin\\git.exe' -> 'git'"""
    if WINDOWS:
        return re.sub(r"\.(exe|cmd|bat|com)$", "", ntpath.basename(word.lstrip("@")).lower())
    return os.path.basename(word).removesuffix(".exe")


def read(runs: list[Run], here: Here) -> list[Step]:
    """The risky steps in these commands, in order."""
    steps: list[Step] = []
    flow = Flow(here)
    here.level += 1
    if here.level > 25:
        raise RecursionError("one command inside another, more than 25 deep")
    for run in runs:
        flow.before(run)
        name = ""
        for start, made in run.lists:
            values = known(spread(made, run, here), here) if made is not None else None
            if start.endswith("+=") and values is not None:
                before = here.names.get(start[:-2], [])
                values = None if before is None else before + values
            here.names[start.rstrip("+=")] = values
        if run.words[:1] not in (["("], [")"]) and (words := unwrap(run.words, here)):
            name = program_name(words[0])
            if name not in DECLARES:
                words[1:] = spread(words[1:], run, here)
            if name not in DELETES and (own := own_script(words[0], name, here)):
                steps += own
            else:
                steps += command(name, words[1:], run, here)
            note_text(name, words[1:], run, here)
        flow.after(run, name)
    here.level -= 1
    return steps


def filled(args: list[str], here: Here) -> list[str]:
    """The arguments with their variables filled in, where those are known."""
    out: list[str] = []
    for i, a in enumerate(args):
        values = expand(a, here) if "$" in a or here.cmd else None
        an_option = i > 0 and args[i - 1].startswith("--") and "=" not in args[i - 1]  # takes one value
        out += values if values and len(values) < (2 if an_option else 100) else [a]
    return out


def spread(words: list[str], run: Run, here: Here) -> list[str]:
    """A variable without quotes can stand for several words, as in FILES="a b"; rm $FILES"""
    if here.cmd or here.ps:
        return words
    out: list[str] = []
    ends = "".join(here.names.get("IFS") or [])
    for w in words:
        values = expand(w, here) if w in run.loose else None
        pieces = [re.split(rf"[\s{re.escape(ends)}]+", v.strip()) for v in values or []]
        if not values or all(len(p) == 1 for p in pieces) or len(out) > MANY:
            out.append(w)
            continue
        for v, p in zip(values, pieces, strict=True):
            out += p
            out += [v] if any(map(os.path.lexists, everywhere(v, here))) else []  # zsh doesn't cut it
    return out


def assign(start: str, values: list[str] | None, here: Here) -> None:
    """name=value, or name+=value which adds to it. `start` is all of it up to the =."""
    name = start.rstrip("+=")
    if start.endswith("+="):
        before = value_of(name, here) if name in here.names or variable(name, here) is not None else [""]
        values = None if values is None or before is None else [b + v for b in before for v in values]
    here.names[name] = values if values is None or len(values) <= MANY else None


DECLARES = {"export", "declare", "local", "readonly", "typeset"}


def command(name: str, args: list[str], run: Run, here: Here) -> list[Step]:
    if name in ("cd", "chdir", "pushd", "popd"):
        change_folder(name, args, run, here)
    elif name in ("for", "select"):
        names = args[2:] if args[1:2] == ["in"] else None
        if args and here.cmd:
            names = None
        if args:
            here.names[args[0]] = known(names, here)
    elif name in DECLARES or name in ("set", "read", "unset"):
        for a in args:
            if name in ("read", "unset") and not a.startswith("-"):
                here.names[a] = None
            elif m := re.fullmatch(r"(\w+\+?=)(.*)", a, re.S):
                assign(m[1], expand(m[2], here), here)
    elif name in SHELLS:
        script = script_of(args)
        if script is not None:
            inner = split(script)
            for r in inner:
                if not (r.fed or r.reads or r.source):
                    r.fed = run.fed
            return read(inner, replace(here.copy(), cmd=False, ps=False))
        if not plain(args) or "-s" in args:
            here.cmd = here.ps = False
            return read(split(given(run, here)), here)
        return script_file(plain(args)[0], here)
    elif name in ("source", ".") and args:
        return script_file(args[0], here)
    elif name == "cmd":
        at = next((i for i, a in enumerate(args) if a.lower() in ("/c", "/k")), len(args))
        rest = args[at + 1 :]
        if len(rest) > 1:  # the quotes around a name with a space in it are gone by now
            rest = [f'"{a}"' if " " in a and '"' not in a else a for a in rest]
        text = " ".join(rest) or given(run, here)
        return read(split_windows(text), replace(here.copy(), cmd=True, ps=False) if here.ps else here)
    elif name in ("powershell", "pwsh"):
        if text := _powershell.script(args):
            return powershell(text, here.copy())
        return powershell(given(run, here), here) if _powershell.listens(args) else []
    elif name == "eval":
        return read(split(" ".join(args)), here)
    elif name == "trap":
        return read(split(args[0]), here.copy()) if args else []
    elif name in ("su", "runuser", "script", "sg") and "-c" in args[:-1]:
        return read(split(args[args.index("-c") + 1]), here.copy())
    elif name == "forfiles":
        at = next((i for i, a in enumerate(args) if a.lower() == "/c"), len(args))
        return read(split_windows(" ".join(args[at + 1 :])), replace(here.copy(), cmd=True, ps=False))
    elif name == "flock":
        rest = _tools.skip_options(args, "-w -E --wait --timeout --conflict-exit-code")[1:]
        if rest[:1] == ["-c"]:
            return read(split("".join(rest[1:2])), here.copy())
        return read([replace(run, words=rest)], here) if rest else []
    elif name == "tmux":
        return read(split(tmux(args)), here.copy())
    elif name == "screen":
        if "stuff" in args:
            return read(split(" ".join(args[args.index("stuff") + 1 :]).replace("\\n", "\n")), here.copy())
        return read([Run(_tools.skip_options(args, "-S -c -e -h -p -s -t -T"))], here.copy())
    elif name in ("at", "batch"):
        jobs = _tools.file_text(_tools.option(args, "-f") or "-", here) or given(run, here)
        return read(split(jobs), here.copy())
    elif (kind := _inline.language(name)) and (code := _inline.code(kind, args, given(run, here))):
        if kind != "python":
            return program(kind, [("", code)], f"{name} code", here)
        if reads_python:
            return python([("", code)], "Python code", here)
        steps = inline(f"{name} code that", found := _inline.deletes(kind, code), here)
        if steps and not here.place:
            paths = [full(n, here) for n in found if n is not None]
            _inline.asked["" if code == given(run, here) else code] = time.time(), paths or None
        return steps
    elif kind and (kind != "python" or reads_python) and (found := own_program(kind, args, here)):
        return found
    elif name == "watch":
        return read(split(" ".join(_tools.skip_options(args, "-n --interval"))), here.copy())
    elif name in ("mv", "move", "mkdir", "md"):
        note_files(name, args, here)
    elif name == "git" and args[:1] == ["mv"]:
        note_files("mv", args[1:], here)
    elif inside := _tools.elsewhere(name, args):
        words, place = inside
        away = Here(None, place=place)
        if len(words) == 1 and " " in words[0]:  # ssh hands the text to a shell over there
            steps = read(split(words[0]), away)
        elif words:
            steps = read(split(" ".join(words)) if name == "ssh" else [replace(run, words=words)], away)
        else:
            steps = read(split(given(run, here)), away)
        return [replace(s, what=f"{s.what} {place}", alike="") for s in steps]
    elif name in ("find", "fd", "fdfind"):
        return find(name, args, here)
    else:
        here.typed = given(run, here) if name in READS_INPUT else ""
        args = args if name in DELETES else filled(args, here)
        if name in DELETES:
            step = rm(args, here)
        else:
            step = windows(name, args, here) or _tools.one(name, args, here)
        if not step and name in RUNNERS:
            return own_tasks(name, args, here)
        return [step] if step else []
    return []


def note_text(name: str, args: list[str], run: Run, here: Here) -> None:
    """Remember what `cat > clean.py <<EOF` writes, because the same line may run it."""
    files = run.writes + (
        plain(args) if name in ("tee", "touch") else copies(args, here) if name == "cp" else []
    )
    if not files or here.place or len(here.new) > 1000:
        return
    here.new.update(p for f in files if (p := full(f, here)) and not os.path.lexists(p))
    if len(here.written) > 100:
        return
    if name in ("echo", "printf"):
        text = " ".join(plain(args)).replace("\\n", "\n") + "\n"
    elif name in ("cat", "tee") and not (name == "cat" and plain(args)):
        text = given(run, here)
    else:
        return
    for f in files:
        if path := full(f, here):
            path = _files.real(path)
            here.written[path] = here.written.get(path, "") + text


def copies(args: list[str], here: Here) -> list[str]:
    """The files that `cp` makes. Not those in a folder that it copies."""
    *old, new = plain(args) or [""]
    if len(old) == 1 and not os.path.isdir(full(new, here) or ""):
        return [] if os.path.isdir(full(old[0], here) or "") or new.endswith("/") else [new]
    return [f"{new}/{os.path.basename(p)}" for p in old if not os.path.isdir(full(p, here) or "")]


def own_script(word: str, name: str, here: Here) -> list[Step]:
    """The steps in a script that is started by its own name."""
    for ending in ("", ".bat", ".cmd") if WINDOWS else ():
        whole = word + ending
        if whole.lower().endswith((".bat", ".cmd")) and (found := script_file(whole, here, kind="cmd")):
            return found
    if here.ps and word.lower().endswith(".ps1"):
        return script_file(word, here, kind="powershell")
    return script_file(word, here, "#!") if "/" in word and name not in SHELLS else []


def own_program(kind: str, args: list[str], here: Here) -> list[Step]:
    name = _inline.script(args)
    if kind == "python" and "-m" in args:
        name = module_file(_tools.option(args, "-m") or "")
    return script_file(name, here, kind=kind)


def module_file(name: str) -> str:
    """The file of `python -m tools.clean`."""
    return name.replace(".", "/") + ".py"


def is_new(name: str, here: Here) -> bool:
    path = None if here.place else full(name, here)
    return path is not None and (_files.real(path) in here.written or _files.is_new(path))


def script_file(name: str, here: Here, start: str = "", kind: str = "") -> list[Step]:
    """The steps in a script that was written while this program runs, so probably by the agent.

    Older scripts are the owner's own, and their many branches would only lead to needless questions.
    """
    path = None if here.place or not name else full(name, here)
    if not path or path in here.scripts or not is_new(path, here):
        return []
    text = here.written.get(_files.real(path)) or _files.text_of(path)
    if start and not re.match(r"#!.*\b(sh|bash|zsh|dash|ksh)\b", text):
        kind = _inline.language(m[1]) if (m := re.match(r"#!.*?(\w+)[\d.]*\s*$", text, re.M)) else ""
        if not kind or (kind == "python" and not reads_python):
            return []
    inside = replace(here.copy(), scripts=(*here.scripts, path), cmd=kind == "cmd", ps=False)
    if kind == "powershell":
        inside.names["psscriptroot"] = [os.path.dirname(path)]
        steps = powershell(text, inside)
    elif kind == "cmd":
        steps = read(split_windows(batch(text, path)), inside)
    elif kind == "python":
        steps = python(_python.with_nearby(path, text), os.path.basename(path), inside)
    elif kind:
        steps = program(kind, _inline.with_nearby(path, text), os.path.basename(path), inside)
    else:
        inside.names["0"] = inside.names["BASH_SOURCE"] = [path]
        steps = read(split(text.replace("\r\n", "\n")), inside)
    if here.scripts:
        return steps
    place = "" if kind and any(os.path.basename(path) in s.what for s in steps) else _files.short(path)
    return [replace(s, what=s.what + (f" (that's in {place})" if place else ""), alike="") for s in steps]


def batch(text: str, path: str) -> str:
    """A .bat file without its comments and labels, and with its own name filled in, as in %~dp0."""
    text = re.sub(
        r"^[ \t]*@?[ \t]*(?:rem\b[^\n]*|:[^\n]*|@)", "", text.replace("\r\n", "\n"), flags=re.I | re.M
    )
    folder, file = os.path.split(path)
    start, ending = os.path.splitext(file)
    parts = {"d": os.path.join(folder, ""), "n": start, "x": ending}  # the drive and p come with d

    def fill(m: re.Match[str]) -> str:
        kinds = m[1].lower()
        if kinds == "dp" and m[2]:  # %~dp0\data, where the folder ends in a backslash already
            return parts["d"]
        return (path if "f" in kinds else "".join(v for k, v in parts.items() if k in kinds) or path) + m[2]

    return re.sub(r"%~([a-z]*)0(\\?)", fill, text, flags=re.I)


def program(kind: str, texts: list[tuple[str, str]], name: str, here: Here) -> list[Step]:
    """The questions for code in another language, by reading it: folders, and the code of a file there."""
    steps = []
    texts = [(folder, _inline.without_comments(kind, text)) for folder, text in texts]
    for folder, text in texts:
        steps += inline(f"{name}, which", _inline.deletes(kind, text, folder), here)
        for c in _inline.commands(kind, text, folder):
            if isinstance(c, str) and WINDOWS:
                steps += read(split_windows(c), replace(here.copy(), cmd=True, ps=False))
            else:
                steps += read(split(c) if isinstance(c, str) else [Run(c)], here.copy())
    steps += _inline.does(name, "\n".join(text for _, text in texts))
    return [replace(s, what=f"Run {name}, which deletes files") if s.what == LISTED else s for s in steps]


def python(texts: list[tuple[str, str]], name: str, here: Here) -> list[Step]:
    """The questions for Python code, by reading it."""
    steps: list[Step] = []
    for folder, text in texts:
        files, commands, others, clear = _python.read(text, folder)
        if not clear:
            files = _inline.deletes("python", text, folder)
        steps += inline(f"{name}, which", files, here)
        for c in commands:
            steps += read(split(c) if isinstance(c, str) else [Run(c)], here.copy())
        steps += [replace(s, what=s.what.replace("{name}", name)) for s in others]
    return [replace(s, what=f"Run {name}, which deletes files") if s.what == LISTED else s for s in steps]


RUNNERS = {"npm": "package.json", "pnpm": "package.json", "yarn": "package.json", "bun": "package.json",
           "make": "Makefile", "gmake": "Makefile", "just": "justfile"}  # fmt: skip


def own_tasks(name: str, args: list[str], here: Here) -> list[Step]:
    """What `npm run x` and `make x` do, if the agent wrote or changed the list of tasks."""
    folder = _tools.option(args, "-C", "--prefix") or "."
    path = None if here.place else full(os.path.join(folder, RUNNERS[name]), here)
    mark = f"{path} {args}"
    if not path or mark in here.scripts or not _files.is_new(path):
        return []
    text = task(args, path, _files.text_of(path))
    if path in _files.tasks and text == task(args, path, _files.tasks[path]):
        return []  # the list is new, this one in it isn't
    inside = replace(
        here.copy(), scripts=(*here.scripts, mark), cwd=os.path.dirname(path), cmd=False, ps=False
    )
    return read(split(text), inside)


def task(args: list[str], path: str, text: str) -> str:
    """The commands of a task, from the text of a package.json, a Makefile or a justfile."""
    words = [a for a in _tools.skip_options(args, "-C -f -j --prefix") if a[:1] != "-" and "=" not in a]
    if not path.endswith("json"):
        rules = re.findall(r"^([\w./-][\w./ -]*):(?![:=])([^\n]*)\n((?:[ \t]+[^\n]*\n?|\n)*)", text, re.M)
        lines = [f'{n}="{v}"' for n, v in re.findall(r"^(\w+)[ \t]*[:?]*=[ \t]*([^\n\"#]*)", text, re.M)]
        lines += [f'{n}="{v}"' for n, _, v in (a.partition("=") for a in args) if v and '"' not in v]
        wanted = set(words or [r[0].split()[0] for r in rules[:1]])
        for _ in range(5):  # what a task needs runs first
            wanted |= {n for names, needs, _ in rules if wanted & set(names.split()) for n in needs.split()}
        for names, _, body in rules:
            if wanted & set(names.split()):
                lines.append(re.sub(r"^[ \t]*[@-]+", "", body, flags=re.M))
        return re.sub(r"\$\((\w+)\)|\{\{\s*(\w+)\s*\}\}", lambda m: f"${{{m[1] or m[2]}}}", "\n".join(lines))
    try:
        tasks = json.loads(text).get("scripts")
        which = next((w for w in words if w not in ("run", "run-script")), "")
        return "\n".join(str(tasks[t]) for t in (f"pre{which}", which, f"post{which}") if t in tasks)
    except (ValueError, TypeError, AttributeError):
        return ""


def inline(name: str, found: list[str | None], here: Here) -> list[Step]:
    """The question for code that deletes these files. None is a file that can't be told."""
    names = [n for n in found if n is not None]
    step = rm(["--", *names], here) if names else None
    if step is None and None in found:
        step = Step("delete", f"Run {name} deletes files")
    return [step] if step else []


KEYS = re.compile(r"[CM]-\w|Escape|Space|Tab|BSpace|Up|Down|Left|Right")
PANES = "new-session new new-window neww split-window splitw respawn-pane run-shell run"


def tmux(args: list[str]) -> str:
    """What a terminal that stays open is told to run."""
    for verb in ("send-keys", "send"):
        if (rest := _tools.after(args, verb)) is not None:
            keys = ["\n" if k in ("Enter", "C-m") else k for k in _tools.skip_options(rest, "-t -N")]
            return " ".join(k for k in keys if not KEYS.fullmatch(k))
    for verb in PANES.split():
        if (rest := _tools.after(args, verb)) is not None:
            return " ".join(_tools.skip_options(rest, "-t -s -n -c -x -y -F -e -l -p"))
    return ""


def given(run: Run, here: Here) -> str:
    """The text a command gets on its input, as far as it can be seen."""
    text, files = run.fed, list(run.reads)
    if run.source and (words := unwrap(run.source.words, here.copy())):
        name = program_name(words[0])
        if name in ("echo", "printf"):
            text += " ".join(plain(words[1:])).replace("\\n", "\n") + "\n"
        elif name in ("cat", "type"):
            text += run.source.fed
            files += [*run.source.reads, *plain(words[1:])]
    return text + "".join(_tools.file_text(f, here) for f in files)


def unwrap(words: list[str], here: Here) -> list[str]:
    """Drop `sudo`, `env X=1` and the like from the front."""
    words = list(words)
    here.given = {}
    changed = 0
    while words and changed < 5000:
        changed += 1
        w = program_name(words[0])
        if m := re.fullmatch(r"(\w+\+?=)(.*)", words[0], re.S):
            words.pop(0)
            if words:
                here.given[m[1].rstrip("+=")] = expand(m[2], here)
            else:
                assign(m[1], expand(m[2], here), here)
        elif words[0].startswith("$") and (value := single(words[0], here)) is not None:
            words[:1] = value.split() or [""]
        elif m := re.fullmatch(r"\$\((?:which|command -v) (\S+)\)", words[0]):
            words[0] = m[1]
        elif words[0] in KEYWORDS and not (here.cmd and w == "if"):
            words.pop(0)
        elif words[0] == "function":
            del words[:2]
        elif here.cmd and w in ("if", "call"):
            words = _after_if(words[1:]) if w == "if" else words[1:]
        elif here.cmd and w == "start":
            words = _after_start(words[1:])
        elif re.fullmatch(r"python[\d.]*|pypy3?|py", w):
            module = _python_module(words[1:])
            if module is None or (reads_python and module and is_new(module_file(module[0]), here)):
                break
            words = module
        elif (inner := _unwrapped(w, words[1:])) is not None:
            words = inner
        else:
            break
    return words


def _unwrapped(name: str, args: list[str]) -> list[str] | None:
    for verbs, plenty, options in WRAPPERS.get(name, ()):
        rest = _tools.after(args, *verbs) if verbs else args
        if rest is None:
            continue
        rest = _tools.skip_options(rest, options)[plenty:]
        if rest[:1] == ["--"]:
            rest = rest[1:]
        if rest and name in ("npx", "bunx", "pnpm", "yarn", "npm"):
            rest = [re.sub(r"(?<=.)@.*", "", rest[0]), *rest[1:]]
        return rest
    return None


def _python_module(args: list[str]) -> list[str] | None:
    """What `python -m twine` or `python manage.py` runs, when that has a name we may know."""
    while args and args[0].startswith("-"):
        if args[0] == "-m":
            return args[1:]
        if args[0] in ("-c", "-"):
            return None
        args = args[2:] if args[0] in ("-W", "-X") else args[1:]
    if args and os.path.basename(args[0]) in ("setup.py", "manage.py"):
        return args
    return None


def _after_if(words: list[str]) -> list[str]:
    """`if not exist reports rd /s reports` -> `rd /s reports`"""
    while words and words[0].lower() in ("/i", "not"):
        words = words[1:]
    return words[2 if words and words[0].lower() in ("exist", "defined", "errorlevel") else 1 :]


def _after_start(words: list[str]) -> list[str]:
    """`start "My window" /wait del a.txt` -> `del a.txt`"""
    if words and (not words[0] or " " in words[0]):
        words = words[1:]
    while words and words[0].startswith("/"):
        words = words[2 if words[0].lower() in ("/d", "/node", "/affinity") else 1 :]
    return words


def script_of(args: list[str]) -> str | None:
    """The commands in `bash -lc "..."`, or None when there is no -c."""
    i = 0
    while i < len(args) and args[i][:1] in ("-", "+") and len(args[i]) > 1:
        if re.fullmatch(r"-\w*c\w*", args[i]):
            rest = [a for a in args[i + 1 :] if not re.fullmatch(r"-\w+", a)]
            return rest[0] if rest else ""
        i += 2 if args[i] in ("-o", "-O", "+o", "+O", "--rcfile", "--init-file") else 1
    return None


def powershell(text: str, here: Here) -> list[Step]:
    here.cmd, here.ps = False, True
    here.level += 1
    if here.level > 25:
        raise RecursionError("one command inside another, more than 25 deep")
    for name, values in _powershell.variables(text):
        filled = [expand(v, here) for v in values or ["$"]]
        here.names[name] = None if None in filled else [v for vs in filled for v in vs or []]
    steps = powershell_runs([r for r in map(_powershell.bare, _powershell.split(text)) if r], text, here)
    here.level -= 1
    return steps


def powershell_runs(runs: list[list[str]], text: str, here: Here) -> list[Step]:
    steps: list[Step] = []
    for i, run in enumerate(runs):
        name = program_name(run[0]).lower()
        words, options = _powershell.options(run[1:])
        after, before = runs[i + 1] if i + 1 < len(runs) else [], runs[i - 1] if i else [""]
        if name in ("cd", "sl", "chdir", "set-location", "push-location", "pushd"):
            change_folder("cd", run[-1:] if run[1:] else ["-"], Run(then="&&"), here)
        elif name in ("pop-location", "popd"):
            here.cwd, here.also = None, ()
        elif name in ("move-item", "mi", "mv", "move"):
            to = options.get("destination")
            note_files(
                "mv", [*words, *([options["path"]] if "path" in options else []), *([to] if to else [])], here
            )
        elif name in ("invoke-expression", "iex"):
            steps += powershell(options.get("command") or " ".join(words), here)
        elif name in ("start-process", "saps", "start"):
            if "filepath" in options:
                words = [options["filepath"], *words]
            more = [options["argumentlist"]] if "argumentlist" in options else words[1:]
            given_words = [w for m in more for part in m.split(",") for w in part.split()]
            steps += read([Run([*words[:1], *given_words])], here) if words else []
        elif name in ("invoke-command", "icm") and (
            to := next(
                (options[k] for k in ("computername", "cn", "hostname", "session") if k in options), ""
            )
        ):
            away = f"on {clean(to, 80)}"
            there = powershell_runs(runs[i + 1 :], text, Here(None, names=here.names, place=away, ps=True))
            return steps + [replace(s, what=f"{s.what} {away}", alike="") for s in there]
        elif own := own_script(run[0], name, here):
            steps += own
        elif step := _powershell.read(run, after, before, text, here):
            steps.append(step)
        elif name not in _powershell.REMOVE and "whatif" not in options:
            steps += command(name, run[1:], Run(run), here)
    return steps


# --- variables, folders and files ---


MANY = 5000
MKTEMP = re.compile(r"\$\(mktemp( -d| -t \S+| -dt \S+)*( 2>/dev/null)?\)|`mktemp( -d)?`")


def expand(word: str, here: Here) -> list[str] | None:
    """The word with its variables filled in. None when only the shell can tell."""
    word = MKTEMP.sub(lambda m: os.path.join(tempfile.gettempdir(), "tmp.askmefirst"), word)
    if here.ps:
        return expand_powershell(word, here)
    if here.cmd:
        m = re.search(r"%(\w+)%|!(\w+)!|%%?~\w+|%%?\w|%\*", word)
    else:
        m = re.search(r"\$(\w+)|\$\{(\w+)\}|\$\(|\$\{|`|\$[@*#?$!-]", word)
    if not m:
        return [word]
    name, end = m[1] or (m[2] if m.re.groups > 1 else ""), m.end()
    if here.place:
        return None
    if name:
        values = value_of(name, here)
    elif m[0] in ("${", "$("):
        at = closing(word, end, "{}" if m[0] == "${" else "()")
        values = (parameter if m[0] == "${" else output)(word[end:at], here)
        end = at + 1
    else:
        return None
    rest = expand(word[end:], here)
    if values is None or rest is None:
        return None
    if len(values) * len(rest) > MANY:
        return None
    return [word[: m.start()] + v + r for v in values for r in rest]


def value_of(name: str, here: Here) -> list[str] | None:
    if name in here.names:
        return here.names[name]
    if name == "PWD" and not here.cmd:
        return folders(here) or None
    value = variable(name, here)
    return None if value is None else [value]


def parameter(inside: str, here: Here) -> list[str] | None:
    """What ${...} stands for: ${dir:?}, ${dir%/}, ${files[@]} and so on."""
    m = re.fullmatch(r"(\w+)(\[(?:[@*]|0)\])?(?::?[-=?](.*)|(%%?|##?)(.*))?", inside, re.S)
    values = value_of(m[1], here) if m else None
    if not m or values is None or (m[2] == "[0]" and len(values) != 1):
        return None
    if m[3] is not None and "" in values:  # then it depends on what follows
        return None
    if m[4]:
        ends = expand(re.sub(r"[\"']", "", m[5]), here)
        return [trim(v, m[4], ends[0]) for v in values] if ends and len(ends) == 1 else None
    return values


def output(inside: str, here: Here) -> list[str] | None:
    """What $(...) stands for, for the few commands that only tell where something is."""
    runs = [r for r in split(inside) if not r.depth]
    there = here.copy()
    for run in runs[:-1]:
        if run.words[:1] != ["cd"] or run.then not in ("&&", ";", "\n"):
            return None
        change_folder("cd", run.words[1:], run, there)
    if not runs or not runs[-1].words or runs[-1].lists or runs[-1].source:
        return None
    name, args = program_name(runs[-1].words[0]), runs[-1].words[1:]
    filled = [expand(a, there) for a in args if a not in ("-P", "-L", "-f", "-m", "--")]
    if name == "git" and args == ["rev-parse", "--show-toplevel"]:
        tops = [top_of_repository(f) for f in folders(there)]
        return [t for t in tops if t] if tops and all(tops) else None
    if name == "pwd" and not filled:
        return folders(there) or None
    if len(filled) != 1 or filled[0] is None:
        return None
    if name in ("dirname", "basename"):
        return [getattr(os.path, name)(v.rstrip("/") or "/") or "." for v in filled[0]]
    if name in ("realpath", "readlink"):
        return [os.path.realpath(p) for v in filled[0] for p in everywhere(v, there)] or None
    return filled[0] if name == "echo" else None


def expand_powershell(word: str, here: Here) -> list[str] | None:
    m = _powershell.VARIABLE.search(word)
    if not m:
        return [word]
    name = (m[2] or m[3] or "").lower()
    if here.place or _powershell.PART.match(word, m.end()):
        return None
    if m[1]:
        value = variable(m[1], here)
        values = None if value is None else [value]
    elif name in here.names:
        values = here.names[name]
    else:
        value = {"home": os.path.expanduser("~"), "pwd": here.cwd}.get(name)
        values = [value] if value else None
    rest = expand_powershell(word[m.end() :], here)
    if values is None or rest is None or len(values) * len(rest) > MANY:
        return None
    return [word[: m.start()] + v + r for v in values for r in rest]


def single(word: str, here: Here) -> str | None:
    """What a word like $CMD stands for, or None when that can't be told or is itself."""
    values = expand(word, here)
    return values[0] if values and len(values) == 1 and values[0] != word else None


def variable(name: str, here: Here) -> str | None:
    if here.cmd or here.ps:  # capitals don't matter there
        return next((v for k, v in here.env.items() if k.lower() == name.lower()), None)
    return here.env.get(name)


def known(words: list[str] | None, here: Here) -> list[str] | None:
    """All the words with their variables filled in, or None if one of them can't be told."""
    out: list[str] = []
    for w in words or []:
        values = expand(w, here)
        if values is None:
            return None
        for v in (b for value in values for b in braces(value)):
            out += (matches(v, here) if re.search(r"[*?\[]", v) else None) or [v]
    return out or None


def change_folder(name: str, args: list[str], run: Run, here: Here) -> None:
    to = next((a for a in args if a.lower() != "/d" and a != "--"), "" if here.cmd else "~")
    values = expand(to, here)
    if name == "popd" or to == "-" or not values or here.place:
        here.cwd, here.also = None, ()
        return
    paths = list(dict.fromkeys(p for v in values for p in everywhere(v, here, False)))[:MANY]
    there = [p for p in paths if os.path.isdir(p) or _files.real(p) in here.made or origins(p, here)]
    if not there and run.then == "&&":
        there = paths  # it has to be made by this same line, or the rest won't run
    # `cd typo; rm -rf *` carries on where it was
    here.cwd, here.also = (there[0], tuple(there[1:])) if there else (None, ())


def everywhere(name: str, here: Here, follow: bool = True) -> list[str]:
    """The full paths for this name in all the folders where the line can be."""
    at = [full(name, replace(here, cwd=c), follow) for c in folders(here)] or [full(name, here, follow)]
    return list(dict.fromkeys(p for p in at if p))


def matches(name: str, here: Here) -> list[str] | None:
    """The paths that a name with * in it stands for. None when that can't be told."""
    out: list[str] = []
    for path in everywhere(name, here):
        found = _files.matches(path)
        if found is None:
            return None
        out += [p for p in found if os.path.isdir(p)] if name.endswith("/") else found
    return out


def full(name: str, here: Here, follow: bool = True) -> str | None:
    """The full path, or None when it depends on a folder that can't be told."""
    if WINDOWS and not here.cmd and not here.ps:  # Git Bash writes C:\work as /c/work
        name = re.sub(r"^/(?:cygdrive/)?([A-Za-z])(?:/|$)", r"\1:/", name)
    if here.cwd is None and not os.path.isabs(os.path.expanduser(name)):
        return None
    return _files.full(name, here.cwd or os.path.expanduser("~"), follow)


def note_files(name: str, args: list[str], here: Here) -> None:
    """Remember what `mkdir` makes and where `mv` puts things, for the commands after it."""
    if name == "mv" and (into := _tools.option(args, "-t", "--target-directory")):
        args = [*_tools.plain(args, {"-t", "--target-directory"}), into + "/"]
    paths = [full(p, here) for p in known(plain(args), here) or []]
    if name in ("mkdir", "md"):
        here.made.update(_files.real(p) for p in paths if p and not os.path.lexists(p))
        return
    *old, new = paths or [None]
    if new is None:
        return
    known_folder = os.path.isdir(new) or _files.real(new) in here.made
    into = known_folder or len(old) > 1 or args[-1].endswith(("/", "\\"))
    for p in old:
        if p:
            to = os.path.join(new, os.path.basename(p)) if into else new
            here.moved[_files.real(to)] = here.moved.pop(_files.real(p), p)
            _files.note_moved(p, to)


def origins(path: str, here: Here) -> list[str]:
    """Where the files at this path were before this line moved them. The path can have a * in it."""
    out = []
    path = _files.real(path)
    parts = path.split(os.sep) if re.search(r"[*?\[]", path) else []
    for new, old in here.moved.items():
        at = new.split(os.sep)
        fits = len(at) >= len(parts) > 0 and all(map(fnmatch.fnmatch, at, parts))
        if _files.inside(new, path) or fits:
            out.append(old)
        elif _files.inside(path, new):
            out.append(old + path[len(new) :])
    return out


def plain(args: list[str]) -> list[str]:
    """The arguments that aren't options."""
    if "--" in args:
        at = args.index("--")
        return [*(a for a in args[:at] if not a.startswith("-")), *args[at + 1 :]]
    return [a for a in args if not a.startswith("-") or a == "-"]


def rm(args: list[str], here: Here) -> Step | None:
    if {"--help", "--version"} & set(args):
        return None
    names = [n for word in plain(args) for n in braces(word)]
    if len(names) > MANY:
        return Step("delete", f"Delete {listing(plain(args))}")
    paths: list[str] = []
    unsure: list[str] = []
    for n in names:
        values = expand(n, here)
        if values is not None and any(map(LATER.search, values)):
            values = None
        for v in [n] if values is None else values:
            places = [] if values is None or here.place else everywhere(v, here)
            found = matches(v, here) if places and re.search(r"[*?\[]", v) else places
            if not places or found is None:
                unsure.append(v)
                continue
            paths += found or places
            paths += [o for p in dict.fromkeys([*places, *(found or [])]) for o in origins(p, here)]
    if not names or (all(LATER.fullmatch(u) for u in unsure) and unsure and not paths):
        return Step("delete", LISTED)
    if any(p == os.path.dirname(p) or p == os.path.expanduser("~") for p in paths):  # / or C:\
        return Step("delete", "Delete everything on this computer it can reach")
    step = _files.delete_step(list(dict.fromkeys(paths)))
    unsure = [u for u in unsure if not _files.scratch_word(u)]
    if not unsure:
        return step
    what = f"Delete {listing(unsure)}"
    if m := next((m for u in unsure if (m := re.fullmatch(r"(\$\{?\w+\}?)/\*?", u))), None):
        what += f". If {m[1]} is empty, that is everything on this computer"
    return Step("delete", f"{what}{f' and {step.what[7:]}' if step else ''}")


DELETES = {"rm", "unlink", "shred", "srm", "trash", "trash-put", "rimraf", "del-cli"}


def braces(word: str) -> list[str]:
    """a.{txt,md} -> a.txt, a.md and x{1..3} -> x1, x2, x3"""
    m = re.search(r"(?<!\$)\{([^{}]*,[^{}]*|-?\d+\.\.-?\d+|[a-zA-Z]\.\.[a-zA-Z])\}", word)
    if not m:
        return [word]
    first, _, last = m[1].partition("..")
    if "," in m[1]:
        parts = m[1].split(",")
    elif first.lstrip("-").isdigit():
        a, b = int(first), int(last)
        wide = max(len(first), len(last)) if first[:1] == "0" or last[:1] == "0" else 0
        parts = [str(n).zfill(wide) for n in range(min(a, b), min(max(a, b), min(a, b) + 1000) + 1)]
    else:
        a, b = sorted((ord(first), ord(last)))
        parts = [chr(n) for n in range(a, b + 1)]
    out: list[str] = []
    for x in parts:
        out += braces(word[: m.start()] + x + word[m.end() :])
        if len(out) > MANY:
            break
    return out


def windows(name: str, args: list[str], here: Here) -> Step | None:
    """`del`, `rd` and `format`, whose options look like /s."""
    if name in ("schtasks", "net", "sc") and (here.cmd or here.ps) and "/delete" in map(str.lower, args):
        return Step("delete", f'Run "{clean(" ".join([name, *args]), 160)}"')
    if not here.cmd or name not in ("del", "erase", "rd", "rmdir", "format"):
        return None
    flags = {a.lower()[:2] for a in args if re.fullmatch(r"/[a-z](:\S*)?", a, re.I)}
    names = plain([a for a in args if not re.fullmatch(r"/[a-z](:\S*)?", a, re.I)])
    if name == "format":
        names = [n for n in names if re.search(r"[:%]|^\\\\", n)]  # D:, %1 or \\?\Volume{...}
        return Step("delete", f"Erase the disk {listing(names)}") if names else None
    if name in ("rd", "rmdir"):  # without /s they only remove empty folders
        return rm(names, here) if "/s" in flags else None
    if "/s" in flags and names:
        where = listing([_files.named(f, False) for f in folders(here)] or ["this folder"])
        return Step("delete", f"Delete every file named {listing(names)} in {where} and the folders in it")
    return rm(names, here) if names else None


def find(name: str, args: list[str], here: Here) -> list[Step]:
    """find and fd, when they delete what they find."""
    runs, rest = [], []
    ways = (
        {"-exec", "-execdir", "-ok", "-okdir"} if name == "find" else {"-x", "--exec", "-X", "--exec-batch"}
    )
    i = 0
    while i < len(args):
        if args[i] in ways:
            end = next((j for j in range(i + 1, len(args)) if args[j] in (";", "+", "\\;")), len(args))
            runs.append(Run(args[i + 1 : end]))
            i = end
        else:
            rest.append(args[i])
        i += 1
    steps = read(runs, here.copy())
    deletes = name == "find" and "-delete" in rest and "-empty" not in rest
    if not deletes and not any(s.what == LISTED for s in steps):
        return steps
    folders = []
    if name == "find":
        while rest and rest[0] in ("-H", "-L", "-P"):
            rest = rest[1:]
        while rest and rest[0][:1] not in "-(!":
            folders.append(rest.pop(0))
    else:
        folders = plain(rest)[1:]
    names = [rest[i + 1] for i, a in enumerate(rest[:-1]) if a in ("-name", "-iname")]
    if names and all(_files.scratch_name(n) for n in names):
        return []
    places = []
    for f in folders or ["."]:
        for v in expand(f, here) or [f]:
            for path in [] if v == f and "$" in f else everywhere(v, here):
                before = origins(path, here)
                places += [] if _files.is_scratch(path) and not before else [_files.named(path, False)]
                v = ""
            places += [v] if v and not _files.scratch_word(v) else []
    if not places:
        return []
    which = f"every file named {listing(names)}" if names else "every matching file"
    return [Step("delete", f"Delete {which} in {listing(places)}")]
