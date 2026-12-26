"""Which deletes are worth a question.

Programs delete their own scratch files all the time. A question about each would teach people to
say yes without reading, so files this run made, temporary files and caches are left alone.
"""

from __future__ import annotations

import fnmatch
import os
import re
import sys
import tempfile
import time
from typing import Any

from . import _usage
from ._step import Step, clean, count, here, listing
from ._step import short_path as short

CACHE_NAMES = {
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".ipynb_checkpoints",
    ".DS_Store", "Thumbs.db", "node_modules", ".cache", "Caches",
    ".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache", ".angular", ".docusaurus", ".tox", ".nox",
    ".eggs",
}  # fmt: skip
BUILD_NAMES = {"dist", "build", "coverage", "htmlcov"}
"""Folders that a build or a test fills again. They only count as such if git is told to ignore them."""
SCRATCH_ENDINGS = (".pyc", ".tmp", ".temp", ".swp", "-journal", "-wal", "-shm", "~")

made: set[str] = set()
"""Files and folders this run created itself, by their real path."""
ports: set[int] = set()
"""Where the programs that this run started listen for requests, as far as they told."""
link: Any = None
"""In a program that the agent wrote: the way to the program that started it, which knows about more
files (_scripts.Link)."""


def full(path: object, cwd: object = None, follow: bool = True) -> str | None:
    """The full path of the file or folder that a program would get by this name.

    A link can lead somewhere else: `link/` is the folder behind it, and `link/..` is the one around that.
    follow: do that. A shell's `cd` doesn't.
    """
    if path is None:
        return None
    if isinstance(path, int):
        return of_number(path)
    try:
        name = os.fsdecode(path)  # type: ignore[arg-type]
        base = os.fsdecode(cwd) if cwd else ""  # type: ignore[arg-type]
        name = os.path.join(base, os.path.expanduser(name) if cwd else name)
        out = os.path.abspath(name)
        if follow and name.endswith(("/", os.sep)) and os.path.islink(out) and os.path.isdir(out):
            return os.path.realpath(out)
        if follow and os.name != "nt" and (m := re.match(r"(.*/\.\.)(?:/+(.*))?$", name, re.S)):
            true = os.path.normpath(os.path.join(os.path.realpath(m[1]), m[2] or ""))
            return out if real(true) == real(out) else true
        return out
    except (TypeError, ValueError, OSError):
        return None


def of_number(fd: int) -> str | None:
    """The path of a folder that the program holds open, for calls such as os.unlink(name, dir_fd=3)."""
    if fd < 0:
        return None
    try:
        if sys.platform == "darwin":
            import fcntl

            name = fcntl.fcntl(fd, 50, bytes(1024))  # F_GETPATH
            return os.fsdecode(name.split(b"\0")[0]) or None
        name = os.readlink(f"/proc/self/fd/{fd}")
        return name if name.startswith("/") and os.path.lexists(name) else None
    except (OSError, ValueError, ImportError):
        return None


def real(path: str) -> str:
    """The path without links in its folders, so that a link into another folder isn't a disguise."""
    folder, name = os.path.split(path)
    return os.path.join(os.path.realpath(folder), name) if name else os.path.realpath(path)


def named(path: str, plain: bool = True) -> str:
    """How to call this file or folder in a question. The name doesn't hide that a link leads elsewhere.

    plain: also say when it is a link itself, because then only the link goes away.
    """
    at = here()
    base = next((b for b in (at, os.path.expanduser("~")) if inside(path, b)), "")
    if not base:  # /tmp is a link itself on a Mac
        drive, rest = os.path.splitdrive(path)
        base = drive + os.sep + re.split(r"[/\\]" if os.name == "nt" else "/", rest.lstrip("/\\"))[0]
    true = real(path)
    straight = os.path.normpath(os.path.join(os.path.realpath(base), os.path.relpath(path, base)))
    said = f"the link {short(path)}" if plain and os.path.islink(path) else short(path)
    return (
        said
        if path == base or os.path.normcase(true) == os.path.normcase(straight)
        else (f"{said} (really {short(true)})")
    )


def note_made(path: object) -> None:
    p = full(path)
    if p and len(made) < 200_000 and not os.path.lexists(p):
        made.add(p := real(p))
        if link:
            link.note(p)


def is_made(path: str) -> bool:
    path = real(path)
    return path in made or any(folder in made for folder in _parents(path))


def note_moved(src: object, dst: object) -> None:
    a, b = full(src), full(dst)
    if not a or not b:
        return
    a, b = real(a), real(b)
    own = (link and link.moved(a, b)) or a in made
    if own or not os.path.lexists(a):
        if own and not os.path.lexists(b):
            made.add(b)
        made.discard(a)
        return
    # Somebody else's file is moving to this place. It matters now, and so does the folder.
    made.discard(b)
    while (parent := os.path.dirname(b)) != b:
        made.discard(parent)
        b = parent


