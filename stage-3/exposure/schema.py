"""Shared field schemas for HTTP request bodies and exported state records (A-6)."""
from __future__ import annotations

from .validation import (
    ValidationError, check_criticality, check_day, check_ecosystem, check_exact_keys,
    check_id, check_likelihood, check_package, check_ranges, check_severity, check_slots,
    check_version, check_windows, is_int,
)


def optional_ecosystem(obj: dict) -> str:
    if "ecosystem" in obj:
        return check_ecosystem(obj["ecosystem"])
    return "plain"


def validate_token_body(body: dict) -> dict:
    allowed = {"token", "day", "team_id", "role", "feed", "scanner"}
    if not isinstance(body, dict) or not {"token", "day"} <= set(body) or set(body) - allowed:
        raise ValidationError("token body has missing or unexpected fields")
    token = body["token"]
    if not isinstance(token, str) or not token:
        raise ValidationError("token must be a non-empty string")
    day = check_day(body["day"])
    team_id = check_id(body["team_id"], "team_id") if "team_id" in body else None
    selectors = []
    role = None
    if "role" in body:
        value = body["role"]
        if not isinstance(value, str) or value not in ("feed", "scanner"):
            raise ValidationError("role must be feed or scanner")
        selectors.append("role")
        role = value
    if "feed" in body:
        if body["feed"] is not True:
            raise ValidationError("feed selector must be true")
        selectors.append("feed")
        role = "feed"
    if "scanner" in body:
        if body["scanner"] is not True:
            raise ValidationError("scanner selector must be true")
        selectors.append("scanner")
        role = "scanner"
    if len(selectors) > 1:
        raise ValidationError("token body names more than one caller")
    if selectors:
        return {"day": day, "token": token, "role": role, "team_id": team_id,
                "selector": "role"}
    if team_id is None:
        raise ValidationError("token body names no caller")
    return {"day": day, "token": token, "role": None, "team_id": team_id,
            "selector": "team"}


def validate_release_body(body: dict) -> dict:
    check_exact_keys(body, ("package", "version", "day"), ("ecosystem",))
    ecosystem = optional_ecosystem(body)
    return {
        "ecosystem": ecosystem,
        "package": check_package(body["package"]),
        "version": check_version(ecosystem, body["version"]),
        "day": check_day(body["day"]),
    }


def validate_advisory_body(body: dict) -> dict:
    check_exact_keys(body, ("advisory_id", "package", "ranges", "severity", "likelihood", "day"),
                     ("ecosystem",))
    ecosystem = optional_ecosystem(body)
    return {
        "advisory_id": check_id(body["advisory_id"], "advisory_id"),
        "ecosystem": ecosystem,
        "package": check_package(body["package"]),
        "ranges": check_ranges(ecosystem, body["ranges"]),
        "severity": check_severity(body["severity"]),
        "likelihood": check_likelihood(body["likelihood"]),
        "day": check_day(body["day"]),
    }


def validate_package_entry(item) -> dict:
    check_exact_keys(item, ("package", "version"), ("ecosystem",))
    ecosystem = optional_ecosystem(item)
    return {
        "ecosystem": ecosystem,
        "package": check_package(item["package"]),
        "version": check_version(ecosystem, item["version"]),
    }


def validate_scan_body(body: dict) -> dict:
    check_exact_keys(body, ("day", "packages"))
    day = check_day(body["day"])
    value = body["packages"]
    if not isinstance(value, list):
        raise ValidationError("packages must be a list")
    packages = []
    seen = set()
    for item in value:
        entry = validate_package_entry(item)
        key = (entry["ecosystem"], entry["package"])
        if key in seen:
            raise ValidationError("a package is listed twice")
        seen.add(key)
        packages.append(entry)
    packages.sort(key=lambda p: (p["ecosystem"], p["package"]))
    return {"day": day, "packages": packages}


def validate_change_body(body: dict) -> dict:
    check_exact_keys(body, ("day",), ("criticality", "windows"))
    if "criticality" not in body and "windows" not in body:
        raise ValidationError("a change needs criticality or windows")
    out = {"day": check_day(body["day"])}
    if "criticality" in body:
        out["criticality"] = check_criticality(body["criticality"])
    if "windows" in body:
        out["windows"] = check_windows(body["windows"])
    return out


def validate_plan_body(body: dict) -> dict:
    check_exact_keys(body, ("day", "slots"))
    return {"day": check_day(body["day"]), "slots": check_slots(body["slots"])}


def validate_yank_body(body: dict) -> dict:
    check_exact_keys(body, ("package", "version", "day"), ("ecosystem",))
    ecosystem = optional_ecosystem(body)
    return {
        "ecosystem": ecosystem,
        "package": check_package(body["package"]),
        "version": check_version(ecosystem, body["version"]),
        "day": check_day(body["day"]),
    }


def validate_freeze_body(body: dict) -> dict:
    check_exact_keys(body, ("deployment_id", "from", "until", "day"))
    deployment_id = check_id(body["deployment_id"], "deployment_id")
    day = check_day(body["day"])
    start = check_day(body["from"], "from")
    until = check_day(body["until"], "until")
    if start < day:
        raise ValidationError("from must be at least day")
    if until < start:
        raise ValidationError("until must be at least from")
    return {"deployment_id": deployment_id, "from": start, "until": until, "day": day}


