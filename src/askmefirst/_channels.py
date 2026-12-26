"""Asking: in the terminal, on the phone, or both at once. The first answer counts."""

from __future__ import annotations

import json
import os
import queue
import re
import secrets
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._keyboard import Notebook, Terminal, find
from ._step import WANTS, Step, clean, count, here, say, short_path

SERVER = "https://ntfy.sh"


@dataclass(frozen=True)
class Reply:
    yes: bool
    how: str
    all: bool = False
    note: str = ""


class PhoneError(Exception):
    """The phone isn't set up, or the message couldn't be sent."""


def config_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "askmefirst" / "phone.json"


def terminal_name() -> str:
    """'/dev/ttys003', or "" when there's no telling."""
    try:
        return os.ttyname(sys.stdin.fileno())
    except (AttributeError, OSError, ValueError):
        return ""


def at_terminal() -> bool:
    """Whether somebody can type an answer here."""
    return find() is not None


def ask_everywhere(step: Step, phone: Phone | None, wait: float, tty: str | None = None) -> Reply:
    keys = find()
    if tty is not None and terminal_name() != tty:
        keys = None
    terminal = keys is not None
    if not terminal and not phone:
        say(f"askmefirst  not done, because there was nobody to ask: {step.what}")
        return Reply(False, "nobody")
    replies: queue.Queue[Reply] = queue.Queue()
    done = threading.Event()
    deadline = time.monotonic() + wait
    question = None
    if phone:
        try:
            question = phone.send(step, wait, replies, done)
        except PhoneError as e:
            say(f"askmefirst  {e}")
            if not terminal:
                return Reply(False, "nobody")
    show(step, terminal, bool(question), wait)
    try:
        if keys:
            answer = type_answer(step, keys, replies, bool(question), deadline)
        else:
            answer = first(replies, deadline)
        reply = answer or Reply(False, "silence")
    finally:
        done.set()
    if question and reply.how != "phone":
        question.close(reply)
    word = "yes" if reply.yes else "no answer, so no" if reply.how == "silence" else "no"
    say(f"askmefirst  {word}{' (from your phone)' if reply.how == 'phone' else ''}")
    return reply


def ask_phone(step: Step, phone: Phone, wait: float, answered: Callable[[], bool]) -> Reply | None:
    """Ask on the phone about a question that is on the computer's screen as well. None if the phone
    didn't answer it."""
    replies: queue.Queue[Reply] = queue.Queue()
    done = threading.Event()
    deadline = time.monotonic() + wait
    also = "The question is on your computer too. The first answer counts."
    question = phone.send(step, wait, replies, done, also)
    reply, title = None, "Answered on the computer"
    try:
        while time.monotonic() < deadline and not (reply := first(replies, time.monotonic() + 1)):
            if answered():
                break
        else:
            title = "Still waiting on your computer"
    finally:  # also when the program with the question stops this one
        done.set()
        if not reply:
            question.end(title)
    return reply


def try_phone(phone: Phone, wait: float) -> Reply | None:
    """Send the test question. None if nobody tapped."""
    replies: queue.Queue[Reply] = queue.Queue()
    done = threading.Event()
    deadline = time.monotonic() + wait
    question = phone.send(Step("ask", "This is a test. Can you see me? Tap Yes."), wait, replies, done)
    question.when = (0, 0.0)  # there's nothing to read here, so a fast yes is fine
    say("Sent. Waiting for your tap...")
    say("On an iPhone, hold the notification down to see the buttons, or open the app.")
    reply = None
    try:
        reply = first(replies, deadline)
    finally:  # also after Ctrl-C
        done.set()
        if not reply:
            question.end("The test is over")
    return reply


def first(replies: queue.Queue[Reply], deadline: float) -> Reply | None:
    try:
        return replies.get(timeout=max(0, deadline - time.monotonic()))
    except queue.Empty:
        return None


def show(step: Step, terminal: bool, phone: bool, wait: float) -> None:
    from ._core import program

    try:
        color = sys.stderr.isatty() and "NO_COLOR" not in os.environ
    except (AttributeError, OSError, ValueError):
        color = False
    bold, dim, end = ("\033[1m", "\033[2m", "\033[0m") if color else ("", "", "")
    lines = [f"askmefirst  {program()} {WANTS[step.kind]}", f"        {bold}{step.what}{end}"]
    if step.detail:
        lines.append(f"        {dim}{step.detail}{end}")
    if terminal:
        lines.append("        y = yes, n = no, or type what it should do instead")
        if step.alike:
            lines.append(f"        a = yes to all: {step.alike} this run")
    sent = "Also sent to your phone. " if terminal and phone else "Sent to your phone. " if phone else ""
    lines.append(f"        {dim}{sent}No answer in {spell(wait)} counts as no.{end}")
    say("\n".join(lines))


def spell(seconds: float) -> str:
    n = round(seconds)
    if n >= 120 and n % 60 == 0:
        return f"{n // 60} minutes"
    return f"{n} second{'' if n == 1 else 's'}"


