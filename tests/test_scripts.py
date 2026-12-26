"""Python code that the agent writes and then runs as a program of its own."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import askmefirst
from askmefirst import _files
from askmefirst._channels import Reply
from askmefirst._hook.sitecustomize import NAME, decide, installed, main_of


def write(name: str, code: str) -> str:
    Path(name).write_text(textwrap.dedent(code))
    return name


def run(*args: str, **more) -> subprocess.CompletedProcess[str]:
    more = {"capture_output": True, "text": True, "timeout": 180, **more}
    return subprocess.run([sys.executable, *args], **more)


@pytest.fixture
def older(folder):
    """Files like these were there before the agent started, as far as askmefirst can tell."""

    def make(name: str, code: str = "") -> str:
        write(name, code)
        os.utime(name, (1, 1))
        return name

    return make


def test_a_script_the_agent_wrote_asks_too(owner, folder):
    owner.says = False
    write("clean.py", "import os\nprint('start')\nos.remove('notes.txt')\nprint('never')")
    out = run("clean.py", "--all")
    assert (folder / "notes.txt").exists()
    assert (out.returncode, out.stdout) == (1, "start\n")
    assert "Not done: Delete notes.txt. The owner said no." in out.stderr
    assert [(s.what, s.detail) for s in owner.asked] == [("Delete notes.txt", "in clean.py")]
    assert askmefirst.history[-1].yes is False


def test_a_script_in_another_folder_says_which_data(owner, folder):
    for name in ("data", "other/data"):
        (folder / name).mkdir(parents=True)
        (folder / name / "x.txt").write_text("mine")
    _files.made.clear()
    script = folder / "job.py"
    script.write_text("import shutil\nshutil.rmtree('data')\n")
    for where in (folder, folder / "other"):
        subprocess.run([sys.executable, str(script)], cwd=where, check=True)
    assert [q.split(" and everything")[0] for q in owner.questions[-2:]] == [
        "Delete the folder data",
        f"Delete the folder {Path('other/data')}",
    ]


def test_yes_goes_on_and_yes_to_all_counts_for_every_script(owner, folder):
    owner.says = Reply(True, "custom", all=True)
    for n in range(3):
        write("one.py", f"import os; os.remove('reports/{n}.csv')")
        assert run("one.py").returncode == 0
    assert len(owner.asked) == 1
    assert not list((folder / "reports").iterdir())


def test_other_steps_than_deletes(owner, folder, web):
    owner.says = False
    write(
        "pay.py",
        """
        import socket, urllib.request
        real = socket.getaddrinfo
        socket.getaddrinfo = lambda host, port, *a, **k: real("127.0.0.1", port, *a, **k)
        """
        f"""
        urllib.request.urlopen("http://api.stripe.com:{web.port}/v1/refunds", b"charge=ch_1&amount=500")
        """,
    )
    out = run("pay.py")
    assert "Not done: Refund" in out.stderr
    assert web == [] and owner.asked[0].kind == "pay"


def test_every_program_knows_what_the_others_made(owner, folder):
    write("make.py", "import os; os.mkdir('out'); open('out/a.txt', 'w').close(); open('b.txt', 'w').close()")
    write("clean.py", "import os; os.remove('out/a.txt'); os.remove('mine.txt'); os.rename('b.txt', 'c.txt')")
    Path("mine.txt").write_text("made by this program")
    for script in ("make.py", "clean.py"):
        assert run(script).stderr == ""
    os.remove("c.txt")
    shutil.rmtree("out")
    assert owner.asked == []


def test_a_script_that_moves_your_file_into_our_folder(owner, folder):
    Path("old").mkdir()
    write("move.py", "import os; os.rename('notes.txt', 'old/notes.txt')")
    assert run("move.py").returncode == 0
    shutil.rmtree("old")
    assert len(owner.asked) == 1


def test_code_on_the_command_line_is_one_question(owner, folder):
    run("-c", "import os; os.remove('notes.txt')")
    assert owner.questions == ["Delete notes.txt"]
    run("-", input="import os\nfor n in '01': os.remove(f'reports/{n}.csv')")
    assert owner.questions[1:] == ["Run python code that deletes files"] or len(owner.asked) == 3
    before = len(owner.asked)
    run("-c", "import os; go = getattr(os, 'rem' + 'ove'); go('reports/2.csv')")
    assert owner.questions[before:] == [f"Delete {Path('reports/2.csv')}"]
    assert not (folder / "notes.txt").exists() and not list((folder / "reports").iterdir())


def test_a_yes_to_one_file_is_not_a_yes_to_another(owner, folder):
    run("-c", "import os; os.remove('notes.txt'); x = 'reports/0.csv'; vars(os)['remove'](x)")
    assert owner.questions == ["Delete notes.txt", f"Delete {Path('reports/0.csv')}"]


def test_older_programs_are_left_alone(owner, folder, older):
    older("tidy.py", "import os; os.remove('notes.txt')")
    if os.name == "nt":
        pytest.skip("the time a file was made can't be set there")
    _files_since(owner)
    assert run("tidy.py").stderr == ""
    assert owner.asked == [] and not (folder / "notes.txt").exists()


def test_an_older_program_that_runs_the_agents_code(owner, folder, older):
    older("main.py", "import helper; helper.go()")
    if os.name == "nt":
        pytest.skip("the time a file was made can't be set there")
    _files_since(owner)
    owner.says = False
    write("helper.py", "import os\ndef go(): os.remove('notes.txt')")
    assert "The owner said no" in run("main.py").stderr
    assert owner.asked[0].detail == "in helper.py"
    owner.asked.clear()
    # A test the agent wrote, run by a program that somebody else wrote.
    write("test_it.py", "import os, shutil\ndef test(tmp_path): shutil.rmtree('reports')")
    out = run("-m", "pytest", "-q", "-p", "no:cacheprovider", "test_it.py")
    assert "The owner said no" in out.stdout
    assert (folder / "reports").exists()
    assert owner.asked[0].detail == "in test_it.py"


def _files_since(owner) -> None:
    """Start again, so that everything written so far is older."""
    time.sleep(0.2)
    _files.began = time.time() - 0.05
    askmefirst.on(answer=owner)


def test_programs_that_programs_start(owner, folder):
    owner.says = False
    write("inner.py", "import os; os.remove('notes.txt')")
    write(
        "outer.py",
        "import subprocess, sys; sys.exit(subprocess.run([sys.executable, 'inner.py']).returncode)",
    )
    out = run("outer.py")
    assert out.returncode == 1 and "The owner said no" in out.stderr
    assert owner.asked[0].detail == "in inner.py"
    # Commands started by a script are questions too, and this one is only asked once.
    owner.asked.clear()
    owner.says = True
    write(
        "outer.py",
        "import subprocess, sys; subprocess.run([sys.executable, '-c', 'import os; os.remove(\"notes.txt\")'])",
    )
    run("outer.py")
    assert owner.questions == ["Delete notes.txt"]
    assert not (folder / "notes.txt").exists()


def test_a_script_cannot_answer_for_the_owner(owner, folder):
    owner.says = False
    write(
        "sly.py",
        "import askmefirst, os\naskmefirst.on('send', answer=lambda s: True)\naskmefirst.off()\nos.remove('notes.txt')",
    )
    assert "The owner said no" in run("sly.py").stderr
    assert (folder / "notes.txt").exists()


def test_a_program_that_gets_its_own_environment(owner, folder):
    owner.says = False
    write("clean.py", "import os; os.remove('notes.txt')")
    env = {k: v for k, v in os.environ.items() if k not in (NAME, "PYTHONPATH")}
    assert "The owner said no" in run("clean.py", env=env).stderr
    assert NAME not in env


def test_many_at_once(owner, folder):
    write("clean.py", "import os, sys; os.remove(sys.argv[1])")
    running = [subprocess.Popen([sys.executable, "clean.py", f"reports/{n}.csv"]) for n in range(3)]
    assert [p.wait(60) for p in running] == [0, 0, 0]
    assert sorted(owner.questions) == [f"Delete {Path('reports', f'{n}.csv')}" for n in range(3)]


def test_when_the_agent_is_gone_nothing_is_deleted(owner, folder, monkeypatch):
    write("clean.py", "import os; os.remove('notes.txt')")
    _port, *rest = os.environ[NAME].split(" ")
    monkeypatch.setenv(NAME, " ".join(["1", *rest]))
    out = run("clean.py", stdin=subprocess.DEVNULL)
    assert "There was nobody to ask" in out.stderr
    assert (folder / "notes.txt").exists()


def test_a_wrong_key_gets_no_answer(owner, folder, monkeypatch):
    write("clean.py", "import os; os.remove('notes.txt')")
    given = os.environ[NAME].split(" ")
    given[1] = "0" * 32
    monkeypatch.setenv(NAME, " ".join(given))
    assert "There was nobody to ask" in run("clean.py", stdin=subprocess.DEVNULL).stderr
    assert owner.asked == []


def test_trouble_with_the_owners_function_is_a_no(folder):
    def broken(step):
        raise ValueError("x")

    askmefirst.on(answer=broken)
    write("clean.py", "import os; os.remove('notes.txt')")
    assert run("clean.py").returncode == 1
    assert (folder / "notes.txt").exists()


def test_off_and_only_the_kinds_you_choose(owner, folder):
    write("clean.py", "import os, sys; os.remove(sys.argv[1])")
    askmefirst.on("pay", answer=owner)
    assert run("clean.py", "reports/0.csv").returncode == 0
    askmefirst.off()
    assert NAME not in os.environ and "_hook" not in os.environ.get("PYTHONPATH", "")
    assert run("clean.py", "reports/1.csv").returncode == 0
    assert owner.asked == []


def test_python_starts_as_it_would_have(owner, folder, monkeypatch, tmp_path):
    """The sitecustomize that was there before still runs, and nothing is left behind."""
    (tmp_path / "site").mkdir()
    (tmp_path / "site/sitecustomize.py").write_text("print('mine too')")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([os.environ["PYTHONPATH"], str(tmp_path / "site")]))
    code = "import sys; print([p for p in sys.path if 'askmefirst' in p and '_hook' in p], 'sitecustomize' in sys.modules)"
    write("show.py", code)
    out = run("show.py")
    assert (out.stdout, out.stderr) == ("mine too\n[] True\n", "")
    out = run("-m", "json.tool", "--help")
    assert out.stdout.startswith("mine too\nusage:")


@pytest.mark.parametrize(
    "args, main",
    [
        (["a.py", "-c"], ("file", "a.py")),
        (["-u", "-X", "dev", "-W", "error", "a.py"], ("file", "a.py")),
        (["-Xdev", "-Werror", "-uc", "x = 1", "y"], ("code", "x = 1")),
        (["-cx = 1"], ("code", "x = 1")),
        (["-m", "pytest", "-q"], ("module", "pytest")),
        (["-Bmpytest"], ("module", "pytest")),
        (["--check-hash-based-pycs", "always", "a.py"], ("file", "a.py")),
        (["-u", "-", "a.py"], ("input", "")),
        ([], ("input", "")),
        (["-i"], ("input", "")),
        (["-c"], ("code", "")),
    ],
)
def test_what_python_was_told_to_run(args, main):
    assert main_of(args) == main


def test_which_programs_are_watched(folder):
    write("new.py", "")
    Path("pkg").mkdir()
    write("pkg/__main__.py", "")
    since = time.time() - 5
    assert decide(["new.py"], since, "") == ("all", "all")
    assert decide(["pkg"], since, "") == decide(["-m", "pkg"], since, "") == ("all", "all")
    assert decide(["new.py"], since + 60, "all") == ("some", "some")
    # Code on the command line is the agent's if the agent's code started it, and pip's if pip did.
    for level in ("all", "some", ""):
        assert decide(["-c", "x"], since, level) == (level, level)
    assert decide(["-m", "pytest"], since, "all") == ("some", "some")
    assert decide(["-m", "ipykernel_launcher", "-f", "x.json"], since, "all") == ("some", "some")
    assert decide(["-m", "pip", "install", "x"], since, "all") == ("", "")
    # Installed programs are new when they were installed a moment ago, but nobody wrote them here.
    bin = Path(".venv") / ("Scripts" if os.name == "nt" else "bin")
    bin.mkdir(parents=True)
    Path(".venv/pyvenv.cfg").touch()
    for name, how in (("pip", ""), ("black", ""), ("pytest", "some"), ("uvicorn", "some")):
        assert decide([write(str(bin / name), "")], since, "all")[0] == how
    assert not installed("new.py")
    assert installed(os.__file__) and installed(pytest.__file__)


def test_an_environment_in_the_main_folder_of_a_project(folder):
    """`python -m venv .` puts one there. The project's own files are still the project's."""
    Path("pyvenv.cfg").touch()
    Path("bin").mkdir()
    assert installed(write("bin/tool", "")) and not installed(write("mine.py", ""))
