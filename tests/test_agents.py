"""What an agent sees after a no, with the real agent packages and a stand-in for the model."""

from __future__ import annotations

import json
import os

import pytest

import askmefirst


def test_anthropic_tool_runner(owner, folder):
    anthropic = pytest.importorskip("anthropic")
    http = _http(anthropic)
    seen = []

    def model(request):
        body = json.loads(request.content)
        seen.append(body["messages"])
        if len(seen) == 1:
            content = [
                {"type": "tool_use", "id": "t1", "name": "delete_file", "input": {"path": "notes.txt"}}
            ]
        else:
            content = [{"type": "text", "text": "I left notes.txt alone."}]
        return http.Response(
            200,
            json={
                "id": "m", "type": "message", "role": "assistant", "model": "stand-in",
                "content": content, "stop_reason": "tool_use" if len(seen) == 1 else "end_turn",
                "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )  # fmt: skip

    client = anthropic.Anthropic(
        api_key="x", http_client=http.Client(transport=http.MockTransport(model)), max_retries=0
    )

    @anthropic.beta_tool
    def delete_file(path: str) -> str:
        """Delete a file."""
        os.remove(path)
        return "deleted"

    owner.says = False
    runner = client.beta.messages.tool_runner(
        model="stand-in",
        max_tokens=100,
        tools=[delete_file],
        messages=[{"role": "user", "content": "Tidy up"}],
    )
    final = runner.until_done()
    assert final.content[0].text == "I left notes.txt alone."
    result = seen[1][-1]["content"][0]
    assert result["is_error"] is True
    assert "The owner said no." in json.dumps(result["content"])
    assert owner.questions == ["Delete notes.txt"] and (folder / "notes.txt").exists()


def test_openai_agents(owner, folder):
    agents = pytest.importorskip("agents")
    openai = pytest.importorskip("openai")
    http = _http(openai)
    seen = []

    def model(request):
        body = json.loads(request.content)
        seen.append(body["messages"])
        call = {
            "id": "c1", "type": "function",
            "function": {"name": "refund", "arguments": '{"customer": "Dana", "dollars": 40}'},
        }  # fmt: skip
        first = len(seen) == 1
        message = {"role": "assistant", "content": None if first else "Not refunded."}
        if first:
            message["tool_calls"] = [call]
        return http.Response(
            200,
            json={
                "id": "x", "object": "chat.completion", "created": 1, "model": "stand-in",
                "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if first else "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )  # fmt: skip

    client = openai.AsyncOpenAI(
        api_key="x", http_client=http.AsyncClient(transport=http.MockTransport(model)), max_retries=0
    )
    agents.set_tracing_disabled(True)
    done = []

    @agents.function_tool(failure_error_function=askmefirst.tool_error)
    @askmefirst.ask_first("Refund ${dollars} to {customer}?")
    def refund(customer: str, dollars: int) -> str:
        """Refund a customer."""
        done.append(customer)
        return "refunded"

    owner.says = False
    agent = agents.Agent(
        name="support",
        tools=[refund],
        model=agents.OpenAIChatCompletionsModel(model="stand-in", openai_client=client),
    )
    result = agents.Runner.run_sync(agent, "Refund Dana")
    assert result.final_output == "Not refunded."
    assert "The owner said no." in seen[1][-1]["content"]
    assert owner.questions == ["Refund $40 to Dana?"] and done == []


def test_tool_error_finds_a_wrapped_no_and_hides_the_rest():
    try:
        try:
            raise askmefirst.NotApproved(askmefirst.Step("pay", "Pay Dana"))
        except askmefirst.NotApproved as e:
            raise ConnectionError("wrapped") from e
    except ConnectionError as e:
        assert askmefirst.tool_error(None, e).startswith("Not done: Pay Dana. The owner said no.")
    assert "secret" not in askmefirst.tool_error(None, ValueError("secret"))


def _http(package):
    """The HTTP library this version of the package uses."""
    import importlib

    base = package.DefaultHttpxClient.__mro__
    name = next(c.__module__.split(".")[0] for c in base if c.__module__.startswith("httpx"))
    return importlib.import_module(name)
