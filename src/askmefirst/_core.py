"""Deciding whether to ask, asking, and remembering the answer."""

from __future__ import annotations

import contextvars
import functools
import inspect
import os
import string
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, TypeVar, overload

from . import _step, _usage
from ._channels import Phone, Reply, ask_everywhere, at_terminal, say, terminal_name
from ._step import KINDS, NotApproved, Step, clean

F = TypeVar("F", bound=Callable[..., Any])


@dataclass(frozen=True)
class Answer:
    """One question and what came of it."""

    step: Step
    yes: bool
    how: str
    """"terminal", "phone", "custom", "all" (covered by an earlier "yes to all"),
    "again" (already refused), "silence", or "nobody"."""
    seconds: float
    note: str = ""


@dataclass
class State:
    kinds: frozenset[str] = frozenset()
    wait: float = 300
    phone: Phone | None = None
    answer: Callable[[Step], object] | None = None
    all_like: set[str] = field(default_factory=set)
    refused: set[tuple[str, str, str]] = field(default_factory=set)
    unanswered: dict[tuple[str, str, str], float] = field(default_factory=dict)
    pid: int = 0
    tty: str | None = None
    """The terminal the owner sits at. An agent can open others, and mustn't answer itself there."""
    link: Any = None
    """In a program that the agent wrote: the way to the program with the owner (_scripts.Link)."""
    least: frozenset[str] = frozenset()
    """What that program watches for. on() and off() can't take anything away from it."""


# Some libraries try a failed step again at once. After no answer, that isn't a new question.
RETRY_SECONDS = 60

state = State()
history: list[Answer] = []
_lock = threading.Lock()


class Pass:
    """Lets a step that was looked at go on without a second question about its parts.

    Tasks that the step starts take a copy with them, so it is closed when the step ends.
    """

    __slots__ = ("layer", "open", "outer")

    def __init__(self, layer: str, outer: Pass | None) -> None:
        self.layer, self.outer, self.open = layer, outer, True


_pass: contextvars.ContextVar[Pass | None] = contextvars.ContextVar("askmefirst_pass", default=None)


@contextmanager
def cleared(layer: str = "") -> Iterator[None]:
    """No questions in here. With a layer, such as "sql", only none about that: a web request to a
    test server may run the program's own code, which can still delete a file."""
    mine = Pass(layer, _pass.get())
    token = _pass.set(mine)
    try:
        yield
    finally:
        mine.open = False
        _pass.reset(token)


def passed(layer: str = "") -> bool:
    at = _pass.get()
    while at:
        if at.open and at.layer in ("", layer):
            return True
        at = at.outer
    return False


def watching(kind: str) -> bool:
    return kind in state.kinds and not passed()


def _forked() -> None:
    """In a new process that was split off from this one, nothing else holds the lock."""
    global _lock
    _lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forked)


def settle(step: Step) -> Answer:
    """Get a yes or a no for this step, from the owner or from what they said before."""
    key = (step.kind, step.what, step.detail)
    began = time.monotonic()
    if state.link:
        with cleared():
            reply = state.link.ask(step)
            if reply:
                history.append(Answer(step, reply.yes, reply.how, time.monotonic() - began, reply.note))
                return history[-1]
            state.phone = state.phone or Phone.load(None)
    with _lock, cleared():  # one question at a time, and none about askmefirst's own work
        if key in state.refused:
            reply = Reply(False, "again")
        elif began - state.unanswered.get(key, -1e9) < RETRY_SECONDS:
            reply = Reply(False, "silence")
        elif step.alike and step.alike in state.all_like:
            reply = Reply(True, "all")
        elif state.answer:
            got = state.answer(step)
            reply = got if isinstance(got, Reply) else Reply(got is True, "custom")
        else:
            reply = ask_everywhere(step, state.phone, state.wait, state.tty)
        if reply.all and step.alike:
            state.all_like.add(step.alike)
        if reply.how in ("silence", "nobody"):
            state.unanswered[key] = time.monotonic()
        elif not reply.yes:
            state.refused.add(key)
        answer = Answer(step, reply.yes, reply.how, time.monotonic() - began, reply.note)
        history.append(answer)
        if reply.how not in ("again", "all"):  # those weren't asked
            _usage.count(
                {
                    step.kind: 1,
                    "mcp": step.what.startswith("Use the tool "),
                    "yes" if reply.yes else "no_answer" if reply.how in ("silence", "nobody") else "no": 1,
                    "on_phone": reply.how == "phone",
                }
            )
            if _usage.daily():  # a server can run for months
                _usage.send_if_due()
    return answer


def check(step: Step | None) -> None:
    """Return if the step may go ahead, raise NotApproved if not."""
    if step := counting(step):
        insist(step)


def insist(step: Step) -> None:
    answer = settle(step)
    if not answer.yes:
        why = answer.how if answer.how in ("again", "silence", "nobody") else "no"
        raise NotApproved(step, why, answer.note)


async def check_async(step: Step | None) -> None:
    import asyncio

    if step := counting(step):
        await asyncio.to_thread(insist, step)


def counting(step: Step | None) -> Step | None:
    """The step if it needs an answer."""
    if step is None or not watching(step.kind):
        return None
    return state.link.mark(step) if state.link else step


