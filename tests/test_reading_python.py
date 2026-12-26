"""Python code that is only read, as inside Claude Code. In your own program it's watched instead."""

from __future__ import annotations

import os
import textwrap

import pytest

from askmefirst import _files, _shell

FOLDER = "Delete the folder reports and everything in it (3 files, 120 bytes)"
NOTES = "Delete notes.txt"
SOME = "Run x.py, which deletes files"


@pytest.fixture(autouse=True)
def reading(folder, monkeypatch):
    monkeypatch.setattr(_shell, "reads_python", True)
    monkeypatch.setattr(_files, "began", 0)
    return folder


def question(command: str) -> str | None:
    step = _shell.typed_step(command, os.getcwd())
    return step and step.what.replace("\\", "/")


ASKS = {
    "import os\nos.remove('notes.txt')": NOTES,
    "from os import unlink as u\nu('notes.txt')": NOTES,
    "import shutil as sh\nD = 'reports'\nsh.rmtree(D, ignore_errors=True)": FOLDER,
    "import shutil\nfrom pathlib import Path\nROOT = Path(__file__).resolve().parent\nshutil.rmtree(ROOT / 'reports')": FOLDER,
    "import os, shutil\nshutil.rmtree(os.path.join(os.getcwd(), 'reports'))": FOLDER,
    "import shutil, os\nshutil.rmtree(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'reports'))": FOLDER,
    "from pathlib import Path\nPath('notes.txt').unlink(missing_ok=True)": NOTES,
    "from pathlib import Path\np = Path('notes.txt')\nif p.exists():\n    p.unlink()": NOTES,
    "from pathlib import Path\nfor f in Path('reports').glob('*.csv'):\n    f.unlink()": "Delete reports/0.csv, reports/1.csv and reports/2.csv",
    "from pathlib import Path\n[f.unlink() for f in sorted(Path('.').rglob('0.csv'))]": "Delete reports/0.csv",
    "import glob, os\nfor f in glob.glob('reports/*'):\n    os.remove(f)": "Delete reports/0.csv, reports/1.csv and reports/2.csv",
    "import os\nfor n in ['notes.txt', 'gone.txt']:\n    os.remove(n)": NOTES,
    "import os\nn = 0\nos.remove(f'reports/{n}.csv')": "Delete reports/0.csv",
    "import os, sys\nos.remove(sys.argv[1])": SOME,
    "from pathlib import Path\ndef clean(p):\n    p.unlink()": SOME,
    "import subprocess\nsubprocess.run(['rm', '-r', 'reports'], check=True)": FOLDER,
    "import subprocess\ncmd = ['rm', 'notes.txt']\nsubprocess.run(cmd)": NOTES,
    "import subprocess\nsubprocess.run('rm notes.txt', shell=True)": NOTES,
    "import os\nd = 'reports'\nos.system(f'rm -rf {d}')": FOLDER,
    "import subprocess, sys\nsubprocess.run(['rm', sys.argv[1]])": "Delete $sys_argv_1",
    "import asyncio\nasync def f():\n    await asyncio.create_subprocess_exec('rm', 'notes.txt')": NOTES,
    "import subprocess\nsubprocess.run(['git', 'push', '--force'])":
        "Overwrite this branch in the shared copy of the repository. Other people's work on it can be lost",
    "import smtplib\nwith smtplib.SMTP('x') as s:\n    s.send_message(m)": "Run x.py, which sends email",
    "import stripe\nstripe.Refund.create(charge='x')": "Run x.py, which moves money",
    "from stripe import StripeClient\nc = StripeClient(k)\nc.payment_intents.create({})": "Run x.py, which moves money",
    "import requests\nrequests.delete('https://api.example.com/users/1')": "Run x.py, which deletes something at api.example.com",
    "import requests\nrequests.post('https://hooks.slack.com/services/T/B/x', json={})": "Run x.py, which uses hooks.slack.com",
    "import boto3\nboto3.client('s3').delete_object(Bucket='b', Key='k')": "Run x.py, which deletes things in AWS",
    "import sqlite3\nc = sqlite3.connect('a.db')\nc.execute('DROP TABLE users')": "Delete the whole table users",
    "import psycopg\nQ = 'DELETE FROM users'\nconn.cursor().execute(Q)": "Delete every row in users",
    "import paramiko\nc.exec_command('rm -rf /srv/x')": "Run x.py, which runs a delete command on another computer",
    "print 'old'\nimport os\nos.remove('notes.txt')": NOTES,  # Python 2, which can't be read as well
}  # fmt: skip
FINE = [
    "import os\nos.remove('gone.txt')",
    "import tempfile, shutil\nd = tempfile.mkdtemp()\nshutil.rmtree(d)",
    "import tempfile, pathlib\nwith tempfile.TemporaryDirectory() as d:\n    (pathlib.Path(d) / 'a').unlink()",
    "import shutil\nshutil.rmtree('__pycache__')",
    "import requests\nrequests.get('https://api.example.com/users/1')",
    "import requests\nrequests.post('https://api.openai.com/v1/responses', json={})",
    "import sqlite3\nc = sqlite3.connect('a.db')\nc.execute('SELECT * FROM users')",
    "import subprocess\nsubprocess.run(['git', 'status'])",
    "from xml.dom.minidom import parse\nparse('a.xml').unlink()",
    "# os.remove('notes.txt')\n'''os.remove('notes.txt')'''\nprint(\"os.remove('notes.txt')\")",
    "import stripe\nstripe.Charge.list()",
    "x = x\nimport os\nos.path.exists(x)",
]


