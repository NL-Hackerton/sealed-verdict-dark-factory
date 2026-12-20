#!/usr/bin/env python3
"""Claude Code PreToolUse hook for factory seats.

Reads the hook event JSON on stdin (`tool_name`, `tool_input`, `cwd`), asks the shared
policy (policy.py) for a decision and, when the call is refused, prints

    {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                            "permissionDecision": "deny",
                            "permissionDecisionReason": "<reason>"}}

An allowed call prints nothing, so Claude Code's normal permission flow applies; a refused
call exits 0 with the JSON above. If the guard itself fails (bad event, import error, any
exception), the reason goes to stderr and the hook exits 2, which Claude Code treats as a
blocking refusal (fail closed).

Register it in the seat's settings.json:

    {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [
        {"type": "command", "command": "python3 /path/to/factory/guard/claude_hook.py"}]}]}}
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def respond(reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))


def main() -> int:
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import policy

        event = json.load(sys.stdin)
        decision, reason = policy.decide(event.get("tool_name", ""), event.get("tool_input") or {},
                                         event.get("cwd") or os.getcwd())
    except BaseException as exc:  # fail closed: exit 2 blocks the tool call
        print(f"factory guard error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if decision == "deny":
        respond(reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
