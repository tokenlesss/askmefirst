"""Where somebody can type an answer: a terminal, a notebook, or the Run window of PyCharm."""

from __future__ import annotations

import os
import stat
import sys
import time
from typing import Any

from ._step import Step, clean, say


def find() -> Terminal | Notebook | None:
    """The place where the person who started this program can type, or None."""
    try:
        if kernel := notebook():
            return Notebook(kernel)
        number = sys.stdin.fileno()
        if os.isatty(number):
            return Terminal(number) if os.name != "nt" or is_console(number) else None
        # PyCharm's Run window isn't a terminal, but what is typed there arrives through this pipe.
        if os.environ.get("PYCHARM_HOSTED") and stat.S_ISFIFO(os.fstat(number).st_mode):
            return Pipe(number)
    except (AttributeError, OSError, ValueError):  # no input at all, or closed
        pass
    return None


class Terminal:
    def __init__(self, number: int) -> None:
        self.number, self.typed = number, b""

    def drop(self) -> bool:
        """Forget what was typed before the question. It can't be an answer to it."""
        return drop_typed(self.number)

    def prompt(self, step: Step) -> None:
        self.typed = b""
        say("        > ", end="")

    def line(self, wait: float) -> str | None:
        """A typed line, None if there isn't one yet, or "" when the terminal is closed."""
        return self.finish(read_console(self.number, wait))

    def finish(self, new: bytes | None) -> str | None:
        if not new:
            return None if new is None else ""
        self.typed += new.replace(b"\r", b"\n")
        if b"\n" not in self.typed:
            return None
        text = self.typed.split(b"\n")[0].decode(getattr(sys.stdin, "encoding", None) or "utf-8", "replace")
        self.typed = b""
        return text + "\n"


class Pipe(Terminal):
    def drop(self) -> bool:
        size, until = 0, time.monotonic() + 0.2
        while time.monotonic() < until and (new := read_pipe(self.number, 0)):
            size += len(new)
        return size > 0

    def line(self, wait: float) -> str | None:
        return self.finish(read_pipe(self.number, wait))


def notebook() -> Any:
    """The kernel of the notebook that this program runs in, if its reader can be asked."""
    if "ipykernel" not in sys.modules:
        return None
    from IPython import get_ipython

    kernel = getattr(get_ipython(), "kernel", None)
    # Not when the notebook runs by itself, and not in a process that was split off from it.
    if kernel is None or not kernel._allow_stdin or kernel.session.pid != os.getpid():
        return None
    return kernel


class Notebook:
    """input() in a notebook waits forever. This stops when the time is up, or the phone answers."""

    def __init__(self, kernel: Any) -> None:
        self.kernel = kernel

    def drop(self) -> bool:
        return False

    def prompt(self, step: Step) -> None:
        for stream in (sys.stdout, sys.stderr):
            if stream:
                stream.flush()
        while self.kernel.stdin_socket.poll(0):  # an answer to an older question
            self.kernel.stdin_socket.recv_multipart()
        # The question again, because some notebooks show the box in another place than the text.
        type(self.kernel).raw_input(Asker(self.kernel), f"{clean(step.what, 150)}  y/n > ")

    def line(self, wait: float) -> str | None:
        if not self.kernel.stdin_socket.poll(max(1, int(wait * 1000))):
            return None
        try:
            _, reply = self.kernel.session.recv(self.kernel.stdin_socket)
        except ValueError:  # not from this notebook
            return None
        value = ((reply or {}).get("content") or {}).get("value")
        if not isinstance(value, str):  # Colab sends other messages here too
            return None
        return "" if value == "\x04" else value + "\n"


class Asker:
    """The kernel, except that it doesn't wait for the answer."""

    def __init__(self, kernel: Any) -> None:
        self._kernel = kernel

    def __getattr__(self, name: str) -> Any:
        return getattr(self._kernel, name)

    def _input_request(self, prompt: str, ident: Any, parent: Any, password: bool = False) -> str:
        content = {"prompt": prompt, "password": password}
        self._kernel.session.send(self._kernel.stdin_socket, "input_request", content, parent, ident=ident)
        return ""


if os.name == "nt":  # pragma: no cover
    import ctypes
    import msvcrt

    _keys: list[str] = []

    def is_console(number: int) -> bool:
        """Windows calls the empty device NUL a terminal too. Background programs get that as their input."""
        kernel = ctypes.WinDLL("kernel32")
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(number))
        return bool(kernel.GetConsoleMode(handle, ctypes.byref(ctypes.c_ulong())))

    def drop_typed(number: int) -> bool:
        found = bool(_keys)
        _keys.clear()
        while msvcrt.kbhit():
            msvcrt.getwch()
            found = True
        return found

    def read_console(number: int, wait: float) -> bytes | None:
        while msvcrt.kbhit():
            key = msvcrt.getwche()
            if key in "\r\n":
                say("")
                line = "".join(_keys) + "\n"
                _keys.clear()
                return line.encode(getattr(sys.stdin, "encoding", None) or "utf-8", "replace")
            if key == "\x03":
                raise KeyboardInterrupt
            if key in "\0\xe0" and msvcrt.kbhit():  # an arrow or F1: a second code follows
                msvcrt.getwch()
            elif key == "\b":
                del _keys[-1:]
            else:
                _keys.append(key)
        time.sleep(wait)
        return None

    def read_pipe(number: int, wait: float) -> bytes | None:
        """What has arrived, None if nothing has, or b"" when the pipe is closed."""
        kernel = ctypes.WinDLL("kernel32")
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(number))
        ready = ctypes.c_ulong()
        if not kernel.PeekNamedPipe(handle, None, 0, None, ctypes.byref(ready), None):
            return b""
        if ready.value:
            return os.read(number, min(ready.value, 65536))
        time.sleep(wait)
        return None

else:
    import fcntl
    import select
    import struct
    import termios

    def drop_typed(number: int) -> bool:
        try:
            if os.tcgetpgrp(number) != os.getpgrp():  # in the background, this would stop the program
                return False
        except OSError:  # not the terminal that this program was started from
            pass
        try:
            waiting = struct.unpack("i", fcntl.ioctl(number, termios.FIONREAD, b"\0" * 4))[0]
            termios.tcflush(number, termios.TCIFLUSH)
        except (OSError, termios.error):
            return False
        return bool(waiting)

    def read_pipe(number: int, wait: float) -> bytes | None:
        """What has arrived, None if nothing has, or b"" when the other side is closed."""
        ready, _, _ = select.select([number], [], [], wait)
        return os.read(number, 65536) if ready else None

    read_console = read_pipe

    def is_console(number: int) -> bool:
        return True
