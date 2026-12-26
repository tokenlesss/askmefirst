"""askmefirst inside Claude Code and Codex: the settings it changes, and what it tells them.

Each test starts the script that those programs start, and gives it what they send.
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

import pytest
from test_phone import Owner, Standin, messages

from askmefirst import _agents, _cli
from askmefirst._channels import Phone, config_file

version_of = _agents.version_of
BASH = {"tool_name": "Bash", "tool_use_id": "t1"}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(_agents, "version_of", lambda program: None)
    for name in ("CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_ENTRYPOINT", "ASKMEFIRST_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture
def phone(monkeypatch):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), type("S", (Standin,), {"messages": []}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    phone = Phone.new(f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("ASKMEFIRST_PHONE", phone.link)
    yield phone
    server.shutdown()
    server.server_close()


class Talk:
    """The file in which Claude Code keeps the conversation."""

    def __init__(self, file) -> None:
        self.file = file
        self.add(type="mode", mode="default")
        self.add(type="user", timestamp="2026-01-01T10:00:00.000Z", message={"content": "go"})

    def add(self, **entry) -> None:
        with open(self.file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def uses(self, command: str, name: str = "t1") -> None:
        part = {"type": "tool_use", "id": name, "name": "Bash", "input": {"command": command}}
        self.add(type="assistant", message={"content": [part]})


@pytest.fixture
def talk(tmp_path) -> Talk:
    return Talk(tmp_path / "talk.jsonl")


def start(
    command: str | dict, talk: Talk | None = None, event: str = "PreToolUse", attended: bool = True, **more
):
    what = {"tool_name": "Bash", "tool_input": {"command": command}} if isinstance(command, str) else command
    given = {
        "session_id": "s", "hook_event_name": event, "cwd": os.getcwd(), "permission_mode": "default",
        "transcript_path": str(talk.file) if talk else "", **what, **more,
    }  # fmt: skip
    env = {**os.environ, "CLAUDE_CODE_SESSION_ATTENDED": str(int(attended))}
    p = subprocess.Popen(
        [sys.executable, _agents.SCRIPT], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", env=env,
    )  # fmt: skip
    p.stdin.write(json.dumps(given))
    p.stdin.close()
    return p


def told(p: subprocess.Popen) -> dict:
    out, trouble = p.stdout.read(), p.stderr.read()
    assert p.wait(60) == 0, trouble
    return json.loads(out)["hookSpecificOutput"] if out else {}


def reason(out: dict) -> str:
    return out["permissionDecisionReason"]


# --- Claude Code ---


def test_claude_shows_the_question(folder, talk):
    out = told(start("rm -r reports", talk))
    assert out == {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": "askmefirst: Delete the folder reports and everything in it (3 files, 120 bytes)",
    }


@pytest.mark.parametrize(
    "command", ["ls", "git status", "npm install", "rm nothing.txt", "python3 -c 'print(1)'"]
)
def test_nothing_is_said_about_the_rest(folder, talk, command):
    assert told(start(command, talk)) == {}
    assert told(start(command, talk, attended=False)) == {}


def test_other_tools(folder, talk):
    mail = {"tool_name": "mcp__claude_ai_Gmail__send_email", "tool_input": {"to": "dana@example.com"}}
    assert (
        reason(told(start(mail, talk)))
        == "askmefirst: Use the tool send_email from claude ai Gmail (to: dana@example.com)"
    )
    assert told(start({"tool_name": "mcp__shop__list_orders", "tool_input": {}}, talk)) == {}
    out = told(start({"tool_name": "PowerShell", "tool_input": {"command": "$f = 'notes.txt'; ri $f"}}, talk))
    assert reason(out) == "askmefirst: Delete notes.txt"


def test_nobody_at_the_computer_and_no_phone(folder, talk):
    out = told(start("rm notes.txt", talk, attended=False))
    assert out["permissionDecision"] == "deny"
    assert reason(out).startswith("Not done: Delete notes.txt. There was nobody to ask")
    assert told(start("rm notes.txt", talk, permission_mode="dontAsk"))["permissionDecision"] == "deny"


@pytest.mark.parametrize("button, decision", [("Yes", "allow"), ("No", "deny")])
def test_nobody_at_the_computer(folder, talk, phone, button, decision):
    owner = Owner(phone, button)
    out = told(start("rm notes.txt", talk, attended=False))
    assert out["permissionDecision"] == decision
    assert ("The owner said no." in reason(out)) == (button == "No")
    assert owner.got["title"] == "Claude Code wants to delete something"
    assert "Delete notes.txt\n\n$ rm notes.txt (in " in owner.got["message"]


@pytest.mark.parametrize("button, decision", [("Yes", "allow"), ("No", "deny")])
def test_the_phone_answers_first(folder, talk, phone, button, decision):
    talk.uses("rm notes.txt")
    owner = Owner(phone, button)
    out = told(start("rm notes.txt", talk, "PermissionRequest"))
    assert out["decision"]["behavior"] == decision
    assert "The question is on your computer too." in owner.got["message"]


@pytest.mark.parametrize("written_late", [False, True])
def test_the_screen_answers_first(folder, talk, phone, written_late):
    if not written_late:
        talk.uses("rm notes.txt")
    p = start("rm notes.txt", talk, "PermissionRequest")
    wait_for(lambda: messages(phone))
    if written_late:
        talk.uses("rm notes.txt")
    talk.uses("ls", "other")
    talk.add(type="call-started", toolUseId="other")
    time.sleep(1.5)
    assert p.poll() is None  # that was another command
    talk.add(type="call-started", toolUseId="t1")
    assert told(p) == {}
    assert messages(phone)[-1]["title"] == "Answered on the computer"


def test_the_screen_answers_first_and_only_the_result_is_noted(folder, talk, phone):
    talk.uses("rm notes.txt")
    p = start("rm notes.txt", talk, "PermissionRequest")
    wait_for(lambda: messages(phone))
    talk.add(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "t1", "content": ""}]})
    assert told(p) == {}


@pytest.mark.skipif(os.name == "nt", reason="Windows stops programs without telling them")
def test_claude_stops_the_question(folder, talk, phone):
    p = start("rm notes.txt", talk, "PermissionRequest")
    wait_for(lambda: messages(phone))
    p.terminate()
    assert told(p) == {}
    assert messages(phone)[-1]["title"] == "Answered on the computer"


def wait_for(done) -> None:
    for _ in range(200):
        if done():
            return
        time.sleep(0.05)
    raise AssertionError("it didn't happen")


def test_no_phone_or_no_way_to_it(folder, talk, monkeypatch):
    assert told(start("rm notes.txt", talk, "PermissionRequest")) == {}  # the screen will do
    monkeypatch.setenv("ASKMEFIRST_PHONE", "http://127.0.0.1:9/askmefirst-x")
    assert told(start("rm notes.txt", talk, "PermissionRequest")) == {}
    assert told(start("rm notes.txt", talk, attended=False))["permissionDecision"] == "deny"


def test_files_that_claude_made_itself(folder, talk):
    talk.add(type="user", toolUseResult={"type": "create", "filePath": str(folder / "notes.txt")})
    talk.add(type="user", toolUseResult={"type": "update", "filePath": str(folder / "reports" / "0.csv")})
    talk.add(type="user", toolUseResult="create")
    assert told(start("rm notes.txt", talk)) == {}
    assert (
        reason(told(start("rm notes.txt reports/0.csv", talk)))
        == f"askmefirst: Delete {os.path.join('reports', '0.csv')}"
    )


@pytest.mark.skipif(os.name == "nt", reason="needs bash")
def test_files_that_its_commands_made(folder, talk):
    def then(command: str, session: str = "s") -> str | None:
        out = told(start(command, talk, session_id=session))
        if not out:
            subprocess.run(["bash", "-c", command], check=True)
        return reason(out) if out else None

    assert then("mkdir -p out && echo 1 > out/a.txt; touch out/b.txt; echo 2 >> notes.txt") is None
    assert (
        then("rm out/a.txt out/b.txt notes.txt", "another")
        == "askmefirst: Delete out/a.txt, out/b.txt and notes.txt"
    )
    assert then("rm -r out reports") == (
        "askmefirst: Delete the folder reports and everything in it (3 files, 120 bytes)"
    )
    assert then("rm notes.txt") == "askmefirst: Delete notes.txt"  # only the last line in it is new
    assert then("rm -r out") is None
    (folder / "out").mkdir()
    (folder / "out" / "a.txt").write_text("1")
    (folder / "out" / "mine.txt").write_text("1")
    assert then("rm -r out") == "askmefirst: Delete the folder out and everything in it (2 files, 2 bytes)"


@pytest.mark.skipif(os.name == "nt", reason="needs bash")
def test_other_files_that_got_the_same_name(folder, talk):
    def then(command: str) -> str | None:
        out = told(start(command, talk))
        if not out:
            subprocess.run(["bash", "-c", command], check=True)
        return reason(out) if out else None

    for name in ("one", "two", "three"):
        (folder / name).write_text("mine")
    (folder / "claude.txt").write_text("1")
    talk.add(type="user", toolUseResult={"type": "create", "filePath": str(folder / "claude.txt")})
    assert then("touch new.txt && mkdir out && touch out/a.txt") is None
    assert then("mv one new.txt; mv two out/a.txt; mv three claude.txt") is None
    assert then("rm new.txt") == "askmefirst: Delete new.txt"
    assert then("rm out/a.txt") == "askmefirst: Delete out/a.txt"
    assert then("rm claude.txt") == "askmefirst: Delete claude.txt"

    assert then("touch again.txt") is None
    assert then("rm again.txt") is None
    (folder / "again.txt").write_text("mine")
    assert then("rm again.txt") == "askmefirst: Delete again.txt"

    assert told(start("rm claude.txt again.txt", talk)) == told(start("rm claude.txt again.txt", talk)) != {}
    (folder / "claude.txt").write_text("2")
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    talk.add(
        type="user", timestamp=now, toolUseResult={"type": "create", "filePath": str(folder / "claude.txt")}
    )
    assert then("rm claude.txt") is None  # it made a new one

    assert then("touch early.txt; cp new.txt copy.txt; cp -r out more; cp new.txt copy.txt out") is None
    assert then("mv early.txt late.txt") is None
    assert then("rm late.txt copy.txt out/new.txt out/copy.txt") is None
    assert then("rm -r more").startswith("askmefirst: Delete the folder more")


def test_folders_that_claude_filled(folder, talk):
    for name in ("app/a.py", "app/tests/b.py"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("1")
        talk.add(type="user", toolUseResult={"type": "create", "filePath": str(folder / name)})
    (folder / "app" / "__pycache__").mkdir()
    (folder / "app" / "__pycache__" / "a.pyc").write_text("")
    assert told(start("rm -rf app", talk)) == {}
    (folder / "app" / "tests" / "mine.txt").write_text("1")
    assert reason(told(start("rm -rf app", talk))).startswith("askmefirst: Delete the folder app")
    assert reason(told(start("rm -rf .", talk))).startswith("askmefirst: Delete the folder ")


def test_scripts_from_before_and_from_now(folder, talk):
    (folder / "clean.sh").write_text("rm notes.txt")
    assert reason(told(start("bash clean.sh", talk))) == "askmefirst: Delete notes.txt (that's in clean.sh)"
    os.utime(folder / "clean.sh", (1e9, 1e9))
    if os.name != "nt":  # the time of the last change can't be set back there
        assert told(start("bash clean.sh", talk))
    late = Talk(folder.parent / "late.jsonl")
    late.file.write_text('{"timestamp": "2100-01-01T00:00:00.000Z"}\n')
    assert told(start("bash clean.sh", late)) == {}


@pytest.mark.parametrize("sent", ["", "[]", "{", '{"tool_name": 5}'])
def test_something_else_arrives(sent):
    p = subprocess.run(
        [sys.executable, _agents.SCRIPT], input=sent, capture_output=True, text=True, timeout=60
    )
    assert p.returncode in (0, 2) and not p.stdout
    assert (p.returncode == 2) == ("couldn't look at this, so it wasn't done" in p.stderr)


def test_the_project_has_files_with_the_names_of_modules(folder, talk):
    for name in ("json", "re", "askmefirst", "signal", "sys"):
        (folder / f"{name}.py").write_text("raise SystemExit('wrong file')")
    assert reason(told(start("rm notes.txt", talk))) == "askmefirst: Delete notes.txt"


# --- Codex ---


def test_codex_can_only_be_told_no(folder):
    out = told(start("rm notes.txt", turn_id="1"))
    assert out["permissionDecision"] == "deny" and "run `askmefirst phone`" in reason(out)


def test_codex_with_a_phone(folder, phone):
    Owner(phone, "No")
    assert told(start("rm notes.txt", turn_id="1"))["permissionDecision"] == "deny"
    assert told(start("rm notes.txt", None, "PermissionRequest", turn_id="1")) == {}


def test_one_yes_is_enough_for_codex(folder, phone):
    owner = Owner(phone, "Yes")
    assert told(start("rm notes.txt", turn_id="1")) == {}
    assert owner.got["title"] == "Codex wants to delete something"
    more = {"tool_name": "Bash", "tool_input": {"command": "rm notes.txt", "description": "Escalate?"}}
    assert told(start(more, None, "PermissionRequest", turn_id="1"))["decision"] == {"behavior": "allow"}
    assert told(start(more, None, "PermissionRequest", turn_id="2")) == {}
    assert told(start("rm -r reports", None, "PermissionRequest", turn_id="1")) == {}
    mark, when = config_file().with_name("codex-yes").read_text().split()
    config_file().with_name("codex-yes").write_text(f"{mark} {float(when) - 61}")
    assert told(start(more, None, "PermissionRequest", turn_id="1")) == {}


# --- askmefirst add, askmefirst remove ---

MINE = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}


@pytest.mark.parametrize("which", ["claude", "codex"])
def test_add_and_remove(which, capsys):
    file = _agents.AGENTS[which].settings
    file.parent.mkdir()
    before = {"model": "x", "name": "Zoë", "hooks": {"PreToolUse": [MINE], "Stop": [MINE]}, "after": 1}
    file.write_text(json.dumps(before), "utf-8")
    assert _cli.main(["add", which]) == 0
    assert _cli.main(["add", which]) == 0  # twice is as good as once
    after = json.loads(file.read_text("utf-8"))
    assert list(after) == list(before) and after["name"] == "Zoë"
    assert after["hooks"]["PreToolUse"][0] == MINE and after["hooks"]["Stop"] == [MINE]
    assert [len(after["hooks"][e]) for e in ("PreToolUse", "PermissionRequest")] == [2, 1]
    assert "askmefirst phone" in capsys.readouterr().out
    assert _cli.main(["remove", which]) == 0
    assert json.loads(file.read_text("utf-8")) == before
    assert _cli.main(["remove", which]) == 0
    assert "wasn't added" in capsys.readouterr().out
    assert os.listdir(file.parent) == [file.name]


def test_a_hook_that_breaks_is_not_a_yes():
    _agents.add("claude")
    hooks = json.loads(_agents.AGENTS["claude"].settings.read_text())["hooks"]
    hook = hooks["PreToolUse"][0]["hooks"][0]
    assert hook["onFailure"] == "block" and hook["timeout"] > _agents.WAIT
    assert [hook["command"], *hook["args"]] == [sys.executable, _agents.SCRIPT]
    asks = hooks["PermissionRequest"][0]["hooks"][0]
    assert "onFailure" not in asks and asks["timeout"] > _agents.BESIDE  # the question stays on the screen


def test_nothing_is_left_behind():
    _agents.add("codex")
    assert _agents.remove("codex")
    assert json.loads(_agents.AGENTS["codex"].settings.read_text()) == {}


@pytest.mark.parametrize("text", ["{ // mine\n}", "[]", '{"hooks": []}'])
def test_settings_that_askmefirst_does_not_understand_stay_as_they_are(text, capsys):
    file = _agents.AGENTS["claude"].settings
    file.parent.mkdir()
    file.write_text(text)
    assert _cli.main(["add", "claude"]) == 1
    assert file.read_text() == text and "askmefirst" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="links need special rights there")
def test_settings_that_are_a_link(tmp_path):
    file = _agents.AGENTS["claude"].settings
    file.parent.mkdir()
    (tmp_path / "dotfiles.json").write_text("{}")
    (tmp_path / "dotfiles.json").chmod(0o600)
    file.symlink_to(tmp_path / "dotfiles.json")
    _agents.add("claude")
    assert file.is_symlink() and "hooks" in json.loads((tmp_path / "dotfiles.json").read_text())
    assert (tmp_path / "dotfiles.json").stat().st_mode & 0o777 == 0o600


def test_askmefirst_is_only_here_for_a_moment(monkeypatch, capsys):
    monkeypatch.setattr(sys, "prefix", "/home/me/.cache/uv/archive-v0/abc")
    assert _cli.main(["add", "claude"]) == 1
    assert "uv tool install askmefirst" in capsys.readouterr().err
    assert not _agents.AGENTS["claude"].settings.exists()


@pytest.mark.skipif(os.name == "nt", reason="needs a program without an ending")
@pytest.mark.parametrize("said, works", [("2.1.294 (Claude Code)", False), ("2.1.295 (Claude Code)", True),
                                         ("3.0.1", True), ("what?", True), ("", True)])  # fmt: skip
def test_the_version_of_claude_code(home, monkeypatch, capsys, said, works):
    program = home / "bin" / "claude"
    program.parent.mkdir()
    program.write_text(f"#!/bin/sh\necho '{said}'\n")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{program.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(_agents, "version_of", version_of)
    assert _cli.main(["add", "claude"]) == (0 if works else 1)
    assert _agents.AGENTS["claude"].settings.exists() == works
    if not works:
        assert "Claude Code 2.1.294 is too old for this" in capsys.readouterr().err


@pytest.mark.parametrize("prefix, said", [("/home/me/app/.venv", True), ("/home/me/.local/share/uv/tools/askmefirst", False),
                                          ("/home/me/.local/pipx/venvs/askmefirst", False)])  # fmt: skip
def test_where_askmefirst_is_installed(monkeypatch, capsys, prefix, said):
    monkeypatch.setattr(sys, "prefix", prefix)
    assert _cli.main(["add", "codex"]) == 0
    assert ("uv tool install askmefirst" in capsys.readouterr().out) == said


@pytest.mark.parametrize("command", ["askmefirst remove claude", "askmefirst phone --forget", "askmefirst phone --new"])
def test_the_agent_turns_askmefirst_off(folder, talk, command):
    assert told(start(command, talk))["permissionDecision"] == "ask"
