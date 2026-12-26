"""Command line programs that can delete, send, pay or publish, and how each is asked to."""

from __future__ import annotations

import base64
import os
import re
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from . import _files, _services, _web
from ._sql import sql_step
from ._step import Step, clean, listing
from ._targets import KUBERNETES, named, server

if TYPE_CHECKING:
    from ._shell import Here

DRY = re.compile(r"--(dry-?run(=(client|server|true|only))?|help|version)")


def one(name: str, args: list[str], here: Here) -> Step | None:
    """The question for one program and its arguments."""
    step = _one(name, args, here)
    return named(step, name, args, here) if step else None


def _one(name: str, args: list[str], here: Here) -> Step | None:
    if any(DRY.fullmatch(a) for a in args):
        return None
    if reader := READERS.get(name):
        return reader(args, here)
    for verbs, kind, what in TABLE.get(name, ()):
        rest = after(args, *verbs)
        if rest is None:
            continue
        words = plain(rest)
        if "{words}" in what:
            what = what.replace("{words}", clean(" ".join(words) or "something", 120))
        return Step(kind, what.replace("{}", listing(words or ["(nothing named)"])))
    if name in IGNORE:
        return None
    # A program we don't know. `hcloud server delete 5` is clear enough all the same.
    words = plain(args)
    for i, w in enumerate(words[:3]):
        if DELETE_VERB.fullmatch(w) and all(re.fullmatch(r"[a-z][\w:-]*", v) for v in words[:i]):
            return Step("delete", f'Run "{clean(" ".join([name, *words]), 120)}"')
    return None


DELETE_VERB = re.compile(r"([\w-]+:)*(delete|destroy|purge|drop|wipe)([-:][\w:-]+)?")
IGNORE = {
    "echo", "printf", "cat", "bat", "less", "more", "head", "tail", "grep", "egrep", "fgrep", "rg", "ag",
    "ack", "ls", "ll", "tree", "cd", "pwd", "touch", "mkdir", "cp", "ln", "chmod", "chown", "stat", "file",
    "wc", "sort", "uniq", "cut", "tr", "sed", "awk", "gawk", "jq", "yq", "diff", "cmp", "test", "[", "[[",
    "which", "type", "man", "whereis", "sleep", "date", "true", "false", "exit", "return", 
    "alias", "java", "go", "code", "vim", "vi",
    "nano", "emacs", "open", "xdg-open", "start", "tar", "zip", "unzip", "gzip", "gunzip", "ssh-keygen",
    "scp", "sftp", "pytest", "ruff", "mypy", "uv", "pip", "pip3", "brew", "apt", "apt-get", "dnf", "yum",
    "choco", "winget", "make", "in", "case", "esac", "fi", "done", "say",
}  # fmt: skip


# --- arguments ---


def after(args: list[str], *verbs: str) -> list[str] | None:
    """What follows these words, or None. Options may come before and between them.

    after(["-n", "prod", "delete", "pod", "x"], "delete") is ["pod", "x"].
    """
    i = 0
    for verb in verbs:
        while i < len(args) and args[i] != verb:
            value = i and args[i - 1].startswith("-") and "=" not in args[i - 1]
            if not args[i].startswith(("-", "+")) and not value:
                return None
            i += 1
        if i == len(args):
            return None
        i += 1
    return args[i:]


VALUES = {
    "-n", "--namespace", "--context", "--kubeconfig", "--profile", "--region", "--repo", "--registry",
    "--project", "--token", "--output", "--format", "--repository", "--repository-url", "--config-file",
    "--username", "--password", "--tag", "--access", "--otp", "--index-url", "--publish-url", "--title",
    "--notes",
}  # fmt: skip


def plain(args: list[str], values: set[str] = VALUES) -> list[str]:
    """The arguments that aren't options, nor the values of options."""
    out, i = [], 0
    while i < len(args):
        if args[i] == "--":
            return out + args[i + 1 :]
        if args[i] in values:
            i += 1
        elif not args[i].startswith("-") or args[i] == "-":
            out.append(args[i])
        i += 1
    return out


def skip_options(args: list[str], values: str) -> list[str]:
    """Drop the options at the front. `values` names those that take a value."""
    takes, i = values.split(), 0
    while i < len(args) and args[i].startswith("-") and args[i] != "--":
        a = args[i]
        i += 2 if a in takes or (re.fullmatch(r"-[A-Za-z]{2,}", a) and f"-{a[-1]}" in takes) else 1
    return args[i:]


def option(args: list[str], *names: str) -> str:
    """The value of `--name value`, `--name=value` or `-nvalue`."""
    for i, a in enumerate(args):
        for n in names:
            if a == n:
                return args[i + 1] if i + 1 < len(args) else ""
            if a.startswith(n + "=") or (
                len(n) == 2 and n != "--" and a.startswith(n) and not a.startswith("--")
            ):
                return a[len(n) :].removeprefix("=")
    return ""


