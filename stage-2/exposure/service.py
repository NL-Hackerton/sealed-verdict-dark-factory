"""Domain state, check ordering, and endpoint operations."""
from __future__ import annotations

import bisect
import json
import re
import threading
from urllib.parse import parse_qsl

from .errors import ApiError, validation_failed
from .store import Store, canonical, day_text, json_dump
from .transfer import make_export, read_export
from .validation import (
    ID_RE, ValidationError, check_criticality, check_day, check_exact_keys, check_id,
    check_package, check_ranges, check_reset_body, check_version, check_windows, in_ranges,
    is_int, parse_version,
)

FIX_BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))
LIMIT_RE = re.compile(r"[0-9]+")


def _reject_constant(value: str):
    raise ValueError(f"invalid JSON constant {value}")


def parse_object(raw: bytes) -> dict:
    try:
        text = raw.decode("utf-8")
        value = json.loads(text, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise validation_failed("malformed JSON body") from None
    if not isinstance(value, dict):
        raise validation_failed("body must be a JSON object")
    return value


def caller_key(caller: dict) -> str:
    if caller["kind"] == "team":
        return "team:" + caller["team_id"]
    return "role:" + caller["role"]


def fix_by_day(opened_day: int, severity: int) -> int:
    return opened_day + next(days for floor, days in FIX_BANDS if severity >= floor)


def _validate_token_body(body: dict) -> dict:
    allowed = {"token", "day", "team_id", "role", "feed", "scanner"}
    if not {"token", "day"} <= set(body) or set(body) - allowed:
        raise validation_failed("token body has missing or unexpected fields")
    token = body["token"]
    if not isinstance(token, str) or not token:
        raise validation_failed("token must be a non-empty string")
    day = check_day(body["day"])
    team_id = check_id(body["team_id"], "team_id") if "team_id" in body else None
    selectors = []
    role = None
    if "role" in body:
        value = body["role"]
        if not isinstance(value, str) or value not in ("feed", "scanner"):
            raise validation_failed("role must be feed or scanner")
        selectors.append("role")
        role = value
    if "feed" in body:
        if body["feed"] is not True:
            raise validation_failed("feed selector must be true")
        selectors.append("feed")
        role = "feed"
    if "scanner" in body:
        if body["scanner"] is not True:
            raise validation_failed("scanner selector must be true")
        selectors.append("scanner")
        role = "scanner"
    if len(selectors) > 1:
        raise validation_failed("token body names more than one caller")
    if selectors:
        return {"day": day, "token": token, "role": role, "team_id": team_id,
                "selector": "role"}
    if team_id is None:
        raise validation_failed("token body names no caller")
    return {"day": day, "token": token, "role": None, "team_id": team_id,
            "selector": "team"}


def _validate_release_body(body: dict) -> dict:
    check_exact_keys(body, ("package", "version", "day"))
    return {
        "package": check_package(body["package"]),
        "version": check_version(body["version"]),
        "day": check_day(body["day"]),
    }


def _validate_advisory_body(body: dict) -> dict:
    check_exact_keys(body, ("advisory_id", "package", "ranges", "severity", "likelihood", "day"))
    advisory_id = check_id(body["advisory_id"], "advisory_id")
    package = check_package(body["package"])
    ranges = check_ranges(body["ranges"])
    severity = body["severity"]
    if not is_int(severity) or not 0 <= severity <= 100:
        raise validation_failed("severity must be an integer from 0 to 100")
    likelihood = body["likelihood"]
    if not is_int(likelihood) or not 0 <= likelihood <= 1000:
        raise validation_failed("likelihood must be an integer from 0 to 1,000")
    day = check_day(body["day"])
    return {"advisory_id": advisory_id, "package": package, "ranges": ranges,
            "severity": severity, "likelihood": likelihood, "day": day}


def _validate_package_list(value) -> list[dict]:
    if not isinstance(value, list):
        raise validation_failed("packages must be a list")
    packages = []
    seen = set()
    for item in value:
        check_exact_keys(item, ("package", "version"))
        package = check_package(item["package"])
        version = check_version(item["version"])
        if package in seen:
            raise validation_failed("a package is listed twice")
        seen.add(package)
        packages.append({"package": package, "version": version})
    packages.sort(key=lambda p: p["package"])
    return packages


def _validate_scan_body(body: dict) -> dict:
    check_exact_keys(body, ("day", "packages"))
    return {"day": check_day(body["day"]), "packages": _validate_package_list(body["packages"])}


def _validate_change_body(body: dict) -> dict:
    check_exact_keys(body, ("day",), ("criticality", "windows"))
    if "criticality" not in body and "windows" not in body:
        raise validation_failed("a change needs criticality or windows")
    out = {"day": check_day(body["day"])}
    if "criticality" in body:
        out["criticality"] = check_criticality(body["criticality"])
    if "windows" in body:
        out["windows"] = check_windows(body["windows"])
    return out


def _validate_plan_body(body: dict) -> dict:
    check_exact_keys(body, ("day", "slots"))
    slots = body["slots"]
    if not is_int(slots) or not 0 <= slots <= 1000:
        raise validation_failed("slots must be an integer from 0 to 1,000")
    return {"day": check_day(body["day"]), "slots": slots}


class ExposureService:
    def __init__(self, db_path: str) -> None:
        self.lock = threading.RLock()
        self.store = Store(db_path)
        self._load()

    def _load(self) -> None:
        state = self.store.load_state()
        self.highest_day = state["highest_day"]
        self.teams = state["teams"]
        self.roles = state["roles"]
        self.used_tokens = state["used_tokens"]
        self.deployments = state["deployments"]
        self.releases = state["releases"]
        self.advisories = state["advisories"]
        self.advisories_by_package = state["advisories_by_package"]
        self.open_exposures = state["open_exposures"]
        self.planned_days = state["planned_days"]
        self.idempotency = state["idempotency"]
        self.release_sorted = {
            package: sorted((parse_version(v), v) for v in versions)
            for package, versions in self.releases.items()
        }
        self.close_cache = {}
        self.token_by_value = {}
        for team_id, token in self.teams.items():
            self.token_by_value[token] = {"kind": "team", "team_id": team_id}
        for role, token in self.roles.items():
            self.token_by_value[token] = {"kind": "role", "role": role}

    # ---- helpers -----------------------------------------------------------------------

    def authenticate(self, token: str | None) -> dict | None:
        if token is None:
            return None
        with self.lock:
            caller = self.token_by_value.get(token)
            return dict(caller) if caller else None

    def _require_role(self, caller: dict, *roles: str) -> None:
        if caller["kind"] != "role" or caller["role"] not in roles:
            raise ApiError(403, "forbidden", "caller may not make this call")

    def _check_path_id(self, value: str, what: str) -> None:
        try:
            check_id(value, what)
        except ValidationError as error:
            raise validation_failed(str(error)) from None

    def _require_ops_or_team(self, caller: dict) -> None:
        if caller["kind"] == "team":
            return
        if caller["kind"] == "role" and caller["role"] == "ops":
            return
        raise ApiError(403, "forbidden", "caller may not make this call")

    def _idempotency_key(self, header: str | None) -> str:
        if header is None or not 1 <= len(header) <= 200:
            raise validation_failed("Idempotency-Key header must be 1 to 200 characters")
        return header

    def _idempotent(self, caller: dict, path: str, body: dict, header: str | None, handler):
        key = self._idempotency_key(header)
        ckey = caller_key(caller)
        canon = canonical(body)
        existing = self.idempotency.get((ckey, key))
        if existing is not None:
            if existing["path"] == path and existing["body"] == canon:
                return existing["status"], existing["response"]
            raise ApiError(409, "idempotency_key_reuse",
                           "this key was used for a different request")
        try:
            with self.store.transaction() as conn:
                status, response_obj, after = handler(conn)
                response_str = json_dump(response_obj)
                conn.execute(
                    "INSERT INTO idempotency(caller, idem_key, path, body, status, response) "
                    "VALUES(?, ?, ?, ?, ?, ?)",
                    (ckey, key, path, canon, status, response_str))
                self.store.set_highest_day(conn, max(self.highest_day, body["day"]))
        except ApiError as error:
            status = error.status
            response_str = json_dump(error.body())
            with self.store.transaction() as conn:
                conn.execute(
                    "INSERT INTO idempotency(caller, idem_key, path, body, status, response) "
                    "VALUES(?, ?, ?, ?, ?, ?)",
                    (ckey, key, path, canon, status, response_str))
            self.idempotency[(ckey, key)] = {
                "path": path, "body": canon, "status": status, "response": response_str,
            }
            return status, response_str
        if after is not None:
            after()
        self.highest_day = max(self.highest_day, body["day"])
        self.idempotency[(ckey, key)] = {
            "path": path, "body": canon, "status": status, "response": response_str,
        }
        return status, response_str

    def _deployment_view(self, dep: dict) -> dict:
        return {
            "deployment_id": dep["deployment_id"],
            "team_id": dep["team_id"],
            "criticality": dep["criticality"],
            "windows": list(dep["windows"]),
            "packages": [{"package": p, "version": dep["packages"][p]}
                         for p in sorted(dep["packages"])],
            "last_scan_day": dep["last_scan_day"],
        }

    def _advisory_view(self, adv: dict) -> dict:
        return {
            "advisory_id": adv["advisory_id"], "package": adv["package"],
            "ranges": [dict(r) for r in adv["ranges"]], "severity": adv["severity"],
            "likelihood": adv["likelihood"], "published_day": adv["published_day"],
            "exploited_day": adv["exploited_day"],
        }

    def _stale(self, day: int) -> None:
        if day < self.highest_day:
            raise ApiError(409, "stale_time", "day is lower than the highest accepted day")

    # ---- test endpoints ----------------------------------------------------------------

    def reset(self, raw: bytes) -> None:
        body = parse_object(raw)
        try:
            reset = check_reset_body(body)
        except ValidationError as error:
            raise validation_failed(str(error)) from None
        tokens = [t["token"] for t in reset["teams"]] + [
            reset["feed_token"], reset["scanner_token"], reset["ops_token"]]
        state = {
            "highest_day": 0,
            "teams": reset["teams"],
            "roles": {"feed": reset["feed_token"], "scanner": reset["scanner_token"],
                      "ops": reset["ops_token"]},
            "used_tokens": tokens,
            "deployments": [{
                "deployment_id": d["deployment_id"], "team_id": d["team_id"],
                "criticality": d["criticality"], "windows": d["windows"],
                "packages": [], "last_scan_day": None,
            } for d in reset["deployments"]],
            "releases": [], "advisories": [], "scans": [], "changes": [],
            "token_grants": [], "exposures": [], "plans": [], "idempotency": [],
        }
        with self.lock:
            self.store.replace_all(state)
            self._load()

    def export(self) -> dict:
        with self.lock:
            return make_export(self.store.export_state())

    def import_state(self, raw: bytes) -> None:
        document = parse_object(raw)
        try:
            state = read_export(document)
        except ValidationError as error:
            raise validation_failed(str(error)) from None
        with self.lock:
            self.store.replace_all(state)
            self._load()

    # ---- tokens ------------------------------------------------------------------------

    def post_tokens(self, caller: dict, raw: bytes, idem_header: str | None, path: str):
        with self.lock:
            self._require_role(caller, "ops")
            body = parse_object(raw)
            try:
                v = _validate_token_body(body)
            except ValidationError as error:
                raise validation_failed(str(error)) from None

            def handler(conn):
                self._stale(v["day"])
                token = v["token"]
                if v["selector"] == "role":
                    if v["team_id"] is not None and v["team_id"] not in self.teams:
                        raise ApiError(404, "not_found", "unknown team")
                    if token in self.used_tokens:
                        raise ApiError(409, "token_taken", "token has been used before")
                    role = v["role"]
                    old = self.roles[role]
                    conn.execute("INSERT INTO used_tokens(token) VALUES(?)", (token,))
                    conn.execute("UPDATE roles SET token=? WHERE role=?", (token, role))
                    conn.execute(
                        "INSERT INTO token_grants(day, kind, target, token) VALUES(?, ?, ?, ?)",
                        (day_text(v["day"]), "role", role, token))
                    out = {"role": role, "day": v["day"]}
                    if v["team_id"] is not None:
                        out["team_id"] = v["team_id"]
                    response = {"token": out}

                    def after():
                        self.used_tokens.add(token)
                        self.roles[role] = token
                        self.token_by_value.pop(old, None)
                        self.token_by_value[token] = {"kind": "role", "role": role}
                    return 200, response, after
                team_id = v["team_id"]
                if team_id not in self.teams:
                    raise ApiError(404, "not_found", "unknown team")
                if token in self.used_tokens:
                    raise ApiError(409, "token_taken", "token has been used before")
                old = self.teams[team_id]
                conn.execute("INSERT INTO used_tokens(token) VALUES(?)", (token,))
                conn.execute("UPDATE teams SET token=? WHERE team_id=?", (token, team_id))
                conn.execute(
                    "INSERT INTO token_grants(day, kind, target, token) VALUES(?, ?, ?, ?)",
                    (day_text(v["day"]), "team", team_id, token))
                response = {"token": {"team_id": team_id, "day": v["day"]}}

                def after():
                    self.used_tokens.add(token)
                    self.teams[team_id] = token
                    self.token_by_value.pop(old, None)
                    self.token_by_value[token] = {"kind": "team", "team_id": team_id}
                return 200, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    # ---- releases ----------------------------------------------------------------------

    def post_releases(self, caller: dict, raw: bytes, idem_header: str | None, path: str):
        with self.lock:
            self._require_role(caller, "feed")
            body = parse_object(raw)
            try:
                v = _validate_release_body(body)
            except ValidationError as error:
                raise validation_failed(str(error)) from None

            def handler(conn):
                self._stale(v["day"])
                versions = self.releases.get(v["package"])
                if versions is not None and v["version"] in versions:
                    raise ApiError(409, "already_released", "this version is already released")
                conn.execute("INSERT INTO releases(package, version, day) VALUES(?, ?, ?)",
                             (v["package"], v["version"], day_text(v["day"])))
                response = {"release": {"package": v["package"], "version": v["version"],
                                        "day": v["day"]}}

                def after():
                    self.releases.setdefault(v["package"], set()).add(v["version"])
                    bisect.insort(self.release_sorted.setdefault(v["package"], []),
                                  (parse_version(v["version"]), v["version"]))
                return 201, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    # ---- advisories --------------------------------------------------------------------

    def post_advisories(self, caller: dict, raw: bytes, idem_header: str | None, path: str):
        with self.lock:
            self._require_role(caller, "feed")
            body = parse_object(raw)
            try:
                v = _validate_advisory_body(body)
            except ValidationError as error:
                raise validation_failed(str(error)) from None

            def handler(conn):
                self._stale(v["day"])
                if v["advisory_id"] in self.advisories:
                    raise ApiError(409, "already_exists", "this advisory already exists")
                record = {
                    "advisory_id": v["advisory_id"], "package": v["package"],
                    "ranges": v["ranges"], "severity": v["severity"],
                    "likelihood": v["likelihood"], "published_day": v["day"],
                    "exploited_day": None,
                }
                conn.execute(
                    "INSERT INTO advisories(advisory_id, package, ranges, severity, likelihood, "
                    "published_day, exploited_day) VALUES(?, ?, ?, ?, ?, ?, NULL)",
                    (record["advisory_id"], record["package"], json_dump(record["ranges"]),
                     record["severity"], record["likelihood"], day_text(record["published_day"])))
                opened = []
                for dep_id, dep in self.deployments.items():
                    running = dep["packages"].get(record["package"])
                    if running is not None and in_ranges(running, record["ranges"]):
                        if record["advisory_id"] in self.open_exposures.get(dep_id, {}):
                            continue
                        due = fix_by_day(v["day"], record["severity"])
                        conn.execute(
                            "INSERT INTO exposures(deployment_id, advisory_id, package, version, "
                            "opened_day, fix_by, closed_day) VALUES(?, ?, ?, ?, ?, ?, NULL)",
                            (dep_id, record["advisory_id"], record["package"], running,
                             day_text(v["day"]), day_text(due)))
                        opened.append((dep_id, record["advisory_id"], record["package"],
                                       running, v["day"], due))
                response = {"advisory": self._advisory_view(record)}

                def after():
                    self.advisories[record["advisory_id"]] = record
                    self.advisories_by_package.setdefault(record["package"], []).append(
                        record["advisory_id"])
                    for dep_id, aid, package, version, opened_day, due in opened:
                        self.open_exposures.setdefault(dep_id, {})[aid] = {
                            "deployment_id": dep_id, "advisory_id": aid, "package": package,
                            "version": version, "opened_day": opened_day, "fix_by": due,
                        }
                return 201, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    def post_advisory_exploited(self, caller: dict, advisory_id: str, raw: bytes,
                                idem_header: str | None, path: str):
        with self.lock:
            self._require_role(caller, "feed")
            self._check_path_id(advisory_id, "advisory_id")
            if advisory_id not in self.advisories:
                raise ApiError(404, "not_found", "unknown advisory")
            body = parse_object(raw)
            try:
                check_exact_keys(body, ("day",))
                day = check_day(body["day"])
            except ValidationError as error:
                raise validation_failed(str(error)) from None

            def handler(conn):
                self._stale(day)
                adv = self.advisories[advisory_id]
                if adv["exploited_day"] is not None:
                    raise ApiError(409, "already_exploited", "this advisory is already exploited")
                conn.execute("UPDATE advisories SET exploited_day=? WHERE advisory_id=?",
                             (day_text(day), advisory_id))
                updated = {**adv, "exploited_day": day}
                response = {"advisory": self._advisory_view(updated)}

                def after():
                    adv["exploited_day"] = day
                return 200, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    def get_advisory(self, caller: dict, advisory_id: str):
        with self.lock:
            self._require_role(caller, "ops")
            self._check_path_id(advisory_id, "advisory_id")
            adv = self.advisories.get(advisory_id)
            if adv is None:
                raise ApiError(404, "not_found", "unknown advisory")
            return 200, {"advisory": self._advisory_view(adv)}

    # ---- deployments and scans ---------------------------------------------------------

    def post_scan(self, caller: dict, deployment_id: str, raw: bytes,
                  idem_header: str | None, path: str):
        with self.lock:
            self._require_role(caller, "scanner")
            self._check_path_id(deployment_id, "deployment_id")
            if deployment_id not in self.deployments:
                raise ApiError(404, "not_found", "unknown deployment")
            body = parse_object(raw)
            try:
                v = _validate_scan_body(body)
            except ValidationError as error:
                raise validation_failed(str(error)) from None

            def handler(conn):
                self._stale(v["day"])
                for item in v["packages"]:
                    if item["version"] not in self.releases.get(item["package"], ()):
                        raise ApiError(409, "unknown_release", "package version is not released")
                day = v["day"]
                dep = self.deployments[deployment_id]
                new_pkgs = {item["package"]: item["version"] for item in v["packages"]}
                new_holding = {}
                for package, version in new_pkgs.items():
                    for aid in self.advisories_by_package.get(package, ()):
                        adv = self.advisories[aid]
                        if in_ranges(version, adv["ranges"]):
                            new_holding[aid] = (package, version)
                existing = self.open_exposures.get(deployment_id, {})
                to_close = [aid for aid in existing if aid not in new_holding]
                to_update = []
                for aid in existing:
                    if aid in new_holding and existing[aid]["version"] != new_holding[aid][1]:
                        to_update.append((aid, new_holding[aid][1]))
                to_open = []
                for aid, (package, version) in new_holding.items():
                    if aid not in existing:
                        adv = self.advisories[aid]
                        to_open.append((aid, package, version, day,
                                        fix_by_day(day, adv["severity"])))
                conn.execute(
                    "UPDATE deployments SET packages=?, last_scan_day=? WHERE deployment_id=?",
                    (json_dump(v["packages"]), day_text(day), deployment_id))
                conn.execute(
                    "INSERT INTO scans(deployment_id, day, packages) VALUES(?, ?, ?)",
                    (deployment_id, day_text(day), json_dump(v["packages"])))
                for aid in to_close:
                    conn.execute(
                        "UPDATE exposures SET closed_day=? WHERE deployment_id=? "
                        "AND advisory_id=? AND closed_day IS NULL",
                        (day_text(day), deployment_id, aid))
                for aid, version in to_update:
                    conn.execute(
                        "UPDATE exposures SET version=? WHERE deployment_id=? "
                        "AND advisory_id=? AND closed_day IS NULL", (version, deployment_id, aid))
                for aid, package, version, opened_day, due in to_open:
                    conn.execute(
                        "INSERT INTO exposures(deployment_id, advisory_id, package, version, "
                        "opened_day, fix_by, closed_day) VALUES(?, ?, ?, ?, ?, ?, NULL)",
                        (deployment_id, aid, package, version, day_text(opened_day),
                         day_text(due)))
                response = {"deployment": {
                    "deployment_id": deployment_id, "team_id": dep["team_id"],
                    "criticality": dep["criticality"], "windows": list(dep["windows"]),
                    "packages": [{"package": item["package"], "version": item["version"]}
                                 for item in v["packages"]],
                    "last_scan_day": day,
                }}

                def after():
                    dep["packages"] = new_pkgs
                    dep["last_scan_day"] = day
                    held = self.open_exposures.setdefault(deployment_id, {})
                    for aid in to_close:
                        held.pop(aid, None)
                    for aid, version in to_update:
                        held[aid]["version"] = version
                    for aid, package, version, opened_day, due in to_open:
                        held[aid] = {
                            "deployment_id": deployment_id, "advisory_id": aid,
                            "package": package, "version": version,
                            "opened_day": opened_day, "fix_by": due,
                        }
                    if not held:
                        self.open_exposures.pop(deployment_id, None)
                return 200, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    def get_deployment(self, caller: dict, deployment_id: str):
        with self.lock:
            self._require_ops_or_team(caller)
            self._check_path_id(deployment_id, "deployment_id")
            dep = self.deployments.get(deployment_id)
            if dep is None:
                raise ApiError(404, "not_found", "unknown deployment")
            if caller["kind"] == "team" and dep["team_id"] != caller["team_id"]:
                raise ApiError(404, "not_found", "unknown deployment")
            return 200, {"deployment": self._deployment_view(dep)}

    def post_change(self, caller: dict, deployment_id: str, raw: bytes,
                    idem_header: str | None, path: str):
        with self.lock:
            self._require_role(caller, "ops")
            self._check_path_id(deployment_id, "deployment_id")
            if deployment_id not in self.deployments:
                raise ApiError(404, "not_found", "unknown deployment")
            body = parse_object(raw)
            try:
                v = _validate_change_body(body)
            except ValidationError as error:
                raise validation_failed(str(error)) from None

            def handler(conn):
                self._stale(v["day"])
                dep = self.deployments[deployment_id]
                criticality = v.get("criticality", dep["criticality"])
                windows = v.get("windows", dep["windows"])
                stored_body = {"day": v["day"]}
                if "criticality" in v:
                    stored_body["criticality"] = v["criticality"]
                if "windows" in v:
                    stored_body["windows"] = v["windows"]
                conn.execute(
                    "UPDATE deployments SET criticality=?, windows=? WHERE deployment_id=?",
                    (criticality, json_dump(windows), deployment_id))
                conn.execute(
                    "INSERT INTO changes(deployment_id, day, body) VALUES(?, ?, ?)",
                    (deployment_id, day_text(v["day"]), json_dump(stored_body)))
                response = {"deployment": {
                    "deployment_id": deployment_id, "team_id": dep["team_id"],
                    "criticality": criticality, "windows": list(windows),
                    "packages": [{"package": p, "version": dep["packages"][p]}
                                 for p in sorted(dep["packages"])],
                    "last_scan_day": dep["last_scan_day"],
                }}

                def after():
                    dep["criticality"] = criticality
                    dep["windows"] = list(windows)
                return 200, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    # ---- exposures ---------------------------------------------------------------------

    def list_exposures(self, caller: dict, query: str):
        with self.lock:
            self._require_ops_or_team(caller)
            pairs = parse_qsl(query, keep_blank_values=True)
            known = {"deployment_id", "limit", "after"}
            seen = set()
            params = {}
            for name, value in pairs:
                if name not in known:
                    continue
                if name in seen:
                    raise validation_failed(f"query parameter {name} is repeated")
                seen.add(name)
                params[name] = value
            limit = 100
            if "limit" in params:
                text = params["limit"]
                if not LIMIT_RE.fullmatch(text):
                    raise validation_failed("limit must be an integer from 1 to 500")
                digits = text.lstrip("0") or "0"
                if len(digits) > 3 or not 1 <= int(digits) <= 500:
                    raise validation_failed("limit must be an integer from 1 to 500")
                limit = int(digits)
            after = None
            if "after" in params:
                text = params["after"]
                parts = text.split("/")
                if len(parts) != 2 or not ID_RE.fullmatch(parts[0]) or \
                        not ID_RE.fullmatch(parts[1]):
                    raise validation_failed("after must be two ids joined by /")
                after = (parts[0], parts[1])
            deployment_filter = None
            if "deployment_id" in params:
                text = params["deployment_id"]
                if not ID_RE.fullmatch(text):
                    raise validation_failed("deployment_id is not a valid id")
                deployment_filter = text
            if deployment_filter is not None:
                dep = self.deployments.get(deployment_filter)
                if dep is None:
                    raise ApiError(404, "not_found", "unknown deployment")
                if caller["kind"] == "team" and dep["team_id"] != caller["team_id"]:
                    raise ApiError(404, "not_found", "unknown deployment")
            rows = []
            for dep_id, held in self.open_exposures.items():
                dep = self.deployments.get(dep_id)
                if dep is None:
                    continue
                if caller["kind"] == "team" and dep["team_id"] != caller["team_id"]:
                    continue
                if deployment_filter is not None and dep_id != deployment_filter:
                    continue
                for advisory_id, exp in held.items():
                    rows.append((dep_id, advisory_id, exp))
            rows.sort(key=lambda item: (item[0], item[1]))
            if after is not None:
                rows = [item for item in rows if (item[0], item[1]) > after]
            page = rows[:limit]
            has_more = len(rows) > limit
            out = []
            for dep_id, advisory_id, exp in page:
                adv = self.advisories[advisory_id]
                out.append({
                    "deployment_id": dep_id, "advisory_id": advisory_id,
                    "package": exp["package"], "version": exp["version"],
                    "opened_day": exp["opened_day"], "fix_by": exp["fix_by"],
                    "exploited": adv["exploited_day"] is not None,
                    "overdue": self.highest_day > exp["fix_by"],
                })
            return 200, {"exposures": out, "has_more": has_more}

    # ---- plans -------------------------------------------------------------------------

    def post_plans(self, caller: dict, raw: bytes, idem_header: str | None, path: str):
        with self.lock:
            self._require_role(caller, "ops")
            body = parse_object(raw)
            try:
                v = _validate_plan_body(body)
            except ValidationError as error:
                raise validation_failed(str(error)) from None

            def handler(conn):
                self._stale(v["day"])
                if v["day"] in self.planned_days:
                    raise ApiError(409, "already_planned", "a plan already exists for this day")
                upgrades = self._make_plan(v["day"], v["slots"])
                conn.execute("INSERT INTO plans(day, slots, upgrades) VALUES(?, ?, ?)",
                             (day_text(v["day"]), v["slots"], json_dump(upgrades)))
                response = {"plan": {"day": v["day"], "slots": v["slots"],
                                     "upgrades": upgrades}}

                def after():
                    self.planned_days.add(v["day"])
                return 201, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    def _closes(self, advisory_id: str, version: str) -> bool:
        key = (advisory_id, version)
        value = self.close_cache.get(key)
        if value is None:
            value = not in_ranges(version, self.advisories[advisory_id]["ranges"])
            self.close_cache[key] = value
        return value

    def _exposure_weight(self, dep: dict, adv: dict, exposure: dict, day: int) -> int:
        exploited = adv["exploited_day"] is not None and adv["exploited_day"] <= day
        late = day > exposure["fix_by"]
        return dep["criticality"] * adv["severity"] * (10 if exploited else 1) * \
            (5 if late else 1)

    def _make_plan(self, day: int, slots: int) -> list[dict]:
        if slots <= 0:
            return []
        weekday = day % 7
        candidates = []
        for dep_id, dep in self.deployments.items():
            if weekday not in dep["windows"]:
                continue
            held = self.open_exposures.get(dep_id)
            if not held:
                continue
            by_package = {}
            for advisory_id, exposure in held.items():
                by_package.setdefault(exposure["package"], []).append((advisory_id, exposure))
            for package, exposures in by_package.items():
                running = dep["packages"].get(package)
                if running is None:
                    continue
                running_tuple = parse_version(running)
                versions = self.release_sorted.get(package, ())
                start = bisect.bisect_right(versions, running_tuple,
                                            key=lambda item: item[0])
                if start >= len(versions):
                    continue
                other_advisories = [aid for aid in self.advisories_by_package.get(package, ())
                                    if aid not in held]
                best_version = None
                best_tuple = None
                best_score = None
                for version_tuple, version in versions[start:]:
                    closed = 0
                    closed_weight = 0
                    for advisory_id, exposure in exposures:
                        if self._closes(advisory_id, version):
                            closed += 1
                            adv = self.advisories[advisory_id]
                            closed_weight += self._exposure_weight(dep, adv, exposure, day)
                    if closed == 0:
                        continue
                    opened_weight = 0
                    for aid in other_advisories:
                        if not self._closes(aid, version):
                            adv = self.advisories[aid]
                            due = fix_by_day(day, adv["severity"])
                            opened_weight += self._exposure_weight(
                                dep, adv, {"fix_by": due}, day)
                    score = closed_weight - opened_weight
                    if best_version is None or score > best_score or \
                            (score == best_score and version_tuple > best_tuple):
                        best_score = score
                        best_version = version
                        best_tuple = version_tuple
                if best_version is not None:
                    candidates.append((best_score, dep_id, package, best_version))
        candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
        chosen = candidates[:slots]
        upgrades = [{"deployment_id": dep_id, "package": package, "version": version}
                    for _, dep_id, package, version in chosen]
        upgrades.sort(key=lambda u: (u["deployment_id"], u["package"]))
        return upgrades

    # ---- summary -----------------------------------------------------------------------

    def summary(self, caller: dict):
        with self.lock:
            self._require_role(caller, "ops")
            day = self.highest_day
            open_count = 0
            overdue = 0
            exploited_open = 0
            risk = 0
            for dep_id, held in self.open_exposures.items():
                dep = self.deployments.get(dep_id)
                if dep is None:
                    continue
                for advisory_id, exposure in held.items():
                    adv = self.advisories[advisory_id]
                    open_count += 1
                    if day > exposure["fix_by"]:
                        overdue += 1
                    if adv["exploited_day"] is not None:
                        exploited_open += 1
                    risk += self._exposure_weight(dep, adv, exposure, day)
            return 200, {"day": day, "open_exposures": open_count, "overdue": overdue,
                         "exploited_open": exploited_open, "risk": risk}
