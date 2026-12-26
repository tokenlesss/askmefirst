"""Saying which cluster, workspace, account or database a command is about.

The commands for the real one and for the one to test with look the same, and mixing them up is how
the worst accidents happen.
"""

from __future__ import annotations

import os
import re
from dataclasses import replace
from typing import TYPE_CHECKING

from . import _files
from ._flow import folders, top_of_repository
from ._sql import place, place_of
from ._step import Step, clean, listing

if TYPE_CHECKING:
    from ._shell import Here

KUBERNETES = "from the Kubernetes cluster"
RESETS = "Delete everything in the database ("


def named(step: Step, name: str, args: list[str], here: Here) -> Step:
    """The same step, with where it happens as far as that can be told."""
    from ._powershell import filled
    from ._tools import option

    if name in ("kubectl", "oc", "helm") and KUBERNETES in step.what:
        said = kubernetes(step.what, [filled(a, here) for a in args], here)
    elif name == "git":
        said = git(step.what, args, here)
    elif name in ("terraform", "tofu"):
        said = terraform(step.what, option(args, "-chdir"), here)
    elif name == "heroku":
        app = option(args, "-a", "--app") or next((a for a in args[1:] if a[:1] != "-"), "")
        said = step.what.replace("a Heroku", f"the Heroku app {clean(app, 60)}" if app else "a Heroku")
        said = re.sub(r"(app \S+) (app|database)", r"\1", said)
        if "everything" in step.what and app:
            said = f"Delete everything in the database of the Heroku app {clean(app, 60)}"
    elif step.what.startswith(RESETS):
        said = step.what
        if at := project_database(step.what, here):
            said = said.replace("the database (", f"{at.removeprefix(' in ')} (") if " in " in at else said
    elif name == "aws":
        account = option(args, "--profile") or value("AWS_PROFILE", here)
        said = step.what + (f", with the AWS profile {clean(account, 60)}" if account else "")
    elif name == "gcloud":
        project = option(args, "--project") or value("CLOUDSDK_CORE_PROJECT", here)
        said = step.what + (f", in the project {clean(project, 60)}" if project else "")
    else:
        return step
    return replace(step, what=said)


def value(name: str, here: Here) -> str:
    known = here.given.get(name) or here.names.get(name) or [here.env.get(name) or ""]
    return known[0] if len(known) == 1 and not here.place else ""


def kubernetes(said: str, args: list[str], here: Here) -> str:
    from ._tools import option

    space = option(args, "-n", "--namespace")
    cluster = option(args, "--context", "--kube-context", "--cluster")
    if not cluster and not here.place:
        path = option(args, "--kubeconfig") or value("KUBECONFIG", here) or "~/.kube/config"
        full = _files.full(path.split(os.pathsep)[0], here.cwd or "/")
        m = re.search(r"^current-context:\s*(.+)$", _files.text_of(full or ""), re.M)
        cluster = m[1].strip().strip("\"'") if m else ""
    if "--all" in args:
        said = said.replace("Delete ", "Delete all ", 1)
    if select := option(args, "-l", "--selector"):
        said = said.replace(f" {clean(select, 60)} ", " ", 1)
        said = said.replace(f" {KUBERNETES}", f" with the label {clean(select, 60)} {KUBERNETES}")
    if space:
        said = said.replace(KUBERNETES, f"in the namespace {clean(space, 60)} {KUBERNETES}")
    return said.replace(KUBERNETES, f"{KUBERNETES} {clean(cluster, 80)}" if cluster else KUBERNETES)


