"""Phone approvals, against a small stand-in for ntfy and, when NTFY_BIN is set, the real server."""

from __future__ import annotations

import http.server
import io
import json
import os
import queue
import socket
import subprocess
import threading
import time
import urllib.request

import pytest

import askmefirst
from askmefirst import _cli
from askmefirst._channels import Phone, Question, Reply, config_file
from askmefirst._step import Step, short_path


class Standin(http.server.BaseHTTPRequestHandler):
    messages: list[dict]
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        msg = json.loads(body) if self.path == "/" else {"topic": self.path[1:], "message": body}
        msg |= {"id": str(len(self.messages)), "time": int(time.time()), "event": "message"}
        self.messages.append(msg)
        out = json.dumps(msg).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self) -> None:
        topic = self.path[1:].split("/")[0]
        since = self.path.split("since=")[1]
        after = int(since) if since.isdigit() else 0
        self.send_response(200)
        self.send_header("Connection", "close")
        self.end_headers()
        seen = len(self.messages) if since == "none" else 0
        opened = {"id": "x", "event": "open", "time": int(time.time()), "topic": topic}
        try:
            if "poll=1" not in self.path:
                self.wfile.write(json.dumps(opened).encode() + b"\n")
            for _ in range(200):
                new = self.messages[seen:]
                seen += len(new)
                for m in new:
                    if m["topic"] == topic and m["time"] >= after:
                        self.wfile.write(json.dumps(m).encode() + b"\n")
                if "poll=1" in self.path:
                    return
                self.wfile.write(
                    b'{"id":"x","event":"keepalive","topic":"t"}\n'
                )  # the real one does it less often
                self.wfile.flush()
                time.sleep(0.05)
        except OSError:
            pass

    def log_message(self, *_: object) -> None:
        pass


REAL = os.environ.get("NTFY_BIN")


