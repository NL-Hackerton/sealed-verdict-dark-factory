"""Tests for the tool-call guard (factory/guard)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[1]
GUARD = KIT / "factory" / "guard"
sys.path.insert(0, str(GUARD))

import policy  # noqa: E402

GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@factory.local",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@factory.local",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


def git(*args: str, cwd: Path) -> str:
    env = {**os.environ, **GIT_ENV}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout


def commit_all(repo: Path, message: str) -> None:
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", message, cwd=repo)
    git("push", "-q", "origin", "HEAD:main", cwd=repo)


class Run:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.run = self.root / "runs" / "r1"
        self.input = self.run / "input"
        self.hub = self.run / "hub.git"
        self.home = self.root / "home"
        (self.input / "held").mkdir(parents=True)
        (self.input / "spec-1.md").write_text("stage one text\n")
        (self.input / "spec-2.md").write_text("stage two text\n")
        (self.input / "notes.txt").write_text("shared notes\n")
        (self.input / "held" / "hidden_test.py").write_text("assert True\n")
        (self.home / ".config" / "dark-factory").mkdir(parents=True)
        (self.home / ".config" / "dark-factory" / "api.key").write_text("not-a-real-key\n")
        (self.run / "seat").mkdir()
        git("init", "-q", "--bare", "-b", "main", str(self.hub), cwd=self.root)
        self.lead = self.clone("lead")
        (self.lead / "plan").mkdir()
        self.write_conf(open_stage=1)
        (self.lead / "stage-1").mkdir()
        (self.lead / "stage-1" / "app.py").write_text("print('service')\n")
        (self.lead / "verification" / "stage-1" / "suite").mkdir(parents=True)
        (self.lead / "verification" / "stage-1" / "suite" / "test_a.py").write_text("x = 1\n")
        commit_all(self.lead, "init")
        self.verifier = self.clone("verifier")
        self.builder = self.clone("builder")

    def clone(self, seat: str) -> Path:
        dest = self.run / "seat" / seat
        git("clone", "-q", str(self.hub), str(dest), cwd=self.root)
        return dest

    def conf(self, open_stage: int = 1, **changes) -> dict:
        conf = {
            "run_id": "r1",
            "stages": [
                {"n": 1, "spec": str(self.input / "spec-1.md"), "folder": "stage-1"},
                {"n": 2, "spec": str(self.input / "spec-2.md"), "folder": "stage-2"},
            ],
            "open_stage": open_stage,
            "held_paths": [str(self.input / "held") + "/**"],
            "check_cmd": None,
            "service": {"port_env": "PORT", "port": 8080, "health": None},
        }
        return {**conf, **changes}

    def write_conf(self, open_stage: int, repo: Path | None = None) -> None:
        ((repo or self.lead) / "plan" / "run.json").write_text(json.dumps(self.conf(open_stage)))

    def push_conf(self, conf) -> None:
        git("pull", "-q", "--rebase", "origin", "main", cwd=self.lead)
        text = conf if isinstance(conf, str) else json.dumps(conf)
        (self.lead / "plan" / "run.json").write_text(text)
        commit_all(self.lead, "run.json")

    def env(self, seat: str) -> dict:
        return {"FACTORY_SEAT": seat, "FACTORY_RUN_DIR": str(self.run), "HOME": str(self.home),
                "PATH": os.environ.get("PATH", "")}

    def decide(self, seat: str, tool: str, tool_input: dict, cwd: Path | None = None):
        cwd = cwd or (self.run / "seat" / seat)
        return policy.decide(tool, tool_input, str(cwd), env=self.env(seat), seat=seat)

    def bash(self, seat: str, command: str, cwd: Path | None = None) -> str:
        return self.decide(seat, "Bash", {"command": command}, cwd)[0]

    def seal(self) -> None:
        seal = self.verifier / "verification" / "stage-1" / "seal"
        seal.write_text(json.dumps({"stage": 1, "files": [], "sealed_at": "2026-01-01T00:00:00Z"}))
        git("pull", "-q", "--rebase", "origin", "main", cwd=self.verifier)
        commit_all(self.verifier, "seal")


@pytest.fixture()
def run(tmp_path: Path) -> Run:
    return Run(tmp_path)


# ------------------------------------------------------------------ spec


def test_open_spec_readable_later_spec_denied(run: Run):
    assert run.decide("builder", "Read", {"file_path": str(run.input / "spec-1.md")})[0] == "allow"
    decision, reason = run.decide("builder", "Read", {"file_path": str(run.input / "spec-2.md")})
    assert decision == "deny" and "[spec]" in reason
    assert run.decide("lead", "Read", {"file_path": str(run.input / "spec-2.md")})[0] == "deny"


def test_spec_rule_in_shell_matches_paths_not_words(run: Run):
    i = run.input
    assert run.bash("builder", f"cat {i}/spec-1.md") == "allow"
    assert run.bash("builder", f"cat {i}/spec-2.md") == "deny"
    assert run.bash("builder", f"head -n 3 < {i}/spec-2.md") == "deny"
    assert run.bash("builder", f"cat {i}/*") == "deny"
    assert run.bash("builder", f"grep -rn word {i}") == "deny"
    assert run.bash("builder", f"ls {i}") == "allow"
    assert run.bash("builder", f"grep spec-2.md {i}/notes.txt") == "allow"
    assert run.bash("builder", "echo spec-2.md") == "allow"
    assert run.bash("builder", f"cd {i} && cat spec-2.md") == "deny"
    assert run.bash("builder", f"X=$(cat {i}/spec-2.md); echo ok") == "deny"


def test_spec_rule_for_search_tools(run: Run):
    i = str(run.input)
    assert run.decide("builder", "Grep", {"pattern": "x", "path": i})[0] == "deny"
    assert run.decide("builder", "Grep", {"pattern": "x", "path": i, "glob": "spec-1.md"})[0] == "allow"
    assert run.decide("builder", "Glob", {"pattern": "*.md", "path": i})[0] == "deny"
    assert run.decide("builder", "Glob", {"pattern": "*.txt", "path": i})[0] == "allow"


def test_spec_opens_when_hub_advances_open_stage(run: Run):
    spec2 = {"file_path": str(run.input / "spec-2.md")}
    # A local, unpushed edit does not open the stage: hub main is authoritative.
    run.write_conf(open_stage=2, repo=run.builder)
    assert run.decide("builder", "Read", spec2)[0] == "deny"
    run.write_conf(open_stage=2)
    commit_all(run.lead, "open stage 2")
    assert run.decide("builder", "Read", spec2)[0] == "allow"


# ------------------------------------------------------------------ held


def test_held_paths(run: Run):
    held = run.input / "held" / "hidden_test.py"
    assert run.decide("auditor", "Read", {"file_path": str(held)})[0] == "deny"
    assert run.decide("auditor", "Read", {"file_path": str(run.input / "notes.txt")})[0] == "allow"
    assert run.bash("auditor", f"cp -r {run.input}/held /tmp/copy") == "deny"
    assert run.bash("auditor", f"python3 -c \"print(open('{held}').read())\"") == "deny"
    assert run.bash("auditor", f"cat {run.input}/notes.txt") == "allow"
    assert run.decide("auditor", "Edit", {"file_path": str(held), "old_string": "a",
                                          "new_string": "b"})[0] == "deny"


# ------------------------------------------------------------------ verifier blind


def test_verifier_blind_reads(run: Run):
    app = run.verifier / "stage-1" / "app.py"
    decision, reason = run.decide("verifier", "Read", {"file_path": str(app)})
    assert decision == "deny" and "[blind]" in reason
    assert run.decide("builder", "Read", {"file_path": str(run.builder / "stage-1" / "app.py")})[0] == "allow"
    # Other seats' clones and the clone's own verification tree.
    assert run.decide("verifier", "Read", {"file_path": str(run.builder / "stage-1" / "app.py")})[0] == "deny"
    suite = run.verifier / "verification" / "stage-1" / "suite" / "test_a.py"
    assert run.decide("verifier", "Read", {"file_path": str(suite)})[0] == "allow"
    assert run.decide("verifier", "Write", {"file_path": str(suite), "content": "x"})[0] == "allow"


@pytest.mark.parametrize("command", [
    "ls stage-1",
    "cat stage-1/app.py",
    "cd stage-1 && ls",
    "python3 stage-1/app.py",
    "docker build -t svc stage-1",
    "grep -rn service .",
    "rg service",
    "find . -name '*.py'",
    "pytest",
    "tar czf /tmp/x.tgz .",
    "git show HEAD:stage-1/app.py",
    "git log -p",
    "git diff HEAD~1",
    "git show HEAD",
    "git grep service",
    "git diff HEAD -- stage-1",
    "python3 - <<EOF\nprint(open('stage-1/app.py').read())\nEOF",
    "bash -c 'cat stage-1/app.py'",
])
def test_verifier_blind_shell_denied(run: Run, command: str):
    assert run.bash("verifier", command) == "deny", command


@pytest.mark.parametrize("command", [
    "ls",
    "ls -la verification",
    "cat verification/stage-1/suite/test_a.py",
    "grep -n stage-1 plan/run.json",
    "git commit -m 'notes about stage-1/app.py'",
    "echo stage-1/app.py",
    "git log --oneline",
    "git status",
    "git diff HEAD~1 -- verification",
    "git diff --stat HEAD~1",
    "git diff HEAD -- . ':!stage-1'",
    "git show HEAD:plan/run.json",
    "pytest verification/stage-1/suite",
    "grep -rn x verification",
    "cat > notes.md <<EOF\nstage-1/app.py is not opened here\nEOF",
    "git pull --rebase origin main",
])
def test_verifier_blind_shell_allowed(run: Run, command: str):
    assert run.bash("verifier", command) == "allow", command


def test_verifier_blind_search_tools_and_cwd(run: Run):
    v = run.verifier
    assert run.decide("verifier", "Glob", {"pattern": "**/*.py", "path": str(v)})[0] == "deny"
    assert run.decide("verifier", "Glob", {"pattern": "verification/**", "path": str(v)})[0] == "allow"
    assert run.decide("verifier", "Grep", {"pattern": "x", "path": str(v)})[0] == "deny"
    assert run.decide("verifier", "Grep", {"pattern": "x", "path": str(v / "verification")})[0] == "allow"
    assert run.bash("verifier", "ls", cwd=v / "stage-1") == "deny"
    assert run.bash("verifier", f"cd {v} && ls", cwd=v / "stage-1") == "allow"


def test_verifier_blind_hub_and_fresh_clone(run: Run):
    assert run.bash("verifier", f"git -C {run.hub} show main:stage-1/app.py") == "deny"
    assert run.bash("verifier", f"git -C {run.hub} log -p main") == "deny"
    assert run.bash("verifier", f"git -C {run.hub} log --oneline main") == "allow"
    fresh = run.root / "fresh"
    git("clone", "-q", str(run.hub), str(fresh), cwd=run.root)
    assert run.decide("verifier", "Read", {"file_path": str(fresh / "stage-1" / "app.py")},
                      cwd=run.verifier)[0] == "deny"
    assert run.bash("verifier", f"cat {fresh}/stage-1/app.py") == "deny"


def test_verifier_sees_stage_after_seal(run: Run):
    app = {"file_path": str(run.verifier / "stage-1" / "app.py")}
    assert run.decide("verifier", "Read", app)[0] == "deny"
    run.seal()
    assert run.decide("verifier", "Read", app)[0] == "allow"
    assert run.bash("verifier", "git log -p") == "allow"


# ------------------------------------------------------------------ secrets


@pytest.mark.parametrize("command", [
    "env",
    "printenv",
    "printenv PATH",
    "env | sort",
    "export -p",
    "declare -x",
    "set",
    "echo $ANTHROPIC_API_KEY",
    "echo \"${GITHUB_TOKEN}\"",
    "cat ~/.config/dark-factory/api.key",
    "base64 < ~/.config/dark-factory/api.key",
    "ls ~/.config/dark-factory",
    "grep -r key ~",
    "security find-generic-password -s svc -w",
    "python3 -c 'import os; print(os.environ)'",
    "node -e 'console.log(process.env)'",
    "ps eww",
    "cat /proc/self/environ",
    "echo $(printenv)",
    "bash -c env",
    "gh auth token",
    "git credential fill",
])
def test_secret_commands_denied(run: Run, command: str):
    assert run.bash("builder", command) == "deny", command


@pytest.mark.parametrize("command", [
    "env FOO=1 python3 -c 'print(1)'",
    "env -i PATH=/bin ls",
    "export FOO=1",
    "set -euo pipefail",
    "echo $HOME",
    "python3 -c 'import os; print(os.environ.get(\"PORT\"))'",
    "ps aux",
    "cat README.md # env printenv",
    "curl -s -H \"Authorization: Bearer $API_TOKEN\" http://127.0.0.1:8080/",
])
def test_secret_lookalikes_allowed(run: Run, command: str):
    assert run.bash("builder", command) == "allow", command


@pytest.mark.parametrize("command", [
    'grep -rn "def main" --include=*.py factory/',
    'grep -rn "run.json\\|held" factory/guard/policy.py factory/ownership/pre_receive.py factory/lib/*.py',
    "ls factory/lib/*.py",
    "rg -n held --glob '*.py' factory",
    "cat .env.example",
])
def test_wildcards_that_do_not_name_credentials_allowed(run: Run, command: str):
    # Run from the kit itself (a real tree under a home directory) and from a seat clone.
    assert run.bash("lead", command, cwd=KIT) == "allow", command
    lib = run.lead / "factory" / "lib"
    lib.mkdir(parents=True, exist_ok=True)
    (lib / "a.py").write_text("x = 1\n")
    (run.lead / ".env.example").write_text("PORT=8080\n")
    assert run.bash("lead", command) == "allow", command


def test_glob_tool_over_source_tree_allowed(run: Run):
    assert run.decide("lead", "Glob", {"pattern": "**/*.py", "path": str(KIT)})[0] == "allow"
    assert run.decide("lead", "Grep", {"pattern": "x", "path": str(KIT / "factory"),
                                       "glob": "*.py"})[0] == "allow"


@pytest.mark.parametrize("command", [
    "cat ~/.config/dark-factory/*.key",
    "grep -r token ~/.ssh",
    "cat ~/.ssh/config",
    "cat .env",
    "cat stage-1/.env.local",
    "cat *.pem",
    "openssl x509 -in certs/server.pem -text",
    "cat id_rsa",
])
def test_credential_names_denied(run: Run, command: str):
    decision, reason = run.decide("builder", "Bash", {"command": command})
    assert decision == "deny" and "[secret]" in reason, (command, reason)


def test_secret_file_read_tool(run: Run):
    key = run.home / ".config" / "dark-factory" / "api.key"
    assert run.decide("builder", "Read", {"file_path": str(key)})[0] == "deny"
    assert run.decide("builder", "Read", {"file_path": "~/.config/dark-factory/api.key"})[0] == "deny"


# ------------------------------------------------------------------ history


@pytest.mark.parametrize("command", [
    "git push --force origin main",
    "git push -f",
    "git push -fu origin main",
    "git push --force-with-lease",
    "git push origin +main",
    "git push origin +HEAD:main",
    "git push origin :main",
    "git push --delete origin main",
    "git push --mirror origin",
    "git filter-branch --tree-filter 'true' HEAD",
    "git branch -f main HEAD~1",
    "git update-ref refs/heads/main HEAD~1",
])
def test_history_rewrite_denied(run: Run, command: str):
    assert run.bash("builder", command) == "deny", command


@pytest.mark.parametrize("command", [
    "git push origin main",
    "git push",
    "git push --force origin topic",
    "git reset --hard origin/main",
    "git commit --amend --no-edit",
])
def test_history_normal_git_allowed(run: Run, command: str):
    assert run.bash("builder", command) == "allow", command


# ------------------------------------------------------------------ adapters


def run_script(args: list[str], payload: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(args, input=payload, capture_output=True, text=True,
                          env={**os.environ, **env})


def test_claude_hook_protocol(run: Run):
    hook = [sys.executable, str(GUARD / "claude_hook.py")]
    env = run.env("verifier")
    event = {"session_id": "s", "hook_event_name": "PreToolUse", "cwd": str(run.verifier),
             "tool_name": "Read", "tool_input": {"file_path": str(run.verifier / "stage-1" / "app.py")}}
    proc = run_script(hook, json.dumps(event), env)
    assert proc.returncode == 0
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "deny"
    assert "[blind]" in out["permissionDecisionReason"]

    event["tool_input"] = {"file_path": str(run.verifier / "plan" / "run.json")}
    proc = run_script(hook, json.dumps(event), env)
    assert proc.returncode == 0 and proc.stdout.strip() == ""

    event = {**event, "tool_name": "Bash", "tool_input": {"command": "printenv"}}
    proc = run_script(hook, json.dumps(event), env)
    assert json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"

    proc = run_script(hook, "not json", env)
    assert proc.returncode == 2 and proc.stdout == ""
    assert "factory guard error" in proc.stderr


def test_claude_hook_fails_closed_when_policy_cannot_load(run: Run, tmp_path: Path):
    lonely = tmp_path / "lonely"
    lonely.mkdir()
    shutil.copy(GUARD / "claude_hook.py", lonely / "claude_hook.py")  # no policy.py beside it
    event = {"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}, "cwd": str(tmp_path)}
    proc = run_script([sys.executable, str(lonely / "claude_hook.py")], json.dumps(event),
                      run.env("lead"))
    assert proc.returncode == 2
    assert "ModuleNotFoundError" in proc.stderr


def test_policy_json_cli_accepts_opencode_names(run: Run):
    cli = [sys.executable, str(GUARD / "policy.py"), "--json"]
    env = run.env("builder")
    req = {"tool": "read", "input": {"filePath": str(run.input / "spec-2.md")}, "cwd": str(run.builder)}
    out = json.loads(run_script(cli, json.dumps(req), env).stdout)
    assert out["decision"] == "deny" and "[spec]" in out["reason"]
    req = {"tool": "bash", "input": {"command": "ls"}, "cwd": str(run.builder)}
    assert json.loads(run_script(cli, json.dumps(req), env).stdout)["decision"] == "allow"
    req = {"tool": "grep", "input": {"pattern": "x", "path": str(run.input), "include": "*.md"},
           "cwd": str(run.builder)}
    assert json.loads(run_script(cli, json.dumps(req), env).stdout)["decision"] == "deny"


# ------------------------------------------------------------------ run.json validation


def test_runconf_validate(run: Run):
    from lib import runconf

    good = run.conf()
    assert runconf.validate(good, str(run.run)) == []

    def bad(fragment: str, **changes):
        reasons = runconf.validate({**good, **changes}, str(run.run))
        assert any(fragment in r for r in reasons), reasons

    stage2 = {"n": 2, "spec": str(run.input / "spec-2.md"), "folder": "stage-2"}
    bad("held_paths must be a list", held_paths=str(run.input / "held") + "/**")
    bad("must be an absolute path", held_paths=["held/**"])
    bad("whole file system", held_paths=["/**/test_*.py"])
    bad("whole file system", held_paths=["/"])
    bad("seats' clones", held_paths=[str(run.run) + "/**"])
    bad("seats' clones", held_paths=[str(run.run / "result") + "/tests/**"])
    bad("must not contain wildcards", stages=[{**stage2, "spec": str(run.input / "spec-2*")}])
    bad("not an existing file", stages=[{**stage2, "spec": str(run.input / "nope.md")}])
    bad("absolute file path", stages=[{**stage2, "spec": "input/spec-2.md"}])
    bad("folder must be", stages=[{**stage2, "folder": "service"}])
    bad("folder must be", stages=[{**stage2, "folder": "stage-3"}])
    bad("ui must be", stages=[{**stage2, "ui": "yes"}])
    bad("open_stage", open_stage="1")
    bad("open_stage", open_stage=0)
    bad("stages must be", stages=[])
    bad("service must be", service="8080")
    assert runconf.validate({**good, "stages": [{**stage2, "ui": True}]}, str(run.run)) == []
    assert runconf.load(b"{not json", None)[1]


def test_invalid_run_json_locks_down_but_lead_can_recover(run: Run):
    run.push_conf(run.conf(held_paths=str(run.input / "held") + "/**"))
    decision, reason = run.decide("builder", "Bash", {"command": "ls"})
    assert decision == "deny" and "[config]" in reason and "held_paths" in reason
    assert run.decide("verifier", "Read", {"file_path": str(run.verifier / "plan" / "run.json")})[0] == "deny"
    lead_json = str(run.lead / "plan" / "run.json")
    assert run.decide("lead", "Read", {"file_path": lead_json})[0] == "allow"
    assert run.decide("lead", "Write", {"file_path": lead_json, "content": "{}"})[0] == "allow"
    assert run.decide("lead", "Edit", {"file_path": lead_json, "old_string": "a",
                                       "new_string": "b"})[0] == "allow"
    for command in ("git add plan/run.json && git commit -m fix && git push origin HEAD:main",
                    "cat plan/run.json", "jq .held_paths plan/run.json",
                    "python3 -m json.tool plan/run.json > /dev/null", "git log --oneline"):
        assert run.bash("lead", command) == "allow", command
    for command in ("cat stage-1/app.py", "python3 x.py", "cat plan/run.json > /tmp/copy"):
        assert run.bash("lead", command) == "deny", command
    assert run.decide("lead", "Read", {"file_path": str(run.lead / "stage-1" / "app.py")})[0] == "deny"
    run.push_conf(run.conf())
    assert run.bash("builder", "ls") == "allow"


def test_local_invalid_run_json_before_hub_has_one(tmp_path: Path):
    # A run whose hub has no run.json yet: the clone's copy is validated.
    run = Run(tmp_path)
    git("rm", "-q", "plan/run.json", cwd=run.lead)
    commit_all(run.lead, "drop")
    (run.lead / "plan").mkdir(exist_ok=True)
    (run.lead / "plan" / "run.json").write_text('{"open_stage": "one"}')
    assert run.bash("lead", "ls") == "allow"  # recovery commands stay open to the lead
    assert run.decide("lead", "Glob", {"pattern": "*"})[0] == "deny"


# ------------------------------------------------------------------ builder blindness


@pytest.mark.parametrize("command", [
    "cat verification/stage-1/suite/test_a.py",
    "ls verification",
    "pytest",
    "python3 -m pytest",
    "pytest verification/stage-1/suite",
    "grep -rn x .",
    "find . -name '*.py'",
    "git show HEAD:verification/stage-1/suite/test_a.py",
    "git diff",
    "git log -p",
    "cd verification && ls",
])
def test_builder_blind_to_verification(run: Run, command: str):
    decision, reason = run.decide("builder", "Bash", {"command": command})
    assert decision == "deny" and "verification" in reason, (command, reason)


@pytest.mark.parametrize("command", [
    "pytest stage-1",
    "grep -rn x stage-1",
    "git diff -- stage-1",
    "git diff -- . ':!verification'",
    "git log --oneline",
    "git pull --rebase origin main",
    "git add -A && git commit -m work",
    "ls",
])
def test_builder_allowed_outside_verification(run: Run, command: str):
    assert run.bash("builder", command) == "allow", command


def test_builder_blind_tools(run: Run):
    b = run.builder
    suite = b / "verification" / "stage-1" / "suite" / "test_a.py"
    assert run.decide("builder", "Read", {"file_path": str(suite)})[0] == "deny"
    assert run.decide("builder", "Glob", {"pattern": "**/*.py", "path": str(b)})[0] == "deny"
    assert run.decide("builder", "Glob", {"pattern": "stage-1/**", "path": str(b)})[0] == "allow"
    assert run.decide("builder", "Grep", {"pattern": "x", "path": str(b)})[0] == "deny"
    assert run.decide("builder", "Grep", {"pattern": "x", "path": str(b / "stage-1")})[0] == "allow"
    # Other seats may read the suite.
    assert run.decide("auditor", "Read", {"file_path": str(suite)})[0] == "allow"
    assert run.decide("verifier", "Read", {"file_path": str(suite)})[0] == "allow"


# ------------------------------------------------------------------ shipped checks


def test_builder_may_not_run_shipped_checks_module(run: Run):
    run.push_conf(run.conf(check_cmd="python3 -m harness check --stage {stage} --repo {repo}"))
    for command in ("python3 -m harness check --stage 1 --repo .",
                    "python -m harness.cli run",
                    "bash -c 'python3 -m harness check'"):
        decision, reason = run.decide("builder", "Bash", {"command": command})
        assert decision == "deny" and "[check]" in reason, command
    assert run.bash("builder", "python3 -m pytest stage-1") == "allow"
    assert run.bash("verifier", "python3 -m harness check --stage 1 --repo .") == "allow"
    assert run.bash("auditor", "python3 -m harness check --stage 1 --repo .") == "allow"


def test_builder_may_not_run_shipped_checks_script(run: Run):
    checks = run.input / "checks"
    checks.mkdir()
    (checks / "run_checks.sh").write_text("#!/bin/sh\n")
    run.push_conf(run.conf(check_cmd=f"{checks}/run_checks.sh --stage {{stage}} {{repo}}"))
    for command in (f"{checks}/run_checks.sh --stage 1 .", f"bash {checks}/run_checks.sh",
                    f"cd {checks} && sh ./run_checks.sh"):
        assert run.bash("builder", command) == "deny", command
    assert run.bash("builder", "sh ./build.sh") == "allow"
    assert run.bash("auditor", f"{checks}/run_checks.sh --stage 1 .") == "allow"


# ------------------------------------------------------------------ set and unknown tools


@pytest.mark.parametrize("command, expected", [
    ("set -x", "allow"), ("set -e", "allow"), ("set +x", "allow"), ("set -o pipefail", "allow"),
    ("set", "deny"), ("declare -p", "deny"), ("export -p", "deny"), ("typeset", "deny"),
])
def test_set_options_versus_dumps(run: Run, command: str, expected: str):
    assert run.bash("lead", command) == expected, command


def test_unknown_tools_get_path_and_command_rules(run: Run):
    spec2 = str(run.input / "spec-2.md")
    assert run.decide("builder", "mcp__fs__read_file", {"path": spec2})[0] == "deny"
    assert run.decide("builder", "mcp__fs__read_many", {"paths": [str(run.input / "notes.txt"), spec2]})[0] == "deny"
    assert run.decide("builder", "mcp__shell__run", {"command": "printenv"})[0] == "deny"
    assert run.decide("builder", "mcp__fs__read_file", {"path": str(run.input / "notes.txt")})[0] == "allow"
    assert run.decide("builder", "WebFetch", {"url": "https://example.com", "prompt": "x"})[0] == "allow"
    assert run.decide("verifier", "mcp__fs__read_file",
                      {"path": str(run.verifier / "stage-1" / "app.py")})[0] == "deny"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_opencode_plugin_blocks_through_policy(run: Run, tmp_path: Path):
    plugin = tmp_path / "plugin" / "opencode-guard.js"
    plugin.parent.mkdir()
    shutil.copy(GUARD / "opencode-guard.js", plugin)  # installed as a copy, like make-seat.sh
    script = f"""
const mod = await import({json.dumps(plugin.as_uri())});
const hooks = await mod.FactoryGuard({{ directory: {json.dumps(str(run.verifier))} }});
const before = hooks["tool.execute.before"];
const results = [];
for (const args of [{{ filePath: {json.dumps(str(run.verifier / "stage-1" / "app.py"))} }},
                    {{ filePath: {json.dumps(str(run.verifier / "plan" / "run.json"))} }}]) {{
  try {{ await before({{ tool: "read", sessionID: "s", callID: "c" }}, {{ args }}); results.push("allow") }}
  catch (e) {{ results.push("deny:" + e.message) }}
}}
console.log(JSON.stringify(results));
"""
    env = {**run.env("verifier"), "FACTORY_GUARD_POLICY": str(GUARD / "policy.py")}
    proc = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True,
                          text=True, env={**os.environ, **env})
    assert proc.returncode == 0, proc.stderr
    first, second = json.loads(proc.stdout)
    assert first.startswith("deny:") and "[blind]" in first
    assert second == "allow"
