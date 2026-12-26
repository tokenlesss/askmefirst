"""Watching what is typed into a program that stays open, such as a shell, and new Python processes."""

from __future__ import annotations

import functools
import pickle
import sys
import threading
from typing import Any

from . import _core, _scripts
from ._core import check, check_async, cleared, passed
from ._shell import Typing, command_step, remote_step
from ._step import Step, clean, listing
from ._wrap import wrap, wrap_async


class _Last(threading.local):
    command: tuple[Any, Any, Any] = "", None, None


last = _Last()
"""The command that this thread started last, as Python reported it."""


class Typed:
    """Stands in for the input of a running shell, and asks before a risky line goes in."""

    def __init__(self, stream: Any, typing: Typing) -> None:
        self._stream, self._typing = stream, typing

    def write(self, data: Any) -> Any:
        self._look(data)
        return self._stream.write(data)

    def writelines(self, lines: Any) -> None:
        for line in lines:
            self.write(line)

    def _look(self, data: Any) -> None:
        if _core.state.kinds and not passed("commands"):
            self._typing.tell(bytes(data) if isinstance(data, memoryview) else data, check)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)

    def __enter__(self) -> Typed:
        self._stream.__enter__()
        return self

    def __exit__(self, *error: Any) -> Any:
        return self._stream.__exit__(*error)


def typed(stream: Any, command: Any, cwd: Any, env: Any) -> Any:
    """The same stream, or one that asks if the program does what it's told there."""
    if stream is None or isinstance(stream, Typed):
        return stream
    typing = Typing(command, cwd, env)
    return Typed(stream, typing) if typing.listens else stream


ENV = 10  # where env is among the arguments of Popen


def _subprocess(module: Any) -> None:
    start, talk = module.Popen.__init__, module.Popen.communicate
    if hasattr(start, "__askmefirst__"):
        return

    @functools.wraps(start)
    def starts(self: Any, *args: Any, **kwargs: Any) -> None:
        if len(args) > ENV:
            args = *args[:ENV], _scripts.with_hook(args[ENV]), *args[ENV + 1 :]
        elif kwargs.get("env") is not None:
            kwargs["env"] = _scripts.with_hook(kwargs["env"])
        start(self, *args, **kwargs)
        if _core.state.kinds and self.stdin is not None:
            self.stdin = typed(self.stdin, *last.command)

    @functools.wraps(talk)
    def talks(self: Any, input: Any = None, timeout: Any = None) -> Any:
        if isinstance(self.stdin, Typed):
            if input:
                self.stdin._look(input)
            self.stdin = self.stdin._stream  # it writes to the pipe itself, in pieces
        return talk(self, input, timeout)

    starts.__askmefirst__ = True  # type: ignore[attr-defined]
    module.Popen.__init__, module.Popen.communicate = starts, talks


def _asyncio(module: Any) -> None:
    """These don't hold up other tasks while the owner thinks, and work with uvloop."""

    def asking(name: str) -> None:
        original = getattr(module, name)
        if hasattr(original, "__askmefirst__"):
            return

        @functools.wraps(original)
        async def starts(*args: Any, **kwargs: Any) -> Any:
            if not _core.state.kinds or passed("commands"):
                return await original(*args, **kwargs)
            command = args if name.endswith("exec") else next(iter(args), kwargs.get("cmd"))
            at = kwargs.get("cwd"), kwargs.get("env")
            await check_async(command_step(command, *at) if command else None)
            with cleared("commands"):
                process = await original(*args, **kwargs)
            process.stdin = typed(process.stdin, command, *at)
            return process

        starts.__askmefirst__ = True  # type: ignore[attr-defined]
        for place in (module, sys.modules.get("asyncio")):
            if place is not None:
                setattr(place, name, starts)

    asking("create_subprocess_exec")
    asking("create_subprocess_shell")


def _ptyprocess(module: Any) -> None:
    """Programs in a terminal of their own. pexpect uses this too."""
    kind = module.PtyProcess
    start = kind.__dict__["spawn"].__func__
    if hasattr(start, "__askmefirst__"):
        return

    @functools.wraps(start)
    def starts(cls: Any, argv: Any, cwd: Any = None, env: Any = None, *args: Any, **kwargs: Any) -> Any:
        if not _core.state.kinds:
            return start(cls, argv, cwd, env, *args, **kwargs)
        if not passed("commands"):
            check(command_step(argv, cwd, env))
        with cleared("commands"):
            process = start(cls, argv, cwd, env, *args, **kwargs)
        process._askmefirst = Typing(argv, cwd, env)
        return process

    starts.__askmefirst__ = True  # type: ignore[attr-defined]
    kind.spawn = classmethod(starts)
    _typing_into(kind, "write", lambda process: process)


