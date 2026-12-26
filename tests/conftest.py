from __future__ import annotations

import http.server
import json
import os
import socket
import threading
from pathlib import Path

import pytest

import askmefirst
from askmefirst import _core, _files


class Owner:
    """Stands in for the person: records each question and gives the next answer."""

    def __init__(self) -> None:
        self.asked: list[askmefirst.Step] = []
        self.says: object = True

    def __call__(self, step: askmefirst.Step) -> object:
        self.asked.append(step)
        return self.says

    @property
    def questions(self) -> list[str]:
        return [s.what for s in self.asked]


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("ASKMEFIRST_PHONE", raising=False)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    yield
    askmefirst.off()
    _core.state.phone = _core.state.answer = None
    askmefirst.history.clear()
    _files.made.clear()


@pytest.fixture
def folder(tmp_path) -> Path:
    """A folder with files that were there before the program started."""
    work = tmp_path / "work"
    (work / "reports").mkdir()
    for n in range(3):
        (work / "reports" / f"{n}.csv").write_bytes(b"a,b\n" * 10)
    (work / "notes.txt").write_text("mine")
    return work


@pytest.fixture
def owner(folder) -> Owner:
    person = Owner()
    askmefirst.on(answer=person)
    return person


@pytest.fixture
def web(monkeypatch):
    """Makes every host name lead to a local server, which records what arrives."""

    class Got(list):
        port = 0

    got = Got()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            got.append((self.command, self.headers["Host"] + self.path, body))
            out = json.dumps({"id": "ok", "object": "charge"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_DELETE = do_PUT = do_POST

        def log_message(self, *_: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    got.port = server.server_port
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: real("127.0.0.1", port, *a, **k))
    for name in [n for n in os.environ if n.lower().endswith("_proxy")]:
        monkeypatch.delenv(name)
    yield got
    server.shutdown()
    server.server_close()
