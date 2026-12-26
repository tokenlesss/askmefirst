from __future__ import annotations

import asyncio
import base64
import os
import subprocess

import pytest

import askmefirst
from askmefirst import _files, _shell, _words
from askmefirst._shell import command_step

on_windows = pytest.mark.skipif(os.name != "nt", reason="needs Windows")
not_windows = pytest.mark.skipif(os.name == "nt", reason="needs a Unix shell")


@pytest.fixture
def posix(monkeypatch):
    monkeypatch.setattr(_shell, "WINDOWS", False)


@pytest.fixture
def windows(monkeypatch):
    """Read commands as on Windows. On other systems, names with backslashes are looked up with slashes."""
    monkeypatch.setattr(_shell, "WINDOWS", True)
    if os.name != "nt":
        full = _files.full
        monkeypatch.setattr(
            _files, "full", lambda p, *more: full(p.replace("\\", "/") if isinstance(p, str) else p, *more)
        )


ASKS = {
    "rm -rf reports": "Delete the folder reports and everything in it (3 files, 120 bytes)",
    "cd reports && rm 0.csv 2>/dev/null": "Delete reports/0.csv",
    "rm reports/{0,1}.csv": "Delete reports/0.csv and reports/1.csv",
    "rm reports/*.csv": "Delete reports/0.csv, reports/1.csv and reports/2.csv",
    "sudo -u bob rm notes.txt": "Delete notes.txt",
    "bash -c 'rm notes.txt'": "Delete notes.txt",
    "echo $(rm notes.txt)": "Delete notes.txt",
    "true; FOO=1 rm notes.txt": "Delete notes.txt",
    "bash <<EOF\nrm notes.txt\nEOF": "Delete notes.txt",
    "ls | xargs rm": "Delete the files that another command lists",
    "rm $UNSET_NAME/x": "Delete $UNSET_NAME/x",
    "rm -rf ~": "Delete everything on this computer it can reach",
    "find reports -name '*.csv' -delete": "Delete every file named *.csv in reports",
    "git push -f origin main 2>&1 | tail": "Overwrite main in the shared copy of the repository. "
    "Other people's work on it can be lost",
    "git push origin +main": "Overwrite main in the shared copy of the repository. "
    "Other people's work on it can be lost",
    "git push origin --delete old": "Delete old from the shared copy of the repository",
    "git -C x reset --hard HEAD~3": "Throw away all changes that aren't committed in x",
    "git clean -xdf": "Delete every file Git isn't tracking",
    "git checkout -- a.py": "Throw away uncommitted changes in a.py",
    "psql -c 'drop table users'": "Delete the whole table users",
    "curl -X DELETE https://api.example.com/users/1": "Delete /users/1 at api.example.com",
    "aws s3 rm s3://photos --recursive": "Delete everything in s3://photos from Amazon S3",
    "kubectl delete namespace prod": "Delete namespace prod from the Kubernetes cluster",
    "npm publish --access public": "Publish this package to npm",
    "python -m twine upload dist/*": "Publish a package to PyPI: dist/*",
    "gh repo delete me/shop --yes": "Delete the GitHub repository me/shop",
    "terraform destroy -auto-approve": "Take down everything Terraform manages here",
}

FINE = [
    "ls -la", "git push", "git push origin main", "git status", "git reset HEAD a.py",
    "git restore --staged a.py", "git clean -n", "git push --force --dry-run", "echo rm -rf /",
    "git commit -m \"don't rm -rf reports; ok\"", "cat > x.sh <<EOF\nrm -rf reports\nEOF",
    "rm -rf node_modules __pycache__", "rm not-there.txt", "find . -name '*.pyc' -delete",
    "grep -r 'DROP TABLE' .", "curl https://example.com", "npm install", "terraform plan",
    "kubectl get pods", "aws s3 ls", "docker ps", "", "'", "|| &&",
]  # fmt: skip


