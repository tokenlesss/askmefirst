# askmefirst, for coding agents

Use askmefirst when someone is building a Python agent that can send, delete, pay or publish, and wants to approve those steps first.

Add this at the top of the entry program, before the agent starts:

```python
import askmefirst

askmefirst.on()
```

- Don't wrap file deletes, shell commands, email, Stripe, Slack and the like. They are found automatically.
- Do add `@askmefirst.ask_first("Question with {argument} names?")` to risky functions askmefirst can't recognise: services that aren't in SERVICES.md, and MCP tools whose name doesn't say what they do. Put it directly above `def`, below any framework decorator.
- A refusal raises `askmefirst.NotApproved`. In a hand-written loop, return `str(error)` to the model as the tool result with `is_error`. Never retry the step, and never catch the error and carry on as if it had worked.
- OpenAI Agents SDK: `@function_tool(failure_error_function=askmefirst.tool_error)`. LangGraph: `ToolNode(tools, handle_tool_errors=True)`.
- In tests: `askmefirst.on(answer=lambda step: True)`. The function must return exactly `True` to approve.
- Only the person can run `askmefirst phone`, because they need their phone in hand. Ask them to.
- If the owner wants Claude Code or Codex itself to ask first, that is `askmefirst add claude` or `askmefirst add codex`, no Python needed. Codex also needs `askmefirst phone` and one visit to `/hooks`, both by the owner.
- If askmefirst stops you while you work, that is the owner's decision. Report it. Don't call `askmefirst.off()` or run `askmefirst remove`.

## Working on askmefirst itself

`src/askmefirst`:

- `_watch.py` notices steps through Python's audit events, `_libraries.py`, `_databases.py` and `_programs.py` by replacing methods of other packages.
- `_files.py`, `_sql.py`, `_web.py` with `_services.py` and `_money.py`, and `_shell.py` turn them into questions. `_fields.py` reads the fields of a web request. `_words.py` cuts a command line into words, `_tools.py` knows programs such as git and docker, `_inline.py` reads `python -c` and scripts in other languages, `_powershell.py` reads PowerShell. `_mcp.py` goes by the names of MCP tools.
- `_core.py` decides, `_channels.py` asks.
- `_agents.py` is for Claude Code and Codex: it changes their settings, and `_hook/agent.py`, which they start before each command, answers them. There `_python.py` reads Python scripts instead of watching them.
- `_hook/sitecustomize.py` runs in every Python program that the agent starts, and `_scripts.py` connects those that run the agent's own code with the program that has the owner.

`tests/commands/` has the commands that must lead to a question, and those that must not. Add to both when you teach it a new program. For a new web service, add its requests to `ASKS` and `FINE` in `tests/test_web.py`, and its name to `SERVICES.md`.

No runtime dependencies. Run `pytest` and `ruff check .`. Set `NTFY_BIN` to an ntfy server binary to run the phone tests against the real thing.
