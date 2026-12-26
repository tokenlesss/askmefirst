"""The `askmefirst` command."""

from __future__ import annotations

import argparse
import os
import re
import runpy
import sys

from . import __version__, _agents, _core, _files, _usage
from ._channels import (
    SERVER,
    Phone,
    PhoneError,
    ask_everywhere,
    at_terminal,
    config_file,
    say,
    try_phone,
)
from ._qr import draw
from ._shell import command_step
from ._step import NotApproved, Step

TEST = 120
"""Seconds to wait for a tap on the test question."""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="askmefirst",
        description="Your agent asks you before it sends, deletes, pays or publishes anything.",
    )
    parser.add_argument("--version", action="version", version=f"askmefirst {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")
    phone = sub.add_parser("phone", help="get the questions on your phone (free, no account)")
    phone.add_argument("--server", default=SERVER, help="your own ntfy server")
    phone.add_argument("--token", default="", help="access token, if your server needs one")
    phone.add_argument("--new", action="store_true", help="make a new private topic")
    phone.add_argument("--forget", action="store_true", help="stop using the phone")
    phone.add_argument("--no-test", action="store_true", help="don't send a test question")
    run = sub.add_parser("run", help="run a Python program with askmefirst on, without changing it")
    run.add_argument("program", help="for example my_agent.py")
    run.add_argument("args", nargs=argparse.REMAINDER, help="arguments for the program")
    add = sub.add_parser("add", help="make Claude Code or Codex ask you before risky steps")
    add.add_argument("agent", choices=_agents.AGENTS)
    remove = sub.add_parser("remove", help="undo that")
    remove.add_argument("agent", choices=_agents.AGENTS)
    ask = sub.add_parser("ask", help="ask a question; exit code 0 for yes, 1 for no")
    ask.add_argument("question")
    ask.add_argument("--wait", type=float, default=300, help="seconds to wait (default 300)")
    check = sub.add_parser("check", help="show what askmefirst would ask about a shell command")
    check.add_argument("shell_command")
    usage = sub.add_parser("usage", help="see or change whether usage is counted (off unless you turn it on)")
    usage.add_argument("change", nargs="*", metavar="on|off")
    a = parser.parse_args(argv)
    if a.command == "usage":
        return _usage.command(a.change)
    try:
        do = {"phone": set_up, "run": run_program, "add": add_agent, "remove": remove_agent}
        return {**do, "ask": ask_question, "check": explain}[a.command](a)
    except (PhoneError, _agents.SetupError, ValueError) as e:
        say(f"askmefirst  {e}")
        return 1
    except KeyboardInterrupt:
        if a.command == "run":
            raise  # it's for the program
        say("")
        return 130


def set_up(a: argparse.Namespace) -> int:
    if a.forget:
        config_file().unlink(missing_ok=True)
        print("Forgotten. Questions will only appear in the terminal.")
        print("You can take the subscription out of the ntfy app too.")
        return 0
    phone = None if a.new or a.server != SERVER or a.token else Phone.load(None)
    if phone is None:
        phone = Phone.new(a.server, a.token)
        phone = Phone.parse(phone.link, a.token)
        phone.save()
    topic = phone.topic
    print(f"""
1. Install the free ntfy app on your phone (App Store, Google Play or F-Droid). No account needed.
2. In the app, add a subscription{"" if phone.server == SERVER else f" on the server {phone.server}"} named:

     {topic}

   Or scan this to use your phone's browser instead of the app. Allow notifications there and keep
   the page open. You don't have to sign up, and the page is empty until step 3.
""")
    print(draw(phone.link))
    print(f"""   {phone.link}

Keep that name private. It works like a password: anyone who has it can read the questions
and answer them. The text of each question passes through {phone.server}.
""")
    if a.no_test or not at_terminal():
        return 0
    try:
        input("3. Press Enter when that's done, and I'll send a test question. ")
    except (EOFError, KeyboardInterrupt):
        print()
        return 0
    reply = try_phone(phone, TEST)
    if not reply:
        print("No tap arrived in 2 minutes. Check the name in the app, then run this again.")
        return 1
    print("It works." if reply.yes else "It works. That was a no, and a no stops the step.")
    print("askmefirst.on() will now ask on your phone too.")
    return 0


def run_program(a: argparse.Namespace) -> int:
    if not os.path.isfile(a.program):
        raise ValueError(f"there is no file called {a.program} here")
    sys.argv = [a.program, *a.args]
    sys.path.insert(0, os.path.dirname(os.path.abspath(a.program)))
    _core.on()
    _usage.count({"run_command": 1})
    try:
        runpy.run_path(a.program, run_name="__main__")
    except NotApproved as e:
        say(f"askmefirst  {a.program} stopped. {str(e).split(' Don', 1)[0]}")
        return 1
    return 0


def add_agent(a: argparse.Namespace) -> int:
    phone = Phone.load(None)
    agent = _agents.add(a.agent)
    print(f"{agent.name} now asks you before it deletes, sends, pays or publishes, in every project.\n")
    if a.agent == "claude":
        print("You get the question in Claude Code" + (" and on your phone." if phone else "."))
        if not phone:
            print("To get it on your phone as well, run: askmefirst phone")
    else:
        print("One thing is left to do. Open Codex, type /hooks, and trust the hooks from askmefirst.")
        print("Codex skips them until you do. If it doesn't know /hooks, update Codex first.\n")
        print(
            "You get the question on your phone."
            if phone
            else "Codex can't show the question itself. Until you set up your phone with\n"
            "`askmefirst phone`, these steps are refused."
        )
    print(f"\nIf {agent.name} is open now, start it again.")
    print(f"To undo this: askmefirst remove {a.agent}. Do that before you uninstall askmefirst.")
    if sys.prefix != sys.base_prefix and not re.search(r"[/\\](uv[/\\]+tools|pipx)[/\\]", sys.prefix):
        then = "Claude Code can't run any command" if a.agent == "claude" else "it stops working"
        print(f"\nIt uses the askmefirst in {_files.short(sys.prefix)}. If you delete that folder, {then}.")
        print("To keep it apart from your projects: uv tool install askmefirst, and then do this again.\n")
    print(f"Changed: {_files.short(agent.settings)}")
    return 0


def remove_agent(a: argparse.Namespace) -> int:
    name = _agents.AGENTS[a.agent].name
    print(f"{name} no longer asks." if _agents.remove(a.agent) else f"askmefirst wasn't added to {name}.")
    return 0


def ask_question(a: argparse.Namespace) -> int:
    reply = ask_everywhere(Step("ask", a.question), Phone.load(None), a.wait)
    return 0 if reply.yes else 1


def explain(a: argparse.Namespace) -> int:
    _files.began = 0  # look into scripts as if the agent had just written them
    _files.quiet = ""
    step = command_step(a.shell_command)
    if step:
        print(f"askmefirst would ask: {step.what}")
    else:
        print(f"askmefirst wouldn't ask about this{f', because {_files.quiet}' if _files.quiet else ''}.")
    if re.search(r"\b(python|pytest)[\d.]*\s+(?!-c)", a.shell_command):
        print("It also watches the Python code that your agent wrote while that runs.")
    return 0
