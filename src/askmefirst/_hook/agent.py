"""Claude Code and Codex run this before they use a tool. `askmefirst add claude` tells them to."""

import sys


def main() -> int:
    try:
        from askmefirst._agents import hook

        return hook()
    except Exception as e:  # no answer counts as no
        why = f"{type(e).__name__}: {e}"
        print(f"askmefirst couldn't look at this, so it wasn't done: {why}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