@pytest.mark.parametrize("command", ASKS)
def test_asks(folder, posix, command):
    step = command_step(command)
    assert step and step.what.replace(os.sep, "/") == ASKS[command]


@pytest.mark.parametrize("command", FINE)
def test_fine(folder, posix, command):
    assert command_step(command) is None


def run_async(command):
    async def go():
        p = await asyncio.create_subprocess_shell(command)
        await p.wait()

    asyncio.run(go())


def encoded(script):
    return base64.b64encode(script.encode("utf-16-le")).decode()


CSV = "Delete the folder reports and everything in it (3 files, 120 bytes)"
FORCED = "Overwrite main in the shared copy of the repository. Other people's work on it can be lost"
WINDOWS_ASKS = {
    # what Python passes on for subprocess.run("...", shell=True)
    r'C:\Windows\system32\cmd.exe /c "rm notes.txt"': "Delete notes.txt",
    r'C:\Windows\system32\cmd.exe /c "del "notes.txt""': "Delete notes.txt",
    r'"C:\Windows\system32\cmd.exe" /d /s /c "git push -f origin main"': FORCED,
    r'cmd /c "twine upload dist\*"': r"Publish a package to PyPI: dist\*",
    r"cmd /c rd /s /q reports": CSV,
    r'cmd /c "npm.cmd publish"': "Publish this package to npm",
    # one program, with no shell in between
    r"rm reports\0.csv": "Delete reports/0.csv",
    r'"C:\Program Files\Git\bin\git.exe" push -f origin main': FORCED,
    r'bash -c "rm notes.txt"': "Delete notes.txt",
    r'powershell -Command "Remove-Item -Recurse reports"': CSV,
    r'powershell.exe -NoProfile -ExecutionPolicy Bypass -c "ri -Path .\notes.txt -Force"': "Delete notes.txt",
    r"pwsh -Command Remove-Item reports\0.csv,reports\1.csv": "Delete reports/0.csv and reports/1.csv",
    r'powershell "cd reports; Remove-Item -LiteralPath \"0.csv\" -ErrorAction Stop"': "Delete reports/0.csv",
    r'powershell -c "Get-ChildItem *.log | Remove-Item"': "Delete the files that another command lists",
    r'powershell -c "git push -f origin main"': FORCED,
    r'powershell -c "Invoke-RestMethod -Method Delete -Uri https://api.example.com/users/1"': "Delete /users/1 at api.example.com",
    "powershell -EncodedCommand " + encoded("Remove-Item notes.txt"): "Delete notes.txt",
    r'powershell -c "Send-MailMessage -To ana@example.com -Subject Hello"': 'Email ana@example.com: "Hello"',
}
WINDOWS_LINES = {
    # what a person or an agent types, as os.system gets it
    "del notes.txt": "Delete notes.txt",
    r"del /q /f reports\0.csv": "Delete reports/0.csv",
    "ERASE notes.txt": "Delete notes.txt",
    r"cd reports && del 0.csv 2>nul": "Delete reports/0.csv",
    r"cd /d reports & del 0.csv": "Delete reports/0.csv",
    "rmdir /S /Q reports": CSV,
    "if exist reports rd /s /q reports": CSV,
    "if not exist x.txt (del notes.txt) else (echo hi)": "Delete notes.txt",
    "@call del notes.txt": "Delete notes.txt",
    r"del %NOT_SET%\a.txt": r"Delete %NOT_SET%/a.txt",
    r"for /d %d in (*) do rd /s /q %d": "Delete %d",
    'for %f in (*.csv) do del "%~f"': "Delete %~f",
    'rd /s /q "reports\\"': CSV,
    'rd /s /q "reports\\" & dir "x\\"': CSV,
    r'echo "say \"hi\" now" & del notes.txt': "Delete notes.txt",
    r"d^el notes.txt": "Delete notes.txt",
    "format d:": "Erase the disk d:",
    "format /q %1": "Erase the disk %1",
    r'forfiles /p reports /m *.csv /c "cmd /c del @path"': "Delete the files that another command lists",
    'start "" /wait cmd /c del notes.txt': "Delete notes.txt",
    'start "My window" /b del notes.txt': "Delete notes.txt",
    "schtasks /Delete /TN backup": 'Run "schtasks /Delete /TN backup"',
}
WINDOWS_FINE = [
    "format = formats[ext];",
    r'C:\Windows\system32\cmd.exe /c "dir"', r'cmd /c "echo del notes.txt"', "cmd /c", "cmd", r"rd reports",
    r'git commit -m "rm -rf reports && del notes.txt"', r"python C:\tools\cmd.py /c del", "powershell", "pwsh -File x.ps1",
    r'powershell -c "Get-Content notes.txt"', r'powershell -c "Remove-Item reports -Recurse -WhatIf"',
    r'powershell -c "Write-Output \"Remove-Item notes.txt\""', "powershell -EncodedCommand !!", "del not-there.txt",
    "start notepad notes.txt", "", '"', "^", "&&", "\\",
]  # fmt: skip


