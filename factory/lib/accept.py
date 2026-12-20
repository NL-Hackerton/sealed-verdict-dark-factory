"""Acceptance conditions for one candidate commit of one stage (contract sections 5-7).

Used by `factory/bin/accept-check` and by the hub's pre-receive hook when the lead appends
to `plan/ACCEPTED`. `check()` returns the reasons the candidate is refused; an empty list
means ACCEPTABLE.
"""
from __future__ import annotations

import hashlib
import json

from . import gitutil, runconf

MIN_FAULTS = 3


class Repo:
    def __init__(self, path: str | None, ref: str):
        self.path = path
        self.ref = ref

    def read(self, rel: str) -> bytes | None:
        return gitutil.show(self.path, self.ref, rel)

    def json(self, rel: str):
        data = self.read(rel)
        if data is None:
            return None, f"{rel} is missing on {self.ref[:12]}"
        try:
            return json.loads(data), None
        except ValueError:
            return None, f"{rel} is not valid JSON"

    def first_added(self, rel: str) -> str | None:
        out = gitutil.text(["log", "--format=%H", "--diff-filter=A", "--reverse", self.ref,
                            "--", rel], self.path).split()
        return out[0] if out else None

    def by_sha(self, directory: str, sha: str, suffix: str) -> str | None:
        """`<directory>/<sha><suffix>`, or a unique file named by an unambiguous prefix."""
        exact = f"{directory}/{sha}{suffix}"
        if gitutil.exists(self.path, self.ref, exact):
            return exact
        matches = []
        for p in gitutil.list_tree(self.path, self.ref, directory):
            stem = p[len(directory) + 1:]
            if not stem.endswith(suffix) or "/" in stem:
                continue
            stem = stem[:-len(suffix)].lower()
            if len(stem) >= 7 and sha.startswith(stem):
                matches.append(p)
        return matches[0] if len(matches) == 1 else None


def check(repo_path: str | None, n: int, sha_arg: str, ref: str) -> list[str]:
    """Reasons the candidate `sha_arg` for stage `n` is refused, judged at `ref`."""
    head = gitutil.resolve_commit(repo_path, ref)
    if not head:
        return [f"{ref} does not resolve to a commit"]
    sha = gitutil.resolve_commit(repo_path, sha_arg)
    if not sha:
        return [f"{sha_arg} is not a commit in the repository"]
    repo = Repo(repo_path, head)
    reasons: list[str] = []

    # Candidate on main, stage folder untouched since.
    if not gitutil.is_ancestor(repo_path, sha, head):
        reasons.append(f"{sha} is not on {ref}")
    conf = runconf.parse(repo.read(runconf.RUN_JSON))
    folder = runconf.folder(conf, n)
    if not gitutil.list_tree(repo_path, sha, folder):
        reasons.append(f"{folder}/ does not exist at {sha}")
    diff = gitutil.run(["diff", "--quiet", sha, head, "--", f"{folder}/"], repo_path, check=False)
    if diff.returncode != 0:
        reasons.append(f"{folder}/ changed between {sha[:12]} and {ref}")

    # Seal.
    seal_rel = f"verification/stage-{n}/seal"
    seal_bytes = repo.read(seal_rel)
    seal_sha = hashlib.sha256(seal_bytes).hexdigest() if seal_bytes is not None else None
    if seal_bytes is None:
        reasons.append(f"{seal_rel} is missing on {ref}")
    else:
        reasons.extend(seal_reasons(repo, seal_rel, seal_bytes, n))

    # Verdict.
    verdict_dir = f"verification/stage-{n}/verdicts"
    verdict_rel = repo.by_sha(verdict_dir, sha, ".json")
    if verdict_rel is None:
        reasons.append(f"no verdict {verdict_dir}/{sha}.json on {ref}")
    else:
        verdict, err = repo.json(verdict_rel)
        if err:
            reasons.append(err)
        else:
            reasons.extend(verdict_reasons(verdict, verdict_rel, sha, n, seal_sha))
        if seal_bytes is not None:
            seal_commit = repo.first_added(seal_rel)
            verdict_commit = repo.first_added(verdict_rel)
            if not seal_commit or not verdict_commit or seal_commit == verdict_commit \
                    or not gitutil.is_ancestor(repo_path, seal_commit, verdict_commit):
                reasons.append(f"{seal_rel} was not committed before {verdict_rel}")

    # Planted faults.
    faults_rel = f"verification/stage-{n}/faults.json"
    faults, err = repo.json(faults_rel)
    if err:
        reasons.append(err)
    else:
        caught = [f for f in faults if isinstance(f, dict) and isinstance(f.get("caught_by"), list)
                  and f["caught_by"]] if isinstance(faults, list) else []
        if len(caught) < MIN_FAULTS:
            reasons.append(f"{faults_rel} records {len(caught)} caught faults; "
                           f"at least {MIN_FAULTS} are required")

    # Auditor review.
    review_dir = f"audit/stage-{n}/review"
    review_rel = repo.by_sha(review_dir, sha, ".md")
    if review_rel is None:
        reasons.append(f"no auditor review {review_dir}/{sha}.md on {ref}")
    else:
        lines = (repo.read(review_rel) or b"").decode(errors="replace").splitlines()
        first_line = next((ln.strip() for ln in lines if ln.strip()), "")
        if (first_line.split() or [""])[0].strip(":.") != "PASS":
            reasons.append(f"{review_rel} does not start with PASS")

    # UI probe, when the stage has a UI.
    entry = runconf.stage(conf, n) or {}
    if entry.get("ui") is True:
        ui_dir = f"audit/stage-{n}/ui"
        ui_rel = repo.by_sha(ui_dir, sha, ".json")
        if ui_rel is None:
            reasons.append(f"stage {n} has a UI but {ui_dir}/{sha}.json is missing on {ref}")
        else:
            result, err = repo.json(ui_rel)
            if err:
                reasons.append(err)
            else:
                reasons.extend(ui_reasons(result, ui_rel))
    return reasons


