#!/usr/bin/env python3
"""Hub `pre-receive` hook: path ownership and freeze rules for `main`.

Reads `<old> <new> <ref>` lines on stdin (standard pre-receive protocol). Only
`refs/heads/main` is enforced; other refs are accepted unchanged. For main it rejects:

- deleting main or a non-fast-forward update;
- a commit whose author is not `<seat>@factory.local` (seats: lead, builder, verifier,
  auditor) or `operator@factory.local`;
- a change to a path its author does not own. Default ownership:
      plan/**          lead
      stage-*/**       builder
      verification/**  verifier
      audit/**         auditor
      README.md, FACTORY.md, LICENSE, mandates/**, factory/**, room.json, room-*.json,
      dispatch/**, media/**, .gitignore, .gitattributes   operator (the only paths the
      operator may change)
  `plan/stage-N/OWNERS` lines `<glob> <seat>` narrow this: when a rule matches a path
  (last match per file wins), only that seat may change it, and only if the default
  table already lets it;
- a change under a stage folder listed in `plan/ACCEPTED` (`stage-N <sha>` lines);
- a change to `plan/ACCEPTED` that is not a pure append of `stage-N <40-hex sha>` lines,
  or whose new line names a candidate that accept-check (factory/lib/accept.py) refuses
  at that commit, or whose stage-N/ differs from the candidate's;
- an invalid `plan/run.json` (factory/lib/runconf.py validate), its deletion, or an
  `open_stage` other than the highest accepted stage + 1 (1 before any acceptance);
- a change to `verification/stage-N/seal` or to any file it lists, once the seal is on
  main; a newly added seal must be valid JSON naming existing files with their SHA-256;
- nested repositories (`.git` path components, gitlinks) and files larger than 20 MB.

Each commit is judged against the state of its first parent, so rules introduced by an
earlier commit of the same push already apply. Rejections print `REJECTED: ...` lines and
exit 1; acceptance exits 0.

Install into a bare hub:  pre_receive.py --install /path/to/hub.git
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import accept, gitutil, globs, runconf  # noqa: E402
from lib.gitutil import ZERO  # noqa: E402

MAIN = "refs/heads/main"
DOMAIN = "factory.local"
SEATS = ("lead", "builder", "verifier", "auditor")
OPERATOR = "operator"
SEAT_PATHS = (("plan/**", "lead"), ("stage-*/**", "builder"),
              ("verification/**", "verifier"), ("audit/**", "auditor"))
OPERATOR_PATHS = ("README.md", "FACTORY.md", "LICENSE", "mandates/**", "factory/**",
                  "room.json", "room-*.json", "dispatch/**", "media/**",
                  ".gitignore", ".gitattributes")
MAX_BYTES = 20 * 1024 * 1024
GITLINK = "160000"
ACCEPTED = "plan/ACCEPTED"
ACCEPTED_LINE = re.compile(r"^stage-(\d+) ([0-9a-f]{40})$")


def default_owner(path: str) -> str | None:
    for pattern in OPERATOR_PATHS:
        if globs.glob_match(pattern, path):
            return OPERATOR
    for pattern, seat in SEAT_PATHS:
        if globs.glob_match(pattern, path):
            return seat
    return None


# ------------------------------------------------------------ repository state at a rev


class State:
    """Rules in force at one revision (None: before the first commit)."""

    def __init__(self, rev: str | None):
        self.rev = rev
        self.owners = self._owners() if rev else []
        self.accepted = self._accepted() if rev else set()
        self.sealed = self._sealed() if rev else {}

    def _owners(self) -> list[tuple[str, list[tuple[str, str]]]]:
        out = []
        for path in gitutil.list_tree(None, self.rev, "plan"):
            parts = path.split("/")
            if len(parts) != 3 or parts[2] != "OWNERS" or not parts[1].startswith("stage-"):
                continue
            rules = []
            text = (gitutil.show(None, self.rev, path) or b"").decode(errors="replace")
            for line in text.splitlines():
                line = line.split("#", 1)[0].strip()
                fields = line.split()
                if len(fields) == 2 and fields[1] in SEATS:
                    rules.append((fields[0].lstrip("/"), fields[1]))
            out.append((path, rules))
        return out

    def _accepted(self) -> set[str]:
        text = (gitutil.show(None, self.rev, "plan/ACCEPTED") or b"").decode(errors="replace")
        out = set()
        for line in text.splitlines():
            fields = line.split()
            if fields and fields[0].startswith("stage-"):
                out.add(fields[0].strip("/"))
        return out

    def _sealed(self) -> dict[str, str]:
        """Frozen path -> the seal that freezes it."""
        out: dict[str, str] = {}
        for path in gitutil.list_tree(None, self.rev, "verification"):
            parts = path.split("/")
            if len(parts) != 3 or parts[2] != "seal":
                continue
            out[path] = path
            try:
                seal = json.loads(gitutil.show(None, self.rev, path) or b"")
            except ValueError:
                continue
            for entry in (seal.get("files") if isinstance(seal, dict) else None) or []:
                if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                    out[normalize(entry["path"])] = path
        return out

    def narrowed_to(self, path: str) -> list[tuple[str, str]]:
        """(OWNERS file, seat) for every OWNERS file with a rule matching `path`."""
        out = []
        for owners_file, rules in self.owners:
            seat = None
            for pattern, rule_seat in rules:
                if globs.glob_match(pattern, path):
                    seat = rule_seat
            if seat:
                out.append((owners_file, seat))
        return out


def normalize(path: str) -> str:
    path = path.strip()
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


# ------------------------------------------------------------ changes of one commit


def parse_raw(data: bytes) -> list[dict]:
    """Parse `git diff-tree -r -z --raw` output."""
    out = []
    fields = data.split(b"\0")
    i = 0
    while i < len(fields):
        head = fields[i].decode(errors="replace")
        if not head.startswith(":"):
            i += 1
            continue
        old_mode, new_mode, old_sha, new_sha, status = head[1:].split(" ")[:5]
        path = fields[i + 1].decode(errors="replace")
        out.append({"path": path, "status": status[0], "new_mode": new_mode, "new_sha": new_sha})
        i += 2
    return out


def changes(commit: str, parents: list[str]) -> list[dict]:
    if not parents:
        raw = gitutil.run(["diff-tree", "-r", "-z", "--raw", "--no-renames", "--root",
                           "--no-commit-id", commit]).stdout
        return parse_raw(raw)
    per_parent = []
    for parent in parents:
        raw = gitutil.run(["diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-commit-id",
                           parent, commit]).stdout
        per_parent.append(parse_raw(raw))
    if len(per_parent) == 1:
        return per_parent[0]
    # A merge changes what differs from every parent (conflict resolutions, edits).
    common = set.intersection(*({c["path"] for c in entries} for entries in per_parent))
    return [c for c in per_parent[0] if c["path"] in common]


def author_of(commit: str) -> tuple[str, str]:
    email = gitutil.text(["log", "-1", "--format=%ae", commit]).strip().lower()
    local, _, domain = email.partition("@")
    return local, domain


def seal_problems(commit: str, path: str) -> list[str]:
    stage_dir = path.split("/")[1]
    try:
        seal = json.loads(gitutil.show(None, commit, path) or b"")
    except ValueError:
        return [f"{path} is not valid JSON"]
    if not isinstance(seal, dict):
        return [f"{path} is not a JSON object"]
    problems = []
    if f"stage-{seal.get('stage')}" != stage_dir:
        problems.append(f"{path}: \"stage\" does not match {stage_dir}")
    files = seal.get("files")
    if not isinstance(files, list) or not files:
        return problems + [f"{path}: \"files\" must be a non-empty list"]
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) \
                or not isinstance(entry.get("sha256"), str):
            problems.append(f"{path}: every file entry needs \"path\" and \"sha256\"")
            continue
        sealed_path = normalize(entry["path"])
        data = gitutil.show(None, commit, sealed_path)
        if data is None:
            problems.append(f"{path}: sealed file {sealed_path} is not in the commit")
        elif hashlib.sha256(data).hexdigest() != entry["sha256"].lower():
            problems.append(f"{path}: SHA-256 of {sealed_path} does not match")
    return problems


def check_commit(commit: str) -> list[str]:
    parents = gitutil.text(["rev-list", "--parents", "-n", "1", commit]).split()[1:]
    seat, domain = author_of(commit)
    if domain != DOMAIN or seat not in SEATS + (OPERATOR,):
        return [f"author must be <seat>@{DOMAIN} (seats: {', '.join(SEATS)}) or "
                f"{OPERATOR}@{DOMAIN}; got {seat}@{domain}"]
    state = State(parents[0] if parents else None)
    problems = []
    commit_changes = changes(commit, parents)
    for change in commit_changes:
        path, status = change["path"], change["status"]
        if ".git" in path.split("/"):
            problems.append(f"{path}: nested repository content (.git) is not allowed")
            continue
        if change["new_mode"] == GITLINK:
            problems.append(f"{path}: gitlinks (submodules) are not allowed")
            continue
        if status != "D" and change["new_sha"] != ZERO:
            size = int(gitutil.text(["cat-file", "-s", change["new_sha"]]).strip() or 0)
            if size > MAX_BYTES:
                problems.append(f"{path}: {size} bytes exceeds the 20 MB limit")
        owner = default_owner(path)
        if owner is None:
            problems.append(f"{path}: no seat owns this path")
        elif seat == OPERATOR or owner == OPERATOR:
            if seat != owner:
                who = "operator paths only" if seat == OPERATOR else "the operator only"
                problems.append(f"{path}: may be changed by {who}")
        elif owner != seat:
            problems.append(f"{path}: owned by {owner}, not {seat}")
        else:
            for owners_file, narrowed in state.narrowed_to(path):
                if narrowed != seat:
                    problems.append(f"{path}: {owners_file} assigns it to {narrowed}")
        top = path.split("/", 1)[0]
        if top in state.accepted:
            problems.append(f"{path}: {top}/ is accepted (plan/ACCEPTED) and frozen")
        if path in state.sealed:
            seal = state.sealed[path]
            what = "the seal" if path == seal else f"a file sealed by {seal}"
            problems.append(f"{path}: {what} may not change once on main")
        parts = path.split("/")
        if status == "A" and len(parts) == 3 and parts[0] == "verification" \
                and parts[2] == "seal" and path not in state.sealed:
            problems.extend(seal_problems(commit, path))
    changed = {c["path"]: c["status"] for c in commit_changes}
    if ACCEPTED in changed:
        problems.extend(accepted_problems(commit, parents[0] if parents else None,
                                          changed[ACCEPTED]))
    if runconf.RUN_JSON in changed:
        problems.extend(run_json_problems(commit, changed[runconf.RUN_JSON]))
    return problems


def accepted_lines(rev: str | None) -> list[str]:
    if not rev:
        return []
    text = (gitutil.show(None, rev, ACCEPTED) or b"").decode(errors="replace")
    return [line.strip() for line in text.splitlines() if line.strip()]


def accepted_problems(commit: str, parent: str | None, status: str) -> list[str]:
    """plan/ACCEPTED is append-only and every new line must pass accept-check."""
    if status == "D":
        return [f"{ACCEPTED} may not be deleted"]
    old, new = accepted_lines(parent), accepted_lines(commit)
    if new[:len(old)] != old:
        return [f"{ACCEPTED} is append-only; existing lines may not change"]
    problems = []
    done = {line.split()[0] for line in old}
    for line in new[len(old):]:
        m = ACCEPTED_LINE.match(line)
        if not m:
            problems.append(f"{ACCEPTED}: {line!r} must be 'stage-N <40-hex sha>'")
            continue
        n, sha = int(m.group(1)), m.group(2)
        if f"stage-{n}" in done:
            problems.append(f"{ACCEPTED}: stage-{n} is already accepted")
            continue
        done.add(f"stage-{n}")
        if not gitutil.resolve_commit(None, sha):
            problems.append(f"{ACCEPTED}: {sha} is not a commit on the hub")
            continue
        same = gitutil.run(["diff", "--quiet", sha, commit, "--", f"stage-{n}/"], check=False)
        if same.returncode != 0:
            problems.append(f"{ACCEPTED}: stage-{n}/ at this commit differs from {sha[:12]}")
        problems.extend(f"{ACCEPTED}: stage-{n} {sha[:12]} refused by accept-check: {r}"
                        for r in accept.check(None, n, sha, commit))
    return problems


def hub_run_dir() -> str | None:
    git_dir = gitutil.text(["rev-parse", "--absolute-git-dir"]).strip()
    return os.path.dirname(git_dir) if os.path.basename(git_dir) == "hub.git" else None


def run_json_problems(commit: str, status: str) -> list[str]:
    if status == "D":
        return [f"{runconf.RUN_JSON} may not be deleted"]
    conf, reasons = runconf.load(gitutil.show(None, commit, runconf.RUN_JSON), hub_run_dir())
    problems = [f"{runconf.RUN_JSON} invalid: {r}" for r in reasons]
    if conf is not None:
        accepted = [int(m.group(1)) for m in map(ACCEPTED_LINE.match, accepted_lines(commit)) if m]
        expected = max(accepted, default=0) + 1
        if conf["open_stage"] != expected:
            problems.append(f"{runconf.RUN_JSON}: open_stage must be {expected} "
                            f"(highest accepted stage + 1), not {conf['open_stage']}")
    return problems


def check_update(old: str, new: str, ref: str) -> list[str]:
    if ref != MAIN:
        return []
    if new == ZERO:
        return ["deleting main is not allowed"]
    if old != ZERO and not gitutil.is_ancestor(None, old, new):
        return ["non-fast-forward update of main (force push) is not allowed"]
    span = [new] if old == ZERO else [new, f"^{old}"]
    commits = gitutil.text(["rev-list", "--reverse", "--topo-order", *span]).split()
    problems = []
    for commit in commits:
        seat, domain = author_of(commit)
        problems.extend(f"{commit[:12]} ({seat}): {p}" for p in check_commit(commit))
    return problems


def install(hub: str) -> int:
    hooks = Path(hub, "hooks")
    if not hooks.is_dir():
        print(f"not a bare repository with hooks/: {hub}", file=sys.stderr)
        return 1
    script = hooks / "pre-receive"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{Path(__file__).resolve()}" "$@"\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(script)
    return 0


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "--install":
        return install(argv[1])
    if argv:
        print("usage: pre_receive.py  (pre-receive protocol on stdin)\n"
              "       pre_receive.py --install HUB.git", file=sys.stderr)
        return 2
    problems = []
    for line in sys.stdin.read().splitlines():
        fields = line.split()
        if len(fields) != 3:
            continue
        old, new, ref = fields
        try:
            problems.extend(f"{ref}: {p}" for p in check_update(old, new, ref))
        except gitutil.GitError as exc:
            problems.append(f"{ref}: could not inspect the push: {exc}")
    for p in problems:
        print(f"REJECTED: {p}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    os.environ.setdefault("GIT_DIR", ".")
    sys.exit(main(sys.argv[1:]))
