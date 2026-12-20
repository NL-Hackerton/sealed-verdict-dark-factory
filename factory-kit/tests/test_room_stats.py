"""room-stats on a temporary room export and a temporary git repository."""
import json
import pathlib
import subprocess
import sys

KIT = pathlib.Path(__file__).resolve().parent.parent
TOOL = KIT / "factory" / "bin" / "room-stats"
sys.path.insert(0, str(KIT / "factory"))

from checks import room_stats  # noqa: E402


def git(repo: pathlib.Path, *args: str, email: str = "operator@example.test") -> None:
    env = {"GIT_AUTHOR_NAME": email, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": email,
           "GIT_COMMITTER_EMAIL": email, "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
           "HOME": str(repo), "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def commit(repo: pathlib.Path, email: str, name: str, lines: int) -> None:
    (repo / name).write_text("".join(f"line {i}\n" for i in range(lines)))
    git(repo, "add", name, email=email)
    git(repo, "commit", "-q", "-m", f"add {name}", email=email)


def make_repo(tmp_path, builder_commits: int) -> pathlib.Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "operator@example.test", "README.md", 2)
    for i in range(builder_commits):
        commit(repo, "builder@example.test", f"b{i}.txt", 3)
    commit(repo, "factory+verifier@example.test", "v.txt", 5)
    commit(repo, "auditor@example.test", "a.txt", 1)
    return repo


MESSAGES = [
    {"senderName": "Operator", "senderType": "user", "messageType": "text",
     "content": "HANDOFF part 1/1", "insertedAt": "2026-12-07T10:00:00Z"},
    {"senderHandle": "owner/lead", "senderType": "agent", "messageType": "text",
     "insertedAt": "2026-12-07T10:00:05Z"},
    {"senderHandle": "owner/lead", "senderType": "agent", "messageType": "tool_call",
     "insertedAt": "2026-12-07T10:00:06Z"},
    {"sender": {"handle": "owner/builder", "type": "agent"}, "type": "tool-call",
     "timestamp": 1796637700},
    {"senderName": "builder", "messageType": "tool_result", "createdAt": "2026-12-07T10:05:00Z"},
    {"senderName": "builder", "messageType": "text", "createdAt": "2026-12-07T10:06:00Z"},
    {"senderName": "verifier", "messageType": "thought", "insertedAt": "2026-12-07T10:30:00Z"},
    {"senderName": "auditor", "messageType": "text", "insertedAt": "2026-12-07T11:15:00Z"},
]


def run(*args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True,
                          text=True, check=False)


def test_json_statistics(tmp_path):
    repo = make_repo(tmp_path, builder_commits=2)
    room = tmp_path / "room.json"
    room.write_text(json.dumps({"messages": MESSAGES}))
    proc = run("--room", room, "--repo", repo, "--json")
    assert proc.returncode == 0, proc.stderr
    stats = json.loads(proc.stdout)
    seats = stats["seats"]
    assert (seats["lead"]["texts"], seats["lead"]["tool_calls"]) == (1, 1)
    assert (seats["builder"]["tool_calls"], seats["builder"]["texts"], seats["builder"]["events"]) == (1, 1, 3)
    assert seats["verifier"]["kinds"] == {"thought": 1}
    assert seats["builder"]["commits"] == 2 and seats["builder"]["lines_added"] == 6
    assert seats["verifier"]["commits"] == 1 and seats["verifier"]["lines_added"] == 5
    assert seats["builder"]["commit_share"] == 0.5
    assert stats["other_commit_authors"] == {"operator": 1}
    assert stats["human_text_messages"] == 1
    assert stats["delivery"]["first"] == "2026-12-07T10:00:05Z"
    assert stats["delivery"]["last"] == "2026-12-07T11:15:00Z"
    assert stats["delivery"]["seconds"] == 4495
    assert seats["builder"]["first"] == "2026-12-07T10:01:40Z"   # epoch timestamp parsed
    assert stats["flags"] == []


def test_flags_dominant_seat_and_late_human_message(tmp_path):
    repo = make_repo(tmp_path, builder_commits=5)
    room = tmp_path / "room.json"
    late = {"senderName": "Operator", "senderType": "user", "messageType": "text",
            "insertedAt": "2026-12-07T10:40:00Z"}
    room.write_text(json.dumps(MESSAGES + [late]))      # bare array form
    proc = run("--room", room, "--repo", repo)
    assert proc.returncode == 0, proc.stderr
    assert "FLAG: builder made 71% of the seat commits (limit 60%)" in proc.stdout
    assert "FLAG: 1 human text message(s) after the first: Operator at 2026-12-07T10:40:00Z" in proc.stdout
    assert "delivery: 2026-12-07T10:00:05Z -> 2026-12-07T11:15:00Z (1h14m55s)" in proc.stdout


def test_empty_repo_and_usage_errors(tmp_path):
    repo = tmp_path / "empty"
    repo.mkdir()
    git(repo, "init", "-q")
    room = tmp_path / "room.json"
    room.write_text("[]")
    proc = run("--room", room, "--repo", repo, "--json")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["seat_commits"] == 0
    assert run("--room", tmp_path / "absent.json", "--repo", repo).returncode == 3
    room.write_text('{"not": "messages"}')
    assert run("--room", room, "--repo", repo).returncode == 3
    room.write_text("[]")
    assert run("--room", room, "--repo", tmp_path).returncode == 3   # not a git repository


def test_seat_resolution():
    seats = room_stats.DEFAULT_SEATS
    assert room_stats.seat_for(["owner/builder"], seats) == "builder"
    assert room_stats.seat_for(["Factory Lead"], seats) == "lead"
    assert room_stats.seat_for(["factory+auditor"], seats) == "auditor"
    assert room_stats.seat_for(["leader"], seats) is None