def read_answer(text: str, step: Step) -> Reply | None:
    """What the person typed. Anything that isn't a clear yes is a no."""
    word = text.strip().lower().rstrip(".!")
    if not word:
        return None  # an accidental Enter isn't an answer
    if word in ("y", "yes", "ok", "okay"):
        return Reply(True, "terminal")
    if word in ("a", "all") and step.alike:
        return Reply(True, "terminal", all=True)
    if word in ("n", "no"):
        return Reply(False, "terminal")
    return Reply(False, "terminal", note=clean(text, 300))


def type_answer(
    step: Step, keys: Terminal | Notebook, replies: queue.Queue[Reply], phone: bool, deadline: float
) -> Reply | None:
    """Wait for a typed answer, while also looking out for one from the phone."""
    if keys.drop():
        say("        (What you typed before this question doesn't count.)")
    keys.prompt(step)
    asked, too_fast = time.monotonic(), 0
    while time.monotonic() < deadline and too_fast < 5:  # after that, it isn't a person
        try:
            reply = replies.get_nowait()
            say("")
            return reply
        except queue.Empty:
            pass
        line = keys.line(0.1)
        if line is None:
            continue
        if line == "":  # nobody can type here any more
            return first(replies, deadline) if phone else None
        typed = read_answer(line, step)
        if typed and typed.yes and time.monotonic() - asked < 0.5:  # typed twice, for the question before
            say("        That was too fast to have read this. Please answer again.")
            keys.drop()
            too_fast += 1
        elif typed:
            return typed
        keys.prompt(step)
        asked = time.monotonic()
    say("")
    return None


