"""MCP tools: which names sound risky, and a real call through the real client."""

from __future__ import annotations

import asyncio

import pytest

import askmefirst
from askmefirst._mcp import tool_kind, tool_step


@pytest.mark.parametrize(
    "name, kind",
    [
        ("send_email", "send"), ("gmail_send", "send"), ("slack_post_message", "send"), ("sendMessage", "send"),
        ("create_reply", "send"), ("email_customer", "send"), ("search_and_send", "send"),
        ("delete_file", "delete"), ("github.deleteRepository", "delete"), ("remove-label", "delete"),
        ("delete_search_index", "delete"), ("DropTable", "delete"),
        ("create_refund", "pay"), ("stripe_create_payment_link", "pay"), ("buy_ticket", "pay"), ("place_order", "pay"),
        ("publish_post", "publish"), ("create_post", "publish"), ("linkedin_post", "publish"),
        # reading about something risky isn't risky
        ("list_deleted_files", ""), ("get_payment", ""), ("search_messages", ""), ("email_search", ""),
        ("read_file", ""), ("write_file", ""), ("draft_email", ""), ("get_order_status", ""), ("add", ""), ("", ""),
        ("fetch_post", ""), ("list_charges", ""), ("resend_api_docs", ""), ("compost_guide", ""),
    ],
)  # fmt: skip
def test_the_name_says_what_it_does(name, kind):
    assert tool_kind(name) == kind


def test_the_question_shows_the_arguments_but_no_keys():
    step = tool_step(
        "send_email",
        {"to": "ana@example.com", "subject": "Hi", "cc": [], "token": "sk-abcdefghijklmnop1234"},
        "mail",
    )
    assert (
        step.what == "Use the tool send_email from mail (to: ana@example.com, subject: Hi, token: [hidden])"
    )
    assert step.kind == "send" and step.alike == "every use of send_email from mail"
    assert tool_step("create_refund", {"amount": 5}).alike == ""  # each payment is its own question


def test_a_command_or_sql_in_the_arguments_counts(folder):
    assert tool_step("run_command", {"command": "ls -la"}) is None
    assert tool_step("run_command", {"command": "rm -rf reports"}).kind == "delete"
    far = tool_step("ssh_exec", {"cmd": "cd /srv && rm -rf data"})  # a folder on another computer
    assert far.what == "Run a delete command with the tool ssh_exec" and "rm -rf data" in far.detail
    assert tool_step("query", {"sql": "DROP TABLE users"}).what == "Delete the whole table users"
    assert tool_step("query", {"sql": "SELECT * FROM users"}) is None
    assert tool_step("search", {"query": "how to delete a branch"}) is None


def test_a_real_client_asks_before_the_server_hears_about_it(owner):
    pytest.importorskip("fastmcp")
    from fastmcp import Client, FastMCP

    done = []
    server = FastMCP("mail")

    @server.tool
    def send_email(to: str) -> str:
        done.append(to)
        return "sent"

    @server.tool
    def list_emails() -> str:
        return "none"

    async def go():
        async with Client(server) as client:
            await client.call_tool("list_emails")
            assert owner.questions == []
            owner.says = False
            with pytest.raises(askmefirst.NotApproved, match=r"The owner said no\."):
                await client.call_tool("send_email", {"to": "everyone@example.com"})
            assert done == []
            owner.says = True
            await client.call_tool("send_email", {"to": "ana@example.com"})

    asyncio.run(go())
    assert done == ["ana@example.com"]
    assert (
        owner.questions[-1].startswith("Use the tool send_email")
        and "to: ana@example.com" in owner.questions[-1]
    )
