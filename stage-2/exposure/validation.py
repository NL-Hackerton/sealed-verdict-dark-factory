"""Input validation shared by the HTTP layer and state import."""
from __future__ import annotations

import functools
import re

VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


class ValidationError(Exception):
    """Raised when a request or document fails the contract's validation rules."""


def is_int(value) -> bool:
    return type(value) is int


@functools.lru_cache(maxsize=65536)
def parse_version(text: str) -> tuple[int, int, int]:
    match = VERSION_RE.fullmatch(text) if isinstance(text, str) else None
    if not match:
        raise ValidationError("not a version")
    return tuple(int(part) for part in match.groups())


def check_version(value, what: str = "version") -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{what} must be a version string")
    try:
        parse_version(value)
    except ValidationError:
        raise ValidationError(f"{what} is not a valid version") from None
    return value


def check_package(value, what: str = "package") -> str:
    if not isinstance(value, str) or not PACKAGE_RE.fullmatch(value):
        raise ValidationError(f"{what} is not a valid package name")
    return value


def check_id(value, what: str = "id") -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise ValidationError(f"{what} is not a valid id")
    return value


def check_day(value, what: str = "day") -> int:
    if not is_int(value) or value < 0:
        raise ValidationError(f"{what} must be an integer of 0 or more")
    return value


def check_criticality(value) -> int:
    if not is_int(value) or not 1 <= value <= 5:
        raise ValidationError("criticality must be an integer from 1 to 5")
    return value


def check_windows(value) -> list[int]:
    if not isinstance(value, list) or not value:
        raise ValidationError("windows must be a non-empty list")
    seen = set()
    for item in value:
        if not is_int(item) or not 0 <= item <= 6:
            raise ValidationError("windows must hold integers from 0 to 6")
        if item in seen:
            raise ValidationError("windows must be distinct")
        seen.add(item)
    return list(value)


def check_exact_keys(obj, required, optional=()) -> None:
    if not isinstance(obj, dict):
        raise ValidationError("expected an object")
    allowed = set(required) | set(optional)
    keys = set(obj)
    if not set(required) <= keys:
        raise ValidationError("missing required field")
    if keys - allowed:
        raise ValidationError("unexpected field")


def check_ranges(value) -> list[dict]:
    if not isinstance(value, list) or not 1 <= len(value) <= 10:
        raise ValidationError("ranges must be a list of 1 to 10 ranges")
    ranges = []
    for item in value:
        check_exact_keys(item, ("introduced", "fixed"))
        introduced, fixed = item["introduced"], item["fixed"]
        intro_t = parse_version(check_version(introduced, "introduced")) if introduced is not None else None
        fixed_t = parse_version(check_version(fixed, "fixed")) if fixed is not None else None
        if intro_t is not None and fixed_t is not None and not intro_t < fixed_t:
            raise ValidationError("introduced must be older than fixed")
        ranges.append({"introduced": introduced, "fixed": fixed})
    return ranges


def in_ranges(version_text: str, ranges: list[dict]) -> bool:
    at = parse_version(version_text)
    for item in ranges:
        introduced = item["introduced"]
        fixed = item["fixed"]
        if introduced is not None and at < parse_version(introduced):
            continue
        if fixed is not None and at >= parse_version(fixed):
            continue
        return True
    return False


def check_reset_body(body) -> dict:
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
