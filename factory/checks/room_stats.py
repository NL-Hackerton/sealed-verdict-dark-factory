"""Per-seat work distribution from a BAND room export and the result repository's history.

The room export may be a JSON array of messages or an object with a ``messages`` array.
Field names are read tolerantly: sender from ``senderHandle``/``senderName``/``sender`` (string
or object), kind from ``messageType``/``type``/``kind``, time from ``insertedAt``/
``createdAt``/``timestamp`` (ISO-8601 or epoch seconds/milliseconds), sender kind from
``senderType``/``role``. A sender maps to a seat when its handle tail or name is, or contains
as a word, a seat name (``owner/builder``, ``builder``, ``factory-builder``).

Commits are attributed to seats by the local part of the author email (``builder@...``,
``factory+builder@...``). Printed per seat: text messages, tool calls, all events, commits,
lines changed, commit share among seat commits, and first/last message times (the span from
the first to the last seat message is the delivery time). Flags: a seat with more than 60% of
the seat commits, and any human text message after the first.

Exit codes: 0 (statistics printed), 3 usage error.
"""
from __future__ import annotations

import collections
import datetime
import json
import pathlib
import re
import subprocess
import sys

from .cli import Parser, fail_usage

DEFAULT_SEATS = ("lead", "builder", "verifier", "auditor")
COMMIT_SHARE_LIMIT = 0.60
HUMAN_KINDS = {"user", "human", "member", "owner", "person"}
AGENT_KINDS = {"agent", "bot", "assistant", "ai"}


def first(mapping: dict, *keys):
    for key in keys:
        value = mapping.get(key)
        if value not in (None, ""):
            return value
    return None


def parse_time(value) -> datetime.datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and re.fullmatch(r"\d+(\.\d+)?", value)):
        number = float(value)
        if number > 1e12:     # milliseconds
            number /= 1000
        return datetime.datetime.fromtimestamp(number, datetime.timezone.utc)
    try:
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.timezone.utc)


def seat_for(candidates: list[str], seats: tuple[str, ...]) -> str | None:
    for candidate in candidates:
        low = candidate.lower()
        tail = low.rsplit("/", 1)[-1]
        words = set(re.split(r"[^a-z0-9]+", tail))
        for seat in seats:
            if tail == seat or seat in words:
                return seat
    return None


def normalize(message: dict, seats: tuple[str, ...]) -> dict:
    """{'who', 'seat', 'human', 'kind', 'time'} for one raw message."""
    sender = message.get("sender")
    sender = sender if isinstance(sender, dict) else {"name": sender} if sender else {}
    handle = first(message, "senderHandle", "sender_handle", "handle") or first(
        sender, "handle", "username", "login")
    name = first(message, "senderName", "sender_name", "author", "from") or first(
        sender, "name", "displayName", "display_name")
    candidates = [str(v) for v in (handle, name) if v]
    seat = seat_for(candidates, seats)
    sender_kind = str(first(message, "senderType", "sender_type", "role")
                      or first(sender, "type", "kind", "role") or "").lower()
    if sender_kind in HUMAN_KINDS:
        human = True
    elif sender_kind in AGENT_KINDS:
        human = False
    else:
        human = seat is None
    who = seat or (str(handle).rsplit("/", 1)[-1] if handle else str(name or "unknown"))
    kind = str(first(message, "messageType", "message_type", "type", "kind") or "unknown")
    kind = kind.lower().replace("-", "_")
    when = parse_time(first(message, "insertedAt", "inserted_at", "createdAt", "created_at",
                            "timestamp", "time", "ts", "sentAt", "sent_at"))
    return {"who": who, "seat": seat, "human": human, "kind": kind, "time": when}


def load_messages(path: pathlib.Path) -> list[dict]:
    data = json.loads(path.read_text())
    if isinstance(data, dict):
        for key in ("messages", "events", "items", "data"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        raise ValueError("expected a JSON array of messages or an object with 'messages'")
    return [m for m in data if isinstance(m, dict)]


def git_commits(repo: pathlib.Path, rev: str) -> list[dict]:
    """[{'sha', 'email', 'added', 'deleted'}] for every commit reachable from ``rev``."""
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                              check=False)

    probe = git("rev-parse", "--git-dir")
    if probe.returncode != 0:
        raise ValueError(f"not a git repository: {repo}")
    if git("rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}").returncode != 0:
        if rev == "HEAD":
            return []     # a repository without commits yet
        raise ValueError(f"unknown revision: {rev}")
    proc = git("log", "--format=%x1e%H%x1f%ae", "--numstat", rev, "--")
    if proc.returncode != 0:
        raise ValueError(f"git log failed: {proc.stderr.strip()}")
    commits = []
    for block in proc.stdout.split("\x1e")[1:]:
        header, _, body = block.partition("\n")
        sha, _, email = header.partition("\x1f")
        added = deleted = 0
        for line in body.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
                added += int(parts[0])
                deleted += int(parts[1])
        commits.append({"sha": sha, "email": email, "added": added, "deleted": deleted})
    return commits