def validate_reset_body(body) -> dict:
    check_exact_keys(body, ("teams", "deployments", "feed_token", "scanner_token", "ops_token"))
    teams = body["teams"]
    deployments = body["deployments"]
    if not isinstance(teams, list):
        raise ValidationError("teams must be a list")
    if not isinstance(deployments, list):
        raise ValidationError("deployments must be a list")
    team_ids: set[str] = set()
    tokens: set[str] = set()
    out_teams = []
    for team in teams:
        check_exact_keys(team, ("team_id", "token"))
        team_id = check_id(team["team_id"], "team_id")
        token = team["token"]
        if not isinstance(token, str) or not token:
            raise ValidationError("team token must be a non-empty string")
        if team_id in team_ids:
            raise ValidationError("duplicate team_id")
        if token in tokens:
            raise ValidationError("duplicate token")
        team_ids.add(team_id)
        tokens.add(token)
        out_teams.append({"team_id": team_id, "token": token})
    role_tokens = {}
    for key in ("feed_token", "scanner_token", "ops_token"):
        token = body[key]
        if not isinstance(token, str) or not token:
            raise ValidationError(f"{key} must be a non-empty string")
        if token in tokens:
            raise ValidationError("duplicate token")
        tokens.add(token)
        role_tokens[key] = token
    dep_ids: set[str] = set()
    out_deployments = []
    for dep in deployments:
        check_exact_keys(dep, ("deployment_id", "team_id", "criticality", "windows"))
        deployment_id = check_id(dep["deployment_id"], "deployment_id")
        team_id = check_id(dep["team_id"], "team_id")
        if deployment_id in dep_ids:
            raise ValidationError("duplicate deployment_id")
        if team_id not in team_ids:
            raise ValidationError("deployment names an unknown team")
        dep_ids.add(deployment_id)
        out_deployments.append({
            "deployment_id": deployment_id,
            "team_id": team_id,
            "criticality": check_criticality(dep["criticality"]),
            "windows": check_windows(dep["windows"]),
        })
    return {
        "teams": out_teams,
        "deployments": out_deployments,
        "feed_token": role_tokens["feed_token"],
        "scanner_token": role_tokens["scanner_token"],
        "ops_token": role_tokens["ops_token"],
    }


# --- export record parsers (shared field rules with requests) ---------------------------

def record_release(obj: dict) -> dict:
    check_exact_keys(obj, ("ecosystem", "package", "version", "day"))
    ecosystem = check_ecosystem(obj["ecosystem"])
    return {
        "ecosystem": ecosystem,
        "package": check_package(obj["package"]),
        "version": check_version(ecosystem, obj["version"]),
        "day": check_day(obj["day"]),
    }


def record_advisory(obj: dict) -> dict:
    check_exact_keys(obj, ("advisory_id", "ecosystem", "package", "ranges", "severity",
                           "likelihood", "published_day", "exploited_day"))
    ecosystem = check_ecosystem(obj["ecosystem"])
    published = check_day(obj["published_day"], "published_day")
    exploited = obj["exploited_day"]
    if exploited is not None:
        exploited = check_day(exploited, "exploited_day")
    return {
        "advisory_id": check_id(obj["advisory_id"], "advisory_id"),
        "ecosystem": ecosystem,
        "package": check_package(obj["package"]),
        "ranges": check_ranges(ecosystem, obj["ranges"]),
        "severity": check_severity(obj["severity"]),
        "likelihood": check_likelihood(obj["likelihood"]),
        "published_day": published,
        "exploited_day": exploited,
    }


def record_package(obj: dict) -> dict:
    check_exact_keys(obj, ("ecosystem", "package", "version"))
    ecosystem = check_ecosystem(obj["ecosystem"])
    return {
        "ecosystem": ecosystem,
        "package": check_package(obj["package"]),
        "version": check_version(ecosystem, obj["version"]),
    }


def record_upgrade(obj: dict) -> dict:
    check_exact_keys(obj, ("deployment_id", "ecosystem", "package", "version"))
    ecosystem = check_ecosystem(obj["ecosystem"])
    return {
        "deployment_id": check_id(obj["deployment_id"], "deployment_id"),
        "ecosystem": ecosystem,
        "package": check_package(obj["package"]),
        "version": check_version(ecosystem, obj["version"]),
    }


def record_exposure(obj: dict) -> dict:
    check_exact_keys(obj, ("deployment_id", "advisory_id", "ecosystem", "package", "version",
                           "opened_day", "fix_by", "closed_day"))
    ecosystem = check_ecosystem(obj["ecosystem"])
    opened = check_day(obj["opened_day"])
    fix_by = obj["fix_by"]
    if not is_int(fix_by) or fix_by < 0:
        raise ValidationError("bad fix_by")
    closed = obj["closed_day"]
    if closed is not None:
        closed = check_day(closed)
    return {
        "deployment_id": check_id(obj["deployment_id"], "deployment_id"),
        "advisory_id": check_id(obj["advisory_id"], "advisory_id"),
        "ecosystem": ecosystem,
        "package": check_package(obj["package"]),
        "version": check_version(ecosystem, obj["version"]),
        "opened_day": opened,
        "fix_by": fix_by,
        "closed_day": closed,
    }


def record_yank(obj: dict) -> dict:
    check_exact_keys(obj, ("ecosystem", "package", "version", "day"))
    ecosystem = check_ecosystem(obj["ecosystem"])
    return {
        "ecosystem": ecosystem,
        "package": check_package(obj["package"]),
        "version": check_version(ecosystem, obj["version"]),
        "day": check_day(obj["day"]),
    }


def record_freeze(obj: dict) -> dict:
    return validate_freeze_body(obj)
