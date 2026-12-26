"""Questions in a notebook, with a real kernel and somebody who types in the box."""

from __future__ import annotations

import os
import queue
import time

import pytest

pytest.importorskip("ipykernel")
from jupyter_client.manager import start_new_kernel

import askmefirst


@pytest.fixture
def notebook(folder, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", os.path.dirname(os.path.dirname(askmefirst.__file__)))
    manager, client = start_new_kernel(cwd=str(folder))

    def run(code: str, answer: str | None = None, pause: float = 0.6, box: bool = True) -> str:
        """What the cell prints, with the text of the box in brackets."""
        client.execute(code, allow_stdin=box)
        out = ""
        until = time.monotonic() + 30
        while time.monotonic() < until:
            try:
                m = client.get_iopub_msg(timeout=0.05)
            except queue.Empty:
                try:
                    out += f"[{client.get_stdin_msg(timeout=0.05)['content']['prompt']}]"
                except queue.Empty:
                    continue
                if answer is not None:
                    time.sleep(pause)
                    client.input(answer)
                continue
            content = m["content"]
            out += content.get("text", "") if m["msg_type"] == "stream" else ""
            out += f"{content['ename']}: {content['evalue']}" if m["msg_type"] == "error" else ""
            if m["msg_type"] == "status" and content["execution_state"] == "idle":
                return out
        raise AssertionError(f"the cell didn't finish: {out}")

    assert "asking you here" in run("import askmefirst, os; askmefirst.on(wait=2)")
    yield run
    client.stop_channels()
    manager.shutdown_kernel(now=True)


def test_in_a_notebook(notebook, folder):
    out = notebook("os.remove('notes.txt')", "y")
    assert "Your notebook wants to delete something" in out and "[Delete notes.txt  y/n > ]" in out
    assert not (folder / "notes.txt").exists()

    out = notebook("os.remove('reports/0.csv')", "keep that one")
    assert 'They wrote: "keep that one"' in out
    assert "didn't answer in time" in notebook("os.remove('reports/1.csv')")  # input() would wait forever
    assert "too fast" in notebook("os.remove('reports/2.csv')", "y", pause=0)
    assert "nobody to ask" in notebook(
        "import shutil; shutil.rmtree('reports')", box=False
    )  # it runs by itself
    assert len(list((folder / "reports").iterdir())) == 3


def test_async_code_and_scripts_in_a_notebook(notebook, folder):
    code = "import asyncio; p = await asyncio.create_subprocess_exec({0!r}, '-c', \"import os; os.remove('{1}')\"); await p.wait()"
    import sys

    out = notebook(code.format(sys.executable, "reports/0.csv"), "y")
    assert "Delete" in out and "0.csv" in out
    assert not (folder / "reports" / "0.csv").exists()
    notebook(code.format(sys.executable, "reports/1.csv"), "n")
    assert (folder / "reports" / "1.csv").exists()
