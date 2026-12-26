"""askmefirst inside coding agents. Claude Code and Codex start `_hook/agent.py` before they run a command.

Claude Code can show a question itself. askmefirst makes it do that for risky steps, and sends the same
question to the phone. The first answer counts. Codex can't, so there it goes to the phone only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from . import _files, _shell
from ._channels import Phone, PhoneError, ask_everywhere, ask_phone, config_file
from ._mcp import tool_step
from ._step import NotApproved, Step, short_path

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_hook", "agent.py")
WAIT = 300
"""Seconds to wait for the phone when there is nobody at the computer."""
BESIDE = 3600
"""And when the question is also on the computer's screen, where it stays."""
OLDEST = (2, 1, 295)
"""An older Claude Code carries on when a hook fails, and some don't read the form of these settings."""


@dataclass(frozen=True)
class Agent:
    name: str
    home: str
    """The environment variable that says where its settings are."""
    folder: str
    file: str
    tools: str
    """Which of its tools askmefirst looks at."""

    @property
    def settings(self) -> Path:
        return Path(os.environ.get(self.home) or Path.home() / self.folder) / self.file


AGENTS = {
    "claude": Agent(
        "Claude Code", "CLAUDE_CONFIG_DIR", ".claude", "settings.json", "^(Bash|PowerShell|Monitor|mcp__.*)$"
    ),
    "codex": Agent("Codex", "CODEX_HOME", ".codex", "hooks.json", "^(Bash|mcp__.*)$"),
}


class SetupError(Exception):
    """The settings couldn't be changed. The text is for the owner."""


# --- askmefirst add, askmefirst remove ---


def add(which: str) -> Agent:
    agent = AGENTS[which]
    if re.search(r"[/\\](archive-v\d+|builds-v\d+|environments-v\d+)[/\\]", sys.prefix):
        raise SetupError(
            "askmefirst is only here for a moment (you ran it with uvx). "
            "Install it first, for example with: uv tool install askmefirst"
        )
    if which == "claude" and (version := version_of("claude")) and version < OLDEST:
        raise SetupError(
            f"Claude Code {'.'.join(map(str, version))} is too old for this. "
            "Update it with `claude update`, and then do this again"
        )
    settings = load(agent)
    hooks = settings.setdefault("hooks", {})
    take_out(hooks)
    for event, wait in (("PreToolUse", WAIT), ("PermissionRequest", BESIDE)):
        hook: dict[str, Any] = {"type": "command"}
        if which == "claude":  # without a shell in between. A hook that breaks isn't a yes
            hook |= {"command": sys.executable, "args": [SCRIPT]}
            if event == "PreToolUse":
                hook["onFailure"] = "block"
        else:
            hook |= {
                "command": shlex.join([sys.executable, SCRIPT]),
                "commandWindows": subprocess.list2cmdline([sys.executable, SCRIPT]),
            }
        if which == "codex" and event == "PermissionRequest":
            wait = 5  # it only passes on the answer from a moment ago
        hook["timeout"] = wait + 60
        hooks.setdefault(event, []).append({"matcher": agent.tools, "hooks": [hook]})
    save(agent, settings)
    return agent