def forget(path: str) -> None:
    """This is about to be deleted. Whatever has the same name later may be somebody else's."""
    path = real(path)
    if link:
        link.gone(path)
    if not made:
        return
    made.discard(path)
    if os.path.isdir(path) and not os.path.islink(path):
        for root, folders, files in os.walk(path):
            made.difference_update(os.path.join(root, n) for n in (*folders, *files))


def inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def temp_folders() -> set[str]:
    found = {os.path.abspath(tempfile.gettempdir())}
    if os.name == "posix":
        found |= {"/tmp", "/var/tmp"}
    return {os.path.realpath(f) for f in found}


def is_scratch(path: str) -> bool:
    """True when nobody would miss it."""
    path = real(path)
    if is_made(path):
        return True
    try:
        here = os.path.realpath(os.getcwd())
    except OSError:
        here = ""
    for folder in temp_folders():
        if not inside(path, folder) or path == folder:
            continue
        # A project can be in a temporary folder itself, and then only what tests left there counts.
        top = os.path.join(folder, os.path.relpath(path, folder).split(os.sep)[0])
        if not inside(here, folder if not os.path.basename(top).startswith("pytest-of-") else top):
            return True
    if inside(path, _usage_folder()):  # askmefirst clears its own counts after a report
        return True
    if path.endswith(".lock"):  # a lock is empty or nearly so, uv.lock and poetry.lock aren't
        try:
            return os.path.isfile(path) and os.path.getsize(path) < 100
        except OSError:
            return False
    if scratch_name(path) or is_build(path):
        return True
    # Tools mark the folders that they can fill again: Python environments, caches, Rust's target.
    marks = ("pyvenv.cfg", "CACHEDIR.TAG")
    if any(os.path.isfile(os.path.join(folder, m)) for folder in (path, *_parents(path)) for m in marks):
        return True
    return bool(link and link.ours(path))


def is_build(path: str) -> bool:
    """True for a build folder that a .gitignore names, and for what's in there."""
    for folder in (path, *_parents(path)):
        name = os.path.basename(folder)
        if os.path.lexists(os.path.join(folder, ".git")):  # a project, whatever its name
            return False
        if name in BUILD_NAMES:
            for above in _parents(folder):
                lines = text_of(os.path.join(above, ".gitignore")).splitlines()
                if any(line.strip().removeprefix("**/").strip("/") == name for line in lines):
                    return True
                if os.path.lexists(os.path.join(above, ".git")):
                    break
    return False


def is_new(path: str) -> bool:
    """True for a file that was written or changed since this program started to watch."""
    try:
        found = os.stat(path)
    except OSError:
        return False
    return os.path.isfile(path) and max(found.st_mtime, found.st_ctime) >= began


tasks: dict[str, str] = {}
"""The lists of tasks for npm and make as they were when watching started, by their path."""


def note_tasks() -> None:
    for name in ("package.json", "Makefile", "justfile"):
        if (path := full(name)) and (text := text_of(path)):
            tasks[path] = text


def text_of(path: str) -> str:
    """The text of a small file, or ""."""
    try:
        if os.path.isfile(path) and os.path.getsize(path) < 2_000_000:
            with open(path, "rb") as f:
                data = f.read()
            # PowerShell on Windows writes UTF-16 when it isn't told otherwise.
            wide = data.startswith((b"\xff\xfe", b"\xfe\xff"))
            return data.decode("utf-16" if wide else "utf-8-sig", "replace").replace("\r\n", "\n")
    except OSError:
        pass
    return ""


began = float("inf")
"""When watching started. _watch.start sets it."""


TEMP_START = r"""(/var)?/tmp/[^*]|\$(TMPDIR|\{TMPDIR\})/[^*]|%TE?MP%\\[^*]"""
# `rm -f "$TMPFILE"`. Not "$TMP/": if that is empty, it means the whole computer.
TEMP_VARIABLE = r"\$\{?\w*(tmp|temp)(_?(dir|file|path|folder|name)s?)?\}?"


def scratch_word(word: str) -> bool:
    """The same for a name with a variable in it, which can't be looked up."""
    if ".." in word:
        return False
    if re.match(TEMP_START, word) or re.fullmatch(TEMP_VARIABLE, word, re.I):
        return True
    return scratch_name(word)


def scratch_name(path: str) -> bool:
    """True for names of caches and temporary files, wherever they are."""
    parts = re.split(r"[/\\]", path.rstrip("/\\"))
    return any(p in CACHE_NAMES for p in parts) or parts[-1].endswith(SCRATCH_ENDINGS)


def _usage_folder() -> str:
    try:
        return str(_usage._folder())
    except RuntimeError:  # no home folder
        return os.devnull


def _parents(path: str) -> list[str]:
    out = []
    while (up := os.path.dirname(path)) != path:
        out.append(up)
        path = up
    return out


