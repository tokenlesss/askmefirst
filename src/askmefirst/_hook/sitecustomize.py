"""Python runs this file when it starts, because askmefirst put this folder on PYTHONPATH.

It turns askmefirst on in programs that run code your agent wrote. Any other Python program, such as pip,
goes on as if this weren't here. It has to be quick, so nothing of askmefirst is imported before that is
known.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "ASKMEFIRST_ASK"
# Installed programs whose job is to run somebody's code.
RUNNERS = {
    "pytest", "py.test", "unittest", "coverage", "behave", "nose2", "nox", "locust",
    "pdb", "ipdb", "debugpy", "trace", "cprofile", "profile", "kernprof", "mprof", "scalene", "runpy",
    "ipython", "ipykernel", "ipykernel_launcher", "jupyter-run", "jupyter-execute", "papermill", "nbconvert",
    "streamlit", "gradio", "chainlit", "flask", "fastapi", "uvicorn", "gunicorn", "hypercorn", "daphne",
    "waitress-serve", "django", "django-admin", "alembic", "celery", "rq", "dramatiq", "huey_consumer",
    "scrapy", "invoke", "inv", "fab", "dagster", "prefect", "airflow", "kedro", "watchfiles",
}  # fmt: skip


def is_new(path, since):
    """Whether this file was written since the agent started, and not by installing something."""
    try:
        found = os.stat(path)
    except OSError:
        return False
    return max(found.st_mtime, found.st_ctime) >= since and not installed(path)


def installed(path):
    """Whether this file belongs to Python or to a package, and not to somebody's project."""
    path = os.path.realpath(path)
    if "site-packages" in path or "dist-packages" in path or path.startswith(LIBRARY):
        return True
    homes = {sys.prefix, sys.base_prefix}
    while os.path.dirname(path) != path:
        name, path = os.path.basename(path), os.path.dirname(path)
        if name.lower() in PARTS and (path in homes or os.path.exists(os.path.join(path, "pyvenv.cfg"))):
            return True
    return False


# The folders of an environment. A project can have its environment in its own main folder.
PARTS = ("bin", "sbin", "scripts", "lib", "lib64", "libexec", "library", "share")
LIBRARY = os.path.join(os.path.realpath(os.path.dirname(os.__file__)), "")


def main_of(args):
    """What Python was told to run: ("code", text), ("module", name), ("file", path) or ("input", "")."""
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-":
            break
        if not a.startswith("-"):
            return "file", a
        i += 1
        if a.startswith("--"):
            i += a == "--check-hash-based-pycs"
            continue
        for at, letter in enumerate(a[1:], 2):
            if letter in "cm":
                return "code" if letter == "c" else "module", a[at:] or "".join(args[i : i + 1])
            if letter in "WX":
                i += not a[at:]
                break
    return "input", ""


def decide(args, since, parent):
    """How to watch this program, and what its own children should know about it.

    "all": every step counts, for code the agent wrote. "some": a step counts when code that the agent
    wrote leads to it. "": not at all.
    """
    kind, what = main_of(args)
    if kind in ("code", "input"):
        if what.startswith("from multiprocessing.resource_tracker"):
            return "", parent
        return parent, parent
    if kind == "module":
        base = os.path.join(os.getcwd(), *what.split("."))
        for path in (base + ".py", os.path.join(base, "__main__.py")):
            if os.path.exists(path):
                kind, what = "file", path
                break
    if kind == "file":
        path = os.path.join(what, "__main__.py") if os.path.isdir(what) else what
        if is_new(path, since):
            return "all", "all"
        if not installed(path):
            return "some", "some"
    name = os.path.basename(what).lower().replace(".exe", "").replace("-script.py", "")
    return ("some", "some") if name.split(".")[0] in RUNNERS or name in RUNNERS else ("", "")


def start():
    given = os.environ.get(NAME, "").split(" ")
    program = os.path.basename(sys.executable or "").lower()
    if len(given) != 8 or sys.version_info < (3, 10) or not ("python" in program or "pypy" in program):
        return
    args = sys.orig_argv[1:]
    how, children = decide(args, float(given[2]), given[3])
    given[3] = children
    os.environ[NAME] = " ".join(given)
    if not how:
        return
    import importlib.util

    folder = os.path.dirname(HERE)
    if "askmefirst" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            "askmefirst", os.path.join(folder, "__init__.py"), submodule_search_locations=[folder]
        )
        sys.modules["askmefirst"] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules["askmefirst"])
    from askmefirst import _scripts

    _scripts.wake(given, how, *main_of(args))


def go_on():
    """Run the sitecustomize that would have run without this one."""
    from importlib.machinery import PathFinder

    spec = PathFinder.find_spec("sitecustomize", sys.path)
    if spec is None or spec.loader is None:
        return
    import importlib.util

    sys.modules["sitecustomize"] = module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)


if __name__ == "sitecustomize":
    sys.path[:] = [p for p in sys.path if os.path.abspath(p) != HERE]
    try:
        start()
    except Exception as e:
        sys.stderr.write("askmefirst  can't watch this Python program: {}: {}\n".format(type(e).__name__, e))
    go_on()
