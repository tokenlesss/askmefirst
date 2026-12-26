"""Typed answers in a real Windows console, with keys that are pressed from inside the program."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="needs Windows")

PROGRAM = r"""
import ctypes, msvcrt, os, sys, threading
from ctypes import wintypes as w


class Key(ctypes.Structure):
    _fields_ = [("down", w.BOOL), ("times", w.WORD), ("key", w.WORD), ("scan", w.WORD),
                ("char", w.WCHAR), ("state", w.DWORD)]


class Record(ctypes.Structure):
    _fields_ = [("type", w.WORD), ("key", Key)]


def press(text):
    records = [Record(1, Key(down, 1, 0, 0, c, 0)) for c in text for down in (1, 0)]
    keyboard = ctypes.c_void_p(msvcrt.get_osfhandle(0))
    all, done = (Record * len(records))(*records), w.DWORD()
    ctypes.WinDLL("kernel32").WriteConsoleInputW(keyboard, all, len(records), ctypes.byref(done))


log = open("log.txt", "w")
try:
    sys.stderr.write("\n")
    sys.stderr.flush()
except OSError:
    print("no console", file=log)
    sys.exit()

import askmefirst

early = sys.argv[1].startswith("early ")
askmefirst.on(phone=False, wait=3 if early else 20)
if early:
    press(sys.argv[1][6:])
else:
    threading.Timer(1, press, [sys.argv[1]]).start()
try:
    os.remove("notes.txt")
    print("deleted", file=log)
except BaseException as e:
    print(type(e).__name__, e, file=log)
"""


@pytest.mark.parametrize(
    "keys, said",
    [
        ("y\r", "deleted"),
        ("no\bo\r", "NotApproved Not done: Delete notes.txt. The owner said no."),
        ("\ruse the bin\r", 'They wrote: "use the bin"'),
        ("early y\r", "NotApproved Not done: Delete notes.txt. The owner didn't answer in time"),
    ],
)
def test_typed_answers(folder, keys, said):
    (folder / "agent.py").write_text(PROGRAM)
    subprocess.run(
        [sys.executable, "agent.py", keys], creationflags=subprocess.CREATE_NEW_CONSOLE, timeout=60
    )
    log = (folder / "log.txt").read_text()
    if log == "no console\n":
        pytest.skip("there's no console here")
    assert said in log
    assert (folder / "notes.txt").exists() == (said != "deleted")


def test_keys_that_are_not_letters(monkeypatch):
    from askmefirst import _keyboard

    keys = list("y\xe0H\0;x\b\r")  # y, arrow up, F1, x, backspace, Enter
    monkeypatch.setattr(_keyboard.msvcrt, "kbhit", lambda: bool(keys))
    for name in ("getwch", "getwche"):
        monkeypatch.setattr(_keyboard.msvcrt, name, lambda: keys.pop(0))
    assert _keyboard.read_console(0, 0) == b"y\n"
    assert not keys
