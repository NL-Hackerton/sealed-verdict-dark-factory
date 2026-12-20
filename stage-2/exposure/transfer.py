"""Export document formats and strict import validation (stage 1 and stage 2)."""
from __future__ import annotations

import hashlib
import json

from .schema import (
    record_advisory, record_exposure, record_freeze, record_package, record_release,
    record_upgrade, record_yank, validate_change_body,
)
from .store import canonical
from .validation import (
    ValidationError, check_criticality, check_day, check_exact_keys, check_id,
    check_package, check_ranges, check_version, check_windows, fix_by_day, in_ranges,
    is_int, parse_version,
)

FORMAT = "exposure-stage2-export"
VERSION = 2
STAGE1_FORMAT = "exposure-stage1-export"
STAGE1_VERSION = 1

STATE_KEYS_V2 = (
    "highest_day", "teams", "roles", "used_tokens", "deployments", "releases",
    "advisories", "scans", "changes", "token_grants", "exposures", "plans", "yanks",
    "freezes", "idempotency",
)
STATE_KEYS_V1 = (
    "highest_day", "teams", "roles", "used_tokens", "deployments", "releases",
    "advisories", "scans", "changes", "token_grants", "exposures", "plans", "idempotency",
)


def make_export(state: dict) -> dict:
    return {
        "format": FORMAT,
        "version": VERSION,
        "checksum": hashlib.sha256(canonical(state).encode("utf-8")).hexdigest(),
        "state": state,
    }


def read_export(document) -> dict:
    check_exact_keys(document, ("format", "version", "checksum", "state"))
    fmt, version = document["format"], document["version"]
    if not is_int(version):
        raise ValidationError("bad export version")
    if fmt == FORMAT and version == VERSION:
        iface = _validate_v2
    elif fmt == STAGE1_FORMAT and version == STAGE1_VERSION:
        iface = _validate_v1_migrate
    else:
        raise ValidationError("unknown export format")
    if not isinstance(document["checksum"], str):
        raise ValidationError("bad checksum")
    state = document["state"]
    if not isinstance(state, dict):
        raise ValidationError("bad state")
    expected = hashlib.sha256(canonical(state).encode("utf-8")).hexdigest()
    if document["checksum"] != expected:
        raise ValidationError("checksum mismatch")
    return iface(state)


def _list(value, what: str) -> list:
    if not isinstance(value, list):
        raise ValidationError(f"{what} must be a list")
    return value


def _identity(state: dict):
    teams = []
    team_ids: set[str] = set()
    tokens: set[str] = set()
    for team in _list(state["teams"], "teams"):
        check_exact_keys(team, ("team_id", "token"))
        team_id = check_id(team["team_id"], "team_id")
        token = team["token"]
        if not isinstance(token, str) or not token:
            raise ValidationError("bad team token")
        if team_id in team_ids or token in tokens:
            raise ValidationError("duplicate team or token")
        team_ids.add(team_id)
        tokens.add(token)
        teams.append({"team_id": team_id, "token": token})
    roles_in = state["roles"]
    check_exact_keys(roles_in, ("feed", "scanner", "ops"))
    roles = {}
    for role in ("feed", "scanner", "ops"):
        token = roles_in[role]
        if not isinstance(token, str) or not token or token in tokens:
            raise ValidationError("bad role token")
        tokens.add(token)
        roles[role] = token
    used_tokens = []
    used_set: set[str] = set()
    for token in _list(state["used_tokens"], "used_tokens"):
        if not isinstance(token, str) or not token or token in used_set:
            raise ValidationError("bad used token")
        used_set.add(token)
        used_tokens.append(token)
    if not tokens <= used_set:
        raise ValidationError("current tokens missing from used_tokens")
    return teams, roles, used_tokens, used_set, team_ids


