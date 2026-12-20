"""Domain state, check ordering, and endpoint operations (stage 2)."""
from __future__ import annotations

import bisect
import heapq
import json
import re
import threading
from contextlib import contextmanager
from urllib.parse import parse_qsl

from .errors import ApiError, validation_failed
from .schema import (
    validate_advisory_body, validate_change_body, validate_freeze_body,
    validate_plan_body, validate_release_body, validate_reset_body, validate_scan_body,
    validate_token_body, validate_yank_body,
)
from .store import Store, canonical, day_text, json_dump
from .transfer import make_export, read_export
from .validation import (
    ECOSYSTEM_SET, ID_RE, ValidationError, check_day, check_exact_keys, check_id,
    fix_by_day, in_ranges, parse_version, parsed_ranges, range_bounds,
)

LIMIT_RE = re.compile(r"[0-9]+")


class RWLock:
    """Readers share the state; a writer excludes readers and other writers (A-1)."""

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._readers = 0
        self._writer = False
        self._waiting_writers = 0

    @contextmanager
    def read(self):
        with self._cond:
            while self._writer or self._waiting_writers:
                self._cond.wait()
            self._readers += 1
        try:
            yield
        finally:
            with self._cond:
                self._readers -= 1
                if self._readers == 0:
                    self._cond.notify_all()

    @contextmanager
    def write(self):
        with self._cond:
            self._waiting_writers += 1
            try:
                while self._writer or self._readers:
                    self._cond.wait()
                self._writer = True
            finally:
                self._waiting_writers -= 1
        try:
            yield
        finally:
            with self._cond:
                self._writer = False
                self._cond.notify_all()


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