def on(
    *kinds: str,
    phone: bool | str | None = None,
    wait: float = 300,
    answer: Callable[[Step], object] | None = None,
) -> None:
    """Ask the owner before this program sends, deletes, pays or publishes anything.

        import askmefirst
        askmefirst.on()

    Put it at the top of the program. The question appears in the terminal, and on your phone if
    you have run `askmefirst phone` once. A no, or no answer, raises askmefirst.NotApproved.

    kinds: only ask about these: "send", "delete", "pay", "publish". Leave out for all four.
    phone: False for the terminal only. True to insist the phone is set up.
    wait: seconds to wait for an answer. No answer counts as no.
    answer: your own function to ask with. It gets a Step and must return True for yes. It can be
        called from any thread.
    """
    unknown = [k for k in kinds if k not in KINDS]
    if unknown:
        raise ValueError(f"askmefirst.on() doesn't know {unknown[0]!r}. Choose from: {', '.join(KINDS)}")
    if wait <= 0:
        raise ValueError("askmefirst.on(wait=...) must be more than 0 seconds")
    arrange(kinds or KINDS, wait, Phone.load(phone), answer)
    if state.link:
        return
    with cleared():
        _usage.count({"runs": 1, "with_phone": bool(state.phone)})
        _usage.send_if_due()
    if not answer:
        where = "on your phone" if state.phone else ""
        if at_terminal():
            where = f"here and {where}" if where else "here"
        verbs = {"send": "sent", "delete": "deleted", "pay": "paid", "publish": "published"}
        words = [verbs[k] for k in KINDS if k in state.kinds]
        said = words[0] if len(words) == 1 else f"{', '.join(words[:-1])} or {words[-1]}"
        text = f"asking you {where} before anything is {said}" if where else (
            f"nobody to ask, so nothing will be {said}. To be asked on your phone: askmefirst phone"
        )  # fmt: skip
        say(f"askmefirst  {text}")


def arrange(
    kinds: tuple[str, ...], wait: float, phone: Phone | None, answer: Callable[[Step], object] | None
) -> None:
    from . import _scripts, _watch

    state.kinds, state.wait, state.phone, state.answer = state.least | set(kinds), wait, phone, answer
    state.all_like.clear()
    state.refused.clear()
    state.unanswered.clear()
    state.pid = os.getpid()
    if state.tty is None or not state.link:
        state.tty = terminal_name()
    _watch.start()
    if not state.link:
        _step.start = ""
        _step.start = _step.here()
        _scripts.open_desk()


def off() -> None:
    """Stop asking."""
    from . import _scripts

    state.kinds = state.least
    if not state.link:
        _scripts.close_desk()
        _step.start = ""


def ask(question: str) -> bool:
    """Ask the owner a yes or no question of your own. No answer counts as no.

    if askmefirst.ask("Book the 9:40 to Lisbon for $212?"):
        book()
    """
    if state.phone is None and state.answer is None:
        state.phone = Phone.load(None)
    return settle(Step("ask", clean(question, 400))).yes


@overload
def ask_first(question: F, /) -> F: ...
@overload
def ask_first(question: str, /) -> Callable[[F], F]: ...
def ask_first(question: Any) -> Any:
    """Ask before every call to one of your own functions.

        @askmefirst.ask_first("Refund {amount} dollars to {customer}?")
        def refund(customer, amount): ...

    Works with plain and async functions, and without a question of your own:
    `@askmefirst.ask_first`. A no raises askmefirst.NotApproved, and the function doesn't run.
    """
    if callable(question):
        return _guard(question, None)
    if not isinstance(question, str):
        raise TypeError('use @askmefirst.ask_first or @askmefirst.ask_first("Question?")')
    return lambda fn: _guard(fn, question)


def _guard(fn: Callable[..., Any], question: str | None) -> Callable[..., Any]:
    signature = inspect.signature(fn)
    if question:
        names = {n.split(".")[0].split("[")[0] for _, n, _, _ in string.Formatter().parse(question) if n}
        if extra := names - set(signature.parameters):
            raise ValueError(
                f"the question for {fn.__name__} mentions {{{sorted(extra)[0]}}}, "
                f"which is not one of its arguments: {', '.join(signature.parameters) or 'none'}"
            )

    def step(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Step:
        bound = signature.bind(*args, **kwargs)  # a wrong call fails here, before the question
        bound.apply_defaults()
        values = dict(bound.arguments)
        if question:
            shown = {k: clean(v, 200) if isinstance(v, str) else v for k, v in values.items()}
            return Step("ask", clean(question.format(**shown), 400))
        given = ", ".join(f"{k}: {clean(v, 80)}" for k, v in values.items() if k not in ("self", "cls"))
        title = fn.__name__.replace("_", " ").strip().capitalize()
        return Step("ask", clean(f"{title}{f' ({given})' if given else ''}", 400))

    def allowed(args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        if state.phone is None and state.answer is None:
            state.phone = Phone.load(None)
        insist(step(args, kwargs))

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def slow(*args: Any, **kwargs: Any) -> Any:
            import asyncio

            await asyncio.to_thread(allowed, args, kwargs)
            with cleared():  # the owner said yes to this, so don't ask again about its parts
                return await fn(*args, **kwargs)

        return slow

    @functools.wraps(fn)
    def quick(*args: Any, **kwargs: Any) -> Any:
        allowed(args, kwargs)
        with cleared():
            return fn(*args, **kwargs)

    return quick


def tool_error(context: object, error: BaseException) -> str:
    """Tell the agent about a no, in frameworks that hide error messages from it.

    For the OpenAI Agents SDK: `@function_tool(failure_error_function=askmefirst.tool_error)`.
    Other errors stay hidden, as they are by default.
    """
    seen: BaseException | None = error
    while seen:  # libraries such as Stripe's wrap errors in their own
        if isinstance(seen, NotApproved):
            return str(seen)
        seen = seen.__cause__ or seen.__context__
    return "An error occurred while running the tool."


def program() -> str:
    """The name the question uses for this program."""
    name = os.path.basename(sys.argv[0] if sys.argv else "")
    if name in ("ipykernel_launcher.py", "colab_kernel_launcher.py"):
        return "Your notebook"
    return name if name and name not in ("-c", "-m", "askmefirst", "__main__.py") else "Your agent"
