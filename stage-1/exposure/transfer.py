"""Export document format and strict import validation."""
from __future__ import annotations

import hashlib
import json

from .store import canonical
from .validation import (
    ValidationError, check_criticality, check_day, check_exact_keys, check_id,
    check_package, check_ranges, check_version, check_windows, is_int, in_ranges,
)

FORMAT = "exposure-stage1-export"
VERSION = 1


def make_export(state: dict) -> dict:
    return {
        "format": FORMAT,
        "version": VERSION,
        "checksum": hashlib.sha256(canonical(state).encode("utf-8")).hexdigest(),
        "state": state,
    }


def read_export(document) -> dict:
    check_exact_keys(document, ("format", "version", "checksum", "state"))
    if document["format"] != FORMAT or not is_int(document["version"]) or document["version"] != VERSION:
        raise ValidationError("unknown export format")
    if not isinstance(document["checksum"], str):
        raise ValidationError("bad checksum")
    state = document["state"]
    if not isinstance(state, dict):
        raise ValidationError("bad state")
    expected = hashlib.sha256(canonical(state).encode("utf-8")).hexdigest()
    if document["checksum"] != expected:
        raise ValidationError("checksum mismatch")
    return validate_state(state)


def _list(value, what: str) -> list:
    if not isinstance(value, list):
        raise ValidationError(f"{what} must be a list")
    return value


