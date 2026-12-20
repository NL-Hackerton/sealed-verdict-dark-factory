"""Find credential-like strings in room exports, text files and directory trees.

Detected shapes: AWS access key ids, ``sk-``/``sk-ant-`` keys, ``band_u_`` tokens, GitHub
tokens (``ghp_``/``gho_``/``ghu_``/``ghs_``/``ghr_``/``github_pat_``), Slack ``xox*`` tokens,
JWTs, PEM private keys, ``Bearer <long token>``, and long high-entropy hex or base64 values
assigned to key-like names (``*key*``, ``*token*``, ``*secret*``, ``*password*``, ...), either
in text or as JSON object fields.

``--secrets-dir DIR`` adds literal matching: every regular file directly in DIR holds one
known secret (its content with surrounding whitespace stripped, at least 12 characters), and
any occurrence of it is reported by the secret file's name only -- the value is never
printed.

Each PATH may be a file or a directory; directories are walked, skipping ``.git`` and
``node_modules``, symlinks, the secrets directory itself, binary files, and files over 5 MB.
Each finding prints as ``FILE:LOCATION: KIND: PREVIEW`` where LOCATION is a JSON path for JSON
input and ``line:column`` for text, and PREVIEW shows only a few leading characters.
``--redact OUT`` writes a copy of a single input file with every finding replaced by
``[REDACTED]``.

Exit codes: 0 clean, 1 credential-like strings found, 3 usage error.
"""
from __future__ import annotations

import dataclasses
import json
import math
import os
import pathlib
import re
import sys

from .cli import Parser, fail_usage

REDACTED = "[REDACTED]"
LITERAL = "known secret"
MIN_SECRET_LENGTH = 12
MAX_FILE_BYTES = 5 * 1024 * 1024
SKIP_DIRS = {".git", "node_modules"}
KEY_NAME = r"(?:api[_-]?key|secret|token|password|passwd|pwd|credential|private[_-]?key|access[_-]?key|auth)"
KEY_LIKE = re.compile(KEY_NAME, re.IGNORECASE)

# Ordered from specific to generic; overlapping matches keep the earlier pattern.
PATTERNS: list[tuple[str, re.Pattern]] = [(kind, re.compile(rx)) for kind, rx in [
    ("PEM private key", r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----[\s\S]*?"
                        r"(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----|$)"),
    ("Anthropic API key", r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    ("sk- API key", r"(?<![A-Za-z0-9_\-])sk-(?!ant-)[A-Za-z0-9_\-]{20,}"),
    ("BAND user token", r"band_u_[A-Za-z0-9_\-]{12,}"),
    ("GitHub fine-grained token", r"github_pat_[A-Za-z0-9_]{20,}"),
    ("GitHub token", r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{20,}"),
    ("Slack token", r"(?<![A-Za-z0-9])xox[abposr]-[A-Za-z0-9\-]{10,}"),
    ("AWS access key id", r"(?<![A-Z0-9])(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA|AIPA)[A-Z0-9]{16}"
                          r"(?![A-Z0-9])"),
    ("JWT", r"eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
    ("Bearer token", r"(?i)\bbearer\s+(?P<secret>[A-Za-z0-9._~+/\-]{20,}=*)"),
    ("secret assigned to key-like name",
     r"(?i)(?P<name>[A-Za-z0-9_.\-]*" + KEY_NAME + r"[A-Za-z0-9_.\-]*)(?:\\?[\"'])?\s*[:=]\s*"
     r"(?:\\?[\"'])?(?P<secret>[A-Za-z0-9+/_\-.=]{16,})"),
]]


def entropy(text: str) -> float:
    counts = {c: text.count(c) for c in set(text)}
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def high_entropy(value: str) -> bool:
    """A long random-looking hex or base64 value, not a word or a placeholder."""
    core = value.rstrip("=")
    has_digit = any(c.isdigit() for c in core)
    has_alpha = any(c.isalpha() for c in core)
    if not (has_digit and has_alpha):
        return False
    if re.fullmatch(r"[0-9a-fA-F]{32,}", core):
        return True
    return (len(core) >= 20 and re.fullmatch(r"[A-Za-z0-9+/_\-.]+", core) is not None
            and entropy(core) >= 3.5)


@dataclasses.dataclass
class Finding:
    location: str
    kind: str
    secret: str
    name: str = ""

    def preview(self) -> str:
        if self.kind == LITERAL:
            return f"matches secrets file {self.name!r}"
        head = self.secret.splitlines()[0] if self.kind == "PEM private key" else self.secret[:4]
        shown = f"{head}...[{len(self.secret)} chars]"
        return f"{self.name}={shown}" if self.name else shown


def load_secrets(directory: pathlib.Path) -> list[tuple[str, str]]:
    """(file name, value) for every regular file directly in ``directory``."""
    secrets = []
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        value = path.read_text(errors="replace").strip()
        if len(value) < MIN_SECRET_LENGTH:
            print(f"room-scan: ignoring secrets file {path.name!r}: shorter than "
                  f"{MIN_SECRET_LENGTH} characters", file=sys.stderr)
            continue
        secrets.append((path.name, value))
    return secrets


def find_spans(text: str, secrets: list[tuple[str, str]] | tuple = ()) -> list[tuple[int, int, str, str]]:
    """Non-overlapping (start, end, kind, name) spans of secrets in ``text``. Literal matches of
    ``secrets`` ((name, value) pairs) come first and carry the secret file's name."""
    spans: list[tuple[int, int, str, str]] = []

    def free(start: int, end: int) -> bool:
        return not any(start < e and s < end for s, e, _, _ in spans)

    for name, value in secrets:
        start = text.find(value)
        while start != -1:
            if free(start, start + len(value)):
                spans.append((start, start + len(value), LITERAL, name))
            start = text.find(value, start + len(value))
    for kind, pattern in PATTERNS:
        for match in pattern.finditer(text):
            group = "secret" if "secret" in pattern.groupindex else 0
            start, end = match.span(group)
            value = match.group(group)
            name = match.groupdict().get("name") or ""
            if kind == "secret assigned to key-like name" and not high_entropy(value):
                continue
            if free(start, end):
                spans.append((start, end, kind, name))
    return sorted(spans)


def redact_text(text: str, spans) -> str:
    out, last = [], 0
    for start, end, _, _ in spans:
        out.append(text[last:start])
        out.append(REDACTED)
        last = end
    out.append(text[last:])
    return "".join(out)


def line_col(text: str, offset: int) -> str:
    line = text.count("\n", 0, offset) + 1
    col = offset - (text.rfind("\n", 0, offset) + 1) + 1
    return f"{line}:{col}"


def json_key(path: str, key: str) -> str:
    return f"{path}.{key}" if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) else f"{path}[{json.dumps(key)}]"


def scan_json(value, path: str, findings: list[Finding], secrets, field: str = ""):
    """Record findings under ``value`` and return its redacted copy."""
    if isinstance(value, dict):
        return {k: scan_json(v, json_key(path, str(k)), findings, secrets, str(k))
                for k, v in value.items()}
    if isinstance(value, list):
        return [scan_json(v, f"{path}[{i}]", findings, secrets, field) for i, v in enumerate(value)]
    if not isinstance(value, str):
        return value
    spans = find_spans(value, secrets)
    for start, end, kind, name in spans:
        where = path if "\n" not in value else f"{path}@{line_col(value, start)}"
        findings.append(Finding(where, kind, value[start:end], name))
    if not spans and field and KEY_LIKE.search(field) and high_entropy(value.strip()):
        findings.append(Finding(path, "secret in key-like field", value, field))
        return REDACTED
    return redact_text(value, spans)


def scan_file(path: pathlib.Path, secrets=()) -> tuple[list[Finding], str]:
    """(findings, redacted file content)."""
    text = path.read_text(errors="replace")
    findings: list[Finding] = []
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, (dict, list)):
        redacted = scan_json(data, "$", findings, secrets)
        return findings, json.dumps(redacted, indent=2, ensure_ascii=False) + "\n"
    spans = find_spans(text, secrets)
    for start, end, kind, name in spans:
        findings.append(Finding(line_col(text, start), kind, text[start:end], name))
    return findings, redact_text(text, spans)


def is_binary(path: pathlib.Path) -> bool:
    with path.open("rb") as handle:
        return b"\0" in handle.read(8192)


def expand(paths: list[pathlib.Path], exclude: pathlib.Path | None) -> tuple[list[pathlib.Path], int]:
    """Files to scan from file and directory arguments, and the number of files skipped."""
    files, skipped = [], 0
    for root in paths:
        if root.is_file():
            files.append(root)
            continue
        for current, dirs, names in os.walk(root):
            here = pathlib.Path(current)
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS
                             and not (here / d).is_symlink()
                             and (exclude is None or (here / d).resolve() != exclude))
            for name in sorted(names):
                path = here / name
                if path.is_symlink() or not path.is_file():
                    continue
                if path.stat().st_size > MAX_FILE_BYTES or is_binary(path):
                    skipped += 1
                    continue
                files.append(path)
    return files, skipped