def git(said: str, args: list[str], here: Here) -> str:
    """Which branch, which repository and which folder."""
    from ._tools import option, plain

    places = [] if here.place else folders(here)
    moved = False
    while args and args[0][:1] == "-":
        if args[0] in ("-C", "--work-tree") or args[0].startswith("--work-tree="):
            to = option(args, "-C", "--work-tree")
            places = [p for f in places if (p := _files.full(to, f))]
            moved = "$" in to
        args = args[2:] if args[0] in ("-C", "-c", "--git-dir", "--work-tree") else args[1:]
    if not places or moved:
        return said
    if args[:1] != ["push"]:
        start = os.path.normcase(os.path.abspath(_files.here()))
        if all(os.path.normcase(p) == start for p in places):
            return said
        where = listing([_files.named(p, False) for p in places])
        at = next((i for w in (", even if", ", with any") if (i := said.find(w)) > 0), len(said))
        return f"{said[:at].removesuffix(' in .')} in {where}{said[at:]}"
    top = top_of_repository(places[0]) if len(places) == 1 else None
    kept = os.path.join(top, ".git") if top else ""
    if os.path.isfile(kept):  # a worktree
        kept = os.path.join(top or "", _files.text_of(kept).partition("gitdir:")[2].strip())
    head = _files.text_of(os.path.join(kept, "HEAD")) if kept else ""
    if head.startswith("ref: refs/heads/"):
        branch = f"Overwrite the branch {clean(head[16:], 80)} in "
        said = said.replace("Overwrite this branch in ", branch).replace("Overwrite HEAD in ", branch)
    remote = next(iter(plain(args[1:], {"-o", "--push-option", "--repo", "--receive-pack"})), "origin")
    if kept and not re.search(r"[:/]", remote):
        common = re.sub(r"[/\\]worktrees[/\\][^/\\]+$", "", kept)
        lines = _files.text_of(os.path.join(common, "config"))
        found = re.search(rf"""\[remote "{re.escape(remote)}"\][^\[]*?\n\s*url\s*=\s*(\S+)""", lines)
        remote = found[1] if found else ""
    if m := re.search(r"(?:@|://(?:[^/@]*@)?)([\w.-]+)(?::\d+)?[:/]+(.+?)(?:\.git)?/?$", remote):
        said = said.replace("of the repository", f"of the repository {clean(m[2], 80)} on {clean(m[1], 60)}")
    return said


def terraform(said: str, folder: str, here: Here) -> str:
    at = _files.full(folder or ".", here.cwd) if here.cwd and not here.place else None
    space = value("TF_WORKSPACE", here) or (
        _files.text_of(os.path.join(at, ".terraform", "environment")).strip() if at else ""
    )
    if at and os.path.normcase(at) != os.path.normcase(os.path.abspath(_files.here())):
        said = f"{said.removesuffix(' here')} in {_files.named(at, False)}"
    return said + (f", in the workspace {clean(space, 60)}" if space and space != "default" else "")


def project_database(said: str, here: Here) -> str:
    """The database that Prisma, Rails or Laravel uses in this folder. Others keep it in their own ways."""
    at = here.cwd if here.cwd and not here.place else ""
    kept = _files.text_of(os.path.join(at, ".env")) if at else ""

    def setting(name: str, file: bool = True) -> str:
        m = re.search(rf"""^\s*(?:export\s+)?{name}\s*=\s*["']?([^"'\s#]+)""", kept, re.M) if file else None
        return value(name, here) or (m[1] if m else "")

    if "(prisma " in said:
        schema = "".join(_files.text_of(os.path.join(at, p, "schema.prisma")) for p in ("prisma", "") if at)
        m = re.search(r"""^\s*url\s*=\s*env\(["'](\w+)["']\)""", schema, re.M)
        return place_of(setting(m[1] if m else "DATABASE_URL"))
    if "(artisan " in said:
        return place(setting("DB_HOST"), setting("DB_DATABASE"))
    return place_of(setting("DATABASE_URL", False)) if "(rails " in said else ""


def server(args: list[str], here: Here, name: str = "") -> str:
    """Which database a command such as psql or mysql talks to."""
    from ._powershell import filled
    from ._tools import option, plain

    args = [filled(a, here) for a in args]
    if address := next((a for a in args if re.match(r"\w+(\+\w+)?://", a)), ""):
        return place_of(address)
    if any("$" in a and not re.search(r"\s", a) for a in args):
        return ""  # it can be that
    host = option(args, "-h", "--host") or value("PGHOST", here)
    database = option(args, "-d", "-D", "--dbname", "--database")
    if not database and name in ("psql", "mysql", "mariadb"):
        rest = plain(args, {"-h", "-U", "-u", "-p", "-P", "-c", "-f", "-e", "-v", "-o", "-S", "-L", "--host"})
        database = next((a for a in rest if re.fullmatch(r"[\w-]+", a)), "")
    return place(host, database)