@pytest.fixture(
    params=["standin", pytest.param("real", marks=pytest.mark.skipif(not REAL, reason="set NTFY_BIN"))]
)
def server(request, tmp_path, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    if request.param == "standin":
        kind = type("S", (Standin,), {"messages": []})
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), kind)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{s.server_port}"
        s.shutdown()
        s.server_close()
        return
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = tmp_path / "server.yml"
    config.write_text(  # these tests ask it all the time, and the cache in memory can't take that
        "visitor-request-limit-burst: 100000\n"
        f"cache-file: {tmp_path / 'cache.db'}\n"
        "cache-startup-queries: pragma journal_mode = WAL; pragma busy_timeout = 15000;\n"
    )
    url = f"http://127.0.0.1:{port}"
    p = subprocess.Popen(
        [REAL, "serve", "--config", str(config), "--listen-http", f"127.0.0.1:{port}", "--base-url", url],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    for _ in range(100):
        try:
            urllib.request.urlopen(url + "/v1/health")
            break
        except OSError:
            time.sleep(0.05)
    yield url
    p.terminate()
    p.wait()


def messages(phone: Phone, topic: str = "") -> list[dict]:
    with phone.request(f"/{topic or phone.topic}/json?poll=1&since=all") as r:
        return [json.loads(line) for line in r]


class Owner(threading.Thread):
    """Waits for a question to reach the phone, then taps a button on it."""

    def __init__(self, phone: Phone, button: str, skip: int = 0, read: float = 1.1) -> None:
        super().__init__(daemon=True)
        self.phone, self.button, self.skip, self.read = phone, button, skip, read
        self.got: dict = {}
        self.start()

    def run(self) -> None:
        for _ in range(100):
            if asked := [m for m in messages(self.phone)[self.skip :] if m.get("actions")]:
                self.got = asked[-1]
                break
            time.sleep(0.05)
        time.sleep(0 if self.button == "No" else self.read)
        tap(next(a for a in self.got["actions"] if a["label"] == self.button))


def tap(action: dict) -> None:
    """Exactly what the ntfy app does when a button is tapped."""
    urllib.request.urlopen(
        urllib.request.Request(
            action["url"], action["body"].encode(), action.get("headers") or {}, method=action["method"]
        )
    ).read()


def test_yes(server, folder):
    phone = Phone.new(server)
    askmefirst.on(phone=phone.link, wait=10)
    owner = Owner(phone, "Yes")
    os.remove("notes.txt")
    assert not (folder / "notes.txt").exists()
    assert owner.got["title"].endswith("wants to delete something")
    assert owner.got["message"].startswith("Delete notes.txt")
    assert "Yes to all: every file deleted from the folder" in owner.got["message"]
    assert [a["label"] for a in owner.got["actions"]] == ["Yes", "Yes to all", "No"]
    assert askmefirst.history[-1].how == "phone"


def test_a_long_question_still_arrives(server, folder):
    phone = Phone.new(server)
    for text in ("a" * 9_000, "文" * 3_000):
        step = askmefirst.Step("delete", f"Delete {text}", "$ rm x")
        _, message = phone.compose(step, "No answer in 5 minutes counts as no.")
        assert len(message["message"].encode()) <= 2_800
        assert "more characters)" in message["message"]
        assert message["message"].endswith(f"{os.sep}work\n\nNo answer in 5 minutes counts as no.")
        assert phone.publish(message)["message"] == message["message"]


def test_the_folder_is_named_once(server, folder):
    phone = Phone.new(server)
    everything = askmefirst.Step("delete", "Delete a.txt", alike=f"every file deleted from the folder {folder}")
    for step in (askmefirst.Step("delete", "Delete a.txt"), everything):
        _, message = phone.compose(step, "No answer in 5 minutes counts as no.")
        assert message["message"].count(short_path(folder)) == 1


def test_no(server, folder):
    phone = Phone.new(server)
    askmefirst.on(phone=phone.link, wait=10)
    Owner(phone, "No")
    with pytest.raises(askmefirst.NotApproved, match="The owner said no"):
        os.remove("notes.txt")
    assert (folder / "notes.txt").exists()


def test_yes_to_all(server, folder):
    phone = Phone.new(server)
    askmefirst.on(phone=phone.link, wait=10)
    Owner(phone, "Yes to all")
    os.remove("reports/0.csv")
    os.remove("reports/1.csv")
    assert [a.how for a in askmefirst.history] == ["phone", "all"]


def test_silence_is_no_and_the_phone_is_told(server, folder):
    phone = Phone.new(server)
    askmefirst.on(phone=phone.link, wait=1)
    with pytest.raises(askmefirst.NotApproved, match="didn't answer in time"):
        os.remove("notes.txt")
    last = messages(phone)[-1]
    assert last["title"] == "No answer, so I said no" and last["message"] == "Delete notes.txt"
    assert not last.get("actions")


def test_a_late_tap_or_a_made_up_answer_does_nothing(server, folder):
    phone = Phone.new(server)
    askmefirst.on(phone=phone.link, wait=1)
    for name in ("notes.txt", "reports/0.csv"):
        with pytest.raises(askmefirst.NotApproved):
            os.remove(name)
        tap(next(m for m in reversed(messages(phone)) if m.get("actions"))["actions"][0])  # too late
        for guess in ("yes", "Yes", "", '{"yes": true}'):
            tap({"url": f"{server}/{phone.topic}-r", "body": guess, "method": "POST"})
        assert (folder / name).exists()
    with pytest.raises(askmefirst.NotApproved):  # an instant retry is not a new question
        os.remove("notes.txt")
    assert len([m for m in messages(phone) if m.get("actions")]) == 2


def test_a_double_tap_does_not_answer_the_next_question(server, folder):
    phone = Phone.new(server)
    askmefirst.on(phone=phone.link, wait=20)

    def questions(at_least: int) -> list[dict]:
        for _ in range(200):
            if len(got := [m for m in messages(phone) if m.get("actions")]) >= at_least:
                return got
            time.sleep(0.05)
        raise AssertionError("no question")

    seen = {}

    def owner() -> None:
        first = questions(1)[0]
        time.sleep(1.1)
        tap(first["actions"][0])
        tap(questions(2)[1]["actions"][0])  # at once, so nobody can have read it
        again = questions(3)[2]
        seen.update(again, there=(folder / "reports" / "0.csv").exists())
        tap(questions(2)[1]["actions"][0])  # its old button
        time.sleep(2.1)
        seen["still there"] = (folder / "reports" / "0.csv").exists()
        tap(again["actions"][0])

    thread = threading.Thread(target=owner, daemon=True)
    thread.start()
    os.remove("notes.txt")
    os.remove("reports/0.csv")
    thread.join(20)
    assert not (folder / "notes.txt").exists() and not (folder / "reports" / "0.csv").exists()
    assert seen["there"] and seen["still there"]
    assert "didn't count" in seen["message"] and seen["message"].startswith("Delete ")


def answer_after(*taps: tuple[int, str], asked: tuple[int, float]) -> tuple[bool, list[dict]]:
    """Whether a yes counts, and what was sent to the phone. Each tap is (server time, code)."""
    phone = Phone.new("http://127.0.0.1:9")
    question = Question(phone, Step("delete", "Delete notes.txt"), {"yes": Reply(True, "phone")})
    question.sent, question.when = {"id": "q", "time": asked[0]}, (asked[0], time.monotonic() - asked[1])
    question.asked.set()
    events = [{"event": "open", "time": 1000}] + [
        {"event": "message", "time": when, "message": code} for when, code in taps
    ]
    stream = b"".join(json.dumps(e).encode() + b"\n" for e in events)
    published: list[dict] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Phone, "request", lambda *_, **__: io.BytesIO(stream))
        patch.setattr(Phone, "publish", lambda self, data, *_: published.append(data) or {})
        replies: queue.Queue[Reply] = queue.Queue()
        question.listen(replies, threading.Event(), time.monotonic() + 0.1)
    return not replies.empty(), published