def validate_state(state: dict) -> dict:
    keys = ("highest_day", "teams", "roles", "used_tokens", "deployments", "releases",
            "advisories", "scans", "changes", "token_grants", "exposures", "plans",
            "idempotency")
    check_exact_keys(state, keys)
    highest = check_day(state["highest_day"], "highest_day")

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

    deployments = []
    deployment_ids: set[str] = set()
    dep_packages: dict[str, dict[str, str]] = {}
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
        seen_packages: set[str] = set()
        package_map = {}
        for item in _list(dep["packages"], "packages"):
            check_exact_keys(item, ("package", "version"))
            package = check_package(item["package"])
            version = check_version(item["version"])
            if package in seen_packages:
                raise ValidationError("duplicate package on deployment")
            seen_packages.add(package)
            package_map[package] = version
            packages.append({"package": package, "version": version})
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
    released: dict[str, set[str]] = {}
    for rel in _list(state["releases"], "releases"):
        check_exact_keys(rel, ("package", "version", "day"))
        package = check_package(rel["package"])
        version = check_version(rel["version"])
        day = check_day(rel["day"])
        if day > highest:
            raise ValidationError("release day above highest day")
        if version in released.setdefault(package, set()):
            raise ValidationError("duplicate release")
        released[package].add(version)
        releases.append({"package": package, "version": version, "day": day})

    advisories = []
    advisory_map = {}
    for adv in _list(state["advisories"], "advisories"):
        check_exact_keys(adv, ("advisory_id", "package", "ranges", "severity", "likelihood",
                               "published_day", "exploited_day"))
        advisory_id = check_id(adv["advisory_id"], "advisory_id")
        if advisory_id in advisory_map:
            raise ValidationError("duplicate advisory_id")
        package = check_package(adv["package"])
        ranges = check_ranges(adv["ranges"])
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
        record = {
            "advisory_id": advisory_id, "package": package, "ranges": ranges,
            "severity": severity, "likelihood": likelihood, "published_day": published_day,
            "exploited_day": exploited_day,
        }
        advisory_map[advisory_id] = record
        advisories.append(record)

    scans = []
    for scan in _list(state["scans"], "scans"):
        check_exact_keys(scan, ("deployment_id", "day", "packages"))
        dep_id = check_id(scan["deployment_id"], "deployment_id")
        if dep_id not in deployment_ids:
            raise ValidationError("scan names unknown deployment")
        day = check_day(scan["day"])
        if day > highest:
            raise ValidationError("scan day above highest day")
        packages = []
        seen_packages = set()
        for item in _list(scan["packages"], "scan packages"):
            check_exact_keys(item, ("package", "version"))
            package = check_package(item["package"])
            version = check_version(item["version"])
            if package in seen_packages:
                raise ValidationError("duplicate package in scan")
            if version not in released.get(package, set()):
                raise ValidationError("scan names unknown release")
            seen_packages.add(package)
            packages.append({"package": package, "version": version})
        scans.append({"deployment_id": dep_id, "day": day, "packages": packages})

    changes = []
    for change in _list(state["changes"], "changes"):
        check_exact_keys(change, ("deployment_id", "day", "body"))
        dep_id = check_id(change["deployment_id"], "deployment_id")
        if dep_id not in deployment_ids:
            raise ValidationError("change names unknown deployment")
        day = check_day(change["day"])
        if day > highest:
            raise ValidationError("change day above highest day")
        body = change["body"]
        check_exact_keys(body, ("day",), ("criticality", "windows"))
        if not ("criticality" in body or "windows" in body):
            raise ValidationError("change needs criticality or windows")
        if check_day(body["day"]) != day:
            raise ValidationError("change day mismatch")
        if "criticality" in body:
            check_criticality(body["criticality"])
        if "windows" in body:
            check_windows(body["windows"])
        changes.append({"deployment_id": dep_id, "day": day, "body": body})

    token_grants = []
    for grant in _list(state["token_grants"], "token_grants"):
        check_exact_keys(grant, ("day", "kind", "target", "token"))
        day = check_day(grant["day"])
        if day > highest:
            raise ValidationError("token grant day above highest day")
        kind = grant["kind"]
        target = grant["target"]
        token = grant["token"]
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
        token_grants.append({"day": day, "kind": kind, "target": target, "token": token})

    exposures = []
    open_pairs: set[tuple[str, str]] = set()
    for exp in _list(state["exposures"], "exposures"):
        check_exact_keys(exp, ("deployment_id", "advisory_id", "package", "version",
                               "opened_day", "fix_by", "closed_day"))
        dep_id = check_id(exp["deployment_id"], "deployment_id")
        advisory_id = check_id(exp["advisory_id"], "advisory_id")
        if dep_id not in deployment_ids or advisory_id not in advisory_map:
            raise ValidationError("exposure names unknown deployment or advisory")
        package = check_package(exp["package"])
        if package != advisory_map[advisory_id]["package"]:
            raise ValidationError("exposure package mismatch")
        version = check_version(exp["version"])
        opened_day = check_day(exp["opened_day"])
        if opened_day > highest:
            raise ValidationError("exposure opened above highest day")
        fix_by = exp["fix_by"]
        if not is_int(fix_by) or fix_by < 0:
            raise ValidationError("bad fix_by")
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
            if dep_packages[dep_id].get(package) != version:
                raise ValidationError("open exposure version does not match deployment")
            if not in_ranges(version, advisory_map[advisory_id]["ranges"]):
                raise ValidationError("open exposure is not inside advisory ranges")
        exposures.append({
            "deployment_id": dep_id, "advisory_id": advisory_id, "package": package,
            "version": version, "opened_day": opened_day, "fix_by": fix_by,
            "closed_day": closed_day,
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
            version = check_version(upgrade["version"])
            if version not in released.get(package, set()):
                raise ValidationError("plan names unknown release")
            if (dep_id, package) in pairs:
                raise ValidationError("duplicate upgrade pair")
            pairs.add((dep_id, package))
            upgrades.append({"deployment_id": dep_id, "package": package, "version": version})
        if len(upgrades) > slots:
            raise ValidationError("plan exceeds slots")
        plan_days.add(day)
        plans.append({"day": day, "slots": slots, "upgrades": upgrades})

    idempotency = []
    idem_keys: set[tuple[str, str]] = set()
    for entry in _list(state["idempotency"], "idempotency"):
        check_exact_keys(entry, ("caller", "key", "path", "body", "status", "response"))
        caller = entry["caller"]
        key = entry["key"]
        path = entry["path"]
        body = entry["body"]
        status = entry["status"]
        response = entry["response"]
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
        if (caller, key) in idem_keys:
            raise ValidationError("duplicate idempotency key")
        try:
            json.loads(body)
            json.loads(response)
        except ValueError:
            raise ValidationError("idempotency payload is not JSON") from None
        idem_keys.add((caller, key))
        idempotency.append({
            "caller": caller, "key": key, "path": path, "body": body,
            "status": status, "response": response,
        })

    return {
        "highest_day": highest, "teams": teams, "roles": roles,
        "used_tokens": used_tokens, "deployments": deployments, "releases": releases,
        "advisories": advisories, "scans": scans, "changes": changes,
        "token_grants": token_grants, "exposures": exposures, "plans": plans,
        "idempotency": idempotency,
    }
