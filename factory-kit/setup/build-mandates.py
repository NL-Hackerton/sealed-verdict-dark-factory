#!/usr/bin/env python3
"""Compose one mandate file per seat from the role source and the shared protocol.

Each mandate starts with the three header lines judges and tools read
(Harness, Model, Effort), then the seat's role text, then the shared protocol.

usage: build-mandates.py --seats seats.json --out DIR
seats.json: {"lead": {"harness": "Claude Code", "model": "...", "effort": "high"}, ...}
"""
import argparse
import json
import pathlib
import sys

SRC = pathlib.Path(__file__).resolve().parent.parent / "mandates" / "src"


def build(seat: str, conf: dict) -> str:
    role = (SRC / f"{seat}.md").read_text(encoding="utf-8").strip()
    protocol = (SRC / "protocol.md").read_text(encoding="utf-8").strip()
    header = [f"Harness: {conf['harness']}", f"Model: {conf['model']}"]
    if conf.get("effort"):
        header.append(f"Effort: {conf['effort']}")
    return "\n".join(header) + "\n\n" + role + "\n\n" + protocol + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seats", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    data = json.loads(pathlib.Path(args.seats).read_text(encoding="utf-8"))
    seats = data.get("seats", data)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for seat, conf in seats.items():
        if not (SRC / f"{seat}.md").exists():
            print(f"no role source for seat {seat}", file=sys.stderr)
            return 1
        (out / f"{seat}.md").write_text(build(seat, conf), encoding="utf-8")
        print(out / f"{seat}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
