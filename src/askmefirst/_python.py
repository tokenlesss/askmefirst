"""What Python code does, by reading it.

Inside a coding agent such as Claude Code, askmefirst can't watch the code while it runs, only read the
command that starts it. In your own program it's watched instead, see _scripts.py.
"""

from __future__ import annotations

import ast
import os
import re
import warnings
from collections.abc import Iterator

from . import _files, _web
from ._inline import TEMPORARY
from ._sql import sql_step
from ._step import Step

RUNS = {
    "subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.check_output",
    "subprocess.Popen", "subprocess.getoutput", "subprocess.getstatusoutput", "os.system", "os.popen",
    "asyncio.create_subprocess_shell", "pexpect.spawn", "pexpect.run",
}  # fmt: skip
DELETES = {"os.remove", "os.unlink", "shutil.rmtree", "send2trash.send2trash", "send2trash"}
SAME = {  # calls that give back the file they get
    "str", "os.fspath", "os.path.abspath", "os.path.realpath", "os.path.normpath", "sorted", "list", "set",
    "reversed", "iter", "tuple",
}  # fmt: skip
PATHS = {"pathlib.Path", "Path", "pathlib.PurePath", "pathlib.PosixPath", "os.path.join"}
# What code does when it uses this package, and calls a method with this name.
DOES = [
    ("send", "sends email",
     r"smtplib|aiosmtplib|yagmail|sendgrid|resend|postmarker|mailjet_rest|django\.core\.mail",
     r"sendmail|send_message|send_mail|send_mass_mail|send"),
    ("send", "sends email", r"boto3|aioboto3", r"send_(raw_|templated_|bulk_)?\w*email"),
    ("send", "sends text messages or calls people", r"twilio|vonage|plivo",
     r"(messages|calls)\.create|send_message"),
    ("send", "posts in Slack", r"slack_sdk|slack_bolt|slack", r"chat_\w*[pP]ost\w+|send"),
    ("send", "sends Telegram messages", r"telegram|telebot|aiogram|telethon", r"send_\w+"),
    ("send", "posts in Discord", r"discord|discord_webhook", r"send|execute"),
    ("pay", "moves money", r"stripe",
     r"(charges|refunds|payouts|transfers|topups|Charge|Refund|Payout|Transfer|Topup)\.create"
     r"|(payment_intents|PaymentIntent)\.(create|confirm|capture)"),
    ("pay", "trades or withdraws money", r"ccxt|alpaca|alpaca_trade_api|binance|robin_stocks|ib_insync",
     r"create_\w*order\w*|submit_order|place_?[oO]rder|withdraw|order_\w+"),
    ("pay", "sends crypto", r"web3|solana|eth_account|bitcoinlib", r"send_\w*transaction|transact"),
    ("publish", "posts on X", r"tweepy", r"create_tweet|update_status\w*"),
    ("publish", "posts on Reddit", r"praw|asyncpraw", r"submit\w*|reply"),
    ("publish", "publishes on GitHub", r"github", r"create_\w*release\w*"),
    ("delete", "deletes things in AWS", r"boto3|aioboto3",
     r"delete_\w+|terminate_instances|(objects|object_versions)\.(all|filter)\.delete"),
    ("delete", "deletes a database or what's in it", r"pymongo|motor|redis",
     r"drop|drop_database|drop_collection|flushall|flushdb"),
    ("delete", "drops tables", r"sqlalchemy|flask_sqlalchemy", r"drop_all"),
    ("delete", "deletes things in Google Cloud", r"google\.cloud", r"delete_\w+|delete"),
]  # fmt: skip
WEB = {"requests", "httpx", "urllib3", "aiohttp"}


def read(text: str, folder: str = "") -> tuple[list[str | None], list[list[str] | str], list[Step], bool]:
    """The files that this code deletes (None: some), the commands it runs, its other risky steps with
    `{name}` for the name of the code, and whether it could be read at all."""
    try:
        with warnings.catch_warnings():  # such as an invalid escape in the agent's code
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return [], [], [], False
    return Reader(tree, folder).read()


def with_nearby(path: str, text: str) -> list[tuple[str, str]]:
    """The folder and text of a script, and of the new files next to it that it imports."""
    found, seen, todo = [(os.path.dirname(path), text)], {path}, [(path, text)]
    while todo and len(seen) < 30:
        at, text = todo.pop()
        for dots, name in re.findall(r"^[ \t]*(?:from[ \t]+(\.*)|import[ \t]+)([\w.]+)", text, re.M):
            base = os.path.join(os.path.dirname(at), *[".."] * (len(dots) - 1), *name.split("."))
            for p in (os.path.normpath(base) + ".py", os.path.join(os.path.normpath(base), "__init__.py")):
                if p not in seen and _files.is_new(p):
                    seen.add(p)
                    more = _files.text_of(p)
                    found.append((os.path.dirname(p), more))
                    todo.append((p, more))
    return found