def _pexpect(module: Any) -> None:
    _typing_into(module.spawn, "send", lambda child: getattr(child, "ptyproc", None))


def _typing_into(kind: Any, name: str, process_of: Any) -> None:
    original = kind.__dict__[name]
    if hasattr(original, "__askmefirst__"):
        return

    @functools.wraps(original)
    def writes(self: Any, data: Any, *args: Any, **kwargs: Any) -> Any:
        typing = getattr(process_of(self), "_askmefirst", None)
        if not _core.state.kinds or passed("commands") or not typing or not typing.listens:
            return original(self, data, *args, **kwargs)
        typing.tell(data, check)
        with cleared("commands"):
            return original(self, data, *args, **kwargs)

    writes.__askmefirst__ = True  # type: ignore[attr-defined]
    setattr(kind, name, writes)


# --- other computers ---


def _host(channel: Any) -> str:
    try:
        return f"on {clean(channel.get_transport().getpeername()[0], 80)}"
    except Exception:
        return "on another computer"


def _paramiko(module: Any) -> None:
    wrap(module.Channel, "exec_command", lambda self, command: remote_step(command, _host(self)), "commands")


def _asyncssh(module: Any) -> None:
    def look(self: Any, factory: Any = None, command: Any = (), *_: Any, **__: Any) -> Step | None:
        host = self.get_extra_info("peername") or ["another computer"]
        return remote_step(command, f"on {clean(host[0], 80)}") if command else None

    wrap_async(module.SSHClientConnection, "create_session", look, "commands")


def _sftp(module: Any) -> None:
    def look(self: Any, path: Any) -> Step:
        return Step("delete", f"Delete {listing([str(path)])} {_host(self.get_channel())}")

    for name in ("remove", "unlink", "rmdir"):
        wrap(module.SFTPClient, name, look, "files")


def _ftplib(module: Any) -> None:
    def look(self: Any, line: Any) -> Step | None:
        verb, _, name = str(line).partition(" ")
        if verb.upper() not in ("DELE", "RMD"):
            return None
        return Step("delete", f"Delete {listing([name])} on {clean(self.host or 'another computer', 80)}")

    wrap(module.FTP, "putcmd", look, "files")


# --- new Python processes ---


class Again:
    """Travels to a process that multiprocessing starts from nothing, and turns askmefirst on there."""

    def __init__(self, state: _core.State) -> None:
        phone = state.phone
        try:
            pickle.dumps(state.answer)
            answer = state.answer
        except Exception:  # then that process has nobody to ask, which counts as no
            answer = None
        self.given = tuple(state.kinds), state.wait, phone and (phone.link, phone.token), answer

    def __reduce__(self) -> Any:
        return _again, self.given


def _again(kinds: Any, wait: float, phone: tuple[str, str] | None, answer: Any) -> None:
    if not _core.state.kinds:  # the main program's own askmefirst.on() may have run here already
        _core.arrange(kinds, wait, _core.Phone.parse(*phone) if phone else None, answer)


def _multiprocessing(module: Any) -> None:
    start = module.BaseProcess.start
    if hasattr(start, "__askmefirst__"):
        return

    @functools.wraps(start)
    def starts(self: Any) -> None:
        self._askmefirst = Again(_core.state) if _core.state.kinds else None
        start(self)

    starts.__askmefirst__ = True  # type: ignore[attr-defined]
    module.BaseProcess.start = starts


PATCHES = {
    "subprocess": _subprocess,
    "asyncio.subprocess": _asyncio,
    "ptyprocess.ptyprocess": _ptyprocess,
    "pexpect.pty_spawn": _pexpect,
    "paramiko.channel": _paramiko,
    "asyncssh.connection": _asyncssh,
    "paramiko.sftp_client": _sftp,
    "ftplib": _ftplib,
    "multiprocessing.process": _multiprocessing,
}
