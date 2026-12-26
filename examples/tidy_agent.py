"""An agent that tidies a folder, and has to ask before it deletes anything.

pip install askmefirst anthropic
export ANTHROPIC_API_KEY=...
python tidy_agent.py some_folder
"""

import os
import sys

import anthropic

import askmefirst

askmefirst.on()

folder = sys.argv[1] if len(sys.argv) > 1 else "."


@anthropic.beta_tool
def list_files() -> str:
    """List the files in the folder, with their sizes in bytes."""
    return "\n".join(f"{e.name}  {e.stat().st_size}" for e in os.scandir(folder) if e.is_file())


@anthropic.beta_tool
def delete_file(name: str) -> str:
    """Delete one file from the folder."""
    os.remove(os.path.join(folder, os.path.basename(name)))
    return "deleted"


runner = anthropic.Anthropic().beta.messages.tool_runner(
    model="claude-opus-5-6",
    max_tokens=16000,
    tools=[list_files, delete_file],
    messages=[{"role": "user", "content": "Delete the files here that look like leftovers."}],
)
for block in runner.until_done().content:
    if block.type == "text":
        print(block.text)