def has(args: list[str], *flags: str) -> bool:
    """has(["-xdf"], "-f", "--force"): short options may be bundled."""
    for a in args:
        for f in flags:
            if a == f or (a.startswith(f + "=") and f.startswith("--")):
                return True
            if len(f) == 2 and re.fullmatch(r"-[A-Za-z]+", a) and f[1] in a[1:]:
                return True
    return False


def file_text(name: str, here: Here) -> str:
    """The text of a small file on this computer, or ""."""
    path = None if here.place else _files.full(name, here.cwd or "/")
    if not path:
        return ""
    text = here.written.get(_files.real(path))
    return _files.text_of(path) if text is None else text


def elsewhere(name: str, args: list[str]) -> tuple[list[str], str] | None:
    """A command run on another computer or in a container: its words, and where."""
    if name == "ssh":
        rest = skip_options(args, "-b -c -D -E -e -F -I -i -J -L -l -m -O -o -p -Q -R -S -W -w")
        return (skip_options(rest[1:], ""), f"on {clean(rest[0], 80)}") if rest else None
    if name in ("docker", "podman", "nerdctl", "docker-compose"):
        opts = "-u -e -w -v -p -l -m -h -f --user --env --workdir --env-file --name --network --entrypoint "
        opts += "--volume --mount --label --publish --platform --memory --cpus --gpus --hostname --add-host "
        opts += "--index --file"
        for verbs in (("exec",), ("compose", "exec"), ("run",), ("compose", "run")):
            if (rest := after(args, *verbs)) is None:
                continue
            # A container that shares no folders with this computer can only lose its own files.
            if verbs == ("run",) and not any(re.match(r"-v|--(volume|mount)", a) for a in rest):
                return None
            rest = skip_options(rest, opts)
            return (rest[1:], f"in the container {clean(rest[0], 80)}") if rest else None
    if name in ("kubectl", "oc") and (rest := after(args, "exec")) is not None:
        at = rest.index("--") if "--" in rest else len(rest)
        pod = plain(rest[:at], VALUES | {"-c", "--container"})
        return rest[at + 1 :] or pod[1:], f"in the pod {clean(pod[0] if pod else '?', 80)}"
    if name == "wsl":
        return skip_options(args, "-d -u --distribution --user --cd"), "in WSL"
    return None


# --- files and versions ---


def rsync(args: list[str], here: Here) -> Step | None:
    words = plain(args, {"-e", "--rsh", "--exclude", "--include", "--filter", "-f", "--exclude-from"})
    if has(args, "-n") or len(words) < 2 or not any(a.startswith("--del") for a in args):
        return None
    return mirror(words[-1], listing(words[:-1]), here)


def mirror(to: str, source: str, here: Here) -> Step | None:
    path = None if ":" in to[2:] else _files.full(to, here.cwd)
    if (
        path
        and not here.place
        and (not os.path.isdir(path) or not os.listdir(path) or _files.is_scratch(path))
    ):
        return None
    return Step("delete", f"Delete whatever is in {clean(to, 160)} but not in {clean(source, 160)}")


def robocopy(args: list[str], here: Here) -> Step | None:
    flags = {a.lower() for a in args if a.startswith("/")}
    words = [a for a in args if not a.startswith("/")]
    if "/l" in flags or len(words) < 2 or not flags & {"/mir", "/purge"}:
        return None
    return mirror(words[1], words[0], here)


def rclone(args: list[str], here: Here) -> Step | None:
    words = plain(args, {"--config", "--filter", "--exclude", "--include", "--max-age", "--min-age"})
    if words[:1] == ["sync"] and words[2:]:
        return mirror(words[2], words[1], here)
    if words[:1] and words[0] in ("delete", "deletefile", "purge"):
        return Step("delete", f"Delete {listing(words[1:] or ['(nothing named)'])} with rclone")
    return None