def seal_reasons(repo: Repo, rel: str, data: bytes, n: int) -> list[str]:
    try:
        seal = json.loads(data)
    except ValueError:
        return [f"{rel} is not valid JSON"]
    if not isinstance(seal, dict):
        return [f"{rel} is not a JSON object"]
    reasons = []
    if seal.get("stage") != n:
        reasons.append(f"{rel} is for stage {seal.get('stage')!r}, not {n}")
    files = seal.get("files")
    if not isinstance(files, list) or not files:
        return reasons + [f"{rel} lists no files"]
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            reasons.append(f"{rel} has an entry without a path")
            continue
        path = entry["path"].strip().removeprefix("./").lstrip("/")
        content = repo.read(path)
        if content is None:
            reasons.append(f"sealed file {path} is missing")
        elif hashlib.sha256(content).hexdigest() != str(entry.get("sha256", "")).lower():
            reasons.append(f"sealed file {path} does not match its SHA-256 in {rel}")
    return reasons


def verdict_reasons(v, rel: str, sha: str, n: int, seal_sha: str | None) -> list[str]:
    if not isinstance(v, dict):
        return [f"{rel} is not a JSON object"]
    reasons = []
    if v.get("verdict") != "PASS":
        reasons.append(f"{rel} verdict is {v.get('verdict')!r}, not PASS")
    if str(v.get("sha", "")).lower() != sha:
        reasons.append(f"{rel} is for sha {v.get('sha')!r}, not {sha}")
    if v.get("stage") != n:
        reasons.append(f"{rel} is for stage {v.get('stage')!r}, not {n}")
    if v.get("isolated") is not True:
        reasons.append(f"{rel} was not run in isolated mode (isolated is not true)")
    harness = v.get("harness")
    if harness is not None:
        if not isinstance(harness, dict) or harness.get("claimed_stage") != n:
            claimed = harness.get("claimed_stage") if isinstance(harness, dict) else harness
            reasons.append(f"{rel} harness.claimed_stage is {claimed!r}, not {n}")
    regressions = v.get("regression_stages")
    covered = set(regressions) if isinstance(regressions, list) else set()
    missing = [k for k in range(1, n) if k not in covered]
    if missing:
        reasons.append(f"{rel} regression_stages misses {missing}")
    checks = v.get("checks")
    passed = checks.get("passed") if isinstance(checks, dict) else None
    failed = checks.get("failed") if isinstance(checks, dict) else None
    if not runconf.is_int(passed) or passed <= 0:
        reasons.append(f"{rel} checks.passed must be an integer > 0 (got {passed!r})")
    if not runconf.is_int(failed) or failed != 0:
        reasons.append(f"{rel} checks.failed must be 0 (got {failed!r})")
    if seal_sha is not None and str(v.get("suite_seal_sha256", "")).lower() != seal_sha:
        reasons.append(f"{rel} suite_seal_sha256 does not match the seal on main")
    return reasons


def ui_reasons(result, rel: str) -> list[str]:
    if not isinstance(result, dict):
        return [f"{rel} is not a JSON object"]
    failures = result.get("failures")
    count = len(failures) if isinstance(failures, list) else failures
    if not runconf.is_int(count):
        return [f"{rel} has no failure count"]
    reasons = []
    if count != 0:
        reasons.append(f"{rel} reports {count} UI failures")
    scenarios = result.get("scenarios")
    if isinstance(scenarios, list):
        if not scenarios:
            reasons.append(f"{rel} ran no scenarios")
        failed = [s.get("name", "?") for s in scenarios if isinstance(s, dict) and s.get("passed") is False]
        if failed and count == 0:
            reasons.append(f"{rel} scenarios failed: {', '.join(map(str, failed))}")
    return reasons
