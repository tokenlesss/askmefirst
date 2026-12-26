from __future__ import annotations

import asyncio
import inspect
import io
import os
import subprocess
import sys
import threading
import time

import pytest

import askmefirst
from askmefirst import _channels
from askmefirst._channels import Reply, read_answer


def test_ask_first_with_a_question(owner):
    done = []

    @askmefirst.ask_first("Refund {amount} dollars to {customer}?")
    def refund(customer: str, amount: int = 5) -> str:
        """Refund a customer."""
        done.append((customer, amount))
        return "ok"

    assert refund("Dana", amount=40) == "ok"
    owner.says = False
    with pytest.raises(askmefirst.NotApproved, match="Refund 5 dollars to Sam"):
        refund("Sam")
    assert done == [("Dana", 40)]
    assert owner.questions[0] == "Refund 40 dollars to Dana?"
    # frameworks build the tool from these
    assert refund.__doc__ == "Refund a customer."
    assert str(inspect.signature(refund)) == "(customer: 'str', amount: 'int' = 5) -> 'str'"


def test_ask_first_plain_and_async(owner):
    @askmefirst.ask_first
    async def book_flight(to, price):
        return to

    assert inspect.iscoroutinefunction(book_flight)
    assert asyncio.run(book_flight("Lisbon", price=212)) == "Lisbon"
    assert owner.questions == ["Book flight (to: Lisbon, price: 212)"]


def test_ask_first_mistakes_show_up_early(owner):
    with pytest.raises(ValueError, match="mentions {who}, which is not one of its arguments: a"):

        @askmefirst.ask_first("Hello {who}?")
        def f(a): ...

    with pytest.raises(TypeError, match=r"use @askmefirst.ask_first"):
        askmefirst.ask_first(3)

    @askmefirst.ask_first
    def g(a): ...

    with pytest.raises(TypeError):
        g()
    assert owner.asked == []


def test_a_yes_covers_what_the_function_does(owner, folder):
    @askmefirst.ask_first("Clean up?")
    def clean_up():
        os.remove("notes.txt")

    clean_up()
    assert owner.questions == ["Clean up?"]
    os.remove("reports/0.csv")
    assert len(owner.asked) == 2


def test_only_true_is_yes(folder):
    for says in (None, 1, "yes", "no", object()):
        askmefirst.on(answer=lambda step, says=says: says)
        assert askmefirst.ask("Go?") is False


def test_nobody_to_ask_means_no(folder, capsys):
    askmefirst.on()
    assert "nobody to ask, so nothing will be sent, deleted, paid or published" in capsys.readouterr().err
    with pytest.raises(askmefirst.NotApproved, match="nobody to ask.*askmefirst phone"):
        os.remove("notes.txt")
    assert (folder / "notes.txt").exists()
    assert askmefirst.history[-1].how == "nobody"


def test_mistakes_in_on():
    with pytest.raises(ValueError, match="doesn't know 'deletes'. Choose from: send, delete"):
        askmefirst.on("deletes")
    with pytest.raises(ValueError, match="more than 0"):
        askmefirst.on(wait=0)
    with pytest.raises(askmefirst.PhoneError, match="Run this once: askmefirst phone"):
        askmefirst.on(phone=True)
    with pytest.raises(ValueError, match="must look like"):
        askmefirst.on(phone="my phone")


def test_typed_answers():
    step = askmefirst.Step("delete", "Delete x", alike="every file")
    assert read_answer("Y\n", step) == Reply(True, "terminal")
    assert read_answer("ok", step).yes
    assert read_answer("a", step).all
    assert not read_answer("a", askmefirst.Step("pay", "Pay")).yes
    assert read_answer("n", step) == Reply(False, "terminal")
    assert read_answer("yes but only the old ones", step) == Reply(
        False, "terminal", note="yes but only the old ones"
    )
    assert read_answer("\n", step) is None