def git(args: list[str], here: Here) -> Step | None:
    while args and args[0].startswith("-"):
        args = args[2:] if args[0] in ("-C", "-c", "--git-dir", "--work-tree") else args[1:]
    if not args:
        return None
    verb, args = args[0], args[1:]
    words = plain(args, {"-b", "-B", "-m", "-o", "--push-option"})
    branch = listing(words[1:]) if words[1:] else "this branch"
    if verb == "push" and not has(args, "-n"):
        if has(args, "--delete", "-d") or any(w.startswith(":") for w in words[1:]):
            gone = listing([w.lstrip(":") for w in words[1:]]) if words[1:] else "a branch"
            return Step("delete", f"Delete {gone} from the shared copy of the repository")
        if has(args, "--mirror", "--prune"):
            return Step("delete", "Overwrite every branch in the shared copy of the repository")
        if has(args, "--force", "-f", "--force-with-lease") or any(w.startswith("+") for w in words[1:]):
            return Step(
                "delete",
                f"Overwrite {branch.lstrip('+')} in the shared copy of the repository. "
                "Other people's work on it can be lost",
            )
    elif verb == "reset" and has(args, "--hard"):
        return Step("delete", "Throw away all changes that aren't committed")
    elif verb == "clean" and has(args, "-f", "--force") and not has(args, "-n"):
        return Step("delete", "Delete every file Git isn't tracking")
    elif verb == "restore" and (has(args, "--worktree", "-W") or not has(args, "--staged", "-S")):
        return Step("delete", f"Throw away uncommitted changes in {listing(words or ['.'])}")
    elif verb in ("checkout", "switch"):
        named = args[args.index("--") + 1 :] if "--" in args else []
        if not named and verb == "checkout" and not has(args, "-b", "-B", "--orphan"):
            # `git checkout notes.txt` puts back the old file. With a branch name first, so does the rest.
            named = [w for w in words if here.cwd and os.path.lexists(os.path.join(here.cwd, w))]
        if named or has(args, "-f", "--force", "--discard-changes"):
            return Step("delete", f"Throw away uncommitted changes in {listing(named or ['.'])}")
    elif verb == "rm" and has(args, "-f", "--force") and not has(args, "--cached"):
        return Step("delete", f"Delete {listing(words or ['files'])}, with any changes that aren't committed")
    elif verb == "worktree" and words[:1] == ["remove"] and has(args, "-f", "--force"):
        return Step("delete", f"Delete the working copy {listing(words[1:] or ['?'])} and its changes")
    elif verb == "branch" and (
        has(args, "-D") or (has(args, "-d", "--delete") and has(args, "-f", "--force"))
    ):
        return Step("delete", f"Delete the branch {listing(words or ['?'])}, even if it isn't merged")
    elif verb == "stash" and words[:1] in (["drop"], ["clear"]):
        return Step("delete", "Delete stashed changes")
    elif verb == "filter-repo" or verb == "filter-branch":
        return Step("delete", "Rewrite the whole history of the repository")
    return None


def github(args: list[str], here: Here) -> Step | None:
    words = plain(args, VALUES | {"-R"})
    if words[:1] == ["api"]:
        fields = ("-f", "-F", "--field", "--raw-field", "--input")
        method = option(args, "-X", "--method") or ("POST" if any(option(args, f) for f in fields) else "GET")
        path = next((w for w in words[1:] if "=" not in w and w.upper() != method.upper()), "")
        return _web.web_step(method, path if "://" in path else "https://api.github.com/" + path.lstrip("/"))
    if len(words) < 2:
        return None
    noun = {"repo": "repository", "run": "workflow run", "ssh-key": "SSH key"}.get(words[0], words[0])
    if words[1] == "delete":
        return Step("delete", f"Delete the GitHub {noun} {listing(words[2:] or ['here'])}")
    if words[:2] == ["release", "create"]:
        return Step("publish", f"Publish a GitHub release: {listing(words[2:] or ['(nothing named)'])}")
    if words[0] in ("repo", "gist") and (
        has(args, "--public")
        or (words[0] == "gist" and has(args, "-p"))
        or option(args, "--visibility") == "public"
    ):
        return Step("publish", f"Make a GitHub {noun} public: {listing(words[2:] or ['this one'])}")
    return None


# --- clouds ---


def aws(args: list[str], here: Here) -> Step | None:
    named = {
        "--profile", "--region", "--output", "--endpoint-url", "--query", "--color", "--ca-bundle",
        "--cli-read-timeout", "--cli-connect-timeout", "--exclude", "--include",
    }  # fmt: skip
    words = plain(args, named)
    if len(words) < 2:
        return None
    service, verb = words[:2]
    if service == "s3" and verb in ("rm", "rb"):
        deep = has(args, "--recursive", "--force")
        what = f"everything in {words[2]}" if deep and words[2:] else listing(words[2:] or ["files"])
        return Step("delete", f"Delete {clean(what)} from Amazon S3")
    if service == "s3" and verb == "sync" and has(args, "--delete") and words[3:]:
        return mirror(words[3], words[2], here)
    if service in ("ses", "sesv2") and verb.startswith("send-"):
        to = option(args, "--to") or option(args, "--destination")
        subject = option(args, "--subject")
        found = re.findall(r"[^\s\"'=,\[\]{}]+@[^\s\"',\[\]{}]+", to)
        return _services.email_step(found, subject)
    if service == "sns" and verb == "publish":
        where = option(args, "--phone-number") or option(args, "--topic-arn") or "a topic"
        said = _services.quoted(option(args, "--message"))
        return Step("send", f"Send a message with Amazon SNS to {clean(where, 80)}{said}")
    if re.match(r"(batch-)?(delete|terminate|purge|deregister|destroy)-", verb):
        action, _, noun = verb.removeprefix("batch-").partition("-")
        ids = [a for a in args if re.match(r"[a-z]+-[0-9a-f]{8,}$", a)]
        ids = ids or [
            v
            for i, v in enumerate(args[1:])
            if re.match(r"--.*(name|id|ids|arn|identifier|url|bucket)$", args[i])
        ]
        which = f" ({listing(ids)})" if ids else ""
        return Step("delete", f"{action.capitalize()} {noun.replace('-', ' ')}{which} on Amazon ({service})")
    return None


