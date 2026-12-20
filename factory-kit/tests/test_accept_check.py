"""Tests for factory/bin/accept-check."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[1]
TOOL = KIT / "factory" / "bin" / "accept-check"
BASE_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(repo: Path, *args: str, author: str = "lead") -> str:
    email = f"{author}@factory.local"
    env = {**os.environ, **BASE_ENV, "GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": email,
           "GIT_COMMITTER_NAME": author, "GIT_COMMITTER_EMAIL": email}
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


def write(repo: Path, author: str, files: dict[str, str | None], message: str = "change") -> str:
    for rel, content in files.items():
        if content is None:
            git(repo, "rm", "-q", rel)
            continue
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message, author=author)
    return git(repo, "rev-parse", "HEAD")


def accept(repo: Path, stage: int, sha: str, *extra: str) -> tuple[int, str]:
    proc = subprocess.run([sys.executable, str(TOOL), "--repo", str(repo), "--stage", str(stage),
                           "--sha", sha, *extra], capture_output=True, text=True,
                          env={**os.environ, **BASE_ENV})
    return proc.returncode, proc.stdout + proc.stderr


SUITE = "def test_requirement(): pass\n"


def seal_json(n: int, files: dict[str, str]) -> str:
    return json.dumps({"stage": n, "sealed_at": "2026-01-01T00:00:00Z", "files": [
        {"path": p, "sha256": hashlib.sha256(c.encode()).hexdigest()} for p, c in files.items()]})


class Scenario:
    """A repository that is ACCEPTABLE for stage `n` unless a test changes it."""

    def __init__(self, root: Path, n: int = 1, ui: bool = False):
        self.n = n
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        conf = {"run_id": "r", "open_stage": n, "held_paths": [], "check_cmd": None,
                "stages": [{"n": k, "spec": f"/in/spec-{k}.md", "folder": f"stage-{k}",
                            **({"ui": True} if ui and k == n else {})} for k in range(1, n + 1)]}
        write(self.repo, "lead", {"plan/run.json": json.dumps(conf)})
        self.suite = {f"verification/stage-{n}/suite/test_r1.py": SUITE}
        self.seal_text = seal_json(n, self.suite)
        self.seal_sha256 = hashlib.sha256(self.seal_text.encode()).hexdigest()
        self.seal_commit = write(self.repo, "verifier",
                                 {**self.suite, f"verification/stage-{n}/seal": self.seal_text})
        self.sha = write(self.repo, "builder", {f"stage-{n}/app.py": "print('ok')\n"})
        self.verdict = {
            "sha": self.sha, "stage": n, "verdict": "PASS", "suite_seal_sha256": self.seal_sha256,
            "isolated": True, "regression_stages": list(range(1, n)),
            "checks": {"passed": 12, "failed": 0},
            "harness": {"claimed_stage": n, "report": None}, "findings": []}
        self.faults = [{"id": f"M-{k}", "description": "planted", "caught_by": [f"R-{k}"],
                        "sha": self.sha} for k in range(1, 4)]
        write(self.repo, "verifier", {self.verdict_rel(): json.dumps(self.verdict),
                                      f"verification/stage-{n}/faults.json": json.dumps(self.faults)})
        files = {f"audit/stage-{n}/review/{self.sha}.md": "PASS\n\nNo blocking findings.\n"}
        if ui:
            files[f"audit/stage-{n}/ui/{self.sha}.json"] = json.dumps(
                {"base": "http://127.0.0.1:8080", "failures": 0,
                 "scenarios": [{"name": "home", "passed": True, "failures": [], "screenshots": []}]})
        write(self.repo, "auditor", files)

    def verdict_rel(self, sha: str | None = None) -> str:
        return f"verification/stage-{self.n}/verdicts/{sha or self.sha}.json"

    def set_verdict(self, **changes) -> None:
        write(self.repo, "verifier", {self.verdict_rel(): json.dumps({**self.verdict, **changes})})

    def check(self, *extra: str, sha: str | None = None) -> tuple[int, str]:
        return accept(self.repo, self.n, sha or self.sha, *extra)


def refused(result: tuple[int, str], fragment: str) -> None:
    rc, out = result
    assert rc == 1, out
    assert "REFUSED:" in out and fragment in out, out


@pytest.fixture()
def s(tmp_path: Path) -> Scenario:
    return Scenario(tmp_path)


def test_acceptable(s: Scenario):
    rc, out = s.check()
    assert rc == 0, out
    lines = out.strip().splitlines()
    head = git(s.repo, "rev-parse", "HEAD")
    assert lines[0] == f"judged: main {head}"
    assert lines[-1] == f"ACCEPTABLE stage-1 {s.sha}"


def test_acceptable_stage_two_with_ui_and_regressions(tmp_path: Path):
    sc = Scenario(tmp_path, n=2, ui=True)
    rc, out = sc.check()
    assert rc == 0, out


def test_acceptable_from_hub_clone_with_short_sha_files(tmp_path: Path, s: Scenario):
    # Files named by an abbreviated sha are found; the default ref is origin/main in a clone.
    short = s.sha[:10]
    write(s.repo, "auditor", {f"audit/stage-1/review/{s.sha}.md": None})
    write(s.repo, "auditor", {f"audit/stage-1/review/{short}.md": "PASS\n"})
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(s.repo), str(clone)], check=True,
                   env={**os.environ, **BASE_ENV})
    rc, out = accept(clone, 1, short)
    assert rc == 0, out


def test_fetches_origin_before_judging(tmp_path: Path, s: Scenario):
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(s.repo), str(clone)], check=True,
                   env={**os.environ, **BASE_ENV})
    assert accept(clone, 1, s.sha)[0] == 0
    # The hub moves on after the clone was made; the stale clone must not hide it.
    later = write(s.repo, "builder", {"stage-1/app.py": "print('later')\n"})
    rc, out = accept(clone, 1, s.sha)
    assert out.splitlines()[0] == f"judged: origin/main {later}"
    refused((rc, out), "stage-1/ changed between")


def test_unreachable_origin_falls_back_to_local_main(tmp_path: Path, s: Scenario):
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(s.repo), str(clone)], check=True,
                   env={**os.environ, **BASE_ENV})
    git(clone, "remote", "set-url", "origin", str(tmp_path / "gone"))
    rc, out = accept(clone, 1, s.sha)
    assert rc == 0, out
    assert "judged: main " in out and "warning: git fetch origin main failed" in out


def test_unknown_sha(s: Scenario):
    refused(s.check(sha="0123456789abcdef0123456789abcdef01234567"), "is not a commit")


def test_sha_not_on_main(s: Scenario):
    git(s.repo, "checkout", "-q", "-b", "side")
    other = write(s.repo, "builder", {"stage-1/app.py": "print('side')\n"})
    git(s.repo, "checkout", "-q", "main")
    refused(s.check(sha=other), "is not on main")


def test_stage_changed_after_sha(s: Scenario):
    write(s.repo, "builder", {"stage-1/app.py": "print('later')\n"})
    refused(s.check(), "stage-1/ changed between")


def test_seal_missing(s: Scenario):
    write(s.repo, "verifier", {"verification/stage-1/seal": None})
    refused(s.check(), "verification/stage-1/seal is missing")


def test_sealed_file_changed(s: Scenario):
    write(s.repo, "verifier", {"verification/stage-1/suite/test_r1.py": "changed\n"})
    refused(s.check(), "does not match its SHA-256")


def test_seal_not_older_than_verdict(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo, "lead", {"plan/run.json": json.dumps({"open_stage": 1, "stages": [
        {"n": 1, "spec": "/in/spec-1.md", "folder": "stage-1"}]})})
    sha = write(repo, "builder", {"stage-1/app.py": "x\n"})
    suite = {"verification/stage-1/suite/t.py": SUITE}
    seal = seal_json(1, suite)
    verdict = {"sha": sha, "stage": 1, "verdict": "PASS", "isolated": True,
               "suite_seal_sha256": hashlib.sha256(seal.encode()).hexdigest(),
               "regression_stages": [], "checks": {"passed": 1, "failed": 0}, "harness": None}
    faults = [{"id": f"M-{k}", "caught_by": ["R-1"]} for k in range(3)]
    # Seal and verdict land in the same commit: the suite was not sealed first.
    write(repo, "verifier", {**suite, "verification/stage-1/seal": seal,
                             f"verification/stage-1/verdicts/{sha}.json": json.dumps(verdict),
                             "verification/stage-1/faults.json": json.dumps(faults)})
    write(repo, "auditor", {f"audit/stage-1/review/{sha}.md": "PASS\n"})
    refused(accept(repo, 1, sha), "was not committed before")


def test_verdict_missing(s: Scenario):
    write(s.repo, "verifier", {s.verdict_rel(): None})
    refused(s.check(), "no verdict")


@pytest.mark.parametrize("changes, fragment", [
    ({"verdict": "BLOCK"}, "not PASS"),
    ({"isolated": False}, "isolated"),
    ({"stage": 2}, "is for stage 2"),
    ({"harness": {"claimed_stage": 2, "report": None}}, "harness.claimed_stage"),
    ({"checks": {"passed": 3, "failed": 1}}, "checks.failed must be 0"),
    ({"checks": {"passed": 0, "failed": 0}}, "checks.passed must be an integer > 0"),
    ({"checks": None}, "checks.passed must be an integer > 0"),
    ({"checks": {"passed": 5}}, "checks.failed must be 0"),
    ({"suite_seal_sha256": "0" * 64}, "suite_seal_sha256"),
    ({"sha": "f" * 40}, "is for sha"),
])
def test_verdict_refusals(s: Scenario, changes: dict, fragment: str):
    s.set_verdict(**changes)
    refused(s.check(), fragment)


def test_verdict_without_harness_is_fine(s: Scenario):
    s.set_verdict(harness=None)
    assert s.check()[0] == 0


def test_regression_stages_required(tmp_path: Path):
    sc = Scenario(tmp_path, n=3)
    sc.set_verdict(regression_stages=[2])
    refused(sc.check(), "regression_stages misses [1]")


def test_faults_too_few_or_uncaught(s: Scenario):
    faults = s.faults[:2] + [{"id": "M-3", "description": "missed", "caught_by": []}]
    write(s.repo, "verifier", {"verification/stage-1/faults.json": json.dumps(faults)})
    refused(s.check(), "records 2 caught faults")


def test_faults_missing(s: Scenario):
    write(s.repo, "verifier", {"verification/stage-1/faults.json": None})
    refused(s.check(), "faults.json is missing")


def test_review_missing_or_blocking(s: Scenario):
    write(s.repo, "auditor", {f"audit/stage-1/review/{s.sha}.md": "BLOCK\n\nR-2 fails.\n"})
    refused(s.check(), "does not start with PASS")
    write(s.repo, "auditor", {f"audit/stage-1/review/{s.sha}.md": None})
    refused(s.check(), "no auditor review")


def test_ui_required_when_flagged(tmp_path: Path):
    sc = Scenario(tmp_path, n=1, ui=True)
    ui_rel = f"audit/stage-1/ui/{sc.sha}.json"
    write(sc.repo, "auditor", {ui_rel: json.dumps({"base": "x", "failures": 2, "scenarios": [
        {"name": "form", "passed": False, "failures": ["a", "b"], "screenshots": []}]})})
    refused(sc.check(), "reports 2 UI failures")
    write(sc.repo, "auditor", {ui_rel: None})
    refused(sc.check(), "has a UI but")


def test_ui_not_required_without_flag(s: Scenario):
    assert not (s.repo / "audit" / "stage-1" / "ui").exists()
    assert s.check()[0] == 0