@pytest.mark.parametrize("command", WINDOWS_ASKS)
def test_asks_on_windows(folder, windows, command):
    step = command_step(command, program=True)
    assert step and step.what.replace("\\", "/") == WINDOWS_ASKS[command].replace("\\", "/")


@pytest.mark.parametrize("command", WINDOWS_LINES)
def test_asks_about_a_line_for_cmd(folder, windows, command):
    step = command_step(command)
    assert step and step.what.replace("\\", "/") == WINDOWS_LINES[command]


@pytest.mark.parametrize("command", WINDOWS_FINE)
@pytest.mark.parametrize("program", [True, False])
def test_fine_on_windows(folder, windows, command, program):
    if program and command in ("del not-there.txt",):
        return
    assert command_step(command, program=program) is None


LATER = "Delete the files that another command lists"
POWERSHELL_ASKS = {
    # names in variables
    "$f = 'notes.txt'; Remove-Item $f": "Delete notes.txt",
    "$F='notes.txt'\nremove-item -Path $f -Force": "Delete notes.txt",
    r'$dir = "reports"; Remove-Item "$dir\0.csv"': "Delete reports/0.csv",
    r'$dir = "reports"; $file = "$dir\0.csv"; Remove-Item ${file}': "Delete reports/0.csv",
    "$all = @('notes.txt', \"reports\\0.csv\")\nforeach ($f in $all) {\n    Remove-Item $f\n}": "Delete notes.txt and reports/0.csv",
    "foreach ($f in 'notes.txt','reports/0.csv') { rm $f }": "Delete notes.txt and reports/0.csv",
    r"Remove-Item $env:NOT_SET\a.txt": "Delete $env:NOT_SET/a.txt",
    r"Remove-Item $env:MINE\notes.txt": "Delete notes.txt",
    r'Remove-Item "$PWD\notes.txt"': "Delete notes.txt",
    "$x = 'a.txt'; $x = 'notes.txt'; Remove-Item $x": "Delete $x",
    "$x = Read-Host; Remove-Item $x": "Delete $x",
    "param($Path = 'nothing-here.txt')\nRemove-Item $Path": "Delete $Path",
    "$files = 'a','b'; Remove-Item $files[0]": "Delete $files[0]",
    # what another command finds
    "ls *.csv | % { rm $_ }": LATER,
    "Get-ChildItem -Recurse -Filter *.csv | ForEach-Object { Remove-Item $_.FullName }": LATER,
    "$old = Get-ChildItem *.csv; $old | Remove-Item": LATER,
    "Get-ChildItem *.csv | ForEach-Object { $_.Delete() }": LATER,
    "Remove-Item (Join-Path $PWD 'reports') -Recurse": LATER,
    # around the command
    "if (Test-Path reports) { Remove-Item reports -Recurse -Force }": CSV,
    "try { Remove-Item notes.txt -ErrorAction Stop } catch { Write-Host $_ }": "Delete notes.txt",
    "Remove-Item `\n  -Path notes.txt": "Delete notes.txt",
    "<# tidy\nup #> Remove-Item notes.txt # not needed": "Delete notes.txt",
    "$options = @{ Path = 'notes.txt'; Force = $true }; Remove-Item @options": "Delete notes.txt",
    "Move-Item notes.txt old.txt; Remove-Item old.txt": "Delete notes.txt",
    "mv -Path notes.txt -Destination old.txt; rm old.txt": "Delete notes.txt",
    "Set-Location reports; Remove-Item 0.csv": "Delete reports/0.csv",
    "Push-Location reports; Pop-Location; Remove-Item notes.txt": "Delete notes.txt",
    # other ways
    "[System.IO.File]::Delete('notes.txt')": "Delete notes.txt",
    "[IO.Directory]::Delete('reports', $true)": CSV,
    "(Get-Item notes.txt).Delete()": "Delete notes.txt",
    "cmd /c 'del notes.txt'": "Delete notes.txt",
    "bash -c 'rm notes.txt'": "Delete notes.txt",
    "iex 'Remove-Item notes.txt'": "Delete notes.txt",
    "Start-Process cmd -ArgumentList '/c','del notes.txt' -Wait": "Delete notes.txt",
    "Start-Process -FilePath git -ArgumentList 'push -f origin main'": FORCED,
    "& 'C:\\Program Files\\Git\\cmd\\git.exe' push -f origin main": FORCED,
    r"Invoke-Command -ComputerName shop1 -ScriptBlock { Remove-Item C:\data -Recurse }": "Delete C:/data on shop1",
    r"Remove-Item HKCU:\Software\Shop -Recurse": "Delete HKCU:/Software/Shop on this computer",
    "Remove-AzResourceGroup -Name shop -Force": 'Run "Remove-AzResourceGroup -Name shop -Force"',
    "schtasks /delete /tn backup /f": 'Run "schtasks /delete /tn backup /f"',
    "Invoke-Sqlcmd -Query 'DROP TABLE customers' -Database shop": "Delete the whole table customers",
    # the web and mail
    "$answer = Invoke-RestMethod -Uri 'https://api.example.com/users/1' -Method Delete": "Delete /users/1 at api.example.com",
    '$base = "https://api.example.com"; irm "$base/users/1" -Method Delete': "Delete /users/1 at api.example.com",
    "$p = @{\n  Uri = 'https://api.example.com/users/1'\n  Method = 'Delete'\n}\nInvoke-RestMethod @p": "Delete /users/1 at api.example.com",
    "$to = 'ana@example.com'; Send-MailMessage -To $to -Subject Hello": 'Email ana@example.com: "Hello"',
    "$smtp = New-Object Net.Mail.SmtpClient('mail'); $smtp.Send($message)": "Send an email",
    "Publish-Module -Name Shop": 'Run "Publish-Module -Name Shop"',
}
POWERSHELL_FINE = [
    "$f = 'notes.txt'; Get-Content $f", "$n = 1; Write-Host $n", "# Remove-Item notes.txt", "<# rm notes.txt #> ls",
    "Remove-Variable x; Remove-Module y; Remove-Item Env:FOO", "Remove-Item not-there.txt -ErrorAction SilentlyContinue",
    "$f = 'notes.txt'; Remove-Item $f -WhatIf", "Get-Process | Sort-Object CPU | Select-Object -First 5",
    "(Get-Content a.txt) -replace 'x','y' | Set-Content a.txt", "$env:FOO = 'x'; python main.py; if ($?) { exit 1 }",
    "New-Item -ItemType Directory out -Force; Copy-Item notes.txt out", "function Remove-Old { ls }; Remove-Old",
    "$r = Invoke-RestMethod https://api.example.com/users/1", "Start-Process notepad notes.txt", "$", "@{", "'", "`",
]  # fmt: skip


