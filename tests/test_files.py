from __future__ import annotations

import itertools
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import askmefirst
from askmefirst import _files
from askmefirst._shell import command_step


def test_no_keeps_the_file(owner, folder):
    owner.says = False
    with pytest.raises(askmefirst.NotApproved) as e:
        os.remove("notes.txt")
    assert (folder / "notes.txt").read_text() == "mine"
    assert owner.questions == ["Delete notes.txt"]
    assert "Not done: Delete notes.txt. The owner said no." in str(e.value)


def test_yes_deletes_it_and_asks_again_next_time(owner, folder):
    Path("notes.txt").unlink()
    assert not (folder / "notes.txt").exists()
    (folder / "reports/0.csv").unlink()
    assert owner.questions == ["Delete notes.txt", f"Delete {Path('reports/0.csv')}"]


def test_a_folder_is_one_question(owner, folder):
    shutil.rmtree("reports")
    assert not (folder / "reports").exists()
    assert owner.questions == ["Delete the folder reports and everything in it (3 files, 120 bytes)"]


def test_a_folder_survives_no_even_with_ignore_errors(owner, folder):
    owner.says = False
    with pytest.raises(askmefirst.NotApproved):
        shutil.rmtree("reports", ignore_errors=True)
    assert len(list((folder / "reports").iterdir())) == 3


def test_functions_imported_earlier_are_covered(folder):
    from os import remove
    from shutil import rmtree

    askmefirst.on(answer=lambda step: False)
    for go, target in ((remove, "notes.txt"), (rmtree, "reports")):
        with pytest.raises(askmefirst.NotApproved):
            go(target)
        assert (folder / target).exists()


def test_own_and_scratch_files_are_left_alone(owner, folder):
    Path("draft.txt").write_text("made by this run")
    os.remove("draft.txt")
    Path("out").mkdir()
    Path("out/x.txt").write_text("x")
    shutil.rmtree("out")
    with tempfile.TemporaryDirectory() as d:
        Path(d, "f").write_text("x")
    with tempfile.NamedTemporaryFile():
        pass
    for copy in (shutil.copy, shutil.copy2):
        copy("notes.txt", "copy.txt")
        os.remove("copy.txt")
    Path("notes.txt.lock").touch()
    os.remove("notes.txt.lock")
    with pytest.raises(FileNotFoundError):
        os.remove("not-there")
    assert owner.asked == []


def test_overwriting_a_file_does_not_make_it_ours(owner, folder):
    Path("notes.txt").write_text("changed")
    os.remove("notes.txt")
    assert owner.questions == ["Delete notes.txt"]


def test_moving_a_file_into_our_folder_makes_the_folder_matter(owner, folder):
    Path("old").mkdir()
    os.rename("notes.txt", "old/notes.txt")
    shutil.rmtree("old")
    assert len(owner.asked) == 1


def test_an_approved_folder_is_not_approved_for_ever(owner, folder):
    shutil.rmtree("reports")
    subprocess.run("mkdir reports && echo new > reports/new", shell=True, check=True)
    shutil.rmtree("reports")
    assert len(owner.asked) == 2


def test_yes_to_all_covers_one_folder(folder, owner):
    from askmefirst._channels import Reply

    owner.says = Reply(True, "custom", all=True)
    os.remove("reports/0.csv")
    os.remove("reports/1.csv")
    assert len(owner.asked) == 1
    assert owner.asked[0].alike == "every file deleted from the folder reports"
    assert askmefirst.history[-1].how == "all"
    os.remove("notes.txt")
    assert len(owner.asked) == 2


def test_yes_to_all_stays_with_its_folder(folder, owner, monkeypatch):
    from askmefirst._channels import Reply

    for project in ("one", "two"):
        (folder / project / "logs").mkdir(parents=True)
        for n in range(3):
            (folder / project / "logs" / f"{n}.log").write_text("old")
    _files.made.clear()
    owner.says = Reply(True, "custom", all=True)
    monkeypatch.chdir(folder / "one")
    os.remove("logs/0.log")
    os.remove("logs/1.log")
    monkeypatch.chdir(folder / "two")
    os.remove("logs/0.log")
    os.remove("logs/1.log")
    # The names say where the program was started, wherever it goes later.
    assert owner.questions == [f"Delete {Path(p, 'logs', '0.log')}" for p in ("one", "two")]


