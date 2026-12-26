"""Your agent asks you before it sends, deletes, pays or publishes anything.

    import askmefirst
    askmefirst.on()

askmefirst.on()         ask before risky steps, found automatically. Put it at the top.
askmefirst.off()        stop asking
askmefirst.ask(text)    ask a yes or no question of your own; returns True or False
askmefirst.ask_first    decorator: ask before every call to one of your functions
askmefirst.tool_error   for the OpenAI Agents SDK, so the agent is told about a no
askmefirst.history      every question so far, and its answer
askmefirst.NotApproved  raised instead of doing the step, when the answer is no or there is none

Run `askmefirst phone` once in a terminal to get the questions on your phone.
"""

from ._channels import PhoneError
from ._core import Answer, ask, ask_first, history, off, on, tool_error
from ._step import NotApproved, Step

__version__ = "0.1.0"
__all__ = [
    "Answer",
    "NotApproved",
    "PhoneError",
    "Step",
    "ask",
    "ask_first",
    "history",
    "off",
    "on",
    "tool_error",
]