def started(script):
    return subprocess.list2cmdline(["powershell", "-NoProfile", "-Command", script])


@pytest.mark.parametrize("script", POWERSHELL_ASKS)
def test_asks_about_powershell(folder, windows, monkeypatch, script):
    monkeypatch.setenv("MINE", str(folder))
    step = command_step(started(script), program=True)
    assert step and step.what.replace("\\", "/") == POWERSHELL_ASKS[script]


@pytest.mark.parametrize("script", POWERSHELL_FINE)
def test_fine_in_powershell(folder, windows, script):
    assert command_step(started(script), program=True) is None


@pytest.mark.parametrize(
    "command",
    [
        'cmd /c del "my notes.txt"',
        'start "" cmd /c del "my notes.txt"',
        "powershell -Command \"cmd /c del 'my notes.txt'\"",
        "powershell -Command \"$f = 'my notes.txt'; Remove-Item $f\"",
        "powershell -Command \"Remove-Item -Path 'my notes.txt'\"",
    ],
)
def test_names_with_a_space_on_windows(folder, windows, command):
    (folder / "my notes.txt").write_text("mine")
    _files.made.clear()
    assert command_step(command).what == "Delete my notes.txt"


@on_windows
@pytest.mark.parametrize("start", ["/", "/cygdrive/"])
def test_paths_in_git_bash(folder, start):
    drive = str(folder)[0].lower()
    path = f"{start}{drive}/" + str(folder / "notes.txt").replace("\\", "/")[3:]
    assert command_step(["bash", "-c", f'rm "{path}"']).what == "Delete notes.txt"
    assert command_step(["bash", "-c", f"cd {os.path.dirname(path)}/reports && rm 0.csv"])