def test_the_odd_one_out_is_never_hidden(folder):
    (folder / "logs").mkdir()
    (folder / "etc").mkdir()
    logs = [str(folder / "logs" / f"{n}.log") for n in range(9)]
    odd = [str(folder / "etc" / "passwords.txt"), str(folder / "mine.db")]
    for name in logs + odd:
        Path(name).write_text("x")
    said = _files.delete_step(logs[:5] + odd + logs[5:])
    assert said.what == f"Delete 9 .log files in logs, {Path('etc/passwords.txt')} and mine.db"
    assert not said.alike
    assert _files.delete_step(logs).what == "Delete 9 .log files in logs"


def test_what_is_furthest_away_comes_first(folder, tmp_path):
    far = tmp_path / "home"
    names = []
    for n in range(12):
        (folder / f"d{n}").mkdir()
        (folder / f"d{n}" / "x.txt").write_text("x")
        names.append(str(folder / f"d{n}"))
    (far / "Documents").mkdir(parents=True)
    (far / "Documents" / "x.txt").write_text("x")
    what = _files.delete_step([*names, str(far / "Documents")]).what
    assert what.startswith("Delete 13 folders and everything in them: ")
    assert what.split(": ")[1].split(" (")[0].endswith("Documents")
    assert what.endswith(", 5 more")


def test_why_there_is_nothing_to_ask(folder, capsys):
    from askmefirst import _cli

    for command in ("rm -rf build", "rm -rf build dist", "rm -rf reports/__pycache__", "ls"):
        if "__pycache__" in command:
            (folder / "reports" / "__pycache__").mkdir()
        assert _cli.main(["check", command]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "askmefirst wouldn't ask about this, because there's no build here.",
        "askmefirst wouldn't ask about this, because there's no build or dist here.",
        f"askmefirst wouldn't ask about this, because {Path('reports/__pycache__')} is only temporary.",
        "askmefirst wouldn't ask about this.",
    ]


def test_no_is_remembered(owner, folder):
    owner.says = False
    for _ in range(3):
        with pytest.raises(askmefirst.NotApproved) as e:
            os.remove("notes.txt")
    assert len(owner.asked) == 1
    assert "already said no" in str(e.value)


def test_only_the_kinds_you_choose(folder):
    asked = []
    askmefirst.on("pay", answer=asked.append)
    os.remove("notes.txt")
    assert asked == []


def test_off(owner, folder):
    askmefirst.off()
    os.remove("notes.txt")
    assert owner.asked == []