def version_of(program: str) -> tuple[int, ...] | None:
    """None if it can't be told, for example when only the desktop app is installed."""
    path = shutil.which(program)
    if not path:
        return None
    try:
        said = subprocess.run([path, "--version"], capture_output=True, stdin=subprocess.DEVNULL, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(rb"\b(\d+)\.(\d+)\.(\d+)", said.stdout)
    return tuple(map(int, m.groups())) if m else None


def remove(which: str) -> bool:
    """False if it wasn't there."""
    agent = AGENTS[which]
    settings = load(agent)
    hooks = settings.get("hooks", {})
    if not take_out(hooks):
        return False
    if not hooks:
        settings.pop("hooks", None)
    save(agent, settings)
    return True


def take_out(hooks: Any) -> bool:
    """Remove what add() put there, also by an askmefirst that was installed somewhere else."""
    if not isinstance(hooks, dict):
        raise SetupError('the "hooks" in the settings are not in the form that askmefirst knows')
    found = False
    for event in list(hooks):
        groups = hooks[event] if isinstance(hooks[event], list) else []
        for group in list(groups):
            inside = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(inside, list) or not any(map(is_ours, inside)):
                continue
            found = True
            group["hooks"] = [h for h in inside if not is_ours(h)]
            if not group["hooks"]:
                groups.remove(group)
        if found and not groups:
            del hooks[event]
    return found


def is_ours(hook: Any) -> bool:
    if not isinstance(hook, dict):
        return False
    words = " ".join(map(str, [hook.get("command", ""), *(hook.get("args") or [])]))
    return bool(re.search(r"askmefirst[/\\]+_hook[/\\]+agent\.py", words))


def load(agent: Agent) -> dict[str, Any]:
    try:
        text = agent.settings.read_text("utf-8-sig")
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise SetupError(f"can't read {short_path(agent.settings)}: {e.strerror}") from None
    try:
        settings = json.loads(text) if text.strip() else {}
    except ValueError as e:
        raise SetupError(
            f"{short_path(agent.settings)} isn't valid JSON, so askmefirst left it alone: {e}"
        ) from None
    if not isinstance(settings, dict):
        raise SetupError(
            f"{short_path(agent.settings)} isn't in the form that askmefirst knows, so it left it alone"
        )
    return settings


def save(agent: Agent, settings: dict[str, Any]) -> None:
    file = Path(os.path.realpath(agent.settings))  # it may be a link into a folder of settings
    text = json.dumps(settings, indent=2, ensure_ascii=False) + "\n"
    new = file.with_name(f"{file.name}.askmefirst.tmp")
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        if file.exists():
            new.touch(0o600)
            os.chmod(new, file.stat().st_mode & 0o777)
        new.write_text(text, "utf-8")
        os.replace(new, file)
    except OSError as e:
        new.unlink(missing_ok=True)
        raise SetupError(f"can't write {short_path(file)}: {e.strerror}") from None


# --- which files are the agent's own ---


class Made:
    """The files that the agent's commands made, for as long as the conversation goes on. Each command
    comes to a new process of askmefirst, so a file keeps them, with a line for everything that happened."""

    def __init__(self, session: str) -> None:
        name = hashlib.sha256(session.encode()).hexdigest()[:32]
        self.file = config_file().with_name("made") / name
        self.own: set[str] = set()
        self.gone: dict[str, float] = {}
        """And when. What is there now may be somebody else's, though the agent made a file there before."""
        leaving: dict[str, tuple[list[int], float]] = {}
        try:
            lines = self.file.read_text("utf-8").splitlines()
        except (OSError, ValueError):
            return
        for line in lines:
            try:
                what, path, when, mark = json.loads(line)
            except ValueError:
                continue
            leaving.pop(path, None)
            if what == "leaving":
                leaving[path] = mark, when
            elif what == "made":
                self.own.add(path)
                self.gone.pop(path, None)
            else:
                self.own.discard(path)
                self.gone[path] = when
        # Now it shows whether the commands ran.
        away = {p: time.time() for p in self.own if not os.path.lexists(p)}
        away |= {p: when for p, (mark, when) in leaving.items() if mark_of(p) != mark}
        self.write([("gone", p, when, []) for p, when in away.items()])
        self.own -= away.keys()
        self.gone |= away

    def note(self, new: set[str], leaving: set[str]) -> None:
        now = time.time()
        self.write([("leaving", p, now, mark_of(p)) for p in leaving] + [("made", p, now, []) for p in new])

    def write(self, lines: list[tuple[str, str, float, list[int]]]) -> None:
        if not lines:
            return
        try:
            if not self.file.exists():
                self.file.parent.mkdir(parents=True, exist_ok=True)
                for old in self.file.parent.iterdir():
                    if time.time() - old.stat().st_mtime > 30 * 24 * 3600:
                        old.unlink()
            with open(self.file, "a", encoding="utf-8") as f:
                f.writelines(json.dumps(line) + "\n" for line in lines)
        except OSError:
            pass


def mark_of(path: str) -> list[int]:
    """Differs once another file is there."""
    try:
        found = os.lstat(path)
    except (OSError, ValueError):
        return []
    return [found.st_ino, found.st_ctime_ns]


def folders_of(files: set[str]) -> set[str]:
    """The folders that hold nothing but these files."""
    out: set[str] = set()
    seen: set[str] = set()
    stop = time.monotonic() + 0.5
    for file in files:
        folder = os.path.dirname(file)
        while folder not in seen and os.path.isdir(folder) and time.monotonic() < stop:
            seen.add(folder)
            inside = (os.path.join(at, n) for at, _, names in os.walk(folder) for n in names)
            if not all(f in files or _files.scratch_name(f) for f in inside):
                break  # and then the folders around it do as well
            out.add(folder)
            folder = os.path.dirname(folder)
    return out


# --- the hook ---

MOVES = re.compile(r"\b(mv|move|mi|ren|rename|rni)\b", re.I)


def hook() -> int:
    """Read what the agent is about to do, and print the decision. Printing nothing means: go on as
    if askmefirst weren't there."""
    given = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
    event, codex = given.get("hook_event_name"), "turn_id" in given
    sys.argv[0] = "Codex" if codex else "Claude Code"  # who the question is from
    record = Record(str(given.get("transcript_path") or ""))
    step = judge(given, record)
    if not step:
        return 0
    out: dict[str, Any] | None
    if event == "PreToolUse":
        out = before(step, given, codex)
    elif event == "PermissionRequest":
        out = passed_on(given) if codex else beside(step, given, record)
    else:
        return 0
    if out:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, **out}}))
    return 0