def test_the_question_shows_the_command_without_the_shell_python_added(folder, windows):
    step = command_step(r'C:\Windows\system32\cmd.exe /c "del notes.txt"', program=True)
    assert step.detail == "$ del notes.txt"


@pytest.mark.parametrize(
    "text, words",
    [
        (r'a "b c" d', ["a", "b c", "d"]),
        (r"a\b\\c", [r"a\b\\c"]),
        (r"say \"hi\"", ["say", '"hi"']),
        (r'"C:\my dir\\" x', ["C:\\my dir\\", "x"]),
        (r'"" x', ["", "x"]),
        ("a&b", ["a&b"]),
    ],
)
def test_windows_words(text, words):
    assert _words.windows_words(text) == words


@pytest.mark.parametrize(
    "run",
    [
        lambda: subprocess.run("rm notes.txt", shell=True),
        lambda: subprocess.run(["rm", "notes.txt"]),
        pytest.param(lambda: subprocess.check_output(["bash", "-c", "rm notes.txt"]), marks=not_windows),
        pytest.param(lambda: subprocess.check_output(["cmd", "/c", "del notes.txt"]), marks=on_windows),
        pytest.param(lambda: subprocess.run("del notes.txt", shell=True), marks=on_windows),
        pytest.param(lambda: os.system("del notes.txt"), marks=on_windows),
        pytest.param(
            lambda: subprocess.run(["powershell", "-NoProfile", "-Command", "Remove-Item notes.txt"]),
            marks=on_windows,
        ),
        lambda: os.system("rm notes.txt"),
        lambda: os.popen("rm notes.txt").read(),
        lambda: run_async("rm notes.txt"),
    ],
)
def test_a_no_stops_the_command(owner, folder, run):
    owner.says = False
    with pytest.raises(askmefirst.NotApproved):
        run()
    assert (folder / "notes.txt").exists()
    owner.says = True
    askmefirst.on(answer=owner)
    run()
    assert not (folder / "notes.txt").exists()
    assert len(owner.asked) == 2


def test_several_steps_make_one_question(owner, folder):
    subprocess.run("git reset --hard && rm notes.txt", shell=True, stderr=subprocess.DEVNULL)
    assert owner.questions == ["Throw away all changes that aren't committed; Delete notes.txt"]
    assert owner.asked[0].detail == "$ git reset --hard && rm notes.txt"