def cloud(args: list[str], here: Here) -> Step | None:
    words = plain(
        args, VALUES | {"-g", "--resource-group", "--zone", "--subscription", "--location", "--account"}
    )
    at = next((i for i, w in enumerate(words) if re.match(r"(delete|purge)($|-)|(rm|rb|del)$", w)), None)
    if at is None:
        return None
    noun = " ".join(words[:at]) or "file"
    gone = words[at + 1 :] or [option(args, "-n", "--name") or "it"]
    return Step("delete", f"Delete {listing(gone)} ({noun}) in the cloud")


def docker(args: list[str], here: Here) -> Step | None:
    if "compose" in args:  # only there, -f names a file
        at = next((i for i, a in enumerate(args) if a == "-f"), len(args))
        args = args[:at] + args[at + 2 :]
    words = plain(args, VALUES | {"--file", "-H", "--host", "--project-name", "-t", "--platform"})
    if words[:1] == ["compose"]:
        words = words[1:]
        if words[:1] == ["down"] and has(args, "-v", "--volumes"):
            return Step("delete", "Delete the containers in this project and the data in their volumes")
    elif words[:1] == ["down"] and has(args, "-v", "--volumes"):
        return Step("delete", "Delete the containers in this project and the data in their volumes")
    if words[:1] in (["container"], ["image"]):
        words = [w if w != "rm" or words[0] == "container" else "rmi" for w in words[1:]]
    if words[:1] == ["push"] or (words[:1] and words[0] in ("build", "buildx") and has(args, "--push")):
        image = (
            listing(words[1:])
            if words[0] == "push" and words[1:]
            else option(args, "-t", "--tag") or "an image"
        )
        return Step("publish", f"Push the image {clean(image)} to a registry")
    if words[:2] == ["volume", "rm"]:
        return Step("delete", f"Delete the Docker volume {listing(words[2:] or ['?'])} and its data")
    if words[:2] == ["volume", "prune"]:
        return Step("delete", "Delete unused Docker volumes and their data")
    if words[:2] == ["system", "prune"]:
        return Step("delete", "Delete unused Docker data")
    if words[:1] == ["rm"] and words[1:]:
        return Step("delete", f"Delete the container {listing(words[1:])} and the files in it")
    return None


# --- web ---

CURL_VALUES = "AbcCdDeEFHKmoPQrtTuUwxXyYz"


def curl(args: list[str], here: Here) -> Step | None:
    method, body, urls, headers = "", "", [], {}
    get = False
    to: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a.startswith("--"):
            name, eq, value = a[2:].partition("=")
            if not eq and i < len(args) and name in CURL_LONG:
                value = args[i]
                i += 1
            name = CURL_LONG.get(name, name) or name
        elif a.startswith("-") and len(a) > 1:
            at = next((n for n, c in enumerate(a[1:], 1) if c in CURL_VALUES), len(a) - 1)
            if "G" in a[1:at]:
                get = True
            name, value = a[at], a[at + 1 :]
            if name in CURL_VALUES and not value and i < len(args):
                value = args[i]
                i += 1
        else:
            urls.append(a)
            continue
        if name == "X":
            method = value
        elif name == "d":
            if value.startswith("@"):
                value = file_text(value[1:], here)
            body += ("&" if body else "") + value
        elif name in ("F", "T"):
            method = method or ("POST" if name == "F" else "PUT")
            body += ("&" if body else "") + (value if name == "F" else "")
        elif name == "H":
            key, _, text = value.partition(":")
            headers[key.strip().lower()] = text.strip()
        elif name == "u":
            headers["authorization"] = "Basic " + base64.b64encode(value.encode()).decode()
        elif name == "G":
            get = True
        elif name == "url":
            urls.append(value)
        elif name == "mail-rcpt":
            to.append(value.strip("<>"))
    if to:
        return _services.email_step(to, "")
    if get and body:
        urls, body = [f"{u}{'&' if '?' in u else '?'}{body}" for u in urls], ""
    # An option we don't know may have left its value here, so real addresses come first.
    urls.sort(key=lambda u: 0 if "://" in u else 1 if re.search(r"[.:]|^localhost", u) else 2)
    for u in urls:
        address = u if "://" in u else "http://" + u
        if step := _web.web_step(method or ("POST" if body else "GET"), address, body, headers):
            return step
    return None


