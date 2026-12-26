"""What code in other languages does, as in `node -e "..."` or a Ruby script that the agent wrote.

The code is only read, not watched while it runs. Python code is watched, see _scripts.py.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Callable
from urllib.parse import urlsplit

from . import _files, _web
from ._sql import sql_step
from ._step import Step, clean

asked: dict[str, tuple[float, list[str] | None]] = {}
"""Python code that the owner was asked about before it ran, "" for code that came in as input: when,
and which files it deletes (None: some). The code itself is watched as well, and mustn't lead to the
same question again."""

NAME = r"""(?:r|b|f)?(["'`])(?P<name>(?:(?!\1).)*)\1"""
CALLS = {
    "python": r"os\.(?:remove|unlink|removedirs)|shutil\.rmtree|rmtree|send2trash",
    "node": r"(?:rm|unlink|rmdir)(?:Sync)?|rimraf(?:\.sync)?|Deno\.remove(?:Sync)?",
    "ruby": r"FileUtils\.rm\w*|File\.(?:delete|unlink)|Dir\.delete",
    "perl": r"unlink|rmtree|remove_tree",
    "php": r"unlink",
}
FLAGS = {
    "python": ("-c",),
    "node": ("-e", "--eval", "-p", "-pe", "--print", "eval"),
    "ruby": ("-e",),
    "perl": ("-e", "-E", "-ne", "-pe", "-le"),
    "php": ("-r",),
}
LANGUAGES = {
    **dict.fromkeys(("node", "nodejs", "deno", "bun", "tsx", "ts-node"), "node"),
    **dict.fromkeys(("python", "pypy", "py"), "python"),
    "ruby": "ruby",
    "perl": "perl",
    "php": "php",
}


def language(program: str) -> str:
    return LANGUAGES.get(re.sub(r"[\d.]+$", "", program), "")


def code(kind: str, args: list[str], typed: str) -> str:
    """The code these arguments ask to run, or "" when it's in a file."""
    for i, a in enumerate(args):
        if a in FLAGS[kind]:
            return args[i + 1] if i + 1 < len(args) else ""
        if kind == "python" and (m := re.fullmatch(r"-[A-Za-z]*c(.*)", a, re.S)) and not a.startswith("--"):
            return m[1] or "".join(args[i + 1 : i + 2])
        if a == "-":
            return typed
        if not a.startswith("-"):
            return ""
    return typed


def script(args: list[str]) -> str:
    """The file that these arguments ask to run."""
    names = [a for a in args if not a.startswith("-")]
    if names[:1] == ["run"]:  # deno and bun
        del names[0]
    return names[0] if names else ""


def deletes(kind: str, text: str, folder: str = "") -> list[str | None]:
    """The names of the files this code deletes. None stands for one it works out by itself.

    folder: where the script is, if it's in a file.
    """
    start, end = r"(?<![\w$])", r"\s*\(\s*"
    if kind in ("ruby", "perl"):  # brackets are optional
        start, end = r"(?<![\w$'\"])", r"(?:\s*\(\s*|\s*(?=[$@\w\[<'\"]))"
    names = Names(kind, text, folder)
    found: list[str | None] = []
    for m in re.finditer(f"{start}(?:{CALLS[kind]}){end}", text):
        marks = "," if m[0].rstrip().endswith("(") else ",;\n"
        what = cut(text, m.end(), marks)[0]
        if what:
            found += names.all_in(what)
    if kind == "python":
        for m in re.finditer(rf"(?:Path\(\s*{NAME}\s*\)|(?P<other>[\w\])]+))\.(?:unlink|rmdir)\(", text):
            found.append(m["name"] if m["other"] is None else None)
    return found


def cut(text: str, at: int, marks: str) -> list[str]:
    """The pieces of code from here up to a closing bracket, cut at these marks. Marks inside quotes
    and brackets don't count."""
    out, depth, quote, start, i = [], 0, "", at, at
    while i < min(len(text), at + 500):
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = ""
        elif c in "\"'`":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            if not depth:
                break
            depth -= 1
        elif not depth and c in marks:
            out.append(text[start:i].strip())
            start = i + 1
        i += 1
    return [*out, text[start:i].strip()]


TEMPORARY = re.compile(
    r"mkdtemp|mktmpdir|makeTempDir|tempnam|sys_get_temp_dir|Tempfile|File::Temp"
    r"|(?<![A-Za-z])(tmp|temp)(?![a-z])|[a-z](Tmp|Temp)(?![a-z])"
)
BESIDE = re.compile(  # the folder of the script
    r"__dirname|import\.meta\.dirname|__dir__|__DIR__|(File\.)?dirname\(__FILE__\)"
    r"|(path\.)?dirname\((url\.)?fileURLToPath\(import\.meta\.url\)\)"
)
HERE = re.compile(r"process\.cwd\(\)|Deno\.cwd\(\)|Dir\.pwd|getcwd\(\)")
JOIN = re.compile(r"(?:(?:path|posix|File)\.)?(?:join|resolve|expand_path)\((.*)\)", re.S)
INSIDE = {  # what is filled in between quotes
    "node": ("`", r"\$\{([^{}]*)\}"),
    "ruby": ('"', r"#\{([^{}]*)\}"),
    "php": ('"', r"\{?(\$\w+)\}?"),
    "perl": ('"', r"(\$\w+)"),
}


class Names:
    """Works out which file an expression stands for, as far as the text around it tells."""

    def __init__(self, kind: str, text: str, folder: str = "") -> None:
        self.kind, self.text, self.folder = kind, text, folder
        self.known: dict[str, str | None] = {}

    def all_in(self, code: str) -> list[str | None]:
        """One name, or those in a list. Temporary files are left out."""
        items = cut(code, 1, ",") if code[:1] == "[" else [code]
        return [n for i in items if i and (n := self.of(i)) != ""]

    def of(self, code: str, level: int = 0) -> str | None:
        """The name, "" for a temporary file, or None when it can't be told."""
        if code not in self.known and len(self.known) < 200 and level < 8:
            self.known[code] = None  # in case it stands for itself
            self.known[code] = self._of(code, level + 1)
        return self.known.get(code)

    def _of(self, code: str, level: int) -> str | None:
        if m := re.fullmatch(NAME, code, re.S):
            quote, inside = INSIDE.get(self.kind, ("", ""))
            if m[1] != quote:
                return None if self.kind == "python" and "{" in m["name"] else m["name"]
            parts = [self.of(p, level) for p in re.findall(inside, m["name"])]
            if None in parts:
                return None
            filled = iter(parts)
            return "" if "" in parts else re.sub(inside, lambda _: str(next(filled)), m["name"])
        if BESIDE.fullmatch(code):
            return self.folder or None
        if HERE.fullmatch(code):
            return "."
        if m := re.fullmatch(r"new URL\((.*),\s*import\.meta\.url\)", code, re.S):
            code = f"path.join(__dirname, {m[1]})"
        if m := JOIN.fullmatch(code):
            return self._together([self.of(c, level) for c in cut(m[1], 0, ",") if c], os.path.join)
        if TEMPORARY.search(code):
            return ""
        if len(parts := cut(code, 0, "." if self.kind in ("php", "perl") else "+")) > 1:
            return self._together([self.of(p, level) for p in parts], lambda *p: "".join(p))
        if not re.fullmatch(r"[$@]?\w+", code):
            return None
        given = list(re.finditer(rf"(?<![\w$@.]){re.escape(code)}\s*(?::\s*\w+\s*)?=(?![=>~])\s*", self.text))
        return self.of(cut(self.text, given[0].end(), ",;\n")[0], level) if len(given) == 1 else None

    @staticmethod
    def _together(parts: list[str | None], how: Callable[..., str]) -> str | None:
        if not parts or None in parts:
            return None
        return "" if "" in parts else how(*parts)


# What a script does when it mentions this package, and calls this.
DOES = [
    ("send", "sends email", r"""["'](nodemailer|@sendgrid/mail|sendgrid-ruby)""",
     r"\.sendMail\(|\.send(Multiple)?\("),
    ("send", "sends email", r"""["']resend["']""", r"\.(emails|batch|broadcasts)\.send\("),
    ("send", "sends email", r"""["'](postmark|mailgun)""", r"\.send\w*Email\w*\(|\.messages\.create\("),
    ("send", "sends email", r"""["'](@aws-sdk/client-ses|aws-sdk)""",
     r"Send\w*EmailCommand\(|\.send_?[eE]mail\("),
    ("send", "sends email", r"PHPMailer|Swift_Message|Symfony.Component.Mailer", r"->send\("),
    ("send", "sends email", r"""Net::SMTP|["'](mail|pony)["']""", r"\.send_message|\.deliver!?|Pony\.mail"),
    ("send", "sends email", r"<\?php", r"(?<![\w>:$])(?<!function )mail\("),
    ("send", "sends text messages or calls people", r"""["']twilio|Twilio.Rest""",
     r"\b(messages|calls)\s*(\.|->)create\(?"),
    ("send", "posts in Slack", r"""["'](@slack/|slack)""", r"chat[._]postMessage|[wW]ebhook\.send\("),
    ("send", "posts in Discord", r"""["'](discord(\.js|rb)|@discordjs/)""", r"\.send(_message)?\(|\.reply\("),
    ("send", "sends Telegram messages", r"""["'](telegra[mf]|node-telegram|grammy)""",
     r"\.sendMessage\(|send_message"),
    ("pay", "moves money", r"""["']stripe|Stripe\\|StripeClient""",
     r"(charges|refunds|payouts|transfers|topups)\s*(\.|->)create\("
     r"|payment_?[iI]ntents\s*(\.|->)(create|confirm|capture)\(|(Charge|Refund|Payout|Transfer)(\.|::)create"),
    ("pay", "trades or withdraws money", r"""["']ccxt|ccxt\\""", r"\bcreate_?\w*[oO]rder\w*\(|\bwithdraw\("),
    ("pay", "sends crypto", r"""["'](ethers|viem|web3|@solana/)""",
     r"\.(send(And\w+|Raw|Signed)?Transaction|writeContract|sendUserOperation)\("),
    ("delete", "deletes everything in a table or a database", "",
     r"\.(deleteMany|delete_all|destroy_all)\(\s*(\{\s*\})?\s*\)|\.(delete|destroy)_all\b|\.dropDatabase\("
     r"|\.flush(all|db|All|Db)\("),
    ("publish", "publishes on GitHub", r"""["'](@octokit/|octokit)""", r"\.createRelease\(|create_release"),
    ("publish", "posts on X", r"""["'](twitter|x_api)""", r"\.tweet\(|update_with_media|\.createTweet\("),
]  # fmt: skip
COMMENTS = {
    "node": r"(?<![:\\\w\"'`])//[^\n]*|/\*.*?\*/",
    "php": r"(?<![:\\\w\"'])//[^\n]*|/\*.*?\*/|^[ \t]*#[^\n]*",
    "ruby": r"^[ \t]*#[^\n]*",
    "perl": r"^[ \t]*#[^\n]*|^=[a-z].*?(?:^=cut\b|\Z)|^__(END|DATA)__.*",
}
SQL = re.compile(
    r"""(["'`])\s*((?:DROP\s+(?:TABLE|DATABASE|SCHEMA)|TRUNCATE\s+TABLE|DELETE\s+FROM|(?-i:TRUNCATE))\b"""
    r"""[^"'`]*)\1""",
    re.I,
)
NAMED_LATER = re.compile(r"\b(exists|from|table|database|schema|truncate)\W*$|[#$]\{|\{\$", re.I)
DELETE_REQUEST = re.compile(r"""method:\s*["']DELETE["']|\.delete\(\s*["'`]https://|HTTP::Delete""")
POSTS = re.compile(r"[\"']POST[\"']|\.post\(|CURLOPT_POST|HTTP::Post|HTTP\.post|->post\(")
RUNS = re.compile(
    r"(?<![\w$])(?:exec|execSync|execaCommand|execaCommandSync|spawn|spawnSync|execFile|execFileSync|execa|system"
    r"|shell_exec|passthru|popen|capture2e?|capture3|Bun\.spawn|Bun\.spawnSync)\s*\(?\s*\[?\s*"
    rf"{NAME}(?P<rest>(?:[\s,\[]+(?:\"[^\"\n]*\"|'[^'\n]*'))*)"
)
QUOTED = re.compile(r"""\"([^\"\n]*)\"|'([^'\n]*)'""")
SHELL = {  # code for the shell between backticks
    "node": r"(?:\$|Bun\.\$)`([^`]+)`",
    "ruby": r"`([^`]+)`|%x[({\[]([^)}\]]+)",
    "perl": r"`([^`]+)`|qx[({\[]([^)}\]]+)",
}


def without_comments(kind: str, text: str) -> str:
    return re.sub(COMMENTS[kind], " ", text, flags=re.S | re.M) if kind in COMMENTS else text


def does(what: str, text: str) -> list[Step]:
    """The questions for code that sends, pays or publishes. what: "send.js", or "node code"."""
    steps = []
    for kind, words, package, call in DOES:
        if re.search(package, text) and re.search(call, text):
            steps.append(Step(kind, f"Run {what}, which {words}"))
    for m in SQL.finditer(text):
        if len(steps) >= 20:
            break
        if NAMED_LATER.search(m[2]):
            steps.append(Step("delete", f"Run {what}, which deletes everything in a table or a database"))
        elif step := sql_step(m[2]):
            steps.append(step)
    urls = list(dict.fromkeys(re.findall(r"https://[\w.-]+/[\w./-]*", text)))[:50]
    if DELETE_REQUEST.search(text) and (url := next((u for u in urls if _web.web_step("DELETE", u)), "")):
        site = clean(urlsplit(url).hostname, 80)
        steps.append(Step("delete", f"Run {what}, which sends a DELETE request to {site}"))
    if not steps and POSTS.search(text):
        for url in urls:
            if step := _web.web_step("POST", url):
                steps.append(Step(step.kind, f"Run {what}, which uses {clean(url, 80)}"))
                break
    return steps


def commands(kind: str, text: str, folder: str = "") -> list[list[str] | str]:
    """The commands that this code runs: one line for a shell, or a program and its arguments."""
    found: list[list[str] | str] = []
    for m in RUNS.finditer(text):
        rest = [a or b for a, b in QUOTED.findall(m["rest"])]
        found.append([m["name"], *rest] if rest else m["name"])
    for m in re.finditer(SHELL.get(kind, r"(?!)"), text):
        found.append(next(g for g in m.groups() if g))
    names, inside = Names(kind, text, folder), INSIDE[kind][1]

    def fill(m: re.Match[str]) -> str:
        return shlex.quote(name) if (name := names.of(m[1])) else "/tmp/x" if name == "" else m[0]

    return [re.sub(inside, fill, c) if isinstance(c, str) else c for c in found[:200]]


NEARBY = re.compile(
    r"""(?:require|import|from|require_relative|require_once|include|include_once)\s*\(?\s*["'](\.{1,2}/[^"'\n]+"""
    r"""|[\w/-]+(?:\.(?:php|rb))?)["']"""
)


def with_nearby(path: str, text: str) -> list[tuple[str, str]]:
    """The folder and the text of a script, and of the new files next to it that it loads."""
    found, seen, todo = [(os.path.dirname(path), text)], {path}, [(path, text)]
    while todo and len(seen) < 30:
        at, text = todo.pop()
        for name in NEARBY.findall(text):
            base = os.path.normpath(os.path.join(os.path.dirname(at), name))
            for ending in ("", ".js", ".ts", ".mjs", ".cjs", ".rb", ".php", "/index.js", "/index.ts"):
                if (p := base + ending) not in seen and _files.is_new(p):
                    seen.add(p)
                    more = _files.text_of(p)
                    found.append((os.path.dirname(p), more))
                    todo.append((p, more))
                    break
    return found
