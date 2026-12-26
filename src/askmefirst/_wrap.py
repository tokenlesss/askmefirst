"""Replacing a method with one that asks first."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from . import _core
from ._core import check, check_async, cleared, passed
from ._step import Step, clean

Look = Callable[..., "Step | None"]
Layer = str | Callable[..., str]


def wrap(owner: Any, name: str, look: Look, layer: Layer) -> None:
    """`look` turns the method's arguments into a Step, or None. The layer keeps the parts that the
    method calls in turn from asking the same again."""
    original = _original(owner, name)
    if original is None:
        return

    @functools.wraps(original)
    def asks(*args: Any, **kwargs: Any) -> Any:
        if not _core.state.kinds or passed(at := _named(layer, args, kwargs)):
            return original(*args, **kwargs)
        check(seen(look, args, kwargs))
        with cleared(at):
            return original(*args, **kwargs)

    _put(owner, name, asks)


def wrap_async(owner: Any, name: str, look: Look, layer: Layer) -> None:
    original = _original(owner, name)
    if original is None:
        return

    @functools.wraps(original)
    async def asks(*args: Any, **kwargs: Any) -> Any:
        if not _core.state.kinds or passed(at := _named(layer, args, kwargs)):
            return await original(*args, **kwargs)
        await check_async(seen(look, args, kwargs))
        with cleared(at):
            return await original(*args, **kwargs)

    _put(owner, name, asks)


def _original(owner: Any, name: str) -> Any:
    original = vars(owner).get(name)
    return None if original is None or hasattr(original, "__askmefirst__") else original


def _put(owner: Any, name: str, asks: Any) -> None:
    asks.__askmefirst__ = True
    setattr(owner, name, asks)


def _named(layer: Layer, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
    if isinstance(layer, str):
        return layer
    try:
        return layer(*args, **kwargs)
    except Exception:
        return "?"


def seen(look: Look, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Step | None:
    try:
        return look(*args, **kwargs)
    except TypeError as e:
        if e.__traceback__ and not e.__traceback__.tb_next:  # called wrongly: the real function says so
            return None
    except Exception:
        pass
    return Step("send", "Do something that askmefirst can't make sense of", clean(look.__qualname__))