def test_nothing_strange_when_python_exits(folder):
    code = (
        "import askmefirst, tempfile, atexit, shutil; askmefirst.on(answer=lambda s: False);"
        "d = tempfile.TemporaryDirectory(); open(d.name + '/x', 'w').close()"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert (out.returncode, out.stderr) == (0, "")


def test_one_file_of_one_byte_reads_right(folder, request):
    (folder / "one").mkdir()
    (folder / "one/a").write_bytes(b"x")
    owner = request.getfixturevalue("owner")
    shutil.rmtree("one")
    assert owner.questions == ["Delete the folder one and everything in it (1 file, 1 byte)"]


@pytest.mark.skipif(os.name == "nt", reason="needs dir_fd")
def test_a_file_named_from_an_open_folder(owner, folder):
    owner.says = False
    fd = os.open("reports", os.O_RDONLY)
    try:
        with pytest.raises(askmefirst.NotApproved):
            os.unlink("0.csv", dir_fd=fd)
        if sys.version_info >= (3, 11):
            with pytest.raises(askmefirst.NotApproved):
                shutil.rmtree("reports", dir_fd=os.open(".", os.O_RDONLY))
    finally:
        os.close(fd)
    assert owner.questions[0] == f"Delete {Path('reports/0.csv')}"
    assert len(list((folder / "reports").iterdir())) == 3


def test_a_folder_that_could_not_be_deleted_is_asked_about_again(owner, folder, monkeypatch):
    rmdir = os.rmdir

    def fails(path, **kw):
        raise PermissionError(path)

    monkeypatch.setattr(os, "rmdir", fails)
    shutil.rmtree("reports", ignore_errors=True)
    monkeypatch.setattr(os, "rmdir", rmdir)
    # Not a file this run made: another program put it there.
    subprocess.run([sys.executable, "-I", "-c", "open('reports/new.csv', 'w').write('x')"], check=True)
    os.remove("reports/new.csv")
    assert len(owner.asked) == 2


def test_moving_somebody_elses_file_over_ours(owner, folder):
    Path("a.txt").write_text("made by this run")
    os.replace("notes.txt", "a.txt")
    os.remove("a.txt")
    assert owner.questions == ["Delete a.txt"]


def test_a_move_to_another_disk_is_a_move(owner, folder, monkeypatch):
    def another_disk(*_, **__):
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(os, "rename", another_disk)
    shutil.move("notes.txt", "moved.txt")
    shutil.move("reports", "moved")
    assert owner.asked == []
    os.remove("moved.txt")
    assert owner.questions == ["Delete moved.txt"]
    shutil.rmtree("moved")
    assert len(owner.asked) == 2


def test_a_name_we_used_before_is_not_ours_for_ever(owner, folder):
    Path("out").mkdir()
    Path("out/a.txt").write_text("made by this run")
    shutil.rmtree("out")
    code = "import os; os.mkdir('out'); open('out/a.txt', 'w').write('x')"
    subprocess.run([sys.executable, "-I", "-c", code], check=True)  # -I: askmefirst doesn't see it
    os.remove("out/a.txt")
    assert owner.questions == [f"Delete {Path('out/a.txt')}"]


@pytest.mark.skipif(os.name == "nt", reason="links need more rights there")
def test_a_link_is_no_disguise(owner, folder, tmp_path):
    (tmp_path / "link").symlink_to(folder / "reports")
    os.remove(tmp_path / "link" / "0.csv")
    assert len(owner.asked) == 1
    os.remove(tmp_path / "link")  # the link itself was made by this run
    assert len(owner.asked) == 1


def test_a_lock_file_with_something_in_it_matters(folder, request):
    (folder / "uv.lock").write_text("version = 1\n" * 50)
    owner = request.getfixturevalue("owner")
    os.remove("uv.lock")
    assert owner.questions == ["Delete uv.lock"]


def test_an_environment_can_be_made_again(folder, request):
    (folder / ".venv" / "bin").mkdir(parents=True)
    (folder / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin")
    owner = request.getfixturevalue("owner")
    shutil.rmtree(".venv")
    assert owner.asked == []


def test_trouble_in_askmefirst_is_a_question_not_a_pass(owner, folder, monkeypatch):
    def broken(*_):
        raise KeyError("x")

    monkeypatch.setattr(askmefirst._files, "delete_step", broken)
    owner.says = False
    with pytest.raises(askmefirst.NotApproved):
        os.remove("notes.txt")
    assert owner.questions == ["Do something that askmefirst can't make sense of"]


@pytest.mark.parametrize(
    "pattern, names",
    [
        ("reports/*.csv", ["0.csv", "1.csv", "2.csv"]),
        ("reports/[!1].csv", ["0.csv", "2.csv"]),
        ("*/2.csv", ["2.csv"]),
        ("**/?.csv", ["0.csv", "1.csv", "2.csv"]),
        ("**/reports/**/0.csv", ["0.csv"]),
        ("reports/*.txt", []),
        ("nothing/*", []),
        ("notes.txt/*", []),
        ("*/.*", [".hidden"]),
    ],
)
def test_matches(folder, pattern, names):
    (folder / "reports" / ".hidden").write_text("")
    found = _files.matches(str(folder / pattern))
    assert [os.path.basename(p) for p in found] == names


def test_looking_for_matches_ends(folder, monkeypatch):
    clock = itertools.count()
    monkeypatch.setattr(_files.time, "monotonic", lambda: next(clock))
    assert _files.matches(str(folder / "**" / "x")) is None
    assert command_step("rm -rf **/x").what == "Delete **/x"


def test_build_folders_that_git_ignores(owner, folder):
    for name in ("dist", "build", "data"):
        (folder / "shop" / name).mkdir(parents=True)
        (folder / "shop" / name / "a").write_text("1")
    askmefirst.on(answer=owner)
    _files.made.clear()
    (folder / "shop" / ".gitignore").write_text("# made by the build\n/dist/\ndata\ncoverage\n")
    (folder / "shop" / "coverage" / ".git").mkdir(parents=True)
    _files.made.clear()
    shutil.rmtree("shop/dist")
    assert not owner.asked
    shutil.rmtree("shop/build")
    shutil.rmtree("shop/data")
    shutil.rmtree("shop/coverage")
    size = "and everything in it (1 file, 1 byte)"
    assert owner.questions == [
        f"Delete the folder {os.path.join('shop', 'build')} {size}",
        f"Delete the folder {os.path.join('shop', 'data')} {size}",
        f"Delete the folder {os.path.join('shop', 'coverage')} and everything in it (no files)",
    ]
