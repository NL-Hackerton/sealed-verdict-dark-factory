"""Shape and generic-wording checks for mandate files.

Complements mandate_lint (which compares mandates with a task's requirement files) with
checks that need no task: the four standing sections every seat mandate carries, and
wording that usually signals task-specific or unmeasurable instructions -- URL-style
endpoint paths, HTTP status codes, snake_case identifiers in code spans, and
superlatives.

usage: mandate-shape FILE...      exit 0 clean, 1 findings
"""
from __future__ import annotations

import re
import sys

SECTIONS = ("## Owns", "## Picks up work", "## Passes work on", "## Says no when")
ENDPOINT = re.compile(r"(?<![\w.~$])/(?:v\d+|api)(?:/[\w{}.-]+)+")
STATUS = re.compile(r"\bHTTP\s*[45]\d\d\b|\b[45]\d\d\s+error\b", re.I)
CODE_IDENT = re.compile(r"`([a-z][a-z0-9]*_[a-z0-9_]+)`")
SUPERLATIVE = re.compile(
    r"\b(best|worst|fastest|slowest|greatest|smallest|largest|biggest|highest|lowest|"
    r"easiest|hardest|cheapest|newest|oldest|strongest|weakest|simplest)\b",
    re.I,
)


def check(path: str) -> list[str]:
    findings = []
    text = open(path, encoding="utf-8").read()
    for heading in SECTIONS:
        if not re.search(rf"^{re.escape(heading)}\s*$", text, re.M):
            findings.append(f"{path}: missing section '{heading}'")
    in_header = True
    for no, line in enumerate(text.splitlines(), 1):
        if in_header and re.match(r"^(Harness|Model|Effort):", line):
            continue
        in_header = False
        for kind, rx in (("endpoint path", ENDPOINT), ("status code", STATUS),
                         ("identifier in code", CODE_IDENT), ("superlative", SUPERLATIVE)):
            for m in rx.finditer(line):
                findings.append(f"{path}:{no}: {kind}: {m.group(0)}")
    return findings


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 3
    findings = [f for p in argv for f in check(p)]
    for f in findings:
        print(f)
    print(f"checked {len(argv)} files, {len(findings)} findings")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