class ExposureService:
    def __init__(self, db_path: str) -> None:
        self.rw = RWLock()
        self.store = Store(db_path)
        self._load()

    def _load(self) -> None:
        state = self.store.load_state()
        self.highest_day = state["highest_day"]
        self.teams = state["teams"]
        self.roles = state["roles"]
        self.used_tokens = state["used_tokens"]
        self.deployments = state["deployments"]
        self.releases = {}
        self.release_sorted = {}
        for item in state["releases"]:
            key = (item["ecosystem"], item["package"])
            order = parse_version(item["ecosystem"], item["version"])
            self.releases.setdefault(key, {})[order] = item["version"]
            self.release_sorted.setdefault(key, []).append((order, item["version"]))
        for entries in self.release_sorted.values():
            entries.sort(key=lambda entry: entry[0])
        self.advisories = state["advisories"]
        self.advisories_by_package = state["advisories_by_package"]
        self.open_exposures = state["open_exposures"]
        self.planned_days = state["planned_days"]
        self.yanked = {}
        for yank in state["yanks"]:
            key = (yank["ecosystem"], yank["package"])
            order = parse_version(yank["ecosystem"], yank["version"])
            self.yanked.setdefault(key, set()).add(order)
        self.freezes = state["freezes"]
        self.idempotency = state["idempotency"]
        self._target_cache = {}
        self.token_by_value = {}
        for team_id, token in self.teams.items():
            self.token_by_value[token] = {"kind": "team", "team_id": team_id}
        for role, token in self.roles.items():
            self.token_by_value[token] = {"kind": "role", "role": role}

    # ---- helpers -----------------------------------------------------------------------

    def authenticate(self, token: str | None) -> dict | None:
        if token is None:
            return None
        with self.rw.read():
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
        packages = []
        for (ecosystem, package) in sorted(dep["packages"]):
            packages.append({
                "ecosystem": ecosystem, "package": package,
                "version": dep["packages"][(ecosystem, package)],
            })
        return {
            "deployment_id": dep["deployment_id"],
            "team_id": dep["team_id"],
            "criticality": dep["criticality"],
            "windows": list(dep["windows"]),
            "packages": packages,
            "last_scan_day": dep["last_scan_day"],
        }

    def _advisory_view(self, adv: dict) -> dict:
        return {
            "advisory_id": adv["advisory_id"], "ecosystem": adv["ecosystem"],
            "package": adv["package"], "ranges": [dict(r) for r in adv["ranges"]],
            "severity": adv["severity"], "likelihood": adv["likelihood"],
            "published_day": adv["published_day"], "exploited_day": adv["exploited_day"],
        }

    def _stale(self, day: int) -> None:
        if day < self.highest_day:
            raise ApiError(409, "stale_time", "day is lower than the highest accepted day")

    def _frozen_on(self, deployment_id: str, day: int) -> bool:
        for freeze in self.freezes.get(deployment_id, ()):
            if freeze["from"] <= day <= freeze["until"]:
                return True
        return False

    def _target_versions(self, key: tuple[str, str]) -> list[tuple]:
        cached = self._target_cache.get(key)
        if cached is None:
            gone = self.yanked.get(key, ())
            cached = [(order, version) for order, version in self.release_sorted.get(key, ())
                      if order not in gone]
            self._target_cache[key] = cached
        return cached

    def _invalidate_targets(self, key: tuple[str, str]) -> None:
        self._target_cache.pop(key, None)

    # ---- test endpoints ----------------------------------------------------------------

    def reset(self, raw: bytes) -> None:
        body = parse_object(raw)
        try:
            reset = validate_reset_body(body)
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
            "token_grants": [], "exposures": [], "plans": [], "yanks": [], "freezes": [],
            "idempotency": [],
        }
        with self.rw.write():
            self.store.replace_all(state)
            self._load()

    def export(self) -> dict:
        with self.rw.write():
            return make_export(self.store.export_state())

    def import_state(self, raw: bytes) -> None:
        document = parse_object(raw)
        try:
            state = read_export(document)
        except ValidationError as error:
            raise validation_failed(str(error)) from None
        with self.rw.write():
            self.store.replace_all(state)
            self._load()

    # ---- tokens ------------------------------------------------------------------------

    def post_tokens(self, caller: dict, raw: bytes, idem_header: str | None, path: str):
        with self.rw.write():
            self._require_role(caller, "ops")
            body = parse_object(raw)
            try:
                v = validate_token_body(body)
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
        with self.rw.write():
            self._require_role(caller, "feed")
            body = parse_object(raw)
            try:
                v = validate_release_body(body)
            except ValidationError as error:
                raise validation_failed(str(error)) from None
            key = (v["ecosystem"], v["package"])
            order = parse_version(v["ecosystem"], v["version"])

            def handler(conn):
                self._stale(v["day"])
                if order in self.releases.get(key, {}):
                    raise ApiError(409, "already_released", "this version is already released")
                conn.execute(
                    "INSERT INTO releases(ecosystem, package, version, day) VALUES(?, ?, ?, ?)",
                    (v["ecosystem"], v["package"], v["version"], day_text(v["day"])))
                response = {"release": {
                    "ecosystem": v["ecosystem"], "package": v["package"],
                    "version": v["version"], "day": v["day"],
                }}

                def after():
                    self.releases.setdefault(key, {})[order] = v["version"]
                    bisect.insort(self.release_sorted.setdefault(key, []),
                                  (order, v["version"]))
                    self._invalidate_targets(key)
                return 201, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    # ---- advisories --------------------------------------------------------------------

    def post_advisories(self, caller: dict, raw: bytes, idem_header: str | None, path: str):
        with self.rw.write():
            self._require_role(caller, "feed")
            body = parse_object(raw)
            try:
                v = validate_advisory_body(body)
            except ValidationError as error:
                raise validation_failed(str(error)) from None
            key = (v["ecosystem"], v["package"])

            def handler(conn):
                self._stale(v["day"])
                if v["advisory_id"] in self.advisories:
                    raise ApiError(409, "already_exists", "this advisory already exists")
                record = {
                    "advisory_id": v["advisory_id"], "ecosystem": v["ecosystem"],
                    "package": v["package"], "ranges": v["ranges"],
                    "severity": v["severity"], "likelihood": v["likelihood"],
                    "published_day": v["day"], "exploited_day": None,
                }
                conn.execute(
                    "INSERT INTO advisories(advisory_id, ecosystem, package, ranges, severity, "
                    "likelihood, published_day, exploited_day) VALUES(?, ?, ?, ?, ?, ?, ?, NULL)",
                    (record["advisory_id"], record["ecosystem"], record["package"],
                     json_dump(record["ranges"]), record["severity"], record["likelihood"],
                     day_text(record["published_day"])))
                opened = []
                for dep_id, dep in self.deployments.items():
                    running = dep["packages"].get(key)
                    if running is not None and in_ranges(v["ecosystem"], running, record["ranges"]):
                        if record["advisory_id"] in self.open_exposures.get(dep_id, {}):
                            continue
                        due = fix_by_day(v["day"], record["severity"])
                        conn.execute(
                            "INSERT INTO exposures(deployment_id, advisory_id, ecosystem, package, "
                            "version, opened_day, fix_by, closed_day) "
                            "VALUES(?, ?, ?, ?, ?, ?, ?, NULL)",
                            (dep_id, record["advisory_id"], v["ecosystem"], v["package"],
                             running, day_text(v["day"]), day_text(due)))
                        opened.append((dep_id, record["advisory_id"], v["ecosystem"],
                                       v["package"], running, v["day"], due))
                response = {"advisory": self._advisory_view(record)}

                def after():
                    self.advisories[record["advisory_id"]] = record
                    self.advisories_by_package.setdefault(key, []).append(record["advisory_id"])
                    for dep_id, aid, eco, package, version, opened_day, due in opened:
                        self.open_exposures.setdefault(dep_id, {})[aid] = {
                            "deployment_id": dep_id, "advisory_id": aid, "ecosystem": eco,
                            "package": package, "version": version, "opened_day": opened_day,
                            "fix_by": due,
                        }
                return 201, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    def post_advisory_exploited(self, caller: dict, advisory_id: str, raw: bytes,
                                idem_header: str | None, path: str):
        with self.rw.write():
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
        with self.rw.read():
            self._require_role(caller, "ops")
            self._check_path_id(advisory_id, "advisory_id")
            adv = self.advisories.get(advisory_id)
            if adv is None:
                raise ApiError(404, "not_found", "unknown advisory")
            return 200, {"advisory": self._advisory_view(adv)}

    # ---- deployments and scans ---------------------------------------------------------

    def post_scan(self, caller: dict, deployment_id: str, raw: bytes,
                  idem_header: str | None, path: str):
        with self.rw.write():
            self._require_role(caller, "scanner")
            self._check_path_id(deployment_id, "deployment_id")
            if deployment_id not in self.deployments:
                raise ApiError(404, "not_found", "unknown deployment")
            body = parse_object(raw)
            try:
                v = validate_scan_body(body)
            except ValidationError as error:
                raise validation_failed(str(error)) from None

            def handler(conn):
                self._stale(v["day"])
                for item in v["packages"]:
                    key = (item["ecosystem"], item["package"])
                    order = parse_version(item["ecosystem"], item["version"])
                    if order not in self.releases.get(key, {}):
                        raise ApiError(409, "unknown_release", "package version is not released")
                day = v["day"]
                dep = self.deployments[deployment_id]
                new_pkgs = {(item["ecosystem"], item["package"]): item["version"]
                            for item in v["packages"]}
                new_holding = {}
                for item in v["packages"]:
                    key = (item["ecosystem"], item["package"])
                    for aid in self.advisories_by_package.get(key, ()):
                        adv = self.advisories[aid]
                        if in_ranges(item["ecosystem"], item["version"], adv["ranges"]):
                            new_holding[aid] = (key, item["version"])
                existing = self.open_exposures.get(deployment_id, {})
                to_close = [aid for aid in existing if aid not in new_holding]
                to_update = []
                for aid in existing:
                    if aid in new_holding and existing[aid]["version"] != new_holding[aid][1]:
                        to_update.append((aid, new_holding[aid][1]))
                to_open = []
                for aid, (key, version) in new_holding.items():
                    if aid not in existing:
                        adv = self.advisories[aid]
                        to_open.append((aid, key[0], key[1], version, day,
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
                for aid, eco, package, version, opened_day, due in to_open:
                    conn.execute(
                        "INSERT INTO exposures(deployment_id, advisory_id, ecosystem, package, "
                        "version, opened_day, fix_by, closed_day) "
                        "VALUES(?, ?, ?, ?, ?, ?, ?, NULL)",
                        (deployment_id, aid, eco, package, version, day_text(opened_day),
                         day_text(due)))
                response = {"deployment": {
                    "deployment_id": deployment_id, "team_id": dep["team_id"],
                    "criticality": dep["criticality"], "windows": list(dep["windows"]),
                    "packages": [{"ecosystem": item["ecosystem"], "package": item["package"],
                                  "version": item["version"]} for item in v["packages"]],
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
                    for aid, eco, package, version, opened_day, due in to_open:
                        held[aid] = {
                            "deployment_id": deployment_id, "advisory_id": aid,
                            "ecosystem": eco, "package": package, "version": version,
                            "opened_day": opened_day, "fix_by": due,
                        }
                    if not held:
                        self.open_exposures.pop(deployment_id, None)
                return 200, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    def get_deployment(self, caller: dict, deployment_id: str):
        with self.rw.read():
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
        with self.rw.write():
            self._require_role(caller, "ops")
            self._check_path_id(deployment_id, "deployment_id")
            if deployment_id not in self.deployments:
                raise ApiError(404, "not_found", "unknown deployment")
            body = parse_object(raw)
            try:
                v = validate_change_body(body)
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
                    "packages": [{"ecosystem": eco, "package": pkg,
                                  "version": dep["packages"][(eco, pkg)]}
                                 for eco, pkg in sorted(dep["packages"])],
                    "last_scan_day": dep["last_scan_day"],
                }}

                def after():
                    dep["criticality"] = criticality
                    dep["windows"] = list(windows)
                return 200, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    # ---- exposures ---------------------------------------------------------------------

    def list_exposures(self, caller: dict, query: str):
        with self.rw.read():
            return self._list_exposures_locked(caller, query)

    def _list_exposures_locked(self, caller: dict, query: str):
        self._require_ops_or_team(caller)
        pairs = parse_qsl(query, keep_blank_values=True)
        known = {"deployment_id", "limit", "after", "ecosystem"}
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
        ecosystem_filter = None
        if "ecosystem" in params:
            text = params["ecosystem"]
            if text not in ECOSYSTEM_SET:
                raise validation_failed("ecosystem must be plain, wren, heron or crane")
            ecosystem_filter = text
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
                if ecosystem_filter is not None and exp["ecosystem"] != ecosystem_filter:
                    continue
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
                "ecosystem": exp["ecosystem"], "package": exp["package"],
                "version": exp["version"], "opened_day": exp["opened_day"],
                "fix_by": exp["fix_by"],
                "exploited": adv["exploited_day"] is not None,
                "overdue": self.highest_day > exp["fix_by"],
            })
        return 200, {"exposures": out, "has_more": has_more}

    # ---- plans -------------------------------------------------------------------------

    def post_plans(self, caller: dict, raw: bytes, idem_header: str | None, path: str):
        with self.rw.write():
            self._require_role(caller, "ops")
            body = parse_object(raw)
            try:
                v = validate_plan_body(body)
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

    def _closes_any(self, ecosystem: str, version: str, held: dict) -> bool:
        for advisory_id in held:
            if not in_ranges(ecosystem, version, self.advisories[advisory_id]["ranges"]):
                return True
        return False

    def _make_plan(self, day: int, slots: int) -> list[dict]:
        if slots <= 0:
            return []
        weekday = day % 7
        eligible = []
        for dep_id, dep in self.deployments.items():
            if weekday not in dep["windows"] or self._frozen_on(dep_id, day):
                continue
            held = self.open_exposures.get(dep_id)
            if held:
                eligible.append((dep_id, dep, held))
        if not eligible:
            return []

        # Per-plan package cache: target versions (non-yanked, sorted) and advisory
        # coverage intervals over those target indices.
        package_cache: dict[tuple[str, str], tuple[list, list, dict]] = {}

        def package_data(key):
            cached = package_cache.get(key)
            if cached is not None:
                return cached
            targets = self._target_versions(key)
            orders = [item[0] for item in targets]
            total = len(targets)
            intervals_by_adv = {}
            if total:
                ecosystem = key[0]
                for advisory_id in self.advisories_by_package.get(key, ()):
                    advisory = self.advisories[advisory_id]
                    ranges = parsed_ranges(ecosystem, range_bounds(advisory["ranges"]))
                    spans = []
                    for introduced, fixed in ranges:
                        start = 0 if introduced is None else bisect.bisect_left(orders, introduced)
                        end = total if fixed is None else bisect.bisect_left(orders, fixed)
                        if start < end:
                            spans.append((start, end))
                    spans.sort()
                    merged = []
                    for start, end in spans:
                        if merged and start <= merged[-1][1]:
                            if end > merged[-1][1]:
                                merged[-1] = (merged[-1][0], end)
                        else:
                            merged.append((start, end))
                    intervals_by_adv[advisory_id] = merged
            cached = (targets, orders, intervals_by_adv)
            package_cache[key] = cached
            return cached

        pair_held: dict[tuple[str, tuple[str, str]], dict] = {}
        pair_close: dict[tuple[str, tuple[str, str]], tuple[int, int]] = {}
        pair_scores: dict[tuple[str, tuple[str, str]], tuple[int, list[int]]] = {}
        deps_by_key: dict[tuple[str, str], list[str]] = {}
        group_benefit: dict[tuple[str, str], list[int]] = {}
        plain_candidates = []
        np_keys: set[tuple[str, str]] = set()

        for dep_id, dep, held in eligible:
            held_by_key: dict[tuple[str, str], dict] = {}
            for advisory_id, exposure in held.items():
                key = (exposure["ecosystem"], exposure["package"])
                held_by_key.setdefault(key, {})[advisory_id] = exposure
            for key, held_for_pkg in held_by_key.items():
                running = dep["packages"].get(key)
                if running is None:
                    continue
                ecosystem, _ = key
                try:
                    running_order = parse_version(ecosystem, running)
                except ValidationError:
                    continue
                targets, orders, intervals_by_adv = package_data(key)
                total = len(targets)
                start_idx = bisect.bisect_right(orders, running_order)
                if start_idx >= total:
                    continue
                diff = [0] * (total + 1)
                closed_delta = [0] * (total + 1)
                for advisory_id in self.advisories_by_package.get(key, ()):
                    advisory = self.advisories[advisory_id]
                    intervals = intervals_by_adv.get(advisory_id, ())
                    exploited = (advisory["exploited_day"] is not None and
                                 advisory["exploited_day"] <= day)
                    expl_factor = 10 if exploited else 1
                    exposure = held_for_pkg.get(advisory_id)
                    if exposure is not None:
                        overdue = day > exposure["fix_by"]
                        coefficient = advisory["severity"] * expl_factor * (5 if overdue else 1)
                        if coefficient:
                            diff[0] += coefficient
                            diff[total] -= coefficient
                            for start, end in intervals:
                                diff[start] -= coefficient
                                diff[end] += coefficient
                        closed_delta[0] += 1
                        closed_delta[total] -= 1
                        for start, end in intervals:
                            closed_delta[start] -= 1
                            closed_delta[end] += 1
                    else:
                        if not intervals:
                            continue
                        coefficient = advisory["severity"] * expl_factor
                        for start, end in intervals:
                            diff[start] -= coefficient
                            diff[end] += coefficient
                criticality = dep["criticality"]
                running_sum = 0
                closed_sum = 0
                best_pos_score = None
                best_pos_idx = None
                best_close_score = None
                best_close_idx = None
                scores_slice = [] if ecosystem != "plain" else None
                for index in range(total):
                    running_sum += diff[index]
                    closed_sum += closed_delta[index]
                    if index < start_idx:
                        continue
                    score = running_sum * criticality
                    if scores_slice is not None:
                        scores_slice.append(score)
                    if score > 0 and (best_pos_score is None or score > best_pos_score):
                        best_pos_score = score
                        best_pos_idx = index
                    if closed_sum > 0 and (best_close_score is None or score > best_close_score):
                        best_close_score = score
                        best_close_idx = index
                pair = (dep_id, key)
                pair_held[pair] = held_for_pkg
                if best_close_idx is not None:
                    pair_close[pair] = (best_close_score, best_close_idx)
                if ecosystem == "plain":
                    if best_pos_idx is not None:
                        spelling = targets[best_pos_idx][1]
                        plain_candidates.append(
                            (-best_pos_score, dep_id, key, best_pos_idx, spelling))
                else:
                    pair_scores[pair] = (start_idx, scores_slice)
                    deps_by_key.setdefault(key, []).append(dep_id)
                    arr = group_benefit.setdefault(key, [0] * total)
                    for offset, score in enumerate(scores_slice):
                        if score > 0:
                            arr[start_idx + offset] += score
                    np_keys.add(key)

        upgrades: list[dict] = []
        done: set[tuple[str, tuple[str, str]]] = set()

        def add_upgrade(dep_id: str, key: tuple[str, str], spelling: str) -> None:
            upgrades.append({
                "deployment_id": dep_id, "ecosystem": key[0], "package": key[1],
                "version": spelling,
            })
            done.add((dep_id, key))

        # Greedy positive-value selection: plain upgrades cost one slot each; non-plain
        # groups share one slot and take every available deployment with positive value.
        plain_candidates.sort(key=lambda item: (item[0], item[1], item[2][0], item[2][1],
                                                item[3]))
        plain_ptr = 0
        cost = 0
        while cost < slots:
            while plain_ptr < len(plain_candidates) and \
                    (plain_candidates[plain_ptr][1], plain_candidates[plain_ptr][2]) in done:
                plain_ptr += 1
            best_score = 0
            best_kind = None
            best_payload = None
            best_tie = None
            if plain_ptr < len(plain_candidates):
                neg_score, dep_id, key, index, spelling = plain_candidates[plain_ptr]
                best_score = -neg_score
                best_kind = "plain"
                best_payload = (dep_id, key, index, spelling)
                best_tie = (0, dep_id, key[0], key[1], spelling)
            for key in sorted(np_keys):
                arr = group_benefit[key]
                local_best = 0
                local_idx = -1
                for index, value in enumerate(arr):
                    if value > local_best:
                        local_best = value
                        local_idx = index
                if local_idx < 0:
                    continue
                targets = package_data(key)[0]
                spelling = targets[local_idx][1]
                tie = (1, key[0], key[1], spelling)
                if local_best > best_score or (local_best == best_score and local_best > 0 and
                                               (best_tie is None or tie < best_tie)):
                    best_score = local_best
                    best_kind = "group"
                    best_payload = (key, local_idx, spelling)
                    best_tie = tie
            if best_kind is None or best_score <= 0:
                break
            if best_kind == "plain":
                dep_id, key, _index, spelling = best_payload
                add_upgrade(dep_id, key, spelling)
                cost += 1
                continue
            key, index, spelling = best_payload
            arr = group_benefit[key]
            for dep_id in deps_by_key.get(key, ()):
                pair = (dep_id, key)
                if pair in done:
                    continue
                start_idx, scores_slice = pair_scores[pair]
                if index < start_idx:
                    continue
                score = scores_slice[index - start_idx]
                if score > 0:
                    add_upgrade(dep_id, key, spelling)
                    for offset, value in enumerate(scores_slice):
                        if value > 0:
                            arr[start_idx + offset] -= value
            cost += 1

        # Rule 4: while the plan uses fewer slots than allowed, every open exposure that
        # some allowed upgrade could close must have an upgrade for its deployment/package.
        selected_groups: dict[tuple[str, str], list[tuple[int, str]]] = {}
        for upgrade in upgrades:
            if upgrade["ecosystem"] != "plain":
                key = (upgrade["ecosystem"], upgrade["package"])
                order = parse_version(upgrade["ecosystem"], upgrade["version"])
                targets = package_data(key)[0]
                orders = [item[0] for item in targets]
                index = bisect.bisect_left(orders, order)
                entry = (index, upgrade["version"])
                entries = selected_groups.setdefault(key, [])
                if entry not in entries:
                    entries.append(entry)

        uncovered: set[tuple[str, tuple[str, str]]] = {
            pair for pair in pair_close if pair not in done}
        by_key: dict[tuple[str, str], set] = {}
        for pair in uncovered:
            by_key.setdefault(pair[1], set()).add(pair)
        new_heap = []
        for dep_id, key in uncovered:
            score, index = pair_close[(dep_id, key)]
            spelling = package_data(key)[0][index][1]
            tie = (dep_id, key[0], key[1], spelling)
            new_heap.append((-score, tie, dep_id, key, index, spelling))
        heapq.heapify(new_heap)
        free_heap = []

        def retire(pair) -> None:
            if pair in uncovered:
                uncovered.discard(pair)
                bucket = by_key.get(pair[1])
                if bucket is not None:
                    bucket.discard(pair)
                    if not bucket:
                        by_key.pop(pair[1], None)

        def best_free(pair):
            dep_id, key = pair
            if key[0] == "plain":
                return None
            groups = selected_groups.get(key)
            if not groups:
                return None
            scores_info = pair_scores.get(pair)
            if scores_info is None:
                return None
            start_idx, scores_slice = scores_info
            best = None
            for index, spelling in groups:
                if index < start_idx:
                    continue
                if not self._closes_any(key[0], spelling, pair_held[pair]):
                    continue
                score = scores_slice[index - start_idx]
                tie = (dep_id, key[0], key[1], spelling)
                if best is None or score > best[0] or (score == best[0] and tie < best[1]):
                    best = (score, tie, dep_id, key, index, spelling)
            return best

        def push_free_for_key(key) -> None:
            for pair in list(by_key.get(key, ())):
                option = best_free(pair)
                if option is not None:
                    score, tie, dep_id, k, index, spelling = option
                    heapq.heappush(free_heap, (-score, tie, dep_id, k, index, spelling))

        for key in list(selected_groups):
            push_free_for_key(key)

        while cost < slots and uncovered:
            free_option = None
            while free_heap:
                neg_score, tie, dep_id, key, index, spelling = free_heap[0]
                pair = (dep_id, key)
                if pair not in uncovered:
                    heapq.heappop(free_heap)
                    continue
                groups = selected_groups.get(key)
                if not groups or (index, spelling) not in groups or \
                        not self._closes_any(key[0], spelling, pair_held[pair]):
                    heapq.heappop(free_heap)
                    continue
                free_option = heapq.heappop(free_heap)
                break
            if free_option is not None:
                neg_score, tie, dep_id, key, index, spelling = free_option
                add_upgrade(dep_id, key, spelling)
                pair = (dep_id, key)
                retire(pair)
                start_idx, scores_slice = pair_scores[pair]
                score = scores_slice[index - start_idx]
                if score > 0:
                    arr = group_benefit[key]
                    for offset, value in enumerate(scores_slice):
                        if value > 0:
                            arr[start_idx + offset] -= value
                continue
            choice = None
            while new_heap:
                item = heapq.heappop(new_heap)
                neg_score, tie, dep_id, key, index, spelling = item
                if (dep_id, key) not in uncovered:
                    continue
                choice = item
                break
            if choice is None:
                break
            neg_score, tie, dep_id, key, index, spelling = choice
            if key[0] == "plain":
                add_upgrade(dep_id, key, spelling)
                retire((dep_id, key))
                cost += 1
                continue
            arr = group_benefit[key]
            for other_id in deps_by_key.get(key, ()):
                pair = (other_id, key)
                if pair in done:
                    continue
                start_idx, scores_slice = pair_scores[pair]
                if index < start_idx:
                    continue
                score = scores_slice[index - start_idx]
                if score > 0 or other_id == dep_id:
                    add_upgrade(other_id, key, spelling)
                    retire(pair)
                    for offset, value in enumerate(scores_slice):
                        if value > 0:
                            arr[start_idx + offset] -= value
            entries = selected_groups.setdefault(key, [])
            entry = (index, spelling)
            if entry not in entries:
                entries.append(entry)
                push_free_for_key(key)
            cost += 1

        upgrades.sort(key=lambda u: (u["deployment_id"], u["ecosystem"], u["package"]))
        return upgrades

    # ---- yanks and freezes -------------------------------------------------------------

    def post_yanks(self, caller: dict, raw: bytes, idem_header: str | None, path: str):
        with self.rw.write():
            self._require_role(caller, "feed")
            body = parse_object(raw)
            try:
                v = validate_yank_body(body)
            except ValidationError as error:
                raise validation_failed(str(error)) from None
            key = (v["ecosystem"], v["package"])
            order = parse_version(v["ecosystem"], v["version"])

            def handler(conn):
                self._stale(v["day"])
                spelling = self.releases.get(key, {}).get(order)
                if spelling is None:
                    raise ApiError(409, "unknown_release", "package version is not released")
                if order in self.yanked.get(key, set()):
                    raise ApiError(409, "already_yanked", "this release is already yanked")
                conn.execute(
                    "INSERT INTO yanks(ecosystem, package, version, day) VALUES(?, ?, ?, ?)",
                    (v["ecosystem"], v["package"], spelling, day_text(v["day"])))
                response = {"yank": {"ecosystem": v["ecosystem"], "package": v["package"],
                                     "version": spelling, "day": v["day"]}}

                def after():
                    self.yanked.setdefault(key, set()).add(order)
                    self._invalidate_targets(key)
                return 200, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    def post_freezes(self, caller: dict, raw: bytes, idem_header: str | None, path: str):
        with self.rw.write():
            self._require_ops_or_team(caller)
            body = parse_object(raw)
            try:
                v = validate_freeze_body(body)
            except ValidationError as error:
                raise validation_failed(str(error)) from None

            def handler(conn):
                self._stale(v["day"])
                dep = self.deployments.get(v["deployment_id"])
                if dep is None:
                    raise ApiError(404, "not_found", "unknown deployment")
                if caller["kind"] == "team" and dep["team_id"] != caller["team_id"]:
                    raise ApiError(404, "not_found", "unknown deployment")
                conn.execute(
                    "INSERT INTO freezes(deployment_id, from_day, until_day, day) "
                    "VALUES(?, ?, ?, ?)",
                    (v["deployment_id"], day_text(v["from"]), day_text(v["until"]),
                     day_text(v["day"])))
                response = {"freeze": {
                    "deployment_id": v["deployment_id"], "from": v["from"],
                    "until": v["until"], "day": v["day"],
                }}

                def after():
                    self.freezes.setdefault(v["deployment_id"], []).append(
                        {"from": v["from"], "until": v["until"], "day": v["day"]})
                return 201, response, after

            return self._idempotent(caller, path, body, idem_header, handler)

    # ---- summary -----------------------------------------------------------------------

    def _exposure_weight(self, dep: dict, adv: dict, exposure: dict, day: int) -> int:
        exploited = adv["exploited_day"] is not None and adv["exploited_day"] <= day
        late = day > exposure["fix_by"]
        return dep["criticality"] * adv["severity"] * (10 if exploited else 1) * \
            (5 if late else 1)

    def summary(self, caller: dict):
        with self.rw.read():
            return 200, self._summary_locked(caller)

    def _summary_locked(self, caller: dict) -> dict:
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
        return {"day": day, "open_exposures": open_count, "overdue": overdue,
                "exploited_open": exploited_open, "risk": risk}

    def dashboard_fleet(self, token: str | None, query: str) -> dict:
        """Page-backing read that always answers 200 JSON so the browser logs no failed load."""
        with self.rw.read():
            caller = self.token_by_value.get(token) if token is not None else None
            if caller is None:
                return {"ok": False, "error": {"code": "unauthenticated",
                                               "message": "Token is missing or unknown."}}
            if caller["kind"] != "role" or caller["role"] != "ops":
                return {"ok": False, "error": {"code": "forbidden",
                                               "message": "Token is not the operations token."}}
            pairs = parse_qsl(query, keep_blank_values=True)
            ecosystem = None
            seen = False
            for name, value in pairs:
                if name != "ecosystem":
                    continue
                if seen:
                    return {"ok": False, "error": {"code": "validation_failed",
                                                   "message": "ecosystem is repeated"}}
                seen = True
                if value not in ECOSYSTEM_SET:
                    return {"ok": False, "error": {
                        "code": "validation_failed",
                        "message": "ecosystem must be plain, wren, heron or crane"}}
                ecosystem = value
            summary = self._summary_locked(caller)
            exposure_query = "limit=50"
            if ecosystem is not None:
                exposure_query += "&ecosystem=" + ecosystem
            status, page = self._list_exposures_locked(caller, exposure_query)
            if status != 200:
                return {"ok": False, "error": {"code": "internal_error",
                                               "message": "Could not read exposures."}}
            # Decimal strings keep arbitrary-size days exact in the browser.
            summary_text = {field: str(value) for field, value in summary.items()}
            rows = [{**row, "fix_by": str(row["fix_by"])} for row in page["exposures"]]
            return {"ok": True, "summary": summary_text, "exposures": rows}