@pytest.mark.parametrize(
    "server, here, counts", [(0, 0.3, False), (1, 0.3, False), (1, 1.2, True), (2, 1.2, True), (90, 90, True)]
)
def test_a_yes_that_is_too_fast(server, here, counts):
    counted, published = answer_after((1000 + server, "yes"), asked=(1000, here))
    assert counted is counts and len(published) == (not counts)
    if not counts:
        assert published[0]["sequence_id"] == "q" and "didn't count" in published[0]["message"]


@pytest.mark.parametrize("gap, counts", [(0, False), (1, False), (2, True)])
def test_a_yes_right_after_a_tap_on_another_question(gap, counts):
    assert answer_after((1050 - gap, "another"), (1050, "yes"), asked=(1000, 50))[0] is counts


def test_it_listens_before_it_asks(folder, monkeypatch):
    """A tap that arrives while askmefirst is still connecting could get lost."""
    order: list[str] = []
    request = Phone.request

    def slow(self: Phone, path: str, data: object = None, timeout: float = 15) -> object:
        if "/json" in path:
            time.sleep(0.3)
        order.append("ask" if data else "listen")
        return request(self, path, data, timeout)

    monkeypatch.setattr(Phone, "request", slow)
    askmefirst.on(phone="http://127.0.0.1:9/askmefirst-x", wait=5)
    with pytest.raises(askmefirst.NotApproved):
        os.remove("notes.txt")
    assert order[:2] == ["listen", "ask"]


def test_a_quick_no_counts(server, folder):
    phone = Phone.new(server)
    askmefirst.on(phone=phone.link, wait=10)
    for name in ("notes.txt", "reports/0.csv"):
        tap({"url": f"{server}/{phone.topic}-r", "body": "another question", "method": "POST"})
        Owner(phone, "No", len(messages(phone)))
        with pytest.raises(askmefirst.NotApproved, match="The owner said no"):
            os.remove(name)


