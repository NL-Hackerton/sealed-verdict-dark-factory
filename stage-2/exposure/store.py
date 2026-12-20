"""SQLite persistence for the Exposure service (stage 2)."""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS teams (team_id TEXT PRIMARY KEY, token TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS roles (role TEXT PRIMARY KEY, token TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS used_tokens (token TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS deployments (
    deployment_id TEXT PRIMARY KEY,
    team_id TEXT NOT NULL,
    criticality INTEGER NOT NULL,
    windows TEXT NOT NULL,
    packages TEXT NOT NULL,
    last_scan_day TEXT
);
CREATE TABLE IF NOT EXISTS releases (
    ecosystem TEXT NOT NULL,
    package TEXT NOT NULL,
    version TEXT NOT NULL,
    day TEXT NOT NULL,
    PRIMARY KEY (ecosystem, package, version)
);
CREATE TABLE IF NOT EXISTS advisories (
    advisory_id TEXT PRIMARY KEY,
    ecosystem TEXT NOT NULL,
    package TEXT NOT NULL,
    ranges TEXT NOT NULL,
    severity INTEGER NOT NULL,
    likelihood INTEGER NOT NULL,
    published_day TEXT NOT NULL,
    exploited_day TEXT
);
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deployment_id TEXT NOT NULL,
    day TEXT NOT NULL,
    packages TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deployment_id TEXT NOT NULL,
    day TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS token_grants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    token TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS exposures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deployment_id TEXT NOT NULL,
    advisory_id TEXT NOT NULL,
    ecosystem TEXT NOT NULL,
    package TEXT NOT NULL,
    version TEXT NOT NULL,
    opened_day TEXT NOT NULL,
    fix_by TEXT NOT NULL,
    closed_day TEXT
);
CREATE TABLE IF NOT EXISTS plans (
    day TEXT PRIMARY KEY,
    slots INTEGER NOT NULL,
    upgrades TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS yanks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ecosystem TEXT NOT NULL,
    package TEXT NOT NULL,
    version TEXT NOT NULL,
    day TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS freezes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deployment_id TEXT NOT NULL,
    from_day TEXT NOT NULL,
    until_day TEXT NOT NULL,
    day TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS idempotency (
    caller TEXT NOT NULL,
    idem_key TEXT NOT NULL,
    path TEXT NOT NULL,
    body TEXT NOT NULL,
    status INTEGER NOT NULL,
    response TEXT NOT NULL,
    PRIMARY KEY (caller, idem_key)
);
"""

ALL_TABLES = (
    "meta", "teams", "roles", "used_tokens", "deployments", "releases", "advisories",
    "scans", "changes", "token_grants", "exposures", "plans", "yanks", "freezes",
    "idempotency",
)


def json_dump(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def day_text(value):
    """Days are arbitrary-size non-negative integers; bind them to SQLite as text."""
    return None if value is None else str(value)


class Store:
    def __init__(self, path: str) -> None:
        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(SCHEMA)
        self.conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('highest_day', '0')")

    def close(self) -> None:
        self.conn.close()

    @contextlib.contextmanager
    def transaction(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")

    def set_highest_day(self, conn, day: int) -> None:
        conn.execute("INSERT INTO meta(key, value) VALUES('highest_day', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(day),))

    def clear_all(self, conn) -> None:
        for table in ALL_TABLES:
            conn.execute(f"DELETE FROM {table}")

    def load_state(self) -> dict:
        conn = self.conn
        meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
        highest_day = int(meta.get("highest_day", "0"))
        teams = {row[0]: row[1] for row in conn.execute("SELECT team_id, token FROM teams")}
        roles = {row[0]: row[1] for row in conn.execute("SELECT role, token FROM roles")}
        used_tokens = {row[0] for row in conn.execute("SELECT token FROM used_tokens")}
        deployments = {}
        for dep_id, team_id, criticality, windows, packages, last_scan in conn.execute(
                "SELECT deployment_id, team_id, criticality, windows, packages, last_scan_day "
                "FROM deployments"):
            deployments[dep_id] = {
                "deployment_id": dep_id,
                "team_id": team_id,
                "criticality": criticality,
                "windows": json.loads(windows),
                "packages": {(item["ecosystem"], item["package"]): item["version"]
                             for item in json.loads(packages)},
                "last_scan_day": int(last_scan) if last_scan is not None else None,
            }
        releases = [
            {"ecosystem": row[0], "package": row[1], "version": row[2], "day": int(row[3])}
            for row in conn.execute(
                "SELECT ecosystem, package, version, day FROM releases "
                "ORDER BY ecosystem, package, version")]
        advisories = {}
        by_package = {}
        for row in conn.execute(
                "SELECT advisory_id, ecosystem, package, ranges, severity, likelihood, "
                "published_day, exploited_day FROM advisories ORDER BY advisory_id"):
            advisory = {
                "advisory_id": row[0], "ecosystem": row[1], "package": row[2],
                "ranges": json.loads(row[3]), "severity": row[4], "likelihood": row[5],
                "published_day": int(row[6]),
                "exploited_day": int(row[7]) if row[7] is not None else None,
            }
            advisories[row[0]] = advisory
            by_package.setdefault((row[1], row[2]), []).append(row[0])
        open_exposures = {}
        for row in conn.execute(
                "SELECT deployment_id, advisory_id, ecosystem, package, version, opened_day, "
                "fix_by FROM exposures WHERE closed_day IS NULL"):
            open_exposures.setdefault(row[0], {})[row[1]] = {
                "deployment_id": row[0], "advisory_id": row[1], "ecosystem": row[2],
                "package": row[3], "version": row[4], "opened_day": int(row[5]),
                "fix_by": int(row[6]),
            }
        planned_days = {int(row[0]) for row in conn.execute("SELECT day FROM plans")}
        yanks = [
            {"ecosystem": row[0], "package": row[1], "version": row[2], "day": int(row[3])}
            for row in conn.execute(
                "SELECT ecosystem, package, version, day FROM yanks ORDER BY id")]
        freezes = {}
        for row in conn.execute(
                "SELECT deployment_id, from_day, until_day, day FROM freezes ORDER BY id"):
            freezes.setdefault(row[0], []).append(
                {"from": int(row[1]), "until": int(row[2]), "day": int(row[3])})
        idempotency = {}
        for caller, key, path, body, status, response in conn.execute(
                "SELECT caller, idem_key, path, body, status, response FROM idempotency"):
            idempotency[(caller, key)] = {
                "path": path, "body": body, "status": status, "response": response,
            }
        return {
            "highest_day": highest_day,
            "teams": teams,
            "roles": roles,
            "used_tokens": used_tokens,
            "deployments": deployments,
            "releases": releases,
            "advisories": advisories,
            "advisories_by_package": by_package,
            "open_exposures": open_exposures,
            "planned_days": planned_days,
            "yanks": yanks,
            "freezes": freezes,
            "idempotency": idempotency,
        }

    def export_state(self) -> dict:
        conn = self.conn
        meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
        teams = [{"team_id": row[0], "token": row[1]} for row in conn.execute(
            "SELECT team_id, token FROM teams ORDER BY team_id")]
        roles = {row[0]: row[1] for row in conn.execute("SELECT role, token FROM roles")}
        used_tokens = [row[0] for row in conn.execute(
            "SELECT token FROM used_tokens ORDER BY token")]
        deployments = []
        for dep_id, team_id, criticality, windows, packages, last_scan in conn.execute(
                "SELECT deployment_id, team_id, criticality, windows, packages, last_scan_day "
                "FROM deployments ORDER BY deployment_id"):
            deployments.append({
                "deployment_id": dep_id, "team_id": team_id, "criticality": criticality,
                "windows": json.loads(windows), "packages": json.loads(packages),
                "last_scan_day": int(last_scan) if last_scan is not None else None,
            })
        releases = [{
            "ecosystem": r[0], "package": r[1], "version": r[2], "day": int(r[3]),
        } for r in conn.execute(
            "SELECT ecosystem, package, version, day FROM releases "
            "ORDER BY ecosystem, package, version")]
        advisories = [{
            "advisory_id": r[0], "ecosystem": r[1], "package": r[2], "ranges": json.loads(r[3]),
            "severity": r[4], "likelihood": r[5], "published_day": int(r[6]),
            "exploited_day": int(r[7]) if r[7] is not None else None,
        } for r in conn.execute(
            "SELECT advisory_id, ecosystem, package, ranges, severity, likelihood, "
            "published_day, exploited_day FROM advisories ORDER BY advisory_id")]
        scans = [{"deployment_id": r[0], "day": int(r[1]), "packages": json.loads(r[2])}
                 for r in conn.execute(
                     "SELECT deployment_id, day, packages FROM scans ORDER BY id")]
        changes = [{"deployment_id": r[0], "day": int(r[1]), "body": json.loads(r[2])}
                   for r in conn.execute(
                       "SELECT deployment_id, day, body FROM changes ORDER BY id")]
        token_grants = [{"day": int(r[0]), "kind": r[1], "target": r[2], "token": r[3]}
                        for r in conn.execute(
                            "SELECT day, kind, target, token FROM token_grants ORDER BY id")]
        exposures = [{
            "deployment_id": r[0], "advisory_id": r[1], "ecosystem": r[2], "package": r[3],
            "version": r[4], "opened_day": int(r[5]), "fix_by": int(r[6]),
            "closed_day": int(r[7]) if r[7] is not None else None,
        } for r in conn.execute(
            "SELECT deployment_id, advisory_id, ecosystem, package, version, opened_day, "
            "fix_by, closed_day FROM exposures ORDER BY id")]
        plan_rows = conn.execute("SELECT day, slots, upgrades FROM plans").fetchall()
        plan_rows.sort(key=lambda r: int(r[0]))
        plans = [{"day": int(r[0]), "slots": r[1], "upgrades": json.loads(r[2])}
                 for r in plan_rows]
        yanks = [{
            "ecosystem": r[0], "package": r[1], "version": r[2], "day": int(r[3]),
        } for r in conn.execute(
            "SELECT ecosystem, package, version, day FROM yanks ORDER BY id")]
        freezes = [{
            "deployment_id": r[0], "from": int(r[1]), "until": int(r[2]), "day": int(r[3]),
        } for r in conn.execute(
            "SELECT deployment_id, from_day, until_day, day FROM freezes ORDER BY id")]
        idempotency = [{
            "caller": r[0], "key": r[1], "path": r[2], "body": r[3], "status": r[4],
            "response": r[5],
        } for r in conn.execute(
            "SELECT caller, idem_key, path, body, status, response FROM idempotency "
            "ORDER BY caller, idem_key")]
        return {
            "highest_day": int(meta.get("highest_day", "0")),
            "teams": teams, "roles": roles, "used_tokens": used_tokens,
            "deployments": deployments, "releases": releases, "advisories": advisories,
            "scans": scans, "changes": changes, "token_grants": token_grants,
            "exposures": exposures, "plans": plans, "yanks": yanks, "freezes": freezes,
            "idempotency": idempotency,
        }

    def replace_all(self, state: dict) -> None:
        with self.transaction() as conn:
            self.clear_all(conn)
            self.set_highest_day(conn, state["highest_day"])
            conn.executemany("INSERT INTO teams(team_id, token) VALUES(?, ?)",
                             [(t["team_id"], t["token"]) for t in state["teams"]])
            conn.executemany("INSERT INTO roles(role, token) VALUES(?, ?)",
                             list(state["roles"].items()))
            conn.executemany("INSERT INTO used_tokens(token) VALUES(?)",
                             [(t,) for t in state["used_tokens"]])
            conn.executemany(
                "INSERT INTO deployments(deployment_id, team_id, criticality, windows, packages, "
                "last_scan_day) VALUES(?, ?, ?, ?, ?, ?)",
                [(d["deployment_id"], d["team_id"], d["criticality"], json_dump(d["windows"]),
                  json_dump(d["packages"]), day_text(d["last_scan_day"]))
                 for d in state["deployments"]])
            conn.executemany(
                "INSERT INTO releases(ecosystem, package, version, day) VALUES(?, ?, ?, ?)",
                [(r["ecosystem"], r["package"], r["version"], day_text(r["day"]))
                 for r in state["releases"]])
            conn.executemany(
                "INSERT INTO advisories(advisory_id, ecosystem, package, ranges, severity, "
                "likelihood, published_day, exploited_day) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                [(a["advisory_id"], a["ecosystem"], a["package"], json_dump(a["ranges"]),
                  a["severity"], a["likelihood"], day_text(a["published_day"]),
                  day_text(a["exploited_day"])) for a in state["advisories"]])
            conn.executemany("INSERT INTO scans(deployment_id, day, packages) VALUES(?, ?, ?)",
                             [(s["deployment_id"], day_text(s["day"]), json_dump(s["packages"]))
                              for s in state["scans"]])
            conn.executemany("INSERT INTO changes(deployment_id, day, body) VALUES(?, ?, ?)",
                             [(c["deployment_id"], day_text(c["day"]), json_dump(c["body"]))
                              for c in state["changes"]])
            conn.executemany(
                "INSERT INTO token_grants(day, kind, target, token) VALUES(?, ?, ?, ?)",
                [(day_text(g["day"]), g["kind"], g["target"], g["token"])
                 for g in state["token_grants"]])
            conn.executemany(
                "INSERT INTO exposures(deployment_id, advisory_id, ecosystem, package, version, "
                "opened_day, fix_by, closed_day) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                [(e["deployment_id"], e["advisory_id"], e["ecosystem"], e["package"],
                  e["version"], day_text(e["opened_day"]), day_text(e["fix_by"]),
                  day_text(e["closed_day"])) for e in state["exposures"]])
            conn.executemany("INSERT INTO plans(day, slots, upgrades) VALUES(?, ?, ?)",
                             [(day_text(p["day"]), p["slots"], json_dump(p["upgrades"]))
                              for p in state["plans"]])
            conn.executemany(
                "INSERT INTO yanks(ecosystem, package, version, day) VALUES(?, ?, ?, ?)",
                [(y["ecosystem"], y["package"], y["version"], day_text(y["day"]))
                 for y in state["yanks"]])
            conn.executemany(
                "INSERT INTO freezes(deployment_id, from_day, until_day, day) "
                "VALUES(?, ?, ?, ?)",
                [(f["deployment_id"], day_text(f["from"]), day_text(f["until"]),
                  day_text(f["day"])) for f in state["freezes"]])
            conn.executemany(
                "INSERT INTO idempotency(caller, idem_key, path, body, status, response) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                [(i["caller"], i["key"], i["path"], i["body"], i["status"], i["response"])
                 for i in state["idempotency"]])
