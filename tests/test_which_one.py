"""Questions that could be about more than one place have to name the right one, or all of them."""

import os
import re

import pytest

import askmefirst
from askmefirst import _files, _shell
from askmefirst._shell import command_step
from askmefirst._sql import sql_step


def slashes(text: str) -> str:
    """Windows writes back slashes in the questions."""
    return text.replace(os.sep, "/")


@pytest.fixture(autouse=True)
def project(folder, tmp_path, monkeypatch):
    monkeypatch.setattr(_shell, "WINDOWS", False)
    for name in ("KUBECONFIG", "AWS_PROFILE", "TF_WORKSPACE", "PGHOST", "DATABASE_URL", "IFS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KUBECONFIG", str(tmp_path / "kube"))
    (tmp_path / "kube").write_text("apiVersion: v1\ncurrent-context: prod-eu\n")
    for name in ("a/dist/f", "b/dist/f", "c/other/f", "x y/f", "infra/.terraform/environment", "web/.env"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("x")
    (folder / "infra/.terraform/environment").write_text("production")
    (folder / "web/.env").write_text(
        'DATABASE_URL="postgresql://me:secret@db.example.com:5432/shop"\n', newline="\n"
    )
    outside = tmp_path / "Documents"
    outside.mkdir()
    (outside / "tax.pdf").write_text("x")
    if os.name != "nt":
        (folder / "out").symlink_to(outside)
    (folder / "repo/.git").mkdir(parents=True)
    (folder / "repo/.git/HEAD").write_text("ref: refs/heads/main\n", newline="\n")
    (folder / "repo/.git/config").write_text(
        '[remote "origin"]\n\turl = git@github.com:me/shop.git\n\tfetch = +refs/heads/*\n'
        '[remote "live"]\n\turl = https://me:token@git.example.com:8443/me/live.git\n',
        newline="\n",
    )
    _files.made.clear()
    return folder


SIZE = " and everything in it (1 file, 1 byte)"
A, B = (f"the folder {d}/dist{SIZE}" for d in "ab")
BOTH = f"Delete {A} and {B}"
OVER, SHARED = "Overwrite", "the shared copy of the repository"
LOST = ". Other people's work on it can be lost"
WORDS = {
    # Loops and conditions that can end up in more than one folder
    "for d in a b; do (cd $d && rm -rf dist); done": BOTH,
    'for d in */; do cd "$d"; rm -rf dist; cd ..; done': BOTH,
    "for d in a b; do cd $d; find . -name f -delete; cd ..; done": "Delete every file named f in a and b",
    "if [ -d a ]; then cd a; else cd b; fi; rm -rf dist": f"Delete {B} and {A}",
    "if [ -n $X ]; then cd b; fi; rm -rf dist": f"Delete {B}",
    "D=a; if [ -n $X ]; then D=b; fi; rm -rf $D/dist": f"Delete {B} and {A}",
    "D=a; [ -n $X ] && D=b; rm -rf $D/dist": f"Delete {B} and {A}",
    "case $X in 1) D=a;; *) D=b;; esac; rm -rf $D/dist": BOTH,
    "case $X in\n  1)\n    D=a\n    ;;\n  *)\n    D=b\n    ;;\nesac\nrm -rf $D/dist": BOTH,
    "cd a && make || rm -rf dist b/dist": f"Delete {A} and {B}",
    # Where the way is clear, there is only one
    "cd a || exit 1; rm -rf dist": f"Delete {A}",
    "cd a || { echo no; exit 1; }; rm -rf dist": f"Delete {A}",
    "if [ ! -d a ]; then cd b; exit 1; fi; cd a; rm -rf dist": f"Delete {A}",
    "(cd b; ls); cd a; rm -rf dist": f"Delete {A}",
    "f() {\n cd b\n}\ncd a; rm -rf dist": f"Delete {A}",
    "cd b & cd a; rm -rf dist": f"Delete {A}",
    "cd b | cat; cd a; rm -rf dist": f"Delete {A}",
    # Variables that hold more than one name, or a part of one
    'D="a/dist b/dist"; rm -rf $D': BOTH,
    'F="notes.txt reports/0.csv"; for f in $F; do rm $f; done': "Delete notes.txt and reports/0.csv",
    'D="-rf a/dist"; rm $D': f"Delete {A}",
    'D="x y"; rm -rf "$D"': f"Delete the folder x y{SIZE}",
    'D="x y"; rm -rf $D': f"Delete the folder x y{SIZE}",  # zsh doesn't cut it in two
    "D=a; D+=/dist; rm -rf $D": f"Delete {A}",
    'F=(notes.txt "reports/0.csv"); rm "${F[@]}"': "Delete notes.txt and reports/0.csv",
    "F=(notes.txt); F+=(reports/0.csv); rm ${F[*]}": "Delete notes.txt and reports/0.csv",
    "F=($(ls)); rm ${F[@]}": "Delete ${F[@]}",
    "IFS=,; D=a/dist,b/dist; rm -rf $D": BOTH,
    'D=a; rm -rf "${D:?}"/dist': f"Delete {A}",
    'D=a; rm -rf "${D:-b}/dist"': f"Delete {A}",
    "D=a/; rm -rf ${D%/}/dist": f"Delete {A}",
    "F=notes.txt.bak; rm ${F%.*}": "Delete notes.txt",
    "F=x/y/notes.txt; rm ${F##*/}": "Delete notes.txt",
    "F=v1-notes.txt; rm ${F#v1-}": "Delete notes.txt",
    'rm -rf "${NOT_SET:-a}/dist"': "Delete ${NOT_SET:-a}/dist",
    "rm -rf $(pwd)/a/dist": f"Delete {A}",
    'rm "$(dirname a/x)"/dist/f': "Delete a/dist/f",
    "cd a && rm -rf $(cd .. && pwd)/b/dist": f"Delete {B}",
    "cd a && X=$(cd ../b && pwd) && rm -rf dist": f"Delete {A}",
    "rm $(cat list.txt)": "Delete $(cat list.txt)",
    # Links
    "rm -rf */": "Delete 8 folders and everything in them: a (1 file, 1 byte), b (1 file, 1 byte), "
    "c (1 file, 1 byte), infra (1 file, 10 bytes), repo (2 files, 169 bytes), reports (3 files, 120 bytes), web (1 file, 63 bytes), "
    "x y (1 file, 1 byte) and the link out",
    "rm -rf out": "Delete the link out",
    "rm out/tax.pdf": "Delete out/tax.pdf (really {home}/Documents/tax.pdf)",
    "rm -rf out/*": "Delete out/tax.pdf (really {home}/Documents/tax.pdf)",
    "rm -rf out/": f"Delete the folder {{home}}/Documents{SIZE}",
    "rm -rf out/../Documents": f"Delete the folder {{home}}/Documents{SIZE}",
    "cd out && rm -rf ../Documents": f"Delete the folder {{home}}/Documents{SIZE}",
    "cd out && cd .. && rm notes.txt": "Delete notes.txt",
    "find out/ -type f -delete": "Delete every matching file in {home}/Documents",
    # Which cluster, account or database
    "kubectl delete pod web -n shop": "Delete pod web in the namespace shop from the Kubernetes cluster prod-eu",
    "kubectl --context dev delete pods --all": "Delete all pods from the Kubernetes cluster dev",
    "kubectl delete pods -l app=web": "Delete pods with the label app=web from the Kubernetes cluster prod-eu",
    "KUBECONFIG=/nowhere kubectl delete ns x": "Delete ns x from the Kubernetes cluster",
    "terraform -chdir=infra destroy": "Take down everything Terraform manages in infra, in the workspace production",
    "cd infra && terraform destroy": "Take down everything Terraform manages in infra, in the workspace production",
    "TF_WORKSPACE=dev terraform destroy": "Take down everything Terraform manages here, in the workspace dev",
    "AWS_PROFILE=prod aws s3 rm s3://b/x": "Delete s3://b/x from Amazon S3, with the AWS profile prod",
    "gcloud sql instances delete x --project p": "Delete x (sql instances) in the cloud, in the project p",
    "heroku apps:destroy shop --confirm shop": "Delete the Heroku app shop and its data",
    "heroku pg:reset DATABASE_URL -a shop": "Delete everything in the database of the Heroku app shop",
    "cd web && npx prisma migrate reset --force": "Delete everything in the database shop on db.example.com "
    "(prisma migrate reset)",
    "cd web && supabase db reset": "Delete everything in the database (supabase db reset)",
    "DATABASE_URL=mysql://me@h.example/shop rails db:drop": "Delete everything in the database shop on h.example "
    "(rails db:drop)",
    "dropdb -h db.example.com shop": "Delete the whole database shop on db.example.com",
    "psql -h db.example.com -d shop -c 'DROP TABLE a' -c 'TRUNCATE b CASCADE'": "Delete the whole table a; Delete "
    "every row in b and in every table that refers to it in the database shop on db.example.com",
    'U=postgres://me:pw@127.0.0.1/dev; psql "$U" -c "DROP TABLE a"': "Delete the whole table a in the database dev "
    "on localhost",
    'psql "$NOT_SET" -c "DROP TABLE a"': "Delete the whole table a",
    'for t in a b; do psql shop -c "DROP TABLE $t"; done': "Delete the whole table a; "
    "Delete the whole table b in the database shop",
    # Which branch and which repository
    "cd repo && git push -f": f"{OVER} the branch main in {SHARED} me/shop on github.com{LOST}",
    "git -C repo push -f live HEAD": f"{OVER} the branch main in {SHARED} me/live on git.example.com{LOST}",
    "cd repo && git push -f elsewhere x": f"{OVER} x in {SHARED}{LOST}",
    "git push -f": f"{OVER} this branch in {SHARED}{LOST}",
    "git -C repo clean -fdx": "Delete every file Git isn't tracking in repo",
    "cd repo && git checkout -- .": "Throw away uncommitted changes in repo",
    "for d in a b; do (cd $d; git reset --hard); done": "Throw away all changes that aren't committed in a and b",
    "B=x; cd repo; git branch -D $B": "Delete the branch x in repo, even if it isn't merged",
    "git reset --hard": "Throw away all changes that aren't committed",
    "redis-cli -h cache.example.com FLUSHALL": "Delete everything in the Redis database on cache.example.com",
}


@pytest.mark.parametrize("command", WORDS)
def test_words(command, tmp_path):
    if os.name == "nt" and ("out" in command or "*/]" in f"{command}]"):
        pytest.skip("links need more rights there")
    assert slashes(command_step(command).what) == slashes(WORDS[command].replace("{home}", str(tmp_path)))


@pytest.mark.parametrize("command", ["cd b & rm -rf dist", "cd b | rm -rf dist", "(cd b; ls); rm -rf dist"])
def test_a_folder_that_only_another_shell_went_to(command):
    assert command_step(command) is None


@pytest.mark.skipif(os.name == "nt", reason="links need more rights there")
def test_python_and_a_link(owner, project):
    import shutil

    for name in ("out/tax.pdf", "out/"):
        owner.says = False
        with pytest.raises(askmefirst.NotApproved):
            (shutil.rmtree if name == "out/" else os.remove)(name)
    first, second = map(slashes, owner.questions[:2])
    assert first.startswith("Delete out/tax.pdf (really ")
    assert second.endswith("/Documents and everything in it (1 file, 1 byte)")
    assert "out" not in second.split("/Documents")[0].rpartition("/")[2]


@pytest.mark.skipif(os.name == "nt", reason="links need more rights there")
@pytest.mark.parametrize(
    "command",
    [
        "mv notes.txt {to} && rm {there}/notes.txt",
        "mv notes.txt {to} && cd {there} && rm notes.txt",
        "mv notes.txt {to}/new.txt && rm {there}/new.txt",
        "mkdir {to}/new && mv notes.txt {there}/new && rm {to}/new/notes.txt",
        "mkdir {to}/new && cd {there}/new && rm ../../work/notes.txt",
        "mv notes.txt {to} && mv {there}/notes.txt {to}/b.txt && rm {there}/b.txt",
        "mv notes.txt {to} && rm -rf {there}/*.txt",
        "mv notes.txt reports/ && mv reports {to} && rm -rf {there}/reports",
        "echo 'rm notes.txt' > {to}/x.sh && bash {there}/x.sh",
        "mv -t {to} notes.txt && rm {there}/notes.txt",
        "git mv notes.txt {to} && rm -r {there}/*",
        "mv notes.txt {to} && find {there} -name '*.txt' -delete",
    ],
)
def test_a_file_that_goes_through_a_link(command, project, tmp_path):
    """/tmp is a link on every Mac."""
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    ways = [tmp_path / "link", f"{tmp_path}/link/", tmp_path / "real", f"{tmp_path}/link/../link", "../link/"]
    for to in ways:
        for there in ways:
            step = command_step(command.replace("{to}", str(to)).replace("{there}", str(there)))
            assert step and re.search(r"notes\.txt|reports|every file", step.what), (to, there, step)


def test_a_long_script_never_hides_a_payment(project, monkeypatch):
    lines = [f"rm -rf {'long-name-' * 6}{n}" for n in range(60)]
    for n in range(60):
        (project / f"{'long-name-' * 6}{n}").mkdir()
        (project / f"{'long-name-' * 6}{n}" / "f").write_text("x")
    _files.made.clear()
    said = command_step("; ".join([*lines, "npm publish"])).what
    assert said.startswith("Publish this package to npm; Delete the folder ")
    assert said.endswith(" more steps") and len(said) < 1_700


def test_a_payment_after_a_delete_when_only_payments_ask(folder):
    asked = []
    askmefirst.on("pay", answer=lambda step: asked.append(step.kind) or False)
    with pytest.raises(askmefirst.NotApproved):
        os.system("rm notes.txt; stripe charges create --amount 100")
    assert asked == ["pay"]
    assert (folder / "notes.txt").exists()


SQL = {
    "WITH old AS (DELETE FROM users RETURNING *) SELECT count(*) FROM old": "Delete every row in users",
    "WITH old AS (DELETE FROM users WHERE id = 1 RETURNING *) SELECT * FROM old": None,
    "TRUNCATE users CASCADE": "Delete every row in users and in every table that refers to it",
}


@pytest.mark.parametrize("sql", SQL)
def test_sql(sql):
    step = sql_step(sql)
    assert (step and step.what) == SQL[sql]