def main(argv: list[str] | None = None) -> int:
    parser = Parser(prog="room-scan",
                    description="Report credential-like strings in room exports, text files or "
                                "directory trees. Exit 0 clean, 1 found, 3 usage error.")
    parser.add_argument("paths", nargs="+", type=pathlib.Path, metavar="PATH",
                        help="file or directory to scan")
    parser.add_argument("--redact", type=pathlib.Path, metavar="OUT",
                        help="write a copy of the single input file with findings replaced by "
                             f"{REDACTED}")
    parser.add_argument("--secrets-dir", type=pathlib.Path, metavar="DIR",
                        help="directory whose files each hold one known secret to match "
                             f"literally (at least {MIN_SECRET_LENGTH} characters)")
    args = parser.parse_args(argv)
    missing = [str(p) for p in args.paths if not p.exists()]
    if missing:
        return fail_usage(f"path not found: {', '.join(missing)}")
    if args.redact and (len(args.paths) != 1 or not args.paths[0].is_file()):
        return fail_usage("--redact takes exactly one input file")
    if args.redact and args.redact.resolve() == args.paths[0].resolve():
        return fail_usage("--redact OUT must differ from the input file")
    secrets: list[tuple[str, str]] = []
    exclude = None
    if args.secrets_dir is not None:
        if not args.secrets_dir.is_dir():
            return fail_usage(f"secrets directory not found: {args.secrets_dir}")
        secrets = load_secrets(args.secrets_dir)
        exclude = args.secrets_dir.resolve()
    files, skipped = expand(args.paths, exclude)
    total = 0
    for path in files:
        findings, redacted = scan_file(path, secrets)
        total += len(findings)
        for finding in findings:
            print(f"{path}:{finding.location}: {finding.kind}: {finding.preview()}")
        if args.redact:
            args.redact.parent.mkdir(parents=True, exist_ok=True)
            args.redact.write_text(redacted)
    extra = f", {skipped} binary or oversized file(s) skipped" if skipped else ""
    print(f"room-scan: {total} credential-like string(s) in {len(files)} file(s){extra}")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
