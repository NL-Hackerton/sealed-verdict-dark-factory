"""Tests for the hub pre-receive ownership hook (factory/ownership/pre_receive.py)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[1]
HOOK = KIT / "factory" / "ownership" / "pre_receive.py"
BASE_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(repo: Path, *args: str, author: str = "operator", check: bool = True):
    email = author if "@" in author else f"{author}@factory.local"
    env = {**os.environ, **BASE_ENV, "GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": email,
           "GIT_COMMITTER_NAME": author, "GIT_COMMITTER_EMAIL": email}
    proc = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}")
    return proc


class Hub:
    def __init__(self, root: Path):
        self.root = root
        self.hub = root / "hub.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.hub)], check=True,
                       env={**os.environ, **BASE_ENV})
        out = subprocess.run([sys.executable, str(HOOK), "--install", str(self.hub)],
                             capture_output=True, text=True, check=True)
        assert out.stdout.strip().endswith("pre-receive")
        self.work = root / "work"
        subprocess.run(["git", "clone", "-q", str(self.hub), str(self.work)], check=True,
                       capture_output=True, env={**os.environ, **BASE_ENV})
        git(self.work, "checkout", "-q", "-b", "main", check=False)
        rc, err = self.commit("operator", {"README.md": "# result\n", "FACTORY.md": "rules\n",
                                           "mandates/lead.md": "m\n", "factory/tool.py": "x = 1\n"})
        assert rc == 0, err
        self.input = root / "input"
        self.input.mkdir()
        for n in (1, 2, 3):
            (self.input / f"spec-{n}.md").write_text(f"stage {n} text\n")

    def conf(self, open_stage: int = 1, **changes) -> str:
        conf = {"run_id": "r1", "open_stage": open_stage, "check_cmd": None,
                "held_paths": [str(self.input / "held") + "/**"],
                "stages": [{"n": n, "spec": str(self.input / f"spec-{n}.md"),
                            "folder": f"stage-{n}"} for n in (1, 2, 3)]}
        return json.dumps({**conf, **changes})

    def head(self) -> str:
        return git(self.work, "rev-parse", "HEAD").stdout.strip()

    def make_acceptable(self, n: int = 1) -> str:
        """Push everything accept-check needs for stage n; return the candidate sha."""
        suite = {f"verification/stage-{n}/suite/test_r1.py": "def test_r1(): pass\n"}
        seal = seal_for(suite, stage=n)
        assert_accepted(self.commit("verifier", {**suite, f"verification/stage-{n}/seal": seal}))
        assert_accepted(self.commit("builder", {f"stage-{n}/app.py": f"print({n})\n"}))
        sha = self.head()
        verdict = {"sha": sha, "stage": n, "verdict": "PASS", "isolated": True,
                   "suite_seal_sha256": hashlib.sha256(seal.encode()).hexdigest(),
                   "regression_stages": list(range(1, n)), "checks": {"passed": 4, "failed": 0},
                   "harness": None, "findings": []}
        faults = [{"id": f"M-{k}", "description": "planted", "caught_by": ["R-1"], "sha": sha}
                  for k in range(1, 4)]
        assert_accepted(self.commit("verifier", {
            f"verification/stage-{n}/verdicts/{sha}.json": json.dumps(verdict),
            f"verification/stage-{n}/faults.json": json.dumps(faults)}))
        assert_accepted(self.commit("auditor", {f"audit/stage-{n}/review/{sha}.md": "PASS\n"}))
        return sha

    def commit(self, author: str, files: dict[str, str | bytes | None], push: bool = True,
               message: str = "change"):
        for rel, content in files.items():
            path = self.work / rel
            if content is None:
                git(self.work, "rm", "-q", "-r", rel)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content)
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", message, author=author)
        if not push:
            return 0, ""
        return self.push()

    def push(self, *args: str, author: str = "operator"):
        proc = git(self.work, "push", "-q", *(args or ("origin", "HEAD:main")), author=author,
                   check=False)
        if proc.returncode != 0:
            # Leave the work tree on the hub's main so the next scenario starts clean.
            git(self.work, "fetch", "-q", "origin")
            git(self.work, "reset", "-q", "--hard", "origin/main")
        return proc.returncode, proc.stderr


@pytest.fixture()
def hub(tmp_path: Path) -> Hub:
    return Hub(tmp_path)


def assert_rejected(result, *fragments: str):
    rc, err = result
    assert rc != 0, "push was accepted"
    assert "REJECTED:" in err
    for fragment in fragments:
        assert fragment in err, err


def assert_accepted(result):
    rc, err = result
    assert rc == 0, err


def test_seats_change_their_own_paths(hub: Hub):
    assert_accepted(hub.commit("lead", {"plan/run.json": hub.conf()}))
    assert_accepted(hub.commit("builder", {"stage-1/app.py": "print(1)\n"}))
    assert_accepted(hub.commit("verifier", {"verification/stage-1/suite/t.py": "x\n"}))
    assert_accepted(hub.commit("auditor", {"audit/stage-1/gaps.md": "none\n"}))


def test_seat_outside_its_paths_rejected(hub: Hub):
    assert_rejected(hub.commit("builder", {"plan/run.json": "{}\n"}), "owned by lead, not builder")
    assert_rejected(hub.commit("verifier", {"stage-1/app.py": "x\n"}), "owned by builder")
    assert_rejected(hub.commit("lead", {"README.md": "changed\n"}), "operator only")
    assert_rejected(hub.commit("auditor", {"factory/tool.py": "y\n"}), "operator only")


def test_operator_limited_to_operator_paths(hub: Hub):
    assert_accepted(hub.commit("operator", {"room.json": "[]\n"}))
    assert_rejected(hub.commit("operator", {"stage-1/app.py": "x\n"}), "operator paths only")


def test_unknown_author_and_unowned_path_rejected(hub: Hub):
    assert_rejected(hub.commit("someone@example.com", {"plan/x.md": "x\n"}), "author must be")
    assert_rejected(hub.commit("intruder", {"plan/x.md": "x\n"}), "author must be")
    assert_rejected(hub.commit("lead", {"docs/x.md": "x\n"}), "no seat owns this path")


def test_force_push_and_delete_main_rejected(hub: Hub):
    assert_accepted(hub.commit("lead", {"plan/a.md": "1\n"}))
    git(hub.work, "reset", "-q", "--hard", "HEAD~1")
    hub.commit("lead", {"plan/b.md": "2\n"}, push=False)
    assert_rejected(hub.push("--force", "origin", "HEAD:main"), "non-fast-forward")
    assert_rejected(hub.push("--delete", "origin", "main"), "deleting main")


def test_owners_file_narrows_but_never_widens(hub: Hub):
    owners = "stage-1/web/** auditor\nstage-1/api/** builder\nplan/** builder\n"
    assert_accepted(hub.commit("lead", {"plan/stage-1/OWNERS": owners}))
    assert_accepted(hub.commit("builder", {"stage-1/api/a.py": "x\n"}))
    assert_rejected(hub.commit("builder", {"stage-1/web/a.js": "x\n"}), "assigns it to auditor")
    # The rule naming the auditor does not widen the auditor's paths.
    assert_rejected(hub.commit("auditor", {"stage-1/web/a.js": "x\n"}), "owned by builder")
    # A rule giving plan/** to the builder does not widen the builder either.
    assert_rejected(hub.commit("builder", {"plan/notes.md": "x\n"}), "owned by lead")


def test_accepted_stage_is_frozen(hub: Hub):
    assert_accepted(hub.commit("lead", {"plan/run.json": hub.conf()}))
    sha = hub.make_acceptable(1)
    assert_accepted(hub.commit("lead", {"plan/ACCEPTED": f"stage-1 {sha}\n",
                                        "plan/run.json": hub.conf(open_stage=2)}))
    assert_rejected(hub.commit("builder", {"stage-1/app.py": "v2\n"}), "stage-1/ is accepted")
    assert_rejected(hub.commit("builder", {"stage-1/app.py": None}), "stage-1/ is accepted")
    assert_accepted(hub.commit("builder", {"stage-2/app.py": "v1\n"}))


def test_accepted_requires_accept_check(hub: Hub):
    assert_accepted(hub.commit("lead", {"plan/run.json": hub.conf()}))
    assert_accepted(hub.commit("builder", {"stage-1/app.py": "v1\n"}))
    sha = hub.head()
    assert_rejected(hub.commit("lead", {"plan/ACCEPTED": f"stage-1 {sha}\n"}),
                    "refused by accept-check", "no verdict")


def test_accepted_line_format_and_append_only(hub: Hub):
    assert_accepted(hub.commit("lead", {"plan/run.json": hub.conf()}))
    sha = hub.make_acceptable(1)
    assert_rejected(hub.commit("lead", {"plan/ACCEPTED": f"stage-1: {sha}\n"}),
                    "must be 'stage-N <40-hex sha>'")
    assert_rejected(hub.commit("lead", {"plan/ACCEPTED": f"stage-1 {sha[:12]}\n"}),
                    "must be 'stage-N <40-hex sha>'")
    assert_accepted(hub.commit("lead", {"plan/ACCEPTED": f"stage-1 {sha}\n"}))
    assert_rejected(hub.commit("lead", {"plan/ACCEPTED": "\n"}), "append-only")
    assert_rejected(hub.commit("lead", {"plan/ACCEPTED": None}), "may not be deleted")
    assert_rejected(hub.commit("lead", {"plan/ACCEPTED": f"stage-1 {sha}\nstage-1 {sha}\n"}),
                    "already accepted")


def test_accepted_folder_must_match_candidate(hub: Hub):
    # accept-check passed for sha, then the builder pushed once more before the gate.
    assert_accepted(hub.commit("lead", {"plan/run.json": hub.conf()}))
    sha = hub.make_acceptable(1)
    assert_accepted(hub.commit("builder", {"stage-1/extra.py": "late\n"}))
    assert_rejected(hub.commit("lead", {"plan/ACCEPTED": f"stage-1 {sha}\n"}),
                    "stage-1/ at this commit differs")


def test_open_stage_follows_accepted(hub: Hub):
    assert_rejected(hub.commit("lead", {"plan/run.json": hub.conf(open_stage=2)}),
                    "open_stage must be 1")
    assert_accepted(hub.commit("lead", {"plan/run.json": hub.conf()}))
    sha = hub.make_acceptable(1)
    assert_accepted(hub.commit("lead", {"plan/ACCEPTED": f"stage-1 {sha}\n"}))
    assert_rejected(hub.commit("lead", {"plan/run.json": hub.conf(open_stage=3)}),
                    "open_stage must be 2")
    assert_accepted(hub.commit("lead", {"plan/run.json": hub.conf(open_stage=2)}))


def test_invalid_run_json_rejected(hub: Hub):
    held_as_string = hub.conf(held_paths=str(hub.input / "held") + "/**")
    assert_rejected(hub.commit("lead", {"plan/run.json": held_as_string}),
                    "plan/run.json invalid", "held_paths must be a list")
    covers_seats = hub.conf(held_paths=[str(hub.root) + "/**"])
    assert_rejected(hub.commit("lead", {"plan/run.json": covers_seats}), "seats' clones")
    assert_rejected(hub.commit("lead", {"plan/run.json": "{"}), "not valid JSON")
    wild_spec = json.loads(hub.conf())
    wild_spec["stages"][1]["spec"] = str(hub.input / "spec-2*")
    assert_rejected(hub.commit("lead", {"plan/run.json": json.dumps(wild_spec)}), "wildcards")
    assert_accepted(hub.commit("lead", {"plan/run.json": hub.conf()}))
    assert_rejected(hub.commit("lead", {"plan/run.json": None}), "may not be deleted")


def seal_for(files: dict[str, str], stage: int = 1) -> str:
    return json.dumps({"stage": stage, "sealed_at": "2026-01-01T00:00:00Z", "files": [
        {"path": p, "sha256": hashlib.sha256(c.encode()).hexdigest()} for p, c in files.items()]})


def test_seal_freezes_itself_and_its_files(hub: Hub):
    suite = {"verification/stage-1/suite/test_a.py": "def test_a(): pass\n"}
    assert_accepted(hub.commit("verifier", {**suite, "verification/stage-1/seal": seal_for(suite)}))
    assert_rejected(hub.commit("verifier", {"verification/stage-1/suite/test_a.py": "changed\n"}),
                    "sealed by verification/stage-1/seal")
    assert_rejected(hub.commit("verifier", {"verification/stage-1/suite/test_a.py": None}),
                    "sealed by")
    assert_rejected(hub.commit("verifier", {"verification/stage-1/seal": "{}"}),
                    "the seal may not change")
    assert_rejected(hub.commit("verifier", {"verification/stage-1/seal": None}),
                    "the seal may not change")
    assert_accepted(hub.commit("verifier", {
        "verification/stage-1/suite/added/test_b.py": "def test_b(): pass\n",
        "verification/stage-1/added.json": '{"withdrawn": []}\n'}))


def test_seal_rule_applies_within_one_push(hub: Hub):
    suite = {"verification/stage-1/suite/test_a.py": "a\n"}
    hub.commit("verifier", {**suite, "verification/stage-1/seal": seal_for(suite)}, push=False)
    hub.commit("verifier", {"verification/stage-1/suite/test_a.py": "b\n"}, push=False)
    assert_rejected(hub.push(), "sealed by")


def test_invalid_new_seal_rejected(hub: Hub):
    suite = {"verification/stage-1/suite/test_a.py": "a\n"}
    bad = seal_for({"verification/stage-1/suite/test_a.py": "other\n"})
    assert_rejected(hub.commit("verifier", {**suite, "verification/stage-1/seal": bad}),
                    "does not match")
    assert_rejected(hub.commit("verifier", {"verification/stage-1/seal": "not json"}),
                    "not valid JSON")
    missing = seal_for({"verification/stage-1/suite/nothere.py": "x\n"})
    assert_rejected(hub.commit("verifier", {"verification/stage-1/seal": missing}),
                    "not in the commit")
    wrong_stage = seal_for(suite, stage=2)
    assert_rejected(hub.commit("verifier", {**suite, "verification/stage-1/seal": wrong_stage}),
                    "does not match stage-1")


def test_gitlink_rejected(hub: Hub):
    inner = hub.work / "stage-1" / "vendored"
    inner.mkdir(parents=True)
    git(inner, "init", "-q")
    (inner / "f.txt").write_text("x\n")
    git(inner, "add", "f.txt")
    git(inner, "commit", "-q", "-m", "inner", author="builder")
    git(hub.work, "add", "stage-1/vendored")
    git(hub.work, "commit", "-q", "-m", "embed", author="builder")
    assert_rejected(hub.push(), "gitlinks")


def test_large_file_rejected(hub: Hub):
    big = b"\0" * (20 * 1024 * 1024 + 1)
    assert_rejected(hub.commit("builder", {"stage-1/blob.bin": big}), "exceeds the 20 MB limit")
    assert_accepted(hub.commit("builder", {"stage-1/small.bin": b"\0" * 1024}))


def test_other_branches_not_enforced(hub: Hub):
    hub.commit("builder", {"plan/scratch.md": "x\n"}, push=False)
    assert_accepted(hub.push("origin", "HEAD:refs/heads/topic"))
    # Fast-forwarding main to that commit is still judged commit by commit.
    assert_rejected(hub.push("origin", "HEAD:main"), "owned by lead")


def test_merge_commit_checked(hub: Hub):
    assert_accepted(hub.commit("lead", {"plan/a.md": "1\n"}))
    base = git(hub.work, "rev-parse", "HEAD").stdout.strip()
    hub.commit("builder", {"stage-1/app.py": "x\n"}, push=False)
    side = git(hub.work, "rev-parse", "HEAD").stdout.strip()
    git(hub.work, "reset", "-q", "--hard", base)
    hub.commit("lead", {"plan/b.md": "2\n"}, push=False)
    git(hub.work, "merge", "-q", "--no-edit", side, author="lead")
    # The merge itself changes nothing that differs from both parents.
    assert_accepted(hub.push())