def test_a_phone_that_cannot_be_reached_is_no(folder, capsys):
    askmefirst.on(phone="http://127.0.0.1:9/askmefirst-x", wait=5)
    with pytest.raises(askmefirst.NotApproved):
        os.remove("notes.txt")
    assert "couldn't reach your phone through http://127.0.0.1:9" in capsys.readouterr().err


def test_setting_up_and_forgetting(server, capsys):
    assert _cli.main(["phone", "--server", server]) == 0
    out = capsys.readouterr().out
    saved = Phone.load(True)
    assert saved and saved.server == server and saved.topic in out and "█" in out
    if os.name == "posix":
        assert config_file().stat().st_mode & 0o777 == 0o600
    assert _cli.main(["phone", "--forget"]) == 0
    assert Phone.load(None) is None


@pytest.mark.parametrize(
    "button, said", [("Yes", "It works.\n"), ("No", "That was a no"), ("", "No tap arrived")]
)
def test_the_test_question(server, monkeypatch, capsys, button, said):
    phone = Phone.new(server)
    phone.save()
    monkeypatch.setattr(_cli, "at_terminal", lambda: True)
    monkeypatch.setattr(_cli, "TEST", 10 if button else 1)
    monkeypatch.setattr("builtins.input", lambda _: button and Owner(phone, button, read=0))
    start = time.monotonic()
    assert _cli.main(["phone"]) == (0 if button else 1)
    assert time.monotonic() - start < 5
    assert said in capsys.readouterr().out
    assert (messages(phone)[-1]["title"] == "The test is over") == (not button)


def test_stopping_the_test_question(server, monkeypatch, capsys):
    phone = Phone.new(server)
    phone.save()
    monkeypatch.setattr(_cli, "at_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "")

    def ctrl_c(*_: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("askmefirst._channels.first", ctrl_c)
    assert _cli.main(["phone"]) == 130
    assert messages(phone)[-1]["title"] == "The test is over"


def test_the_environment_can_set_the_phone(monkeypatch):
    monkeypatch.setenv("ASKMEFIRST_PHONE", "https://ntfy.example.com/my-topic")
    monkeypatch.setenv("ASKMEFIRST_TOKEN", "tk_1")
    assert Phone.load(None) == Phone("my-topic", "https://ntfy.example.com", "tk_1")
    assert Phone.load(False) is None


def test_ask_command(server, monkeypatch):
    phone = Phone.new(server)
    monkeypatch.setenv("ASKMEFIRST_PHONE", phone.link)
    Owner(phone, "Yes")
    assert _cli.main(["ask", "Deploy to production?", "--wait", "10"]) == 0
    assert _cli.main(["ask", "Again?", "--wait", "0.5"]) == 1


def test_run_command(folder, capsys):
    (folder / "agent.py").write_text("import os, sys\nprint(sys.argv)\nos.remove('notes.txt')\n")
    assert _cli.main(["run", "agent.py", "--fast"]) == 1
    got = capsys.readouterr()
    assert "['agent.py', '--fast']" in got.out
    assert "agent.py stopped. Not done: Delete notes.txt." in got.err
    assert (folder / "notes.txt").exists()
    assert _cli.main(["run", "missing.py"]) == 1


def test_qr_code_reads_back():
    zxingcpp = pytest.importorskip("zxingcpp")
    np = pytest.importorskip("numpy")
    from askmefirst._qr import matrix

    for size in (1, 17, 18, 32, 47, 53, 78, 106, 134):
        text = ("https://ntfy.sh/askmefirst-" + "a7k2m9xq" * 20)[:size]
        grid = np.pad(np.array(matrix(text)), 4)
        image = np.kron(np.where(grid, 0, 255).astype("uint8"), np.ones((6, 6), "uint8"))
        assert zxingcpp.read_barcodes(image)[0].text == text
    with pytest.raises(ValueError, match="too long"):
        matrix("x" * 135)
