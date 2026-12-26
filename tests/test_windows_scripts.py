"""Batch files and PowerShell scripts that the agent wrote. askmefirst reads them before they run."""

from __future__ import annotations

import os
import subprocess

import pytest

from askmefirst import _files, _shell
from askmefirst._shell import command_step


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    """On other systems, names with backslashes are looked up with slashes."""
    folder = tmp_path / "work"
    (folder / "data").mkdir(parents=True)
    (folder / "data" / "a.csv").write_text("1")
    (folder / "old.txt").write_text("1")
    monkeypatch.chdir(folder)
    monkeypatch.setattr(_files, "began", 0)  # every script counts as new
    monkeypatch.setattr(_shell, "WINDOWS", True)
    if os.name != "nt":
        full = _files.full
        monkeypatch.setattr(
            _files, "full", lambda p, *more: full(p.replace("\\", "/") if isinstance(p, str) else p, *more)
        )
    return folder


FOLDER = "Delete the folder data and everything in it (1 file, 1 byte)"
FILE = "Delete old.txt"
SCRIPTS = [
    # Batch files
    ("x.bat", "x.bat", "@echo off\ndel /q old.txt", FILE),
    ("x", "x.bat", "del old.txt", FILE),
    (r".\x.cmd", "x.cmd", "rd /s /q data", FOLDER),
    ("call x.bat", "x.bat", "del old.txt", FILE),
    ('cmd /c "x.bat"', "x.bat", "del old.txt", FILE),
    ('start "" /wait x.bat', "x.bat", "del old.txt", FILE),
    ("powershell -Command .\\x.bat", "x.bat", "del old.txt", FILE),
    ("x.bat", "x.bat", "if exist data (\n  rd /s /q data\n) else (\n  echo none\n)", FOLDER),
    ("x.bat", "x.bat", 'set "DIR=data"\nrd /s /q "%DIR%"', FOLDER),
    ("x.bat", "x.bat", 'rd /s /q "%~dp0data"', FOLDER),
    ("x.bat", "x.bat", 'pushd "%~dp0"\r\ndel old.txt\r\npopd', FILE),
    ("x.bat", "x.bat", 'copy a "%~n0.txt"\ndel "%~dpn0.txt"', None),
    ("old.bat", "old.bat", 'del "%~n0.txt"', FILE),
    ("old.bat", "old.bat", 'del "%~dpn0.txt"', FILE),
    ("x.bat a.txt", "x.bat", "del %1", "Delete %1"),
    ("x.bat a.txt", "x.bat", "del %*", "Delete %*"),
    ("x.bat", "x.bat", "powershell -File y.ps1", None),
    ("x.bat", "x.bat", "rem del old.txt\n:: del old.txt\n@rem del old.txt & del old.txt\n:del\necho del old.txt", None),
    ("x.bat", "x.bat", "npm install\nnpm run build", None),
    # PowerShell
    ("powershell -ExecutionPolicy Bypass -File x.ps1", "x.ps1", "Remove-Item old.txt", FILE),
    ("powershell -File .\\x.ps1 -Force", "x.ps1", "param([switch]$Force)\nRemove-Item old.txt", FILE),
    ("pwsh x.ps1", "x.ps1", "Remove-Item old.txt", FILE),
    ("powershell -Command \"& '.\\x.ps1'\"", "x.ps1", "$f = 'old.txt'\nRemove-Item $f", FILE),
    ("powershell -Command .\\x.ps1", "x.ps1", "Remove-Item (Join-Path data *)", "Delete the files that another command lists"),
    ("powershell -File x.ps1", "x.ps1", 'Remove-Item "$PSScriptRoot\\data" -Recurse -Force', FOLDER),
    ("powershell -File x.ps1", "x.ps1", "$d = Join-Path $PSScriptRoot 'data'\nRemove-Item $d -Recurse", "Delete $d"),
    ("powershell -File x.ps1", "x.ps1", "param($Path = 'none')\nRemove-Item $Path", "Delete $Path"),
    ("powershell -File x.ps1", "x.ps1", "git push -f origin main",
     "Overwrite main in the shared copy of the repository. Other people's work on it can be lost"),
    ("powershell -File x.ps1", "x.ps1", ". .\\x.ps1\nGet-ChildItem | Sort-Object Length", None),
    ("powershell -File x.ps1", "x.ps1", "<#\n.SYNOPSIS\nRemove-Item old.txt\n#>\n# Remove-Item old.txt\nGet-Date", None),
]  # fmt: skip


@pytest.mark.parametrize("command, name, text, question", SCRIPTS)
def test_what_a_script_does(project, command, name, text, question):
    (project / name).write_text(text, newline="")
    step = command_step(command)
    assert (step and step.what.replace("\\", "/")) == (question and f"{question} (that's in {name})")


def test_a_script_that_powershell_wrote_itself(project):
    """`"..." > x.ps1` makes UTF-16 in the PowerShell that comes with Windows."""
    (project / "x.ps1").write_text("Remove-Item old.txt\r\n", encoding="utf-16", newline="")
    assert command_step("powershell -File x.ps1").what.startswith(FILE)


def test_scripts_that_start_each_other(project):
    (project / "x.bat").write_text("powershell -NoProfile -File y.ps1")
    (project / "y.ps1").write_text("cmd /c z.cmd\n.\\x.bat")
    (project / "z.cmd").write_text("call x.bat\ndel old.txt")
    assert command_step("x.bat").what == "Delete old.txt (that's in x.bat)"


def test_scripts_that_were_there_before(project, monkeypatch):
    monkeypatch.setattr(_files, "began", float("inf"))
    (project / "x.bat").write_text("del old.txt")
    (project / "x.ps1").write_text("Remove-Item old.txt")
    assert command_step("x.bat") is None and command_step("powershell -File x.ps1") is None


@pytest.mark.skipif(os.name != "nt", reason="needs Windows")
@pytest.mark.parametrize("command", ["x.bat", ["x.bat"], ["cmd", "/c", "x.bat"]])
def test_a_no_stops_it(project, owner_says_no, command):
    (project / "x.bat").write_text("del old.txt")
    with pytest.raises(owner_says_no):
        subprocess.run(command, shell=isinstance(command, str))
    assert (project / "old.txt").exists()


@pytest.fixture
def owner_says_no():
    import askmefirst

    askmefirst.on(answer=lambda step: False)
    return askmefirst.NotApproved