@pytest.mark.parametrize("code", ASKS)
def test_asks(folder, code):
    (folder / "x.py").write_text(code)
    wanted = ASKS[code]
    assert question("python3 x.py") == (wanted if "x.py" in wanted else f"{wanted} (that's in x.py)")


@pytest.mark.parametrize("code", FINE)
def test_fine(folder, code):
    (folder / "x.py").write_text(code)
    assert question("python3 x.py") is None


@pytest.mark.parametrize(
    "command",
    [
        "python3 - <<'EOF'\nimport os\nos.remove('notes.txt')\nEOF",
        "python -c \"import os; os.remove('notes.txt')\"",
        "echo \"import os; os.remove('notes.txt')\" | python3",
    ],
)
def test_code_in_the_command(command):
    assert question(command) == NOTES


REMOVE = "import os; os.remove('notes.txt')"


@pytest.mark.parametrize(
    "command",
    [
        f"cat > new.py <<'EOF'\n{REMOVE}\nEOF\npython3 new.py",
        f"cat <<'EOF' > new.py && python3 ./new.py\n{REMOVE}\nEOF",
        f"tee new.py >/dev/null <<'EOF'\n{REMOVE}\nEOF\nuv run python new.py",
        f'mkdir -p tools; echo "{REMOVE}" > tools/new.py; python3 -m tools.new',
        "cat > new.sh <<'EOF'\n#!/bin/bash\nrm notes.txt\nEOF\nchmod +x new.sh && ./new.sh",
        "printf 'rm notes.txt\\n' > new.sh; bash new.sh",
        "echo 'cd reports' > new.sh; echo 'rm ../notes.txt' >> new.sh; sh new.sh",
        f"cat > new.py <<'EOF'\n#!/usr/bin/env python3\n{REMOVE}\nEOF\nchmod +x new.py; ./new.py",
    ],
)
def test_the_same_command_writes_and_runs_it(command):
    assert question(command).startswith(NOTES)


def test_writing_alone_is_fine():
    assert question(f"cat > new.py <<'EOF'\n{REMOVE}\nEOF\nls") is None


def test_code_that_it_imports(folder):
    (folder / "helpers").mkdir()
    (folder / "helpers" / "__init__.py").write_text("")
    (folder / "helpers" / "files.py").write_text(textwrap.dedent(REMOVE))
    (folder / "x.py").write_text("from helpers.files import clean\nimport x\nclean()")
    assert question("python3 x.py") == f"{NOTES} (that's in x.py)"


def test_older_scripts_are_the_owners_own(folder, monkeypatch):
    (folder / "x.py").write_text(REMOVE)
    monkeypatch.setattr(_files, "began", float("inf"))
    assert question("python3 x.py") is None