def _changes_valid(change, deployment_ids: set[str], highest: int) -> dict:
    check_exact_keys(change, ("deployment_id", "day", "body"))
    dep_id = check_id(change["deployment_id"], "deployment_id")
    if dep_id not in deployment_ids:
        raise ValidationError("change names unknown deployment")
    day = check_day(change["day"])
    if day > highest:
        raise ValidationError("change day above highest day")
    body = validate_change_body(change["body"])
    if body["day"] != day:
        raise ValidationError("change day mismatch")
    return {"deployment_id": dep_id, "day": day, "body": body}


def _token_grants_valid(grants, team_ids, used_set, highest) -> list:
    out = []
    previous_day = -1
    for grant in _list(grants, "token_grants"):
        check_exact_keys(grant, ("day", "kind", "target", "token"))
        day = check_day(grant["day"])
        if day > highest:
            raise ValidationError("token grant day above highest day")
        if day < previous_day:
            raise ValidationError("token grant days are not in order")
        previous_day = day
        kind, target, token = grant["kind"], grant["target"], grant["token"]
        if kind == "team":
            if not isinstance(target, str) or target not in team_ids:
                raise ValidationError("bad token grant target")
        elif kind == "role":
            if target not in ("feed", "scanner", "ops"):
                raise ValidationError("bad token grant target")
        else:
            raise ValidationError("bad token grant kind")
        if not isinstance(token, str) or not token or token not in used_set:
            raise ValidationError("bad token grant token")
        out.append({"day": day, "kind": kind, "target": target, "token": token})
    return out


def _idempotency_valid(entries) -> list:
    out = []
    seen: set[tuple[str, str]] = set()
    for entry in _list(entries, "idempotency"):
        check_exact_keys(entry, ("caller", "key", "path", "body", "status", "response"))
        caller, key, path = entry["caller"], entry["key"], entry["path"]
        body, status, response = entry["body"], entry["status"], entry["response"]
        if not isinstance(caller, str) or not caller:
            raise ValidationError("bad idempotency caller")
        if not isinstance(key, str) or not 1 <= len(key) <= 200:
            raise ValidationError("bad idempotency key")
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValidationError("bad idempotency path")
        if not isinstance(body, str):
            raise ValidationError("bad idempotency body")
        if not is_int(status) or not 100 <= status <= 599:
            raise ValidationError("bad idempotency status")
        if not isinstance(response, str):
            raise ValidationError("bad idempotency response")
        if (caller, key) in seen:
            raise ValidationError("duplicate idempotency key")
        try:
            json.loads(body)
            json.loads(response)
        except ValueError:
            raise ValidationError("idempotency payload is not JSON") from None
        seen.add((caller, key))
        out.append({
            "caller": caller, "key": key, "path": path, "body": body,
            "status": status, "response": response,
        })
    return out


def _plan_target_newer(plan_day: int, dep_id: str, ecosystem: str, package: str,
                       version: str, scan_history: dict) -> bool:
    """Whether the target could be newer than the running version on the plan day."""
    target_order = parse_version(ecosystem, version)
    current: dict = {}
    for scan_day, scan_map in scan_history.get(dep_id, ()):
        if scan_day < plan_day:
            current = scan_map
        elif scan_day == plan_day:
            running = current.get((ecosystem, package))
            if running is not None and parse_version(ecosystem, running) < target_order:
                return True
            current = scan_map
    running = current.get((ecosystem, package))
    return running is not None and parse_version(ecosystem, running) < target_order


def _check_open_exposure_set(open_pairs: set, dep_packages: dict, advisory_map: dict) -> None:
    by_package: dict = {}
    for advisory in advisory_map.values():
        by_package.setdefault((advisory["ecosystem"], advisory["package"]), []).append(advisory)
    expected = set()
    for dep_id, package_map in dep_packages.items():
        for key, running in package_map.items():
            for advisory in by_package.get(key, ()):
                if in_ranges(key[0], running, advisory["ranges"]):
                    expected.add((dep_id, advisory["advisory_id"]))
    if expected != open_pairs:
        raise ValidationError("open exposures do not match deployments and advisories")


# --- stage-1 documents ------------------------------------------------------------------

