"""Watching the Python code that the agent writes and then runs as a program of its own.

askmefirst.on() opens a desk: a port on this computer that only programs with the right key can use. It
puts _hook on PYTHONPATH, and the hook wakes askmefirst up in every new Python process that runs the
agent's code. That process sends its questions to the desk, so the owner is asked in one place, and
"yes to all" and "already said no" hold there too.
"""

from __future__ import annotations

import atexit
import hmac
import json
import os
import secrets
import socket
import sys
import threading
import time
from collections.abc import Iterable, MutableMapping
from dataclasses import asdict, replace
from typing import Any

from . import _core, _files, _inline, _step, _web
from ._channels import Reply
from ._hook.sitecustomize import HERE, NAME, installed
from ._step import KINDS, Step, clean

PACKAGE = os.path.dirname(HERE)
QUICK = 20  # seconds to wait for anything but the owner


# --- in the program that has the owner ---


class Desk:
    """Answers the questions of the programs that this one started."""

    def __init__(self) -> None:
        self.key = secrets.token_hex(16)
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.pid = os.getpid()
        threading.Thread(target=self._open, name="askmefirst", daemon=True).start()

    def _open(self) -> None:
        while True:
            try:
                line, _ = self.socket.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(line,), name="askmefirst", daemon=True).start()

    def _serve(self, line: socket.socket) -> None:
        with line, line.makefile("rwb") as file:
            for text in file:
                try:
                    message = json.loads(text)
                    if not hmac.compare_digest(str(message.pop("key", "")), self.key):
                        return
                    out = self._answer(**message)
                except Exception as e:  # no answer counts as no
                    out = {"trouble": f"{type(e).__name__}: {e}"}
                try:
                    file.write(json.dumps(out).encode() + b"\n")
                    file.flush()
                except OSError:  # that program ended while the owner was thinking
                    return

    def _answer(
        self,
        made: Iterable[str] = (),
        ports: Iterable[int] = (),
        codes: dict[str, Any] | None = None,
        code: str | None = None,
        moved: tuple[str, str] | None = None,
        gone: str = "",
        ours: str = "",
        port: int = 0,
        step: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        _files.made.update(made)
        _files.ports.update(ports)
        _inline.asked.update(codes or {})  # type: ignore[arg-type]
        out: dict[str, Any] = {}
        if code is not None and code in _inline.asked:
            asked_at, files = _inline.asked.pop(code)
            if time.time() - asked_at < 60:  # else it's about another program that never came here
                out["agreed"] = files
        if ours:
            out["ours"] = _files.is_made(ours)
        if port:
            out["ours"] = _web.is_own_port(port)
        if moved:
            out["ours"] = moved[0] in _files.made
            _files.note_moved(*moved)
        if gone:
            _files.forget(gone)
        if step:
            question = Step(**step)
            if question.kind in _core.state.kinds or question.kind == "ask":
                answer = _core.settle(question)
                out.update(yes=answer.yes, how=answer.how, note=answer.note)
            else:
                out.update(yes=True, how="off", note="")
        return out


_desk: Desk | None = None


def open_desk() -> None:
    """Make the Python programs that this one starts ask here."""
    global _desk
    if not os.path.isfile(os.path.join(HERE, "sitecustomize.py")):
        return  # inside a zip file, for example
    try:
        if _desk is None or _desk.pid != os.getpid():
            _desk = Desk()
    except (OSError, RuntimeError):  # a place without a network of its own, or without threads
        return
    state = _core.state
    kinds = ",".join(k for k in KINDS if k in state.kinds)
    start = os.fsencode(_step.start).hex()
    given = _desk.port, _desk.key, _files.began, "all", kinds, state.wait, state.tty or "", start
    os.environ[NAME] = " ".join(map(str, given))
    _add_hook(os.environ)


def close_desk() -> None:
    """The desk itself stays open, for programs that are still running. They get a yes from now on."""
    if os.environ.pop(NAME, None):
        rest = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and p != HERE]
        if rest:
            os.environ["PYTHONPATH"] = os.pathsep.join(rest)
        else:
            os.environ.pop("PYTHONPATH", None)


def _add_hook(env: MutableMapping[str, str]) -> None:
    rest = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p and p != HERE]
    env["PYTHONPATH"] = os.pathsep.join([HERE, *rest])


def with_hook(env: Any) -> Any:
    """The same environment for a new program, with what the hook needs."""
    given = os.environ.get(NAME)
    if not given or env is None or NAME in env or not all(isinstance(k, str) for k in env):
        return env
    env = {**env, NAME: given}
    _add_hook(env)
    return env


def _forked() -> None:
    # Only the desk's own process answers. Without this, a program could wait here for ever.
    if _desk:
        _desk.socket.close()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forked)


# --- in a program that the agent wrote ---


