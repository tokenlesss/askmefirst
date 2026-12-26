"""Noticing risky steps as they happen, so nothing in the program has to be wrapped.

Three ways in:
- Python's own audit events, for deletes and shell commands. These can't be missed by importing a
  function under another name.
- The methods that mail, web and database libraries all go through (_libraries.py and
  _databases.py), and those that talk to a program that stays open, such as a shell (_programs.py).
- An import hook, so libraries loaded after askmefirst.on() are covered too.
"""

from __future__ import annotations

import importlib.abc
import importlib.util
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any

from . import _core, _databases, _files, _libraries, _programs, _shell, _web
from ._core import NotApproved, check, passed, watching
from ._step import Step, clean

PATCHES = {**_libraries.PATCHES, **_databases.PATCHES, **_programs.PATCHES}
_started = False


def start() -> None:
    """Start watching. It can't be undone in Python, but askmefirst.off() makes it do nothing."""
    global _started
    if _started:
        return
    _started = True
    _files.began = time.time() - 0.1  # file times are a little coarser than the clock
    _files.note_tasks()
    sys.addaudithook(_audit)
    for module, patch in PATCHES.items():
        if module in sys.modules:
            patch(sys.modules[module])
    sys.meta_path.insert(0, _Finder())


# --- deletes and commands ---


def _audit(event: str, args: tuple[Any, ...]) -> None:
    handler = EVENTS.get(event)
    if not handler or not _core.state.kinds or sys.is_finalizing():
        return
    try:
        step = handler(*args)
    except Exception:
        if event in NOTES:
            return
        step = Step("delete", "Do something that askmefirst can't make sense of", clean(f"{event} {args}"))
    if step and event == "os.exec" and os.getpid() != _core.state.pid:
        _check_in_child(step)
    check(step)


def _check_in_child(step: Step) -> None:
    """A new process was split off only to become this program. After a no it must not live on as a
    second copy of the agent."""
    try:
        check(step)
    except NotApproved as e:
        try:
            os.write(2, f"{e}\n".encode())
        finally:
            os._exit(126)


def _called_by(file: str, *names: str) -> bool:
    """Whether the call that led here was made inside this standard library file."""
    frame = sys._getframe(2)
    for _ in range(60):
        if frame.f_code.co_filename == file and (not names or frame.f_code.co_name in names):
            return True
        if frame.f_back is None:
            break
        frame = frame.f_back
    return False


SHUTIL = shutil.move.__code__.co_filename


def _opened(path: object, mode: object, flags: object) -> None:
    writes = (isinstance(flags, int) and flags & os.O_CREAT) or (isinstance(mode, str) and mode[:1] in "wax")
    if writes and isinstance(path, (str, bytes, os.PathLike)):
        _made(path)


def _made(path: object) -> None:
    # What shutil.move copies to another disk was there before, so it isn't this run's own.
    if not _called_by(SHUTIL, "move"):
        _files.note_made(path)


def _place(path: object, dir_fd: object) -> str | None:
    folder = _files.of_number(dir_fd) if isinstance(dir_fd, int) and dir_fd >= 0 else None
    if folder is None and dir_fd not in (-1, None):
        raise ValueError("a folder that can't be found")
    return _files.full(path, folder)


def _removed(path: object, dir_fd: object = -1) -> Step | None:
    # Inside shutil it is part of a delete that was asked about as a whole, or of a move.
    if not watching("delete") or _called_by(SHUTIL):
        return None
    place = _place(path, dir_fd)
    return _files.delete_step([place]) if place else None


def _tree_removed(path: object, dir_fd: object = None) -> Step | None:
    if not watching("delete") or _called_by(SHUTIL, "move"):
        return None
    place = _place(path, dir_fd)
    return _files.delete_step([place]) if place else None


def _ran(executable: object, args: object, cwd: object, env: object) -> Step | None:
    _programs.last.command = args, cwd, env
    if _files.link:
        _files.link.flush()
    return None if passed("commands") else _shell.command_step(args, cwd, env, program=True)


def _became(path: object, args: Any, env: object = None) -> Step | None:
    """os.exec and os.posix_spawn. The subprocess and pty modules use them too, and were asked about."""
    if passed("commands") or _called_by(SUBPROCESS) or _called_by(PTY, "spawn"):
        return None
    return _shell.command_step([path, *list(args)[1:]], None, env)


SUBPROCESS = subprocess.list2cmdline.__code__.co_filename
PTY = os.path.join(os.path.dirname(SHUTIL), "pty.py")
NOTES: dict[str, Callable[..., None]] = {
    "open": _opened,
    "os.mkdir": lambda path, *_: _made(path),
    "os.link": lambda src, dst, *_: _made(dst),
    "os.symlink": lambda src, dst, *_: _made(dst),
    "_winapi.CopyFile2": lambda src, dst, *_: _made(dst),  # shutil.copy2 on Windows
    "os.rename": lambda src, dst, *_: _files.note_moved(src, dst),
    "sqlite3.connect": lambda name, *_: _made(name),
    "socket.bind": lambda sock, address: _web.note_server(sock, address),
}
"""Nothing to ask here, only something to remember."""
EVENTS: dict[str, Callable[..., Step | None]] = {
    **NOTES,
    "os.remove": _removed,
    "shutil.rmtree": _tree_removed,
    "subprocess.Popen": _ran,
    "os.system": lambda command: _shell.command_step(command),
    "os.exec": _became,
    "os.posix_spawn": _became,
    "os.spawn": lambda mode, path, args, env: _became(path, args, env),
    "pty.spawn": lambda argv: _shell.command_step(argv),
}  # type: ignore[dict-item]


class _Finder(importlib.abc.MetaPathFinder):
    """Patches a library right after it is first imported."""

    def find_spec(self, name: str, path: Any, target: Any = None) -> Any:
        patch = PATCHES.get(name)
        if not patch:
            return None
        for finder in sys.meta_path:
            if finder is self or not hasattr(finder, "find_spec"):
                continue
            if spec := finder.find_spec(name, path, target):
                break
        else:
            return None
        if spec.loader and hasattr(spec.loader, "exec_module"):
            run = spec.loader.exec_module

            def exec_module(module: Any) -> None:
                run(module)
                patch(module)

            spec.loader.exec_module = exec_module  # type: ignore[method-assign]
        return spec