def _validate_v1_migrate(state: dict) -> dict:
    check_exact_keys(state, STATE_KEYS_V1)
    highest = check_day(state["highest_day"], "highest_day")
    teams, roles, used_tokens, used_set, team_ids = _identity(state)

    deployments = []
    deployment_ids: set[str] = set()
    dep_packages: dict[str, dict[tuple[str, str], str]] = {}
    for dep in _list(state["deployments"], "deployments"):
        check_exact_keys(dep, ("deployment_id", "team_id", "criticality", "windows", "packages",
                               "last_scan_day"))
        dep_id = check_id(dep["deployment_id"], "deployment_id")
        if dep_id in deployment_ids:
            raise ValidationError("duplicate deployment_id")
        team_id = check_id(dep["team_id"], "team_id")
        if team_id not in team_ids:
            raise ValidationError("unknown team on deployment")
        criticality = check_criticality(dep["criticality"])
        windows = check_windows(dep["windows"])
        packages = []
        seen: set[tuple[str, str]] = set()
        package_map: dict[tuple[str, str], str] = {}
        for item in _list(dep["packages"], "packages"):
            check_exact_keys(item, ("package", "version"))
            package = check_package(item["package"])
            version = check_version("plain", item["version"])
            key = ("plain", package)
            if key in seen:
                raise ValidationError("duplicate package on deployment")
            seen.add(key)
            package_map[key] = version
            packages.append({"ecosystem": "plain", "package": package, "version": version})
        last_scan = dep["last_scan_day"]
        if last_scan is not None:
            check_day(last_scan, "last_scan_day")
            if last_scan > highest:
                raise ValidationError("last_scan_day above highest day")
        deployment_ids.add(dep_id)
        dep_packages[dep_id] = package_map
        deployments.append({
            "deployment_id": dep_id, "team_id": team_id, "criticality": criticality,
            "windows": windows, "packages": packages, "last_scan_day": last_scan,
        })

    releases = []
    released: dict[tuple[str, str], set[str]] = {}
    release_days: dict[tuple[str, str], dict[str, int]] = {}
    for rel in _list(state["releases"], "releases"):
        check_exact_keys(rel, ("package", "version", "day"))
        package = check_package(rel["package"])
        version = check_version("plain", rel["version"])
        day = check_day(rel["day"])
        if day > highest:
            raise ValidationError("release day above highest day")
        if version in released.setdefault(("plain", package), set()):
            raise ValidationError("duplicate release")
        released[("plain", package)].add(version)
        release_days.setdefault(("plain", package), {})[version] = day
        releases.append({"ecosystem": "plain", "package": package, "version": version, "day": day})

    advisories = []
    advisory_map = {}
    for adv in _list(state["advisories"], "advisories"):
        check_exact_keys(adv, ("advisory_id", "package", "ranges", "severity", "likelihood",
                               "published_day", "exploited_day"))
        advisory_id = check_id(adv["advisory_id"], "advisory_id")
        if advisory_id in advisory_map:
            raise ValidationError("duplicate advisory_id")
        package = check_package(adv["package"])
        ranges = check_ranges("plain", adv["ranges"])
        severity = adv["severity"]
        if not is_int(severity) or not 0 <= severity <= 100:
            raise ValidationError("bad severity")
        likelihood = adv["likelihood"]
        if not is_int(likelihood) or not 0 <= likelihood <= 1000:
            raise ValidationError("bad likelihood")
        published_day = check_day(adv["published_day"])
        if published_day > highest:
            raise ValidationError("published_day above highest day")
        exploited_day = adv["exploited_day"]
        if exploited_day is not None:
            check_day(exploited_day)
            if exploited_day > highest:
                raise ValidationError("exploited_day above highest day")
            if exploited_day < published_day:
                raise ValidationError("exploited_day precedes published_day")
        record = {
            "advisory_id": advisory_id, "ecosystem": "plain", "package": package,
            "ranges": ranges, "severity": severity, "likelihood": likelihood,
            "published_day": published_day, "exploited_day": exploited_day,
        }
        advisory_map[advisory_id] = record
        advisories.append(record)

    scans = []
    latest_scan: dict[str, tuple[int, dict]] = {}
    scan_history: dict[str, list] = {}
    previous_scan_day = -1
    for scan in _list(state["scans"], "scans"):
        check_exact_keys(scan, ("deployment_id", "day", "packages"))
        dep_id = check_id(scan["deployment_id"], "deployment_id")
        if dep_id not in deployment_ids:
            raise ValidationError("scan names unknown deployment")
        day = check_day(scan["day"])
        if day > highest:
            raise ValidationError("scan day above highest day")
        if day < previous_scan_day:
            raise ValidationError("scan days are not in order")
        previous_scan_day = day
        packages = []
        seen_pkg: set[tuple[str, str]] = set()
        scan_map: dict[tuple[str, str], str] = {}
        for item in _list(scan["packages"], "scan packages"):
            check_exact_keys(item, ("package", "version"))
            package = check_package(item["package"])
            version = check_version("plain", item["version"])
            key = ("plain", package)
            if key in seen_pkg:
                raise ValidationError("duplicate package in scan")
            if version not in released.get(key, set()):
                raise ValidationError("scan names unknown release")
            seen_pkg.add(key)
            scan_map[key] = version
            packages.append({"ecosystem": "plain", "package": package, "version": version})
        scans.append({"deployment_id": dep_id, "day": day, "packages": packages})
        latest_scan[dep_id] = (day, scan_map)
        scan_history.setdefault(dep_id, []).append((day, scan_map))

    changes = []
    previous_change_day = -1
    for change in _list(state["changes"], "changes"):
        item = _changes_valid(change, deployment_ids, highest)
        if item["day"] < previous_change_day:
            raise ValidationError("change days are not in order")
        previous_change_day = item["day"]
        changes.append(item)

    token_grants = _token_grants_valid(state["token_grants"], team_ids, used_set, highest)

    exposures = []
    open_pairs: set[tuple[str, str]] = set()
    previous_opened_day = -1
    for exp in _list(state["exposures"], "exposures"):
        check_exact_keys(exp, ("deployment_id", "advisory_id", "package", "version",
                               "opened_day", "fix_by", "closed_day"))
        dep_id = check_id(exp["deployment_id"], "deployment_id")
        advisory_id = check_id(exp["advisory_id"], "advisory_id")
        if dep_id not in deployment_ids or advisory_id not in advisory_map:
            raise ValidationError("exposure names unknown deployment or advisory")
        advisory = advisory_map[advisory_id]
        package = check_package(exp["package"])
        if package != advisory["package"]:
            raise ValidationError("exposure package mismatch")
        version = check_version("plain", exp["version"])
        if version not in released.get(("plain", package), set()):
            raise ValidationError("exposure names unknown release")
        opened_day = check_day(exp["opened_day"])
        if opened_day > highest:
            raise ValidationError("exposure opened above highest day")
        if opened_day < advisory["published_day"]:
            raise ValidationError("exposure opened before advisory published")
        if opened_day < previous_opened_day:
            raise ValidationError("exposure opening days are not in order")
        previous_opened_day = opened_day
        fix_by = exp["fix_by"]
        if not is_int(fix_by) or fix_by < 0:
            raise ValidationError("bad fix_by")
        if fix_by != fix_by_day(opened_day, advisory["severity"]):
            raise ValidationError("fix_by does not match opened_day and severity")
        closed_day = exp["closed_day"]
        if closed_day is not None:
            check_day(closed_day)
            if closed_day < opened_day or closed_day > highest:
                raise ValidationError("bad closed_day")
        else:
            pair = (dep_id, advisory_id)
            if pair in open_pairs:
                raise ValidationError("duplicate open exposure")
            open_pairs.add(pair)
            if dep_packages[dep_id].get(("plain", package)) != version:
                raise ValidationError("open exposure version does not match deployment")
            if not in_ranges("plain", version, advisory["ranges"]):
                raise ValidationError("open exposure is not inside advisory ranges")
        exposures.append({
            "deployment_id": dep_id, "advisory_id": advisory_id, "ecosystem": "plain",
            "package": package, "version": version, "opened_day": opened_day,
            "fix_by": fix_by, "closed_day": closed_day,
        })

    plans = []
    plan_days: set[int] = set()
    for plan in _list(state["plans"], "plans"):
        check_exact_keys(plan, ("day", "slots", "upgrades"))
        day = check_day(plan["day"])
        if day > highest:
            raise ValidationError("plan day above highest day")
        if day in plan_days:
            raise ValidationError("duplicate plan day")
        if plans and day < plans[-1]["day"]:
            raise ValidationError("plan days are not in order")
        slots = plan["slots"]
        if not is_int(slots) or not 0 <= slots <= 1000:
            raise ValidationError("bad slots")
        upgrades = []
        pairs: set[tuple[str, str]] = set()
        for upgrade in _list(plan["upgrades"], "upgrades"):
            check_exact_keys(upgrade, ("deployment_id", "package", "version"))
            dep_id = check_id(upgrade["deployment_id"], "deployment_id")
            if dep_id not in deployment_ids:
                raise ValidationError("plan names unknown deployment")
            package = check_package(upgrade["package"])
            version = check_version("plain", upgrade["version"])
            if version not in released.get(("plain", package), set()):
                raise ValidationError("plan names unknown release")
            if release_days.get(("plain", package), {}).get(version, highest + 1) > day:
                raise ValidationError("plan names a release newer than the plan day")
            if (dep_id, package) in pairs:
                raise ValidationError("duplicate upgrade pair")
            pairs.add((dep_id, package))
            if not _plan_target_newer(day, dep_id, "plain", package, version, scan_history):
                raise ValidationError("plan upgrade is not newer than the running version")
            upgrades.append({"deployment_id": dep_id, "ecosystem": "plain",
                             "package": package, "version": version})
        if len(upgrades) > slots:
            raise ValidationError("plan exceeds slots")
        plan_days.add(day)
        plans.append({"day": day, "slots": slots, "upgrades": upgrades})

    idempotency = _idempotency_valid(state["idempotency"])

    # Derived invariants.
    by_id = deployments_by_id(deployments)
    for dep_id, package_map in dep_packages.items():
        for key, version in package_map.items():
            if version not in released.get(key, set()):
                raise ValidationError("deployment runs an unreleased version")
        if dep_id in latest_scan:
            day, scan_map = latest_scan[dep_id]
            if by_id[dep_id]["last_scan_day"] != day or package_map != scan_map:
                raise ValidationError("deployment does not match its latest scan")
        elif by_id[dep_id]["last_scan_day"] is not None or package_map:
            raise ValidationError("deployment has packages without a scan")
    _check_open_exposure_set(open_pairs, dep_packages, advisory_map)

    return {
        "highest_day": highest, "teams": teams, "roles": roles,
        "used_tokens": used_tokens, "deployments": deployments, "releases": releases,
        "advisories": advisories, "scans": scans, "changes": changes,
        "token_grants": token_grants, "exposures": exposures, "plans": plans,
        "yanks": [], "freezes": [], "idempotency": idempotency,
    }