def judge(given: dict[str, Any], record: Record) -> Step | None:
    """The question for this use of a tool, or None."""
    tool, arguments = str(given.get("tool_name") or ""), given.get("tool_input")
    arguments = arguments if isinstance(arguments, dict) else {}
    try:
        os.chdir(str(given.get("cwd") or "."))
    except OSError:
        pass
    cwd = os.getcwd()
    _files.began = record.began()
    _shell.reads_python = True
    command = arguments.get("command")
    new: set[str] = set()

    def look(own: set[str]) -> Step | None:
        _files.made.clear()
        _files.made.update(own)
        if tool.startswith("mcp__"):
            server, _, name = tool[5:].partition("__")
            return tool_step(name or server, arguments, server.replace("_", " "))
        if not isinstance(command, str):
            return None
        return _shell.typed_step(command, cwd, tool == "PowerShell", new)

    kept = Made(str(given.get("session_id") or ""))
    own = kept.own
    step = look(own)
    if MOVES.search(str(command)) or (step and step.kind == "delete"):  # reading the record takes time
        own = own | {p for p, when in record.made().items() if when > kept.gone.get(p, -1)}
        own |= folders_of(own)
        step = look(own)
    if not step and given.get("hook_event_name") == "PreToolUse":
        kept.note({_files.real(p) for p in new} | (_files.made - own), own - _files.made)
    if not step:
        return None
    where = f"in {short_path(cwd)}"
    return replace(step, alike="", detail=f"{step.detail} ({where})" if step.detail else where)


def before(step: Step, given: dict[str, Any], codex: bool) -> dict[str, Any] | None:
    if not codex and attended(given):
        return {"permissionDecision": "ask", "permissionDecisionReason": f"askmefirst: {step.what}"}
    reply = ask_everywhere(step, Phone.load(None), WAIT, tty="none")
    if reply.yes:
        if codex:  # it can only be told no here. If it wants to ask as well, passed_on() answers.
            remember(given)
            return None
        return {"permissionDecision": "allow", "permissionDecisionReason": "The owner said yes on the phone."}
    why = reply.how if reply.how in ("silence", "nobody") else "no"
    return {"permissionDecision": "deny", "permissionDecisionReason": str(NotApproved(step, why, reply.note))}


def attended(given: dict[str, Any]) -> bool:
    """Whether Claude Code can show a question. With `claude -p`, or in an app, it can't."""
    if given.get("permission_mode") == "dontAsk":
        return False
    said = os.environ.get("CLAUDE_CODE_SESSION_ATTENDED")
    return said == "1" if said else os.environ.get("CLAUDE_CODE_ENTRYPOINT", "cli") == "cli"


