"""Programs that are started, that stay open, or that run on another computer."""

from __future__ import annotations

import asyncio
import ftplib
import multiprocessing
import os
import shutil
import subprocess
import sys
import textwrap
import threading

import pytest

import askmefirst

not_windows = pytest.mark.skipif(os.name == "nt", reason="needs a Unix shell")


def refuses(owner, go):
    owner.says = False
    with pytest.raises(askmefirst.NotApproved):
        go()


@not_windows
def test_commands_written_to_an_open_shell(owner, folder):
    shell = subprocess.Popen(["/bin/bash"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    shell.stdin.write("cd reports; echo here\n")
    shell.stdin.flush()
    assert shell.stdout.readline() == "here\n"
    refuses(owner, lambda: shell.stdin.write("rm 0.csv; echo gone\n"))
    owner.says = True
    print("rm 1.csv", file=shell.stdin)
    out, _ = shell.communicate("echo bye\n")
    assert out == "bye\n"
    assert owner.questions == [f"Delete {os.path.join('reports', n)}" for n in ("0.csv", "1.csv")]
    assert sorted(p.name for p in (folder / "reports").iterdir()) == ["0.csv", "2.csv"]


@not_windows
def test_input_handed_to_a_shell(owner, folder):
    refuses(owner, lambda: subprocess.run("bash", input=b"rm notes.txt\n", shell=True))
    assert (folder / "notes.txt").exists()
    out = subprocess.run(["cat"], input="rm notes.txt", capture_output=True, text=True).stdout
    assert out == "rm notes.txt"
    assert len(owner.asked) == 1


@not_windows
def test_an_open_shell_in_async_code(owner, folder):
    """The way the bash tool of many agents works."""

    async def go():
        shell = await asyncio.create_subprocess_shell(
            "/bin/bash", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
        )
        owner.says = False
        with pytest.raises(askmefirst.NotApproved):
            shell.stdin.write(b"rm notes.txt; echo '<<exit>>'\n")
        owner.says = True
        askmefirst.on(answer=owner)
        shell.stdin.write(b"rm notes.txt; echo '<<exit>>'\n")
        await shell.stdin.drain()
        assert await shell.stdout.readline() == b"<<exit>>\n"
        out, _ = await shell.communicate(b"echo bye\n")
        assert out == b"bye\n"

    asyncio.run(go())
    assert owner.questions == ["Delete notes.txt"] * 2
    assert not (folder / "notes.txt").exists()


@not_windows
def test_other_tasks_go_on_while_a_command_waits_for_an_answer(folder):
    ticks = []

    async def go():
        done = asyncio.Event()

        async def clock():
            while not done.is_set():
                ticks.append(1)
                await asyncio.sleep(0.01)

        ticking = asyncio.create_task(clock())
        process = await asyncio.create_subprocess_exec("rm", "notes.txt")
        await process.wait()
        done.set()
        await ticking

    def slow(step):
        threading.Event().wait(0.2)
        return True

    askmefirst.on(answer=slow)
    asyncio.run(go())
    assert len(ticks) > 5
    assert not (folder / "notes.txt").exists()


@not_windows
@pytest.mark.parametrize("way", ["posix_spawn", "exec", "pty"])
def test_the_lower_ways_to_start_a_program(owner, folder, way):
    import pty

    rm = shutil.which("rm", path="/bin:/usr/bin")
    if way == "exec":  # it would replace this process, so only the no can be tried here
        refuses(owner, lambda: os.execv(rm, ["rm", "notes.txt"]))
    elif way == "pty":
        refuses(owner, lambda: pty.spawn([rm, "notes.txt"]))
    else:
        refuses(owner, lambda: os.posix_spawn(rm, ["rm", "notes.txt"], os.environ))
    assert (folder / "notes.txt").exists()
    assert owner.questions == ["Delete notes.txt"]


@not_windows
def test_a_forked_process_stops_after_a_no(folder):
    """Without that, a second copy of the agent would carry on where the first one is."""
    code = """
        import askmefirst, os, sys
        askmefirst.on(answer=lambda step: False)
        pid = os.fork()
        if pid == 0:
            os.execvp("rm", ["rm", "notes.txt"])
        print("status", os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))
    """
    out = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True)
    assert out.stdout == "status 126\n"
    assert "Not done: Delete notes.txt." in out.stderr
    assert (folder / "notes.txt").exists()


@not_windows
def test_pexpect(owner, folder):
    pexpect = pytest.importorskip("pexpect")
    refuses(owner, lambda: pexpect.run("rm notes.txt"))
    shell = pexpect.spawn("/bin/bash", ["--norc"], encoding="utf-8")
    refuses(owner, lambda: shell.sendline("cd reports && rm 0.csv"))
    owner.says = True
    askmefirst.on(answer=owner)
    shell.send("rm notes.txt")
    shell.sendline("")
    shell.sendline("exit")
    shell.expect(pexpect.EOF)
    first = ["Delete notes.txt", f"Delete {os.path.join('reports', '0.csv')}"]
    assert owner.questions == [*first, "Delete notes.txt"]
    assert not (folder / "notes.txt").exists()
    assert (folder / "reports/0.csv").exists()


def work_in_another_process(name):
    try:
        os.remove(name)
    except askmefirst.NotApproved as e:
        return str(e)
    return "deleted"


def says_no(step):
    return False


@pytest.mark.parametrize("way", multiprocessing.get_all_start_methods())
def test_worker_processes_ask_too(folder, way):
    askmefirst.on(answer=says_no)
    with multiprocessing.get_context(way).Pool(1) as pool:
        said = pool.apply(work_in_another_process, ("notes.txt",))
    assert said.startswith("Not done: Delete notes.txt. The owner said no.")
    assert (folder / "notes.txt").exists()


def test_a_worker_with_nobody_to_ask_deletes_nothing(folder, monkeypatch):
    askmefirst.on(answer=lambda step: True)  # can't be sent to another process
    monkeypatch.delenv("ASKMEFIRST_ASK")  # the other way to reach the owner
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        said = pool.apply(work_in_another_process, ("notes.txt",))
    assert "There was nobody to ask" in said


def test_ftp(owner, monkeypatch):
    sent = []
    monkeypatch.setattr(ftplib.FTP, "putline", lambda self, line: sent.append(line))
    monkeypatch.setattr(ftplib.FTP, "getresp", lambda self: "250 ok")
    ftp = ftplib.FTP()
    ftp.host = "files.example.com"
    ftp.pwd = lambda: "/"
    refuses(owner, lambda: ftp.delete("a.txt"))
    assert sent == []
    owner.says = True
    ftp.sendcmd("NOOP")
    ftp.rmd("old")
    assert sent == ["NOOP", "RMD old"]
    assert owner.questions == ["Delete a.txt on files.example.com", "Delete old on files.example.com"]


def test_ssh(owner, folder):
    paramiko = pytest.importorskip("paramiko")

    class Channel(paramiko.Channel):
        def __init__(self):
            pass

        def __del__(self):
            pass

        def get_transport(self):
            return self

        def getpeername(self):
            return ("shop.example.com", 22)

    refuses(owner, lambda: Channel().exec_command("cd /srv && rm -rf app"))
    assert owner.questions == ["Delete app on shop.example.com"]
