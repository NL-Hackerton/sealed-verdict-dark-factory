"""Thin wrappers around the git command line."""
from __future__ import annotations

import subprocess

ZERO = "0" * 40


class GitError(RuntimeError):
    pass


def run(args: list[str], repo: str | None = None, check: bool = True,
        input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    cmd = ["git"] + (["-C", repo] if repo else []) + args
    proc = subprocess.run(cmd, input=input_bytes, capture_output=True)
    if check and proc.returncode != 0:
        raise GitError(f"{' '.join(cmd)}: {proc.stderr.decode(errors='replace').strip()}")
    return proc


def text(args: list[str], repo: str | None = None) -> str:
    return run(args, repo).stdout.decode(errors="replace")


def ok(args: list[str], repo: str | None = None) -> bool:
    return run(args, repo, check=False).returncode == 0


def show(repo: str | None, rev: str, path: str) -> bytes | None:
    """Content of `path` at `rev`, or None when it does not exist there."""
    proc = run(["cat-file", "blob", f"{rev}:{path}"], repo, check=False)
    return proc.stdout if proc.returncode == 0 else None


def exists(repo: str | None, rev: str, path: str) -> bool:
    return ok(["cat-file", "-e", f"{rev}:{path}"], repo)


def resolve_commit(repo: str | None, rev: str) -> str | None:
    proc = run(["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"], repo, check=False)
    return proc.stdout.decode().strip() if proc.returncode == 0 else None


def is_ancestor(repo: str | None, older: str, newer: str) -> bool:
    return ok(["merge-base", "--is-ancestor", older, newer], repo)


def list_tree(repo: str | None, rev: str, path: str) -> list[str]:
    """Paths of files under `path` at `rev` (recursive), relative to the repository root."""
    proc = run(["ls-tree", "-r", "-z", "--name-only", rev, "--", path], repo, check=False)
    if proc.returncode != 0:
        return []
    return [p for p in proc.stdout.decode(errors="replace").split("\0") if p]
