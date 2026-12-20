#!/usr/bin/env python3
"""Render a dispatch template and post it to the run's room as the human, mentioning lead.

usage: dispatch.py --run RUN_DIR --template FILE --vars VARS.json [--dry-run]

VARS.json holds the placeholder values ({{NAME}} in the template). HUB, RESULT and
SEAT_ROOT are filled from the run directory. The rendered text is saved next to the run
as dispatch-<n>.md so the exact human input is on record.
"""
import argparse
import json
import pathlib
import re
import subprocess
import sys


def participant_id(chat: str, handle_suffix: str) -> str:
    out = subprocess.run(["band", "room", "participants", chat], capture_output=True, text=True, check=True).stdout
    for line in out.splitlines():
        if line.split(" ", 1)[0].endswith("/" + handle_suffix):
            m = re.search(r"id=([0-9a-f-]+)", line)
            if m:
                return m.group(1)
    raise SystemExit(f"seat {handle_suffix} not found in room {chat}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", required=True)
    ap.add_argument("--template", required=True)
    ap.add_argument("--vars", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    run = pathlib.Path(a.run).resolve()
    values = json.loads(pathlib.Path(a.vars).read_text(encoding="utf-8"))
    values.setdefault("HUB", str(run / "hub.git"))
    values.setdefault("RESULT", str(run / "result"))
    values.setdefault("SEAT_ROOT", str(run / "seat"))
    text = pathlib.Path(a.template).read_text(encoding="utf-8")
    text = re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: str(values[m.group(1)]), text).strip()
    if len(text) > 12000:
        print(f"dispatch is {len(text)} characters; keep it under 12000", file=sys.stderr)
        return 1
    if a.dry_run:
        print(text)
        return 0
    n = len(list(run.glob("dispatch-*.md"))) + 1
    (run / f"dispatch-{n}.md").write_text(text + "\n", encoding="utf-8")
    chat = (run / "chat_id").read_text().strip()
    lead = participant_id(chat, "lead")
    subprocess.run(["band", "room", "send", chat, text, "--mention", lead], check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