def deployments_by_id(deployments: list[dict]) -> dict[str, dict]:
    return {dep["deployment_id"]: dep for dep in deployments}


# --- stage-2 documents ------------------------------------------------------------------

def _validate_v2(state: dict) -> dict:
    check_exact_keys(state, STATE_KEYS_V2)
    highest = check_day(state["highest_day"], "highest_day")
    teams, roles, used_tokens, used_set, team_ids = _identity(state)

    deployments = []
    deployment_ids: set[str] = set()
    dep_packages: dict[str, dict[tuple[str, str], str]] = {}
    for dep in _list(state["deployments"], "deployments"):
        check_exact_keys(dep, ("deployment_id", "team_id", "criticality", "windows", "packages",
                               "last_scan_day"))
        dep_id = check_id(dep["deployment_id"], "deployment_id")
        if dep_id in deployment_ids:
            raise ValidationError("duplicate deployment_id")
        team_id = check_id(dep["team_id"], "team_id")
        if team_id not in team_ids:
            raise ValidationError("unknown team on deployment")
        criticality = check_criticality(dep["criticality"])
        windows = check_windows(dep["windows"])
        packages = []
        seen: set[tuple[str, str]] = set()
        package_map: dict[tuple[str, str], str] = {}
        for item in _list(dep["packages"], "packages"):
            entry = record_package(item)
            key = (entry["ecosystem"], entry["package"])
            if key in seen:
                raise ValidationError("duplicate package on deployment")
            seen.add(key)
            package_map[key] = entry["version"]
            packages.append(entry)
        last_scan = dep["last_scan_day"]
        if last_scan is not None:
            check_day(last_scan, "last_scan_day")
            if last_scan > highest:
                raise ValidationError("last_scan_day above highest day")
        deployment_ids.add(dep_id)
        dep_packages[dep_id] = package_map
        deployments.append({
            "deployment_id": dep_id, "team_id": team_id, "criticality": criticality,
            "windows": windows, "packages": packages, "last_scan_day": last_scan,
        })

    releases = []
    released: dict[tuple[str, str], dict[tuple, dict]] = {}
    for rel in _list(state["releases"], "releases"):
        entry = record_release(rel)
        if entry["day"] > highest:
            raise ValidationError("release day above highest day")
        key = (entry["ecosystem"], entry["package"])
        order = parse_version(entry["ecosystem"], entry["version"])
        table = released.setdefault(key, {})
        if order in table:
            raise ValidationError("duplicate release version")
        table[order] = {"version": entry["version"], "day": entry["day"]}
        releases.append(entry)

    advisories = []
    advisory_map = {}
    for adv in _list(state["advisories"], "advisories"):
        entry = record_advisory(adv)
        if entry["published_day"] > highest:
            raise ValidationError("published_day above highest day")
        if entry["exploited_day"] is not None and entry["exploited_day"] > highest:
            raise ValidationError("exploited_day above highest day")
        if entry["exploited_day"] is not None and \
                entry["exploited_day"] < entry["published_day"]:
            raise ValidationError("exploited_day precedes published_day")
        if entry["advisory_id"] in advisory_map:
            raise ValidationError("duplicate advisory_id")
        advisory_map[entry["advisory_id"]] = entry
        advisories.append(entry)

    scans = []
    latest_scan: dict[str, tuple[int, dict]] = {}
    scan_history: dict[str, list] = {}
    previous_scan_day = -1
    for scan in _list(state["scans"], "scans"):
        check_exact_keys(scan, ("deployment_id", "day", "packages"))
        dep_id = check_id(scan["deployment_id"], "deployment_id")
        if dep_id not in deployment_ids:
            raise ValidationError("scan names unknown deployment")
        day = check_day(scan["day"])
        if day > highest:
            raise ValidationError("scan day above highest day")
        if day < previous_scan_day:
            raise ValidationError("scan days are not in order")
        previous_scan_day = day
        packages = []
        seen_pkg: set[tuple[str, str]] = set()
        scan_map: dict[tuple[str, str], str] = {}
        for item in _list(scan["packages"], "scan packages"):
            entry = record_package(item)
            key = (entry["ecosystem"], entry["package"])
            if key in seen_pkg:
                raise ValidationError("duplicate package in scan")
            order = parse_version(entry["ecosystem"], entry["version"])
            if order not in released.get(key, {}):
                raise ValidationError("scan names unknown release")
            seen_pkg.add(key)
            scan_map[key] = entry["version"]
            packages.append(entry)
        scans.append({"deployment_id": dep_id, "day": day, "packages": packages})
        latest_scan[dep_id] = (day, scan_map)
        scan_history.setdefault(dep_id, []).append((day, scan_map))

    changes = []
    previous_change_day = -1
    for change in _list(state["changes"], "changes"):
        item = _changes_valid(change, deployment_ids, highest)
        if item["day"] < previous_change_day:
            raise ValidationError("change days are not in order")
        previous_change_day = item["day"]
        changes.append(item)

    token_grants = _token_grants_valid(state["token_grants"], team_ids, used_set, highest)

    exposures = []
    open_pairs: set[tuple[str, str]] = set()
    previous_opened_day = -1
    for exp in _list(state["exposures"], "exposures"):
        entry = record_exposure(exp)
        dep_id, advisory_id = entry["deployment_id"], entry["advisory_id"]
        if dep_id not in deployment_ids or advisory_id not in advisory_map:
            raise ValidationError("exposure names unknown deployment or advisory")
        advisory = advisory_map[advisory_id]
        if entry["ecosystem"] != advisory["ecosystem"] or \
                entry["package"] != advisory["package"]:
            raise ValidationError("exposure package mismatch")
        key = (entry["ecosystem"], entry["package"])
        order = parse_version(entry["ecosystem"], entry["version"])
        if order not in released.get(key, {}):
            raise ValidationError("exposure names unknown release")
        opened_day = entry["opened_day"]
        if opened_day > highest:
            raise ValidationError("exposure opened above highest day")
        if opened_day < advisory["published_day"]:
            raise ValidationError("exposure opened before advisory published")
        if opened_day < previous_opened_day:
            raise ValidationError("exposure opening days are not in order")
        previous_opened_day = opened_day
        if entry["fix_by"] != fix_by_day(opened_day, advisory["severity"]):
            raise ValidationError("fix_by does not match opened_day and severity")
        closed_day = entry["closed_day"]
        if closed_day is not None:
            if closed_day < opened_day or closed_day > highest:
                raise ValidationError("bad closed_day")
        else:
            pair = (dep_id, advisory_id)
            if pair in open_pairs:
                raise ValidationError("duplicate open exposure")
            open_pairs.add(pair)
            if dep_packages[dep_id].get(key) != entry["version"]:
                raise ValidationError("open exposure version does not match deployment")
            if not in_ranges(entry["ecosystem"], entry["version"], advisory["ranges"]):
                raise ValidationError("open exposure is not inside advisory ranges")
        exposures.append(entry)

    plans = []
    plan_days: set[int] = set()
    for plan in _list(state["plans"], "plans"):
        check_exact_keys(plan, ("day", "slots", "upgrades"))
        day = check_day(plan["day"])
        if day > highest:
            raise ValidationError("plan day above highest day")
        if day in plan_days:
            raise ValidationError("duplicate plan day")
        if plans and day < plans[-1]["day"]:
            raise ValidationError("plan days are not in order")
        slots = plan["slots"]
        if not is_int(slots) or not 0 <= slots <= 1000:
            raise ValidationError("bad slots")
        upgrades = []
        pairs: set[tuple[str, str, str]] = set()
        groups: set[tuple[str, str, tuple]] = set()
        plain_count = 0
        for upgrade in _list(plan["upgrades"], "upgrades"):
            entry = record_upgrade(upgrade)
            dep_id = entry["deployment_id"]
            if dep_id not in deployment_ids:
                raise ValidationError("plan names unknown deployment")
            key = (entry["ecosystem"], entry["package"])
            order = parse_version(entry["ecosystem"], entry["version"])
            release_entry = released.get(key, {}).get(order)
            if release_entry is None:
                raise ValidationError("plan names unknown release")
            if release_entry["version"] != entry["version"]:
                raise ValidationError("plan upgrade does not use release spelling")
            if release_entry["day"] > day:
                raise ValidationError("plan names a release newer than the plan day")
            if (dep_id, entry["ecosystem"], entry["package"]) in pairs:
                raise ValidationError("duplicate upgrade pair")
            pairs.add((dep_id, entry["ecosystem"], entry["package"]))
            if entry["ecosystem"] == "plain":
                plain_count += 1
            else:
                groups.add((entry["ecosystem"], entry["package"], order))
            if not _plan_target_newer(day, dep_id, entry["ecosystem"], entry["package"],
                                      entry["version"], scan_history):
                raise ValidationError("plan upgrade is not newer than the running version")
            upgrades.append(entry)
        if plain_count + len(groups) > slots:
            raise ValidationError("plan exceeds slots")
        plan_days.add(day)
        plans.append({"day": day, "slots": slots, "upgrades": upgrades})

    yanks = []
    yanked: dict[tuple[str, str], set[tuple]] = {}
    yank_days: dict[tuple[str, str], dict[tuple, int]] = {}
    previous_yank_day = -1
    for yank in _list(state["yanks"], "yanks"):
        entry = record_yank(yank)
        if entry["day"] > highest:
            raise ValidationError("yank day above highest day")
        if entry["day"] < previous_yank_day:
            raise ValidationError("yank days are not in order")
        previous_yank_day = entry["day"]
        key = (entry["ecosystem"], entry["package"])
        order = parse_version(entry["ecosystem"], entry["version"])
        release_entry = released.get(key, {}).get(order)
        if release_entry is None:
            raise ValidationError("yank names unknown release")
        if release_entry["version"] != entry["version"]:
            raise ValidationError("yank does not use release spelling")
        if entry["day"] < release_entry["day"]:
            raise ValidationError("yank day precedes release day")
        table = yanked.setdefault(key, set())
        if order in table:
            raise ValidationError("duplicate yank")
        table.add(order)
        yank_days.setdefault(key, {})[order] = entry["day"]
        yanks.append(entry)

    freezes = []
    previous_freeze_day = -1
    for freeze in _list(state["freezes"], "freezes"):
        entry = record_freeze(freeze)
        if entry["deployment_id"] not in deployment_ids:
            raise ValidationError("freeze names unknown deployment")
        if entry["day"] > highest:
            raise ValidationError("freeze day above highest day")
        if entry["day"] < previous_freeze_day:
            raise ValidationError("freeze days are not in order")
        previous_freeze_day = entry["day"]
        freezes.append(entry)

    idempotency = _idempotency_valid(state["idempotency"])

    # Derived invariants.
    by_id = deployments_by_id(deployments)
    for dep_id, package_map in dep_packages.items():
        for key, version in package_map.items():
            order = parse_version(key[0], version)
            if order not in released.get(key, {}):
                raise ValidationError("deployment runs an unreleased version")
        if dep_id in latest_scan:
            day, scan_map = latest_scan[dep_id]
            if by_id[dep_id]["last_scan_day"] != day or package_map != scan_map:
                raise ValidationError("deployment does not match its latest scan")
        elif by_id[dep_id]["last_scan_day"] is not None or package_map:
            raise ValidationError("deployment has packages without a scan")
    _check_open_exposure_set(open_pairs, dep_packages, advisory_map)
    for plan in plans:
        plan_day = plan["day"]
        for upgrade in plan["upgrades"]:
            key = (upgrade["ecosystem"], upgrade["package"])
            order = parse_version(upgrade["ecosystem"], upgrade["version"])
            yanked_day = yank_days.get(key, {}).get(order)
            if yanked_day is not None and yanked_day < plan_day:
                raise ValidationError("plan upgrades to a release yanked before the plan day")
            for freeze in freezes:
                if freeze["deployment_id"] == upgrade["deployment_id"] and \
                        freeze["day"] < plan_day and \
                        freeze["from"] <= plan_day <= freeze["until"]:
                    raise ValidationError("plan upgrades a deployment frozen on the plan day")

    return {
        "highest_day": highest, "teams": teams, "roles": roles,
        "used_tokens": used_tokens, "deployments": deployments, "releases": releases,
        "advisories": advisories, "scans": scans, "changes": changes,
        "token_grants": token_grants, "exposures": exposures, "plans": plans,
        "yanks": yanks, "freezes": freezes, "idempotency": idempotency,
    }


def validate_state(state: dict) -> dict:
    return _validate_v2(state)