CURL_LONG = {
    "request": "X", "data": "d", "data-raw": "d", "data-binary": "d", "data-ascii": "d",
    "data-urlencode": "d", "json": "d", "form": "F", "form-string": "F", "upload-file": "T",
    "header": "H", "user": "u", "get": "G",
    "url": "url", "mail-rcpt": "mail-rcpt", "url-query": "",
    **dict.fromkeys([
        "mail-from", "output", "user-agent", "referer", "cookie", "cookie-jar", "max-time", "connect-timeout",
        "retry", "retry-delay", "retry-max-time", "cacert", "capath", "cert", "cert-type", "key", "key-type",
        "proxy", "proxy-user", "write-out", "resolve", "range", "limit-rate", "max-redirs", "interface",
        "config", "netrc-file", "ciphers", "tls-max", "oauth2-bearer", "aws-sigv4", "unix-socket",
        "connect-to", "dns-servers", "output-dir", "max-filesize", "speed-limit", "speed-time", "noproxy",
        "pass", "dump-header", "stderr", "trace", "trace-ascii", "time-cond", "variable",
    ], ""),
}  # fmt: skip


def wget(args: list[str], here: Here) -> Step | None:
    body = option(args, "--post-data", "--body-data")
    method = option(args, "--method") or ("POST" if body or option(args, "--post-file") else "GET")
    for u in args:
        address = u if "://" in u else "http://" + u
        if not u.startswith("-") and "." in address and (step := _web.web_step(method, address, body)):
            return step
    return None


def httpie(args: list[str], here: Here) -> Step | None:
    words = plain(args, {"-a", "--auth", "-A", "--auth-type", "-o", "--output", "--session", "--timeout"})
    method = words.pop(0).upper() if words and re.fullmatch(r"[A-Za-z]{3,7}", words[0]) else ""
    if not words:
        return None
    fields = {}
    for item in words[1:]:
        if m := re.match(r"([\w.\[\]-]+)(:=|==?)(.*)", item, re.S):
            fields[m[1]] = m[3].strip('"')
    address = words[0] if "://" in words[0] else "https://" + words[0].lstrip(":/")
    return _web.web_step(method or ("POST" if fields else "GET"), address, fields)


# --- databases ---


def database(name: str) -> Callable[[list[str], Here], Step | None]:
    def reader(args: list[str], here: Here) -> Step | None:
        step = statements(args, here)
        return step and replace(step, what=step.what + server(args, here, name))

    return reader


def dropdb(args: list[str], here: Here) -> Step | None:
    names = plain(args, {"-h", "-p", "-U", "--host", "--port", "--username", "--maintenance-db"})
    where = server([a for a in args if a not in names], here)
    return Step("delete", f"Delete the whole database {listing(names or ['of the current user'])}{where}")


def statements(args: list[str], here: Here) -> Step | None:
    """The question for the SQL in these arguments, in the files they name, and in the input."""
    texts = [re.sub(r"^(?:--command=|--execute=|--query=|-[ceqQ](?=\w))", "", a) for a in args]
    for i, a in enumerate(args):
        if a in ("-f", "--file", "-i", "--input-file", "-init") and i + 1 < len(args):
            texts.append(file_text(args[i + 1], here))
        elif m := re.match(r"--file=(.+)|-f(.+)|\.read (.+)", a):
            texts.append(file_text(m[1] or m[2] or m[3], here))
    steps = [step for t in [*texts, here.typed] if (step := sql_step(t))]
    if not steps:
        return None
    what = "; ".join(dict.fromkeys(s.what for s in steps))
    return replace(steps[0], what=clean(what, 1_500))


def file_database(args: list[str], here: Here) -> Step | None:
    """sqlite3 and duckdb keep their data in one file, which may be new or temporary."""
    name = next(iter(plain(args, {"-cmd", "-init", "-separator", "-c", "-s", "-f"})), "")
    path = _files.full(name, here.cwd) if name and here.cwd and not here.place else None
    if path and "$" not in name and (not os.path.exists(path) or _files.is_scratch(path)):
        return None
    step = statements(args, here)
    return replace(step, what=f"{step.what} in {_files.named(path)}") if step and path else step


MONGO = re.compile(
    r"[\w.\[\]\"'()]{0,99}\b(dropDatabase|drop|dropCollection|deleteMany|remove)\(\s*(\{\s*\})?[^()]*\)"
)


def mongo(args: list[str], here: Here) -> Step | None:
    text = " ".join([*args, here.typed])
    m = MONGO.search(text)
    if m and (m[1].startswith("drop") or m[2]):
        return Step("delete", f"Delete data in MongoDB{server(args, here)}: {clean(m[0], 160)}")
    return None


def redis(args: list[str], here: Here) -> Step | None:
    if re.search(r"\bflush(all|db)\b", " ".join([*args, here.typed]), re.I):
        return Step("delete", f"Delete everything in the Redis database{server(args, here)}")
    return None