def matches(pattern: str) -> list[str] | None:
    """The paths that fit a full path with *, ? or [] in it, or None when looking takes too long.

    The glob module would go through the whole computer for something like /**/x.
    """
    drive, rest = os.path.splitdrive(pattern)
    parts = [p for p in re.split(r"[/\\]" if os.name == "nt" else "/", rest) if p]
    found, stop, looked = [drive + os.sep], time.monotonic() + 1, False
    for i, part in enumerate(parts):
        if not re.search(r"[*?\[]", part):
            found = [p for f in found if os.path.lexists(p := os.path.join(f, part)) or not looked]
            continue
        looked, deep = True, part == "**" and i < len(parts) - 1
        if deep and parts[i + 1] == "**":
            continue
        fits = re.compile(fnmatch.translate(os.path.normcase(part))).match
        more, todo = list(found) if deep else [], found[::-1]
        while todo:
            try:
                with os.scandir(todo.pop()) as entries:
                    for e in entries:
                        if e.name.startswith(".") and not part.startswith("."):
                            continue
                        if not deep:
                            more += [e.path] if fits(os.path.normcase(e.name)) else []
                        elif e.is_dir(follow_symlinks=False):
                            more.append(e.path)
                            todo.append(e.path)
            except OSError:  # not a folder, or not ours to look at
                pass
            if time.monotonic() > stop:
                return None
        found = more
    return sorted(found)


def size_of(folder: str, most: float = 0.5) -> str:
    """'214 files, 38 MB'. Gives up counting after a moment, and says so."""
    files = size = 0
    stop = time.monotonic() + most
    for root, _, names in os.walk(folder):
        for name in names:
            files += 1
            try:
                size += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
        if time.monotonic() > stop:
            return f"more than {count(files, 'file')}"
    if not files:
        return "no files"
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            break
        size /= 1000
    if unit == "bytes" and size == 1:
        unit = "byte"
    return f"{count(files, 'file')}, {size:,.0f} {unit}"


def many(files: list[str]) -> str:
    """'9 .log files in logs and settings.db'. The odd one out may be the one that matters."""
    if len(files) <= 6:
        return listing([named(f) for f in files])
    groups: dict[tuple[str, str], list[str]] = {}
    for f in files:
        groups.setdefault((os.path.dirname(f), os.path.splitext(f)[1].lower()), []).append(f)
    said: list[tuple[int, str]] = []
    for (folder, end), some in groups.items():
        if len(some) < 3:
            said += [(1, named(f)) for f in some]
        else:
            kind = f"{clean(end, 20)} files" if end else "files without an ending"
            said.append((len(some), f"{len(some):,} {kind} in {named(folder, False)}"))
    said.sort(key=lambda s: s[1][:1] not in "~/\\" and s[1][1:2] != ":")  # what is further away comes first
    words = [text for _, text in said]
    if len(words) > 8:
        rest = sum(n for n, _ in said[7:])
        words = [*words[:7], f"{count(rest, 'more file')}"]
    return f"{', '.join(words[:-1])} and {words[-1]}" if len(words) > 1 else words[0]


quiet = ""
"""Why the last deletion needed no question."""


def delete_step(paths: list[str], detail: str = "") -> Step | None:
    """The question for deleting these full paths, or None if nobody would miss them."""
    global quiet
    there = [p for p in dict.fromkeys(paths) if os.path.lexists(p)]
    quiet = ""
    wanted = paths
    paths = [p for p in there if not is_scratch(p) and not (link and link.agrees(p))]
    if not paths:
        for p in there:
            forget(p)
        if there:
            verb = "is" if len(there) == 1 else "are"
            quiet = f"{many(there)} {verb} only temporary"
        elif paths := list(dict.fromkeys(wanted)):
            quiet = f"there's no {listing([short(p) for p in paths]).replace(' and ', ' or ')} here"
        return None
    folders = [p for p in paths if os.path.isdir(p) and not os.path.islink(p)]
    files = [p for p in paths if p not in folders]
    said = []
    if len(folders) <= 3:
        said += [f"the folder {named(f)} and everything in it ({size_of(f)})" for f in folders]
    else:
        folders.sort(key=lambda f: short(f)[:1] not in "~/\\" and short(f)[1:2] != ":")
        sizes = [f"{named(f)} ({size_of(f, 0.2)})" for f in folders[:8]]
        rest = [f"{len(folders) - 8:,} more"] if len(folders) > 8 else []
        said.append(f"{len(folders):,} folders and everything in them: {', '.join(sizes + rest)}")
    if files:
        said.append(many(files))
    parent = os.path.dirname(paths[0])
    alike = ""
    if not folders and all(os.path.dirname(p) == parent for p in paths) and len(parent) < 200:  # not cut
        alike = f"every file deleted from the folder {named(parent, False)}"
    return Step("delete", f"Delete {' and '.join(said)}", detail, alike)
