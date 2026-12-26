"""Long lists of commands that agents really use: which ones need a question, and which must not."""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

import pytest

from askmefirst import _files, _shell
from askmefirst._shell import Typing, command_step

pytestmark = pytest.mark.skipif(os.name == "nt", reason="these are for a Unix shell")


def commands(name):
    """One command per line. A here-document goes on to its last line."""
    out, some, end = [], [], ""
    for line in (Path(__file__).parent / "commands" / name).read_text(encoding="utf-8").splitlines():
        some.append(line)
        if not end and (m := re.search(r"(?<!<)<<\s*'?(\w+)", line)):
            end = m[1]
        elif not end or line == end:
            out.append("\n".join(some))
            some, end = [], ""
    return out


@pytest.fixture(autouse=True)
def project(folder, monkeypatch):
    """A folder with something in it for every command to lose."""
    monkeypatch.setattr(_shell, "WINDOWS", False)
    for name in ("dest/0.txt", "src/a.py", "app/main.py", ".venv/pyvenv.cfg", "node_modules/x/y.js"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("x")
    (folder / "a.sql").write_text("DROP TABLE users;")
    (folder / "b.sql").write_text("SELECT 1;")
    (folder / "uv.lock").write_text("version = 1\n" * 50)
    with sqlite3.connect(folder / "shop.db") as shop:
        shop.execute("CREATE TABLE users (name)")
    shop.close()
    _files.made.clear()
    return folder


@pytest.mark.parametrize("command", commands("asks.txt"))
def test_asks(project, command):
    assert command_step(command.replace("{folder}", str(project)))


@pytest.mark.parametrize("command", commands("fine.txt"))
def test_stays_quiet(project, command):
    assert command_step(command) is None


WORDS = {
    'OUT=reports; rm -rf "$OUT"': "Delete the folder reports and everything in it (3 files, 120 bytes)",
    "mv notes.txt old.txt && rm old.txt": "Delete notes.txt",
    "for f in reports/*.csv; do rm $f; done": "Delete reports/0.csv, reports/1.csv and reports/2.csv",
    'rm -rf "$NOT_SET/"*': "Delete $NOT_SET/*. If $NOT_SET is empty, that is everything on this computer",
    "ssh me@host 'rm -rf /data'": "Delete /data on me@host",
    "docker exec db rm -rf /data": "Delete /data in the container db",
    "kubectl exec web -- rm /data/x": "Delete /data/x in the pod web",
    "rsync -a --delete src/ dest/": "Delete whatever is in dest/ but not in src/",
    "psql shop <<EOF\nDROP TABLE users;\nEOF": "Delete the whole table users in the database shop",
    "sqlite3 shop.db < a.sql": "Delete the whole table users in shop.db",
    "cd /nowhere; rm notes.txt": "Delete notes.txt",
    "docker rm -f db": "Delete the container db and the files in it",
    "hcloud server delete 5": 'Run "hcloud server delete 5"',
    "python -c 'import os; os.remove(name)'": "Run python code that deletes files",
    "tmux send-keys -t 1 'rm notes.txt' Enter": "Delete notes.txt",
}


@pytest.mark.parametrize("command", WORDS)
def test_words(project, command):
    assert command_step(command).what == WORDS[command]


def test_reads_a_script_the_agent_just_wrote(project, monkeypatch):
    script = project / "clean.sh"
    script.write_text("#!/bin/bash\nset -e\nrm -rf reports\nbash clean.sh\n")
    monkeypatch.setattr(_files, "began", float("inf"))
    assert command_step("bash clean.sh") is None  # an old script is the owner's own
    monkeypatch.setattr(_files, "began", 0.0)
    asked = "Delete the folder reports and everything in it (3 files, 120 bytes) (that's in clean.sh)"
    for command in ("bash clean.sh", "./clean.sh", "chmod +x clean.sh && ./clean.sh", ". clean.sh"):
        assert command_step(command).what == asked


def test_a_command_it_cannot_read_is_a_question(project, monkeypatch):
    def broken(*_):
        raise IndexError

    monkeypatch.setattr(_shell, "read", broken)
    assert command_step("ls").what == "Run a command that askmefirst can't make sense of"


def test_reads_very_odd_commands_quickly(project):
    for odd in (
        "eval " * 3000,
        "$(" * 3000,
        "`" * 9999,
        "{a,b}" * 40,
        "rm {1..999}{1..999}",
        "A='$A'; $A",
        "$x" * 9999,
    ):
        command_step(odd)


def told(shell, *lines):
    """The questions about these lines, typed one after the other, with yes to all of them."""
    asked = []
    for line in lines:
        shell.tell(line, lambda step: asked.append(step.what) if step else None)
    return asked


def test_a_shell_that_stays_open(project):
    shell = Typing(["/bin/bash"], str(project))
    assert shell.listens
    assert told(shell, "cd reports\n", b"ls\n", "rm 0.csv; echo done\n") == ["Delete reports/0.csv"]
    assert told(shell, "cd ..; F=notes.txt\n", "rm $F", "\n") == ["Delete notes.txt"]
    assert told(shell, "rm no", "tes.txt\n") == ["Delete notes.txt"]
    assert Typing("exec /bin/sh -i").listens
    said = "Delete the whole table users in the database shop"
    assert told(Typing(["psql", "shop"]), "drop table users;\n") == [said]
    assert not Typing(["grep", "x"]).listens
    assert not Typing(["python", "app.py"]).listens


def test_a_refused_line_changes_nothing(project):
    shell = Typing(["bash"], str(project))

    def no(step):
        if step:
            raise PermissionError

    with pytest.raises(PermissionError):
        shell.tell("cd reports; rm 0.csv\n", no)
    assert told(shell, "rm notes.txt\n") == ["Delete notes.txt"]