def framework(what: str, *orders: str) -> Callable[[list[str], Here], Step | None]:
    """Tools that reset a project's database, each with its own word for it."""

    def reader(args: list[str], here: Here) -> Step | None:
        for order in orders:
            verb, *flags = order.split(" --")
            if after(args, *verb.split()) is not None and all(has(args, f"--{f}") for f in flags):
                return Step("delete", f"Delete everything in the database ({what} {order})")
        return None

    return reader


# --- mail, messages and money ---


def sendmail(args: list[str], here: Here) -> Step | None:
    values = {"-f", "-F", "-r", "-a", "-C", "-o", "-O", "-X", "-V", "-N", "-R", "-d", "-L", "-q", "-A"}
    if any(re.match(r"-(b[^m]|q)", a) for a in args):
        return None
    if has(args, "-t") or any(re.fullmatch(r"-\w*t\w*", a) for a in args if a[:2] not in values):
        if here.typed:
            return _services.raw_email_step(here.typed)
        return Step(
            "send", "Send an email. The command reads who it's for from the message", alike="every email"
        )
    to = plain(args, values)
    return _services.email_step(to, "") if to else None


def mail(args: list[str], here: Here) -> Step | None:
    if has(args, "-f", "-u", "-H"):  # reading mail
        return None
    values = {"-s", "-a", "-A", "-r", "-c", "-b", "-S", "-F", "-e", "-i", "-q"}
    files = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-a", "-A") and ": " not in args[i + 1]]
    if "-a" in args and "--" in args:  # mutt: everything up to -- is attached
        files = args[args.index("-a") + 1 : args.index("--")]
        args = args[: args.index("-a")] + args[args.index("--") :]
    to = [*plain(args, values), *filter(None, (option(args, "-c"), option(args, "-b")))]
    return _services.email_step(to, option(args, "-s"), here.typed, files) if to else None


def swaks(args: list[str], here: Here) -> Step | None:
    to = option(args, "--to", "-t")
    files = [a.lstrip("@") for a in [option(args, "--attach")] if a]
    return _services.email_step(_services.people(to), "", files=files) if to else None


def osascript(args: list[str], here: Here) -> Step | None:
    from ._shell import read
    from ._words import split

    text = " ".join(args) + "\n" + here.typed
    for script in re.findall(r'do shell script "((?:[^"\\]|\\.)*)"', text):
        if steps := read(split(re.sub(r"\\(.)", r"\1", script)), here.copy()):
            return steps[0]
    app = next((a for a in ("Mail", "Messages", "Microsoft Outlook", "WhatsApp") if a in text), "")
    if app and re.search(r"\bsend\b", text):
        said = re.search(r'send "((?:[^"\\]|\\.)*)"', text)
        return Step("send", f"Send a message from the app {app}{_services.quoted(said[1] if said else '')}")
    if re.search(r"\bempty (the )?trash\b", text, re.I):
        return Step("delete", "Empty the Trash")
    if m := re.search(r"\bdelete\b[^\n]*", text):
        return Step("delete", f"Run an AppleScript: {clean(m[0], 160)}")
    return None


def stripe(args: list[str], here: Here) -> Step | None:
    words = plain(args, VALUES | {"-d", "--data", "--api-key", "--stripe-account"})
    fields = {k: v for k, v in (d.split("=", 1) for d in every(args, "-d", "--data") if "=" in d)}
    for i, a in enumerate(args):
        if m := re.match(r"--([a-z][\w-]*)(?:=(.*))?$", a, re.S):
            fields[m[1].replace("-", "_")] = m[2] if m[2] is not None else "".join(args[i + 1 : i + 2])
    if words[:1] and words[0] in ("post", "delete") and words[1:]:
        method, path = words[0], words[1]
    elif len(words) > 1:
        verb, name = words[1], "/".join(words[2:3])
        method = "delete" if verb in ("delete", "cancel") else "post"
        path = f"/v1/{words[0]}" + (
            "" if verb == "create" else f"/{name or 'id'}/{verb.replace('_invoice', '')}"
        )
        if method == "delete":
            path = f"/v1/{words[0]}/{name}"
    else:
        return None
    key = "Bearer sk_live_" if has(args, "--live") else "Bearer sk_test_"
    return _web.web_step(method, "https://api.stripe.com/" + path.lstrip("/"), fields, {"authorization": key})


def every(args: list[str], *names: str) -> list[str]:
    return [args[i + 1] for i, a in enumerate(args[:-1]) if a in names]


def twilio(args: list[str], here: Here) -> Step | None:
    words = ":".join(plain(args, VALUES | {"--to", "--from", "--body"}))
    kind = {"messages:create": "Messages", "calls:create": "Calls"}
    for order, noun in kind.items():
        if order in words:
            body = {"To": option(args, "--to"), "Body": option(args, "--body")}
            return _web.web_step("POST", f"https://api.twilio.com/2010-04-01/Accounts/x/{noun}.json", body)
    return None


# --- packages and disks ---