@pytest.mark.skipif(os.name == "nt", reason="needs a pseudo terminal")
class TestTerminal:
    PROGRAM = (
        "import askmefirst, os, sys\n"
        "askmefirst.on(wait=float(sys.argv[1]))\n"
        "try: os.remove('notes.txt'); print('GONE')\n"
        "except askmefirst.NotApproved as e: print('KEPT', e)\n"
    )

    def play(
        self,
        folder,
        typed: str,
        wait: str = "20",
        pause: float = 0.6,
        program: str = "",
        command: list[str] | None = None,
    ) -> str:
        import fcntl
        import pty
        import termios

        (folder / "agent.py").write_text(program or self.PROGRAM)
        ours, theirs = pty.openpty()
        p = subprocess.Popen(
            command or [sys.executable, "agent.py", wait],
            stdin=theirs,
            stdout=theirs,
            stderr=theirs,
            cwd=folder,
            preexec_fn=lambda: (os.setsid(), fcntl.ioctl(0, termios.TIOCSCTTY, 0)),
        )
        os.close(theirs)
        out = b""
        sent = False
        while True:
            try:
                chunk = os.read(ours, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
            if b"> " in out and typed and not sent:
                time.sleep(pause)
                os.write(ours, typed.encode())
                sent = True
        p.wait()
        os.close(ours)
        return out.decode().replace("\r\n", "\n")

    def test_yes(self, folder):
        out = self.play(folder, "y\n")
        assert "agent.py wants to delete something" in out
        assert "GONE" in out and not (folder / "notes.txt").exists()

    def test_an_instruction_is_a_no_and_reaches_the_agent(self, folder):
        out = self.play(folder, "move it to old/ instead\n")
        assert 'They wrote: "move it to old/ instead"' in out
        assert (folder / "notes.txt").exists()

    def test_silence_is_a_no(self, folder):
        began = time.monotonic()
        out = self.play(folder, "", wait="0.5")
        assert "No answer in 0 seconds" in out or "No answer in 1 second" in out or "no answer" in out
        assert "no answer counts as no" in out and (folder / "notes.txt").exists()
        assert time.monotonic() - began < 5

    def test_what_was_typed_before_the_question_is_not_an_answer(self, folder):
        began = "print('> ', flush=True); import time; time.sleep(1)\n"
        out = self.play(folder, "y\n", wait="1", pause=0, program=began + self.PROGRAM)
        assert "(What you typed before this question doesn't count.)" in out
        assert "KEPT" in out and (folder / "notes.txt").exists()

    def test_a_yes_typed_twice_answers_one_question(self, folder):
        two = self.PROGRAM.replace("os.remove(", "os.remove('reports/0.csv'); print('ONE'); os.remove(")
        out = self.play(folder, "y\ny\n", wait="1", program=two)
        assert "ONE" in out and "KEPT" in out and (folder / "notes.txt").exists()

    def test_a_yes_that_nobody_can_have_read_yet(self, folder):
        out = self.play(folder, "y\n", wait="1", pause=0)
        assert "too fast to have read this" in out
        assert "KEPT" in out and (folder / "notes.txt").exists()

    def test_in_the_background(self, folder):
        """Reading from the terminal there would stop the program."""
        shell = f"set -m; {sys.executable} agent.py 0.5 & wait"
        out = self.play(folder, "", command=["bash", "-c", shell])
        assert "KEPT" in out and (folder / "notes.txt").exists()


class TestPyCharm:
    """Its Run window is a pipe, not a terminal."""

    def play(self, folder, *typed: tuple[float, str], hosted: str = "1") -> str:
        (folder / "agent.py").write_text(TestTerminal.PROGRAM + "print('NEXT', sys.stdin.readline())\n")
        p = subprocess.Popen(
            [sys.executable, "-u", "agent.py", "3"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=folder,
            env={**os.environ, "PYCHARM_HOSTED": hosted},
        )  # fmt: skip
        out = b""
        for pause, text in typed:
            while pause and b"> " not in out and p.poll() is None:
                out += p.stdout.read(1)
            time.sleep(pause)
            p.stdin.write(text.encode())
            p.stdin.flush()
        return (out + p.communicate()[0]).decode()

    def test_an_answer(self, folder):
        out = self.play(folder, (0.6, "y\n"), (0.3, "more\n"))
        assert "asking you here" in out and "GONE" in out and "NEXT more" in out
        assert not (folder / "notes.txt").exists()

    def test_what_was_there_before_the_question(self, folder):
        out = self.play(folder, (0, "y\n"))
        assert "doesn't count" in out and "KEPT" in out and (folder / "notes.txt").exists()

    def test_a_program_that_only_says_yes(self, folder):
        (folder / "yes.txt").write_text("y\n" * 100_000)
        (folder / "agent.py").write_text(TestTerminal.PROGRAM)
        with open(folder / "yes.txt") as f, subprocess.Popen(
            [sys.executable, "agent.py", "20"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, cwd=folder, env={**os.environ, "PYCHARM_HOSTED": "1"},
        ) as p:  # fmt: skip
            out, _ = p.communicate(f.read().encode())
        assert b"KEPT" in out and (folder / "notes.txt").exists()

    def test_other_pipes_are_nobody(self, folder):
        out = self.play(folder, (0, "y\n"), hosted="")
        assert "nobody to ask" in out and "KEPT" in out and (folder / "notes.txt").exists()


def test_a_keyboard_that_only_input_can_read(folder, monkeypatch, capsys):
    """IDLE's says that it's a terminal, but it has no number."""

    class Shell(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(sys, "stdin", Shell("y\n"))
    askmefirst.on(phone=False)
    with pytest.raises(askmefirst.NotApproved, match="nobody to ask"):
        os.remove("notes.txt")


def test_questions_from_several_threads_come_one_at_a_time(folder):
    active, most = 0, 0

    def says(step):
        nonlocal active, most
        active += 1
        most = max(most, active)
        time.sleep(0.02)
        active -= 1
        return True

    askmefirst.on(answer=says)
    threads = [threading.Thread(target=askmefirst.ask, args=(f"{n}?",)) for n in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert most == 1 and len(askmefirst.history) == 5


def test_questions_go_to_stderr(folder, monkeypatch, capsys):
    """stdout belongs to the program. An MCP server would break if we wrote there."""
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    askmefirst.on()
    askmefirst.ask("Go?")
    assert capsys.readouterr().out == ""


def test_a_program_without_a_keyboard_says_no_at_once(folder):
    """Services, scheduled jobs and worker processes have an empty input. Windows calls that a terminal."""
    code = """
import askmefirst, os
askmefirst.on(phone=False)
try:
    os.remove("notes.txt")
except askmefirst.NotApproved as e:
    print(e)
"""
    done = subprocess.run(
        [sys.executable, "-c", code], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60
    )
    assert "There was nobody to ask" in done.stdout
    assert "nobody to ask, so nothing will be" in done.stderr
    assert (folder / "notes.txt").exists()


@pytest.mark.parametrize("gone", ["none", "closed"])
def test_a_program_with_no_place_for_its_questions(folder, monkeypatch, gone):
    """An app without a console window has no stderr. It still gets its no, and doesn't stop."""
    errors = io.StringIO()
    errors.close()
    monkeypatch.setattr(sys, "stderr", None if gone == "none" else errors)
    monkeypatch.setattr(sys, "stdin", None)
    askmefirst.on(phone=False)
    with pytest.raises(askmefirst.NotApproved, match="nobody to ask"):
        os.remove("notes.txt")
    _channels.show(askmefirst.Step("delete", "Delete x"), True, True, 60)


def test_spell():
    assert [_channels.spell(n) for n in (1, 45, 90, 300)] == [
        "1 second",
        "45 seconds",
        "90 seconds",
        "5 minutes",
    ]