class Link:
    """The way back to the desk."""

    def __init__(self, port: int, key: str, script: str, some: bool) -> None:
        self.port, self.key, self.script, self.some = port, key, script, some
        self.free: list[Any] = []
        self.pid = os.getpid()
        self.new: set[str] = set()
        self.ports: set[int] = set()
        self.last = time.monotonic()
        self.agreed: list[str] | None = []
        """Files that the owner said yes to when the command was read. None: any."""

    def tell(self, wait: float | None = QUICK, **message: Any) -> dict[str, Any]:
        """Send something to the desk and return its answer. Raises OSError if it's gone."""
        if self.pid != os.getpid():  # split off from the program that opened these
            self.free, self.pid = [], os.getpid()
        new, self.new = self.new, set()
        ports, self.ports = self.ports, set()
        codes, _inline.asked = _inline.asked, {}
        self.last = time.monotonic()
        try:
            line, file = self.free.pop()
        except IndexError:
            line = socket.create_connection(("127.0.0.1", self.port), QUICK)
            file = line.makefile("rwb")
        if wait is None:
            self._say(file, {})  # is anybody there?
            line.settimeout(None)
        out = self._say(file, {**message, "made": [*new], "ports": [*ports], "codes": codes})
        line.settimeout(QUICK)
        self.free.append((line, file))
        return out

    def _say(self, file: Any, message: dict[str, Any]) -> dict[str, Any]:
        file.write(json.dumps({"key": self.key, **message}).encode() + b"\n")
        file.flush()
        text = file.readline()
        if not text:
            raise ConnectionError("the program that started this one is gone")
        out = json.loads(text)
        if "trouble" in out:
            raise RuntimeError(out["trouble"])
        return out

    # What _files asks and tells:

    def note(self, path: str) -> None:
        self.new.add(path)
        if time.monotonic() - self.last > 1:
            self.flush()

    def note_port(self, port: int) -> None:
        self.ports.add(port)
        self.flush()  # a server goes on for long, and others will use it meanwhile

    def flush(self) -> None:
        if self.new or self.ports or _inline.asked:
            self._try()

    def close(self) -> None:
        """The program ends. Python complains about sockets that are still open then."""
        self.flush()
        for line, file in self.free:
            file.close()
            line.close()
        self.free = []

    def ours(self, path: str) -> bool:
        return bool(self._try(ours=path).get("ours"))

    def own_port(self, port: int) -> bool:
        return bool(self._try(port=port).get("ours"))

    def moved(self, src: str, dst: str) -> bool:
        return bool(self._try(moved=(src, dst)).get("ours"))

    def gone(self, path: str) -> None:
        if path in self.new and not os.path.isdir(path):
            self.new.discard(path)
            return
        self.new = {p for p in self.new if not _files.inside(p, path)}
        self._try(gone=path)

    def agrees(self, path: str) -> bool:
        path = _files.real(path)
        return self.agreed is None or any(_files.inside(path, _files.real(p)) for p in self.agreed)

    def _try(self, **message: Any) -> dict[str, Any]:
        try:
            return self.tell(**message)
        except (OSError, RuntimeError, ValueError):
            return {}

    # What _core asks:

    def ask(self, step: Step) -> Reply | None:
        """The owner's answer, or None if there's no way to them from here."""
        try:
            out = self.tell(None, step=asdict(step))
            return Reply(out["yes"], out["how"], note=out["note"])
        except RuntimeError:
            return Reply(False, "nobody")
        except (OSError, ValueError, KeyError):
            return None

    def mark(self, step: Step) -> Step | None:
        """The step, saying which code it comes from. None if that isn't the agent's."""
        script = self.script
        if self.some:
            frame: Any = sys._getframe(1)
            while frame and not _by_agent(frame.f_code.co_filename):
                frame = frame.f_back
            if not frame:
                return None
            file = frame.f_code.co_filename
            script = _files.short(file) if os.path.isfile(file) else "a notebook"
        where = f"in {script}" if script else ""
        both = step.detail and where
        return replace(step, detail=f"{step.detail} ({where})" if both else step.detail or where)


_known: dict[str, bool] = {}


def _by_agent(file: str) -> bool:
    known = _known.get(file)
    if known is None:
        if "ipykernel_" in file or file.startswith("<ipython-input"):  # a cell in a notebook
            known = True
        else:
            known = _files.is_new(file) and not installed(file) and not _files.inside(file, PACKAGE)
        _known[file] = known
    return known


def wake(given: list[str], how: str, kind: str, what: str) -> None:
    """Turn askmefirst on in this program. _hook calls it before the program's first line."""
    port, key, since, _, kinds, wait, tty, start = given
    _step.start = os.fsdecode(bytes.fromhex(start))  # so the owner can tell which folder is meant
    script = _files.short(what) if kind == "file" else f"the module {clean(what, 80)}" if what else ""
    if kind == "code":
        first = next((t for t in what.splitlines() if t.strip()), "")
        script = f"python -c {clean(first, 60)}"
        if "multiprocessing" in first:
            script = ""
    link = Link(int(port), key, script, how == "some")
    state = _core.state
    state.link = _files.link = link
    state.least, state.tty = frozenset(k for k in kinds.split(",") if k), tty
    _core.arrange((), float(wait), None, None)
    _files.began = float(since)
    if kind in ("code", "input"):
        link.agreed = link._try(code=what if kind == "code" else "").get("agreed", [])
    atexit.register(link.close)