JS_LOCAL = {"run", "run-script", "exec", "add", "install", "i", "info", "view", "search", "help", "test"}


def js(args: list[str], here: Here) -> Step | None:
    """npm, pnpm, yarn and bun."""
    words = plain(args, VALUES | {"--prefix", "--filter", "-F", "-C", "--dir", "--cwd", "-w", "--workspace"})
    for i, w in enumerate(words):
        if w in JS_LOCAL:
            return None
        if w == "publish":
            return Step("publish", "Publish this package to npm")
        if w == "unpublish":
            return Step("delete", f"Remove a package from npm: {listing(words[i + 1 :] or ['this one'])}")
    return None


def disk(args: list[str], here: Here) -> Step | None:
    target = next((a[3:] for a in args if a.startswith("of=")), "")
    if target.startswith(("/dev/", "\\\\.\\")) and target not in ("/dev/null", "/dev/stdout", "/dev/stderr"):
        return Step("delete", f"Write over the disk {clean(target)}")
    return None


def diskutil(args: list[str], here: Here) -> Step | None:
    words = plain(args)
    if any(re.match(r"(?i)(erase|secureErase|zero|partition|random)|delete", w) for w in words[:2]):
        return Step("delete", f"Erase a disk: {clean(' '.join(words), 160)}")
    return None


def crontab(args: list[str], here: Here) -> Step | None:
    return Step("delete", "Delete all scheduled jobs") if has(args, "-r") else None


def setup_py(args: list[str], here: Here) -> Step | None:
    return Step("publish", "Publish this package to PyPI") if "upload" in args else None


READERS: dict[str, Callable[[list[str], Here], Step | None]] = {
    **{n: database(n) for n in ("psql", "mysql", "mariadb", "clickhouse-client", "sqlcmd", "snowsql")},
    **{n: database(n) for n in ("cockroach", "pgcli", "usql", "turso", "bq")},
    "rsync": rsync, "robocopy": robocopy, "rclone": rclone, "git": git, "gh": github, "aws": aws,
    "gcloud": cloud, "az": cloud, "doctl": cloud, "gsutil": cloud, "s3cmd": cloud, "oci": cloud, "mc": cloud,
    "docker": docker, "podman": docker, "nerdctl": docker, "docker-compose": docker,
    "curl": curl, "curlie": curl, "wget": wget, "http": httpie, "https": httpie, "xh": httpie, "xhs": httpie,
    "dropdb": dropdb, "sqlite3": file_database, "duckdb": file_database,
    "mongosh": mongo, "mongo": mongo, "redis-cli": redis, "valkey-cli": redis,
    "sendmail": sendmail, "msmtp": sendmail, "ssmtp": sendmail, "mail": mail, "mailx": mail, "s-nail": mail,
    "mutt": mail, "neomutt": mail, "swaks": swaks, "osascript": osascript, "stripe": stripe, "twilio": twilio,
    "npm": js, "pnpm": js, "yarn": js, "bun": js, "dd": disk, "diskutil": diskutil, "crontab": crontab,
    "setup.py": setup_py,
    "prisma": framework("prisma", "migrate reset", "db push --force-reset", "db push --accept-data-loss"),
    "manage.py": framework("manage.py", "flush", "reset_db"),
    "django-admin": framework("django-admin", "flush"),
    "rails": framework("rails", "db:drop", "db:reset", "db:purge", "db:schema:load", "db:migrate:reset"),
    "rake": framework("rake", "db:drop", "db:reset", "db:purge", "db:schema:load", "db:migrate:reset"),
    "supabase": framework("supabase", "db reset"), "alembic": framework("alembic", "downgrade base"),
    "flyway": framework("flyway", "clean"), "typeorm": framework("typeorm", "schema:drop"),
    "sequelize": framework("sequelize", "db:drop"), "sequelize-cli": framework("sequelize", "db:drop"),
}  # fmt: skip
READS_INPUT = {
    "psql", "mysql", "mariadb", "sqlite3", "duckdb", "clickhouse-client", "sqlcmd", "cockroach", "usql",
    "mongosh", "mongo", "redis-cli", "valkey-cli", "osascript", "sendmail", "msmtp", "ssmtp", "mail", "mailx",
    "mutt",
}  # fmt: skip

