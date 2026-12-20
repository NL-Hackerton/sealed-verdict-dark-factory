#!/usr/bin/env python3
"""Block until a room shows a text message matching a pattern, or until a timeout.

usage: wait-room.py --chat CHAT_ID --pattern REGEX [--sender NAME] [--after ISO] \
                    [--timeout SECONDS] [--interval SECONDS]

Prints the matching message line and exits 0, or prints the last few text messages and
exits 1 on timeout. Operator tool: it only reads the room.
"""
import argparse
import re
import subprocess
import sys
import time


def text_lines(chat: str) -> list[str]:
    lines: list[str] = []
    for kind in ("text", "error"):
        out = subprocess.run(["band", "room", "messages", chat, "--type", kind], capture_output=True, text=True).stdout
        lines += [l for l in out.splitlines() if "[text]" in l or "[error]" in l]
    return sorted(lines)

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--chat", required=True)
    ap.add_argument("--pattern", required=True)
    ap.add_argument("--sender", default="")
    ap.add_argument("--after", default="")
    ap.add_argument("--timeout", type=float, default=3600)
    ap.add_argument("--interval", type=float, default=30)
    a = ap.parse_args()
    rx = re.compile(a.pattern, re.S)
    deadline = time.monotonic() + a.timeout
    lines: list[str] = []
    while True:
        lines = text_lines(a.chat)
        for line in lines:
            stamp = line.split(" ", 1)[0]
            if a.after and stamp <= a.after:
                continue
            if a.sender and f"] {a.sender} (" not in line:
                continue
            if rx.search(line):
                print(line[:4000])
                return 0
        if time.monotonic() > deadline:
            print("timeout; last messages:")
            for line in lines[-5:]:
                print(line[:600])
            return 1
        time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main())