class Reader:
    def __init__(self, tree: ast.Module, folder: str) -> None:
        self.folder, self.calls = folder, []
        self.modules: dict[str, str] = {}  # the name in this code -> what was imported
        self.given: dict[str, list[ast.expr]] = {}
        self.items: dict[str, list[ast.expr]] = {}  # loop variables -> what the loop goes through
        self.known: dict[str, list[str | None]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    self.modules[a.asname or a.name.split(".")[0]] = (
                        a.name if a.asname else a.name.split(".")[0]
                    )
            elif isinstance(node, ast.ImportFrom):
                for a in node.names:
                    self.modules[a.asname or a.name] = f"{node.module or ''}.{a.name}"
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    self.note(self.given, target, node.value)
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
                self.note(self.given, node.target, node.value)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                self.note(self.items, node.target, node.iter)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    self.note(self.given, item.optional_vars, item.context_expr)
            elif isinstance(node, ast.Call):
                self.calls.append(node)

    @staticmethod
    def note(where: dict[str, list[ast.expr]], target: ast.expr | None, value: ast.expr | None) -> None:
        if isinstance(target, ast.Name) and value is not None:
            where.setdefault(target.id, []).append(value)

    def read(self) -> tuple[list[str | None], list[list[str] | str], list[Step], bool]:
        files: list[str | None] = []
        commands: list[list[str] | str] = []
        steps: list[Step] = []
        for call in self.calls:
            name = self.name(call.func)
            first = call.args[0] if call.args else next(iter(k.value for k in call.keywords), None)
            if name in DELETES and first is not None:
                files += self.names(first)
            elif name.endswith(".unlink") and isinstance(call.func, ast.Attribute):
                found = self.names(call.func.value)
                if found != [None] or "pathlib" in " ".join(self.modules.values()):  # XML has one too
                    files += found
            elif name in RUNS and first is not None:
                commands += self.command(first)
            elif name == "asyncio.create_subprocess_exec":
                commands.append([self.word(a) for a in call.args])
            else:
                steps += self.other(name, call)
        return [f for f in files if f != ""], commands, steps, True

    def name(self, node: ast.expr) -> str:
        """`sh.rmtree` -> 'shutil.rmtree', after `import shutil as sh`."""
        parts: list[str] = []
        while True:
            if isinstance(node, ast.Attribute):
                parts.append(node.attr)
                node = node.value
            elif isinstance(node, ast.Call):
                node = node.func
            else:
                break
        parts.append(self.modules.get(node.id, node.id) if isinstance(node, ast.Name) else "")
        return ".".join(reversed(parts))

    def other(self, name: str, call: ast.Call) -> Iterator[Step]:
        modules, verb = " ".join(self.modules.values()), name.rpartition(".")[2]
        if verb in ("execute", "executescript", "executemany", "sql", "text") and call.args:
            for sql in self.names(call.args[0]):
                if sql and (step := sql_step(sql)):
                    yield step
        if verb in ("exec_command", "sendline") and call.args:
            for line in self.names(call.args[0]):
                if re.search(r"(?:^|[;&|(\s])(?:rm|rmdir|unlink|shred)\s", line or ""):
                    yield Step("delete", "Run {name}, which runs a delete command on another computer")
        if verb in ("get", "post", "put", "patch", "delete", "request") and self.uses(WEB):
            at = 1 if verb == "request" else 0
            method = (self.names(call.args[0]) or [None])[0] if at and call.args else verb
            for url in self.names(call.args[at]) if len(call.args) > at else []:
                url = re.sub(r"\{\w*\}", "x", url or "")
                if url.startswith("http") and (step := _web.web_step(method or "", url, {})):
                    host = re.sub(r"https?://([^/:]+).*", r"\1", url)
                    what = {"delete": "deletes something at", "pay": "moves money through"}.get(
                        step.kind, "uses"
                    )
                    yield Step(step.kind, f"Run {{name}}, which {what} {host}")
        for kind, words, package, method_name in DOES:
            if re.search(rf"(?:^|\s)(?:{package})\b", modules) and re.search(rf"\.(?:{method_name})$", name):
                yield Step(kind, f"Run {{name}}, which {words}")
                break

    def uses(self, packages: set[str]) -> bool:
        return any(m.split(".")[0] in packages for m in self.modules.values())

    # --- which file or text an expression stands for ---

    def names(self, node: ast.expr, level: int = 0) -> list[str | None]:
        """The names, "" for a temporary file, or None when it can't be told."""
        if level > 12:
            return [None]
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return [n for e in node.elts for n in self.names(e, level + 1)][:200]
        if isinstance(node, ast.Name):
            return self.of_variable(node.id, level)
        if isinstance(node, ast.IfExp):
            return self.names(node.body, level + 1) + self.names(node.orelse, level + 1)
        if isinstance(node, ast.Call):
            called = self.name(node.func)
            if called in SAME and node.args:
                return self.names(node.args[0], level + 1)
            if called in ("glob.glob", "glob.iglob") and node.args:
                return self.fitting(self.names(node.args[0], level + 1))
            if isinstance(node.func, ast.Attribute) and node.func.attr in ("glob", "rglob", "iterdir"):
                part = self.names(node.args[0], level + 1)[0] if node.args else "*"
                if node.func.attr == "rglob" and part:
                    part = f"**/{part}"
                inside = self.names(node.func.value, level + 1)
                return self.fitting([os.path.join(f, part) if f and part else f for f in inside])
        return [self.one(node, level + 1)]

    def of_variable(self, name: str, level: int) -> list[str | None]:
        if name == "__file__":
            return [os.path.join(self.folder, "x.py")] if self.folder else [None]
        if name not in self.known:
            self.known[name] = [None]  # in case it stands for itself
            values, items = self.given.get(name, []), self.items.get(name, [])
            if len(values) + len(items) == 1:
                found = self.names((values or items)[0], level + 1)
                lists = (ast.List, ast.Tuple, ast.Set, ast.Name, ast.Call)
                self.known[name] = found if values or isinstance(items[0], lists) else [None]
            elif TEMPORARY.search(name):
                self.known[name] = [""]
        return self.known[name]

    @staticmethod
    def fitting(patterns: list[str | None]) -> list[str | None]:
        out: list[str | None] = []
        for p in patterns:
            if not p:
                out.append(p)
            else:
                out += found if (found := _files.matches(os.path.abspath(p))) is not None else [None]
        return out[:2000]

    def one(self, node: ast.expr, level: int) -> str | None:
        if isinstance(node, ast.Constant):
            return node.value if isinstance(node.value, str) else str(node.value)
        if isinstance(node, ast.JoinedStr):
            return self.join(
                [
                    self.single(p.value if isinstance(p, ast.FormattedValue) else p, level)
                    for p in node.values
                ],
                "".join,
            )
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
            both = [self.single(node.left, level), self.single(node.right, level)]
            return self.join(both, "".join if isinstance(node.op, ast.Add) else lambda p: os.path.join(*p))
        if isinstance(node, ast.Call):
            called = self.name(node.func)
            if called.startswith("tempfile."):
                return ""
            if called in PATHS and node.args:
                return self.join([self.single(a, level) for a in node.args], lambda p: os.path.join(*p))
            if called in ("os.getcwd", "pathlib.Path.cwd", "Path.cwd"):
                return os.getcwd()
            if called in ("pathlib.Path.home", "Path.home"):
                return os.path.expanduser("~")
            if called == "os.path.expanduser" and node.args:
                return os.path.expanduser(self.single(node.args[0], level) or "") or None
            if called == "os.path.dirname" and node.args:
                return self.parent(self.single(node.args[0], level))
            if isinstance(node.func, ast.Attribute):
                here = node.func.value
                if node.func.attr in ("resolve", "absolute", "expanduser", "as_posix", "strip"):
                    return (n := self.single(here, level)) and os.path.expanduser(n)
                if node.func.attr in ("joinpath", "with_name") and node.args:
                    start = self.single(here, level)
                    if node.func.attr == "with_name":
                        start = self.parent(start)
                    return self.join(
                        [start, *(self.single(a, level) for a in node.args)], lambda p: os.path.join(*p)
                    )
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            return self.parent(self.single(node.value, level))
        return "" if TEMPORARY.search(ast.unparse(node)[:300]) else None

    def single(self, node: ast.expr, level: int) -> str | None:
        found = self.names(node, level + 1)
        return found[0] if len(found) == 1 else None

    @staticmethod
    def parent(path: str | None) -> str | None:
        return path and os.path.dirname(path)

    @staticmethod
    def join(parts: list[str | None], how) -> str | None:  # type: ignore[no-untyped-def]
        """Together with a temporary folder, everything is temporary."""
        return "" if "" in parts[:1] else None if None in parts else how([str(p) for p in parts])

    # --- commands ---

    def command(self, node: ast.expr) -> list[list[str] | str]:
        if isinstance(node, ast.Name) and len(values := self.given.get(node.id, [])) == 1:
            node = values[0]
        if isinstance(node, (ast.List, ast.Tuple)):
            return [[self.word(e) for e in node.elts]] if node.elts else []
        return [self.word(node)]

    def word(self, node: ast.expr) -> str:
        """The text, with `$name` for the parts that only the running code knows."""
        if isinstance(node, ast.JoinedStr):
            return "".join(
                self.word(p.value if isinstance(p, ast.FormattedValue) else p) for p in node.values
            )
        found = self.single(node, 0)
        if found is not None:
            return found or "/tmp/x"
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self.word(node.left) + self.word(node.right)
        return "$" + (re.sub(r"\W+", "_", ast.unparse(node)).strip("_")[:40] or "x")