@dataclass
class Phone:
    """A phone reached through ntfy (https://ntfy.sh), a free and open source push service.

    The topic works like a password: whoever knows it can read the questions and answer them.
    """

    topic: str
    server: str = SERVER
    token: str = ""

    @property
    def link(self) -> str:
        return f"{self.server}/{self.topic}"

    @classmethod
    def new(cls, server: str = SERVER, token: str = "") -> Phone:
        letters = "abcdefghjkmnpqrstuvwxyz23456789"
        name = "".join(secrets.choice(letters) for _ in range(20))
        return cls(f"askmefirst-{name}", server.rstrip("/"), token)

    @classmethod
    def parse(cls, link: str, token: str = "") -> Phone:
        m = re.fullmatch(r"(https?://[^/\s]+)/([-_A-Za-z0-9]{1,62})/?", link.strip())
        if not m:
            raise ValueError("the phone link must look like https://ntfy.sh/your-topic")
        return cls(m[2], m[1], token)

    @classmethod
    def load(cls, choice: bool | str | None) -> Phone | None:
        if choice is False:
            return None
        token = os.environ.get("ASKMEFIRST_TOKEN", "")
        if link := choice if isinstance(choice, str) else os.environ.get("ASKMEFIRST_PHONE"):
            return cls.parse(link, token)
        try:
            saved = json.loads(config_file().read_text())
            return cls.parse(saved["link"], token or saved.get("token", ""))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            if choice:
                raise PhoneError("no phone is set up yet. Run this once: askmefirst phone") from None
            return None

    def save(self) -> Path:
        file = config_file()
        file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"link": self.link, "token": self.token}, f)
        os.chmod(file, 0o600)
        return file

    def request(self, path: str, data: dict[str, Any] | None = None, timeout: float = 15) -> Any:
        import urllib.request  # slow to load, and most programs never need it

        headers = {"User-Agent": "askmefirst"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        body = json.dumps(data, ensure_ascii=False).encode(errors="replace") if data is not None else None
        req = urllib.request.Request(self.server + path, data=body, headers=headers)
        return urllib.request.urlopen(req, timeout=timeout)

    def publish(self, data: dict[str, Any], timeout: float = 15) -> dict[str, Any]:
        import urllib.error

        try:
            with self.request("/", {"topic": self.topic, **data}, timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            why = f"it answered {e.code}"
            if e.code == 429:
                try:
                    daily = b"daily" in e.read(1000)
                except OSError:
                    daily = False
                why = "its daily limit is used up" if daily else "it got too many messages in a short time"
            raise PhoneError(f"couldn't reach your phone through {self.server}: {why}") from None
        except (OSError, ValueError) as e:
            reason = getattr(e, "reason", None) or e
            raise PhoneError(f"couldn't reach your phone through {self.server}: {reason}") from None

    def send(
        self, step: Step, wait: float, replies: queue.Queue[Reply], done: threading.Event, ending: str = ""
    ) -> Question:
        """Ask on the phone. The answer goes to `replies`, unless `done` is set before it comes."""
        codes, message = self.compose(step, ending or f"No answer in {spell(wait)} counts as no.")
        question = Question(self, step, codes)
        listen = (replies, done, time.monotonic() + wait)
        threading.Thread(target=question.listen, args=listen, daemon=True).start()
        question.listening.wait(5)  # before anybody can answer, or a quick tap could be missed
        try:
            question.publish(message)
        except PhoneError:
            done.set()
            raise
        return question

    def compose(self, step: Step, ending: str) -> tuple[dict[str, Reply], dict[str, Any]]:
        """The message with its buttons, and what the code of each button stands for."""
        from ._core import program

        # Each button carries its own one-time code. Nothing else counts as an answer.
        codes = {secrets.token_urlsafe(16): Reply(True, "phone")}
        buttons = [("Yes", next(iter(codes)))]
        text = ""
        if step.detail:
            text += f"\n\n{step.detail}"
        if step.alike:
            code = secrets.token_urlsafe(16)
            codes[code] = Reply(True, "phone", all=True)
            buttons.append(("Yes to all", code))
            text += f"\n\nYes to all: {step.alike} this run."
        code = secrets.token_urlsafe(16)
        codes[code] = Reply(False, "phone")
        buttons.append(("No", code))
        where = short_path(here())  # two programs can look alike
        if (
            step.kind in ("delete", "publish")
            and "(in " not in step.detail
            and f"{where} this run" not in text
        ):
            text += f"\n\nFrom the folder {where}"
        text += f"\n\n{ending}"
        text = fit(step.what, 2_800 - len(text.encode(errors="replace"))) + text
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        return codes, {
            "title": clean(f"{program()} {WANTS[step.kind]}", 200),
            "message": text,
            "priority": 4,
            "actions": [
                {
                    "action": "http",
                    "label": label,
                    "url": f"{self.server}/{self.topic}-r",
                    "method": "POST",
                    "headers": headers,
                    "body": code,
                    "clear": True,
                }
                for label, code in buttons
            ],
        }


def fit(text: str, most: int) -> str:
    """Cut a text to this many bytes, and say so. A notification can't hold more than about 4,000."""
    raw = text.encode(errors="replace")
    if len(raw) <= most:
        return text
    kept = raw[: max(most - 40, 0)].decode(errors="ignore")
    return f"{kept.rstrip()}... (and {count(len(text) - len(kept), 'more character')})"


@dataclass
class Question:
    phone: Phone
    step: Step
    codes: dict[str, Reply]
    sent: dict[str, Any] = field(default_factory=dict)
    when: tuple[int, float] = (0, 0.0)
    """When it was asked, by the server's clock and by this computer's."""
    listening: threading.Event = field(default_factory=threading.Event)
    asked: threading.Event = field(default_factory=threading.Event)

    def listen(self, replies: queue.Queue[Reply], done: threading.Event, deadline: float) -> None:
        """Hold one connection open and wait for a tap. Reconnect if it drops."""
        pause = 1.0
        last = (0, 0.0)  # when the tap before this one arrived, on this question or another
        while not done.is_set() and (left := deadline - time.monotonic()) > 0:
            try:
                path = f"/{self.phone.topic}-r/json?since={self.sent.get('time', 'none')}"
                with self.phone.request(path, timeout=min(left, 60) + 1) as stream:
                    pause = 1.0
                    for line in stream:
                        if done.is_set() or time.monotonic() > deadline:
                            return
                        tap = json.loads(line)
                        event = tap.get("event", "message")
                        if event == "open":
                            self.listening.set()
                        if event != "message":
                            continue
                        before, last = last, (int(tap.get("time") or 0), time.monotonic())
                        reply = self.codes.get(str(tap.get("message", "")).strip())
                        if not reply:
                            continue
                        self.asked.wait(15)
                        if reply.yes and (too_fast(last, self.when) or too_fast(last, before)):
                            self.again()
                            continue
                        replies.put(reply)
                        return
            except (OSError, ValueError):
                pass
            self.listening.set()  # it can't right now, and that shouldn't hold up the question
            done.wait(min(pause, max(0, deadline - time.monotonic())))
            pause = min(pause * 2, 15)

    def again(self) -> None:
        """The next question can appear exactly where the last one was, so the second tap of a double
        tap may be a yes to something that nobody read."""
        self.codes, message = self.phone.compose(
            self.step, "That tap came so fast that it didn't count. Please read this and answer again."
        )
        try:
            self.publish(message)
        except PhoneError:
            pass  # then there is no answer, which counts as no

    def publish(self, message: dict[str, Any], timeout: float = 15) -> None:
        """Newer servers replace the old message, older ones show this as a new one."""
        if self.sent:
            message = {**message, "sequence_id": self.sent.get("id", "")}
        sent = self.phone.publish(message, timeout)
        self.sent = self.sent or sent
        self.when = (int(sent.get("time") or 0), time.monotonic())
        self.asked.set()

    def close(self, reply: Reply) -> None:
        """Tell the phone that the question is over, so nobody taps a dead button."""
        if reply.how == "silence":
            title = "No answer, so I said no"
        else:
            title = f"Answered on the computer: {'yes' if reply.yes else 'no'}"
        self.end(title)

    def end(self, title: str) -> None:
        try:
            self.publish({"title": title, "message": fit(self.step.what, 2_800), "priority": 2}, 4)
        except PhoneError:
            pass


def too_fast(tap: tuple[int, float], before: tuple[int, float]) -> bool:
    """Whether a tap came less than a second after something else. The server only counts whole
    seconds, so this computer's clock decides when it's close."""
    gap = tap[0] - before[0]
    return gap <= 0 or (gap == 1 and tap[1] - before[1] < 1)
