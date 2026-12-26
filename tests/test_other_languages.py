"""Scripts in other languages. askmefirst reads them before they run, if the agent wrote them."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

import askmefirst
from askmefirst import _cli, _files
from askmefirst._shell import command_step


@pytest.fixture
def project(tmp_path, monkeypatch):
    folder = tmp_path / "work"
    (folder / "data").mkdir(parents=True)
    (folder / "data" / "a.csv").write_text("1")
    (folder / "old.txt").write_text("1")
    monkeypatch.chdir(folder)
    monkeypatch.setattr(_files, "began", 0)  # every script counts as new
    return folder


OLD = "Delete the folder data and everything in it (1 file, 1 byte)"
SCRIPTS = [
    # Deletes
    ("node x.js", "const fs = require('fs')\nfs.rmSync('data', { recursive: true })", OLD),
    ("node x.mjs", "import { rm } from 'node:fs/promises'\nawait rm('old.txt')", "Delete old.txt"),
    ("node x.js", "const dir = 'data'\nfs.rmSync(dir, { recursive: true })", OLD),
    ("node x.js", "const dir = process.argv[2]\nfs.rmSync(dir)", "Run x.js, which deletes files"),
    ("npx tsx x.ts", "const dir: string = pick()\nfs.unlinkSync(dir)", "Run x.ts, which deletes files"),
    ("deno run -A x.ts", "await Deno.remove('old.txt')", "Delete old.txt"),
    ("bun run x.ts", "import { unlink } from 'fs'\nunlink('old.txt', () => {})", "Delete old.txt"),
    ("./x", "#!/usr/bin/env node\nfs.unlinkSync('old.txt')", "Delete old.txt"),
    ("ruby x.rb", "require 'fileutils'\nFileUtils.rm_rf('data')", OLD),
    ("ruby x.rb", "File.delete 'old.txt'", "Delete old.txt"),
    ("perl x.pl", "unlink 'old.txt';", "Delete old.txt"),
    ("perl x.pl", "my $f = 'old.txt';\nunlink($f);", "Delete old.txt"),
    ("php x.php", "<?php unlink('old.txt');", "Delete old.txt"),
    ("node x.js", "const out = path.join(__dirname, 'data')\nfs.rmSync(out, { recursive: true, force: true })", OLD),
    ("node x.js", "const at = process.cwd()\nfs.rmSync(path.resolve(at, `${'data'}`))", OLD),
    ("node x.mjs", "await rm(new URL('./old.txt', import.meta.url))", "Delete old.txt"),
    ("node x.js", "const n = 'old'\nfs.unlinkSync(\n  `./${n}.txt`,\n)", "Delete old.txt"),
    ("node x.js", "const n = 'old'\nfs.unlinkSync(n + '.txt')", "Delete old.txt"),
    ("node x.js", "for (const f of files) fs.unlinkSync(path.join('data', f))", "Run x.js, which deletes files"),
    ("node x.js", "let a = b\nlet b = a\nfs.unlinkSync(a)", "Run x.js, which deletes files"),
    ("ruby x.rb", "FileUtils.rm_rf(File.join(__dir__, 'data'))", OLD),
    ("ruby x.rb", "FileUtils.rm_rf ['old.txt', 'data']",
     "Delete the folder data and everything in it (1 file, 1 byte) and old.txt"),
    ("ruby x.rb", "name = 'old'\nFile.delete(\"#{name}.txt\")", "Delete old.txt"),
    ("php x.php", "<?php unlink(__DIR__ . '/old.txt');", "Delete old.txt"),
    ("perl x.pl", 'my $n = "old";\nunlink "$n.txt" or die;', "Run x.pl, which deletes files"),
    ("perl x.pl", 'my $n = "old";\nunlink("$n.txt");', "Delete old.txt"),
    # Commands
    ("node x.js", "const out = 'data'\nexecSync(`rm -rf ${out}`)", OLD),
    ("node x.js", "const tmp = os.tmpdir()\nexecSync(`rm -rf ${tmp}/x`)", None),
    ("node x.js", "require('child_process').execSync('rm -rf data')", OLD),
    ("node x.js", "spawn('rm', ['-rf', 'data'])", OLD),
    ("node x.mjs", "import { $ } from 'zx'\nawait $`git push --force`",
     "Overwrite this branch in the shared copy of the repository. Other people's work on it can be lost"),
    ("ruby x.rb", "system('rm', '-rf', 'data')", OLD),
    ("ruby x.rb", "`rm old.txt`", "Delete old.txt"),
    ("perl x.pl", "system('rm old.txt');", "Delete old.txt"),
    ("php x.php", "<?php shell_exec('rm old.txt');", "Delete old.txt"),
    ("sh x.sh", "node y.js", None),
    # Services
    ("node x.js", "const m = require('nodemailer')\nm.createTransport({}).sendMail({ to })", "Run x.js, which sends email"),
    ("node x.js", "import sgMail from '@sendgrid/mail'\nawait sgMail.send(msg)", "Run x.js, which sends email"),
    ("node x.js", "const c = require('twilio')(a, b)\nc.messages.create({ to: '+1555' })",
     "Run x.js, which sends text messages or calls people"),
    ("node x.js", "const stripe = require('stripe')(k)\nstripe.refunds.create({ charge })", "Run x.js, which moves money"),
    ("node x.js", "import { ethers } from 'ethers'\nwallet.sendTransaction({ to })", "Run x.js, which sends crypto"),
    ("node x.js", "fetch('https://api.resend.com/emails', { method: 'POST', body })",
     "Run x.js, which uses https://api.resend.com/emails"),
    ("ruby x.rb", "require 'stripe'\nStripe::Refund.create({charge: 'ch_1'})", "Run x.rb, which moves money"),
    ("php x.php", "<?php mail($to, $subject, $body);", "Run x.php, which sends email"),
    ("php x.php", "<?php\nuse PHPMailer\\PHPMailer\\PHPMailer;\n$mail->send();", "Run x.php, which sends email"),
    ("node x.js", "await client.query('DROP TABLE users')", "Delete the whole table users"),
    ("node x.js", "for (const t of all) await db.run('DROP TABLE IF EXISTS ' + t)",
     "Run x.js, which deletes everything in a table or a database"),
    ("node x.js", "await db.run(`DELETE FROM ${table}`)", "Run x.js, which deletes everything in a table or a database"),
    ("ruby x.rb", 'db.execute "DELETE FROM users"', "Delete every row in users"),
    ("node x.js", "await prisma.user.deleteMany({})", "Run x.js, which deletes everything in a table or a database"),
    ("ruby x.rb", "User.destroy_all", "Run x.rb, which deletes everything in a table or a database"),
    ("node x.js", "await fetch('https://api.example.com/things/1', { method: 'DELETE' })",
     "Run x.js, which sends a DELETE request to api.example.com"),
    # Nothing to ask about
    ("node x.js", "await client.query('DELETE FROM users WHERE id = 1')\nprisma.user.deleteMany({ where })", None),
    ("node x.js", "request(app).delete('/things/1')\nurl = 'https://example.com/docs'", None),
    ("node x.js", "// fs.rmSync('data')\n/* unlink('old.txt') */\nconsole.log('rm -rf data')", None),
    ("node x.js", "const tmp = fs.mkdtempSync('x')\nfs.rmSync(tmp, { recursive: true })", None),
    ("node x.js", "fs.rmSync(path.join(__dirname, 'missing'), { recursive: true })", None),
    ("node x.js", "const url = 'https://api.stripe.com/v1/charges'\nfetch(url)", None),
    ("node x.js", "import Anthropic from '@anthropic-ai/sdk'\nclient.messages.create({ model })", None),
    ("node x.js", "cp.execSync('git status')\nmap.delete('a')\nform.remove()", None),
    ("ruby x.rb", "# File.delete('old.txt')\nputs 'hi'", None),
    ("perl x.pl", "print 'unlink';", None),
    ("php x.php", "<?php $user->mail('x'); echo 'hi';", None),
]  # fmt: skip


@pytest.mark.parametrize("command, code, what", SCRIPTS)
def test_script(project, command, code, what):
    name = command.split()[-1]
    (project / name).write_text(code)
    step = command_step(command)
    found = step and step.what.removesuffix(f" (that's in {name.removeprefix('./')})")
    assert found == what


def test_older_scripts_are_the_owners_own(project, monkeypatch):
    (project / "x.js").write_text("fs.unlinkSync('old.txt')")
    monkeypatch.setattr(_files, "began", float("inf"))
    assert command_step("node x.js") is None


def test_new_files_that_a_script_loads(project):
    (project / "lib").mkdir()
    (project / "lib" / "clean.js").write_text("require('./x')\nfs.rmSync('old.txt')")
    (project / "x.js").write_text("const clean = require('./lib/clean')\nclean()")
    assert command_step("node x.js").what == "Delete old.txt (that's in x.js)"


def test_node_code_on_the_command_line(project):
    assert (
        command_step("""node -e "require('child_process').execSync('rm old.txt')" """).what
        == "Delete old.txt"
    )
    code = "require('nodemailer').createTransport({}).sendMail({})"
    assert command_step(["node", "-e", code]).what == "Run node code, which sends email"
    assert command_step(["node", "-e", "console.log(1)"]) is None


def test_tasks_in_package_json(project):
    tasks = {"clean": "rm -rf data", "release": "npm run pack && npm publish", "again": "npm run clean",
             "loop": "npm run loop", "test": "vitest", "prestart": "rm old.txt", "start": "vite"}  # fmt: skip
    (project / "package.json").write_text(json.dumps({"name": "shop", "scripts": tasks}))
    assert command_step("npm run clean").what == OLD
    assert command_step("pnpm run again").what == OLD
    assert command_step("yarn clean").what == OLD
    assert command_step("bun run clean").what == OLD
    assert command_step("npm run release").kind == "publish"
    assert command_step("npm start").what == "Delete old.txt"
    for fine in ("npm test", "npm run loop", "npm run missing", "npm install", "npm run"):
        assert command_step(fine) is None
    (project / "package.json").write_text("{")
    assert command_step("npm run clean") is None


def test_a_task_that_was_there_before(project):
    tasks = {"clean": "rm -rf data"}
    (project / "package.json").write_text(json.dumps({"scripts": tasks}))
    _files.note_tasks()
    (project / "package.json").write_text(json.dumps({"version": "1.0.1", "scripts": tasks}))
    assert command_step("npm run clean") is None
    tasks["wipe"] = "npm run clean"
    tasks["clean"] = "rm -rf data old.txt"
    (project / "package.json").write_text(json.dumps({"scripts": tasks}))
    assert command_step("npm run clean") and command_step("npm run wipe")


def test_tasks_in_a_makefile(project):
    (project / "Makefile").write_text(
        "CC := gcc\nall: build\n\nbuild:\n\t@echo hi\n\nclean wipe: check\n\t@rm -rf data\n\t-rm -f x.o\n\n"
        "check:\n\ttrue\n\nship: clean\n\ttrue\n\nDIR ?= data\nend:\n\t(cd . && rm -rf $(DIR))\n"
    )
    assert command_step("make clean").what == OLD
    assert command_step("make -j4 wipe V=1").what == OLD
    assert command_step("make ship").what == OLD
    assert command_step("make end").what == OLD
    assert command_step("make end DIR=old.txt").what == "Delete old.txt"
    assert command_step("cd .. && make -C work clean").what == OLD
    for fine in ("make", "make build", "make missing"):
        assert command_step(fine) is None


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_stops_a_real_script(folder, owner):
    (folder / "x.js").write_text("require('fs').unlinkSync('notes.txt')")
    owner.says = False
    with pytest.raises(askmefirst.NotApproved):
        subprocess.run(["node", "x.js"], check=True)
    assert owner.questions == ["Delete notes.txt (that's in x.js)"]
    assert (folder / "notes.txt").exists()
    owner.says = True
    askmefirst.on(answer=owner)
    subprocess.run(["node", "x.js"], check=True)
    assert not (folder / "notes.txt").exists()


def test_the_check_command(project, capsys):
    (project / "x.js").write_text("fs.unlinkSync('old.txt')")
    assert _cli.main(["check", "node x.js"]) == 0
    assert _cli.main(["check", "node y.js"]) == 0
    assert _cli.main(["check", "python x.py"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "askmefirst would ask: Delete old.txt (that's in x.js)",
        "askmefirst wouldn't ask about this.",
        "askmefirst wouldn't ask about this.",
        "It also watches the Python code that your agent wrote while that runs.",
    ]