def iso(value: datetime.datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value else None


def compute(messages: list[dict], commits: list[dict], seats: tuple[str, ...]) -> dict:
    rows: dict[str, dict] = {}

    def row(who: str) -> dict:
        return rows.setdefault(who, {"texts": 0, "tool_calls": 0, "events": 0,
                                     "kinds": collections.Counter(), "commits": 0,
                                     "lines_added": 0, "lines_deleted": 0,
                                     "first": None, "last": None})

    for seat in seats:
        row(seat)
    humans = []
    for raw in messages:
        msg = normalize(raw, seats)
        if msg["human"]:
            if msg["kind"] == "text":
                humans.append(msg)
            continue
        entry = row(msg["who"])
        entry["events"] += 1
        entry["kinds"][msg["kind"]] += 1
        entry["texts"] += msg["kind"] == "text"
        entry["tool_calls"] += msg["kind"] == "tool_call"
        if msg["time"]:
            entry["first"] = min(filter(None, (entry["first"], msg["time"])))
            entry["last"] = max(filter(None, (entry["last"], msg["time"])))
    other_authors: collections.Counter = collections.Counter()
    for commit in commits:
        local = commit["email"].split("@", 1)[0]
        seat = seat_for([local], seats)
        if seat is None:
            other_authors[local or "(no email)"] += 1
            continue
        entry = row(seat)
        entry["commits"] += 1
        entry["lines_added"] += commit["added"]
        entry["lines_deleted"] += commit["deleted"]
    seat_commits = sum(r["commits"] for r in rows.values())
    flags = []
    out_rows = {}
    for who, entry in rows.items():
        share = entry["commits"] / seat_commits if seat_commits else 0.0
        if share > COMMIT_SHARE_LIMIT:
            flags.append(f"{who} made {share:.0%} of the seat commits "
                         f"(limit {COMMIT_SHARE_LIMIT:.0%})")
        out_rows[who] = {**entry, "kinds": dict(entry["kinds"]), "commit_share": round(share, 4),
                         "first": iso(entry["first"]), "last": iso(entry["last"]),
                         "is_seat": who in seats}
    humans.sort(key=lambda m: m["time"] or datetime.datetime.max.replace(tzinfo=datetime.timezone.utc))
    if len(humans) > 1:
        later = ", ".join(f"{m['who']} at {iso(m['time']) or 'unknown time'}" for m in humans[1:])
        flags.append(f"{len(humans) - 1} human text message(s) after the first: {later}")
    firsts = [r["first"] for r in rows.values() if r["first"]]
    lasts = [r["last"] for r in rows.values() if r["last"]]
    start, end = (min(firsts), max(lasts)) if firsts else (None, None)
    return {
        "seats": out_rows,
        "human_text_messages": len(humans),
        "seat_commits": seat_commits,
        "other_commit_authors": dict(other_authors),
        "delivery": {"first": iso(start), "last": iso(end),
                     "seconds": (end - start).total_seconds() if start else None},
        "flags": flags,
    }


def duration(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    seconds = int(seconds)
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m{seconds % 60:02d}s"


def render(stats: dict) -> str:
    lines = [f"{'seat':<14}{'texts':>7}{'tools':>7}{'events':>8}{'commits':>9}{'share':>7}"
             f"{'+lines':>8}{'-lines':>8}  first message          last message"]
    for who, r in sorted(stats["seats"].items(), key=lambda kv: (not kv[1]["is_seat"], kv[0])):
        lines.append(f"{who:<14}{r['texts']:>7}{r['tool_calls']:>7}{r['events']:>8}"
                     f"{r['commits']:>9}{r['commit_share']:>7.0%}{r['lines_added']:>8}"
                     f"{r['lines_deleted']:>8}  {r['first'] or '-':<22} {r['last'] or '-'}")
    delivery = stats["delivery"]
    lines.append(f"human text messages: {stats['human_text_messages']}")
    lines.append(f"delivery: {delivery['first'] or '-'} -> {delivery['last'] or '-'} "
                 f"({duration(delivery['seconds'])})")
    if stats["other_commit_authors"]:
        others = ", ".join(f"{k} {v}" for k, v in sorted(stats["other_commit_authors"].items()))
        lines.append(f"commits by non-seat authors: {others}")
    lines.extend(f"FLAG: {flag}" for flag in stats["flags"])
    if not stats["flags"]:
        lines.append("flags: none")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = Parser(prog="room-stats",
                    description="Per-seat messages, tool calls, commits and delivery time from a "
                                "room export and the result repository. Exit 0, 3 usage error.")
    parser.add_argument("--room", required=True, type=pathlib.Path, help="room export JSON")
    parser.add_argument("--repo", required=True, type=pathlib.Path, help="result git repository")
    parser.add_argument("--rev", default="HEAD", help="revision whose history counts (default HEAD)")
    parser.add_argument("--seats", default=",".join(DEFAULT_SEATS),
                        help=f"comma-separated seat names (default {','.join(DEFAULT_SEATS)})")
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    args = parser.parse_args(argv)
    seats = tuple(s.strip().lower() for s in args.seats.split(",") if s.strip())
    if not seats:
        return fail_usage("--seats is empty")
    try:
        messages = load_messages(args.room)
    except (OSError, ValueError) as exc:
        return fail_usage(f"cannot read room export {args.room}: {exc}")
    if not args.repo.is_dir():
        return fail_usage(f"repository not found: {args.repo}")
    try:
        commits = git_commits(args.repo, args.rev)
    except (OSError, ValueError) as exc:
        return fail_usage(str(exc))
    stats = compute(messages, commits, seats)
    print(json.dumps(stats, indent=2) if args.json else render(stats))
    return 0


if __name__ == "__main__":
    sys.exit(main())