PYPI, NPM = "Publish this package to PyPI", "Publish this package to npm"
TABLE: dict[str, list[tuple[list[str], str, str]]] = {}
for _order, _kind, _what in [
    ("twine upload", "publish", "Publish a package to PyPI: {}"),
    *((f"{tool} publish", "publish", PYPI) for tool in (
        "uv", "poetry", "hatch", "flit", "pdm", "rye", "maturin")),
    ("maturin upload", "publish", "Publish a package to PyPI: {}"),
    ("lerna publish", "publish", NPM), ("changeset publish", "publish", NPM),
    ("semantic-release", "publish", NPM),
    ("np", "publish", NPM), ("release-it", "publish", NPM),
    ("jsr publish", "publish", "Publish this package to JSR"),
    ("deno publish", "publish", "Publish this package to JSR"),
    ("cargo publish", "publish", "Publish this package to crates.io"),
    ("gem push", "publish", "Publish a gem to RubyGems: {}"),
    ("dart pub publish", "publish", "Publish this package to pub.dev"),
    ("flutter pub publish", "publish", "Publish this package to pub.dev"),
    ("dotnet nuget push", "publish", "Publish a package to NuGet: {}"),
    ("nuget push", "publish", "Publish a package to NuGet: {}"),
    ("mix hex.publish", "publish", "Publish this package to Hex"),
    ("vsce publish", "publish", "Publish this extension for VS Code"),
    ("ovsx publish", "publish", "Publish this extension for VS Code"),
    ("hf upload", "publish", "Upload to Hugging Face: {}"),
    ("huggingface-cli upload", "publish", "Upload to Hugging Face: {}"),
    ("mysqladmin drop", "delete", "Delete the whole database {}"),
    ("artisan migrate:fresh", "delete", "Delete everything in the database (artisan migrate:fresh)"),
    ("php artisan migrate:fresh", "delete", "Delete everything in the database (artisan migrate:fresh)"),
    ("php artisan migrate:reset", "delete", "Delete everything in the database (artisan migrate:reset)"),
    ("php artisan migrate:refresh", "delete", "Delete everything in the database (artisan migrate:refresh)"),
    ("php artisan db:wipe", "delete", "Delete everything in the database (artisan db:wipe)"),
    ("kubectl delete", "delete", f"Delete {{words}} {KUBERNETES}"),
    ("oc delete", "delete", f"Delete {{words}} {KUBERNETES}"),
    ("helm uninstall", "delete", f"Remove {{}} {KUBERNETES}"),
    ("helm delete", "delete", f"Remove {{}} {KUBERNETES}"),
    ("terraform destroy", "delete", "Take down everything Terraform manages here"),
    ("terraform apply", "delete", "Change live systems with Terraform"),
    ("tofu destroy", "delete", "Take down everything OpenTofu manages here"),
    ("tofu apply", "delete", "Change live systems with OpenTofu"),
    ("terragrunt destroy", "delete", "Take down everything Terragrunt manages here"),
    ("terragrunt run-all destroy", "delete", "Take down everything Terragrunt manages here"),
    ("terragrunt apply", "delete", "Change live systems with Terragrunt"),
    ("pulumi destroy", "delete", "Take down everything Pulumi manages here"),
    ("pulumi stack rm", "delete", "Delete the Pulumi stack {}"),
    ("cdk destroy", "delete", "Take down {words} with the AWS CDK"),
    ("serverless remove", "delete", "Take down this Serverless service"),
    ("sls remove", "delete", "Take down this Serverless service"),
    ("sst remove", "delete", "Take down everything SST manages here"),
    ("sam delete", "delete", "Take down this AWS SAM application"),
    ("heroku apps:destroy", "delete", "Delete a Heroku app and its data"),
    ("heroku pg:reset", "delete", "Delete everything in a Heroku database"),
    *((f"{fly} apps destroy", "delete", "Delete the Fly app {}") for fly in ("fly", "flyctl")),
    ("vercel remove", "delete", "Delete {} from Vercel"), ("vercel rm", "delete", "Delete {} from Vercel"),
    ("railway down", "delete", "Take down this Railway service"),
    ("wrangler delete", "delete", "Delete a Cloudflare Worker"),
    ("gio trash", "delete", "Move {} to the trash"),
    ("askmefirst remove", "delete", "Stop askmefirst from asking you in {}"),
    ("askmefirst phone --forget", "delete", "Stop askmefirst from asking you on your phone"),
    ("askmefirst phone --new", "delete", "Send askmefirst's questions to another phone from now on"),
    ("restic forget", "delete", "Delete backups with restic"),
    ("borg prune", "delete", "Delete backups with Borg"),
    ("wipefs -a", "delete", "Erase the disk {}"), ("wipefs --all", "delete", "Erase the disk {}"),
    ("blkdiscard", "delete", "Erase the disk {}"), ("sgdisk --zap-all", "delete", "Erase the disk {}"),
    ("sgdisk -Z", "delete", "Erase the disk {}"),
    *((f"mkfs{kind}", "delete", "Erase the disk {}") for kind in (
        "", ".ext4", ".ext3", ".ext2", ".xfs", ".btrfs", ".vfat", ".fat", ".exfat", ".ntfs", ".f2fs")),
    *((f"newfs_{kind}", "delete", "Erase the disk {}") for kind in ("apfs", "hfs", "msdos", "exfat")),
]:  # fmt: skip
    _tool, *_verbs = _order.split()
    TABLE.setdefault(_tool, []).append((_verbs, _kind, _what))