def beside(step: Step, given: dict[str, Any], record: Record) -> dict[str, Any] | None:
    """Ask on the phone while the same question is on the screen."""
    phone = Phone.load(None)
    if not phone:
        return None

    def stop(*_: object) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)  # how Claude Code says that it was answered on the screen
    try:
        reply = ask_phone(step, phone, BESIDE, record.answered(given))
    except PhoneError:
        return None
    if not reply:
        return None
    if reply.yes:
        return {"decision": {"behavior": "allow"}}
    return {"decision": {"behavior": "deny", "message": str(NotApproved(step, "no", reply.note))}}


# Codex asks its own question after a yes from the phone, if its settings say so. That yes covers it.


def _mark(given: dict[str, Any]) -> str:
    same = [given.get(k) for k in ("session_id", "turn_id", "tool_name")]
    arguments = given.get("tool_input")
    if isinstance(arguments, dict) and "command" in arguments:
        arguments = arguments["command"]  # the rest can differ between the two
    return hashlib.sha256(json.dumps([same, arguments], sort_keys=True).encode()).hexdigest()


def _yes_file() -> Path:
    return config_file().with_name("codex-yes")


def remember(given: dict[str, Any]) -> None:
    try:
        file = _yes_file()
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"{_mark(given)} {time.time()}")
    except OSError:
        pass


def passed_on(given: dict[str, Any]) -> dict[str, Any] | None:
    try:
        mark, when = _yes_file().read_text().split()
    except (OSError, ValueError):
        return None
    if mark == _mark(given) and 0 <= time.time() - float(when) < 60:
        return {"decision": {"behavior": "allow"}}
    return None


class Record:
    """What the agent did so far, from the file it keeps of the conversation. The form of that file
    isn't promised, so whatever isn't found there only leads to a question more."""

    def __init__(self, path: str) -> None:
        self.path = path

    def lines(self, start: int = 0) -> Iterator[bytes]:
        try:
            with open(self.path, "rb") as f:
                f.seek(start)
                yield from f
        except OSError:
            return

    def began(self) -> float:
        """When the conversation started. Scripts that are newer are probably the agent's."""
        for i, line in enumerate(self.lines()):
            if when := time_of(line):
                return when
            if i > 200:
                break
        return time.time() - 24 * 3600

    def made(self) -> dict[str, float]:
        """The files that Claude Code made itself with its Write tool, and when."""
        found = {}
        for line in self.lines():
            if b'"create"' not in line or b'"toolUseResult"' not in line:
                continue
            try:
                result = json.loads(line).get("toolUseResult")
            except (ValueError, AttributeError):
                continue
            if isinstance(result, dict) and result.get("type") == "create" and result.get("filePath"):
                found[_files.real(os.path.abspath(str(result["filePath"])))] = time_of(line)
        return found

    def answered(self, given: dict[str, Any]) -> Answered:
        return Answered(self, given)


def time_of(line: bytes) -> float:
    """0 when it doesn't say."""
    try:
        m = re.search(rb'"timestamp"\s*:\s*"([\dT:.+-]+)Z?"', line)
        return datetime.fromisoformat(m[1].decode() + "+00:00").timestamp() if m else 0.0
    except ValueError:
        return 0.0


class Answered:
    """Whether the question was answered on the screen. After a yes there, Claude Code lets the hook
    wait on, but it notes that the tool was started."""

    def __init__(self, record: Record, given: dict[str, Any]) -> None:
        self.record, self.arguments = record, given.get("tool_input")
        self.ids: set[str] = set()
        try:
            self.at = max(0, os.path.getsize(record.path) - 2_000_000)
        except OSError:
            self.at = 0

    def __call__(self) -> bool:
        for line in self.record.lines(self.at):
            if not line.endswith(b"\n"):  # it's still being written
                break
            self.at += len(line)
            if not re.search(rb'"(tool_use|tool_result|call-started)"', line):
                continue
            try:
                entry = json.loads(line)
                content = (entry.get("message") or {}).get("content")
            except (ValueError, AttributeError):
                continue
            if entry.get("type") == "call-started" and entry.get("toolUseId") in self.ids:
                return True
            for part in content if isinstance(content, list) else []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "tool_use" and part.get("input") == self.arguments:
                    self.ids.add(str(part.get("id")))
                if part.get("type") == "tool_result" and part.get("tool_use_id") in self.ids:
                    self.ids.discard(str(part["tool_use_id"]))
                    if not self.ids:
                        return True
        return False
