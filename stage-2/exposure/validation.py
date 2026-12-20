"""Primitive validation shared by requests, export/import and the domain service."""
from __future__ import annotations

import functools
import re

ECOSYSTEMS = ("plain", "wren", "heron", "crane")
ECOSYSTEM_SET = frozenset(ECOSYSTEMS)
VERSION_LIMIT = 64

NUMBER = r"(?:0|[1-9][0-9]{0,8})"
NUMBER_RE = re.compile(NUMBER)
PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")

_PLAIN_RE = re.compile(rf"({NUMBER})\.({NUMBER})\.({NUMBER})")
_WREN_RE = re.compile(
    rf"({NUMBER})\.({NUMBER})\.({NUMBER})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
_HERON_RE = re.compile(
    rf"(?:({NUMBER})!)?({NUMBER}(?:\.{NUMBER}){{0,4}})"
    rf"(?:(a|b|rc)({NUMBER})|\.(post|dev)({NUMBER}))?")
_CRANE_RE = re.compile(
    rf"(?:({NUMBER}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
_TEN_DIGITS_RE = re.compile(r"[0-9]{10}")
_HERON_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}
_CRANE_END = ((0,), 0)


class ValidationError(Exception):
    """Raised when a request or document fails the contract's validation rules."""


FIX_BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))


def fix_by_day(opened_day: int, severity: int) -> int:
    return opened_day + next(days for floor, days in FIX_BANDS if severity >= floor)


def is_int(value) -> bool:
    return type(value) is int


def check_ecosystem(value) -> str:
    if not isinstance(value, str) or value not in ECOSYSTEM_SET:
        raise ValidationError("ecosystem must be plain, wren, heron or crane")
    return value


def _crane_weight(char: str) -> int:
    return {"~": -1, ".": 300, "+": 301}.get(char, ord(char))


def _crane_part(text: str) -> tuple:
    runs = [((*map(_crane_weight, letters), 0), int(digits or 0))
            for letters, digits in re.findall(r"([^0-9]*)([0-9]*)", text)
            if letters or digits]
    return (*runs, _CRANE_END)


@functools.lru_cache(maxsize=65536)
def parse_version(ecosystem: str, text: str) -> tuple:
    """A comparable sort key for a version of `ecosystem`; raises ValidationError."""
    if not isinstance(text, str) or not text.isascii() or len(text) > VERSION_LIMIT:
        raise ValidationError(f"not a {ecosystem} version")
    if ecosystem == "plain":
        found = _PLAIN_RE.fullmatch(text)
        if not found:
            raise ValidationError("not a plain version")
        return tuple(int(part) for part in found.groups())
    if ecosystem == "wren":
        found = _WREN_RE.fullmatch(text)
        if not found:
            raise ValidationError("not a wren version")
        core = tuple(int(part) for part in found.groups()[:3])
        pre = found.group(4)
        if pre is None:
            return (core, 1, ())
        ids = []
        for identifier in pre.split("."):
            if identifier.isdigit():
                if not NUMBER_RE.fullmatch(identifier):
                    raise ValidationError("not a wren version")
                ids.append((1, int(identifier)))
            else:
                ids.append((0, identifier))
        return (core, 0, tuple(ids))
    if ecosystem == "heron":
        found = _HERON_RE.fullmatch(text)
        if not found:
            raise ValidationError("not a heron version")
        epoch, release, pre, pre_n, other, other_n = found.groups()
        numbers = [int(part) for part in release.split(".")]
        while numbers and numbers[-1] == 0:
            numbers.pop()
        kind, number = (pre, pre_n) if pre else (other, other_n)
        return (int(epoch or 0), tuple(numbers), _HERON_RANK[kind], int(number or 0))
    if ecosystem == "crane":
        found = _CRANE_RE.fullmatch(text)
        if not found or _TEN_DIGITS_RE.search(text):
            raise ValidationError("not a crane version")
        epoch, upstream, revision = found.groups()
        return (int(epoch or 0), _crane_part(upstream), _crane_part(revision or "0"))
    raise ValidationError("unknown ecosystem")


def check_version(ecosystem: str, value, what: str = "version") -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{what} must be a version string")
    try:
        parse_version(ecosystem, value)
    except ValidationError:
        raise ValidationError(f"{what} is not a valid {ecosystem} version") from None
    return value


def same_version(ecosystem: str, first: str, second: str) -> bool:
    return parse_version(ecosystem, first) == parse_version(ecosystem, second)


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


def check_severity(value) -> int:
    if not is_int(value) or not 0 <= value <= 100:
        raise ValidationError("severity must be an integer from 0 to 100")
    return value


def check_likelihood(value) -> int:
    if not is_int(value) or not 0 <= value <= 1000:
        raise ValidationError("likelihood must be an integer from 0 to 1,000")
    return value


def check_slots(value) -> int:
    if not is_int(value) or not 0 <= value <= 1000:
        raise ValidationError("slots must be an integer from 0 to 1,000")
    return value


def check_ranges(ecosystem: str, value) -> list[dict]:
    if not isinstance(value, list) or not 1 <= len(value) <= 10:
        raise ValidationError("ranges must be a list of 1 to 10 ranges")
    ranges = []
    for item in value:
        check_exact_keys(item, ("introduced", "fixed"))
        introduced, fixed = item["introduced"], item["fixed"]
        intro_t = (parse_version(ecosystem, check_version(ecosystem, introduced, "introduced"))
                   if introduced is not None else None)
        fixed_t = (parse_version(ecosystem, check_version(ecosystem, fixed, "fixed"))
                   if fixed is not None else None)
        if intro_t is not None and fixed_t is not None and not intro_t < fixed_t:
            raise ValidationError("introduced must be older than fixed")
        ranges.append({"introduced": introduced, "fixed": fixed})
    return ranges


@functools.lru_cache(maxsize=65536)
def parsed_ranges(ecosystem: str, bounds: tuple) -> tuple:
    """Parse cached range boundaries: ((introduced_order|None, fixed_order|None), ...)."""
    return tuple(
        (parse_version(ecosystem, introduced) if introduced is not None else None,
         parse_version(ecosystem, fixed) if fixed is not None else None)
        for introduced, fixed in bounds)


def range_bounds(ranges: list[dict]) -> tuple:
    return tuple((item["introduced"], item["fixed"]) for item in ranges)


def in_ranges(ecosystem: str, version: str, ranges: list[dict]) -> bool:
    at = parse_version(ecosystem, version)
    for introduced, fixed in parsed_ranges(ecosystem, range_bounds(ranges)):
        if introduced is not None and at < introduced:
            continue
        if fixed is not None and at >= fixed:
            continue
        return True
    return False
