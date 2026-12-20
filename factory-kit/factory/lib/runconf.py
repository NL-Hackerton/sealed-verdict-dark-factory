"""Reading and validating `plan/run.json` (contract section 4)."""
from __future__ import annotations

import json
import os
import re
from typing import Any

from . import globs

RUN_JSON = "plan/run.json"
FOLDER = re.compile(r"^stage-\d+$")


def is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate(conf: Any, run_dir: str | None = None, check_files: bool = True) -> list[str]:
    """Reasons why a parsed run.json is unusable; empty when it is valid.

    `run_dir` (the run directory holding `seat/` and `result/`) lets held paths that would
    cover the seats' own clones be refused. `check_files` requires spec files to exist."""
    if not isinstance(conf, dict):
        return ["run.json must be a JSON object"]
    reasons = []
    if not is_int(conf.get("open_stage")) or conf["open_stage"] < 1:
        reasons.append("open_stage must be an integer >= 1")
    if "run_id" in conf and not isinstance(conf["run_id"], str):
        reasons.append("run_id must be a string")
    entries = conf.get("stages")
    if not isinstance(entries, list) or not entries:
        reasons.append("stages must be a non-empty list")
        entries = []
    seen = set()
    for i, entry in enumerate(entries):
        where = f"stages[{i}]"
        if not isinstance(entry, dict):
            reasons.append(f"{where} must be an object")
            continue
        n = entry.get("n")
        if not is_int(n) or n < 1:
            reasons.append(f"{where}.n must be an integer >= 1")
        elif n in seen:
            reasons.append(f"{where}.n {n} is repeated")
        else:
            seen.add(n)
        spec = entry.get("spec")
        if not isinstance(spec, str) or not os.path.isabs(spec):
            reasons.append(f"{where}.spec must be an absolute file path")
        elif globs.has_magic(spec):
            reasons.append(f"{where}.spec must not contain wildcards")
        elif check_files and not os.path.isfile(spec):
            reasons.append(f"{where}.spec {spec} is not an existing file")
        name = entry.get("folder")
        if name is not None and (not isinstance(name, str) or not FOLDER.match(name)
                                 or (is_int(n) and name != f"stage-{n}")):
            reasons.append(f"{where}.folder must be \"stage-{n}\"")
        if "ui" in entry and not isinstance(entry["ui"], bool):
            reasons.append(f"{where}.ui must be true or false")
    held = conf.get("held_paths", [])
    if not isinstance(held, list):
        reasons.append("held_paths must be a list of absolute path globs")
        held = []
    covered = []
    if run_dir:
        covered = [os.path.join(os.path.realpath(run_dir), d) for d in ("seat", "result")]
    for i, pattern in enumerate(held):
        where = f"held_paths[{i}]"
        if not isinstance(pattern, str) or not os.path.isabs(pattern):
            reasons.append(f"{where} must be an absolute path string")
            continue
        prefix = globs.static_prefix(pattern)
        if prefix.rstrip("/") == "":
            reasons.append(f"{where} {pattern!r} would cover the whole file system")
            continue
        variants = {pattern, os.path.realpath(prefix) + pattern[len(prefix):]}
        for target in covered:
            if any(globs.pattern_reaches(p, target, True) for p in variants):
                reasons.append(f"{where} {pattern!r} would cover the seats' clones ({target})")
                break
    if conf.get("check_cmd") is not None and not isinstance(conf["check_cmd"], str):
        reasons.append("check_cmd must be a string or null")
    if conf.get("service") is not None and not isinstance(conf["service"], dict):
        reasons.append("service must be an object")
    return reasons


def load(data: bytes | str | None, run_dir: str | None = None,
         check_files: bool = True) -> tuple[dict[str, Any] | None, list[str]]:
    """(conf, reasons) for raw run.json content. Absent content is (None, [])."""
    if data is None:
        return None, []
    try:
        conf = json.loads(data)
    except (ValueError, UnicodeDecodeError) as exc:
        return None, [f"run.json is not valid JSON ({exc})"]
    reasons = validate(conf, run_dir, check_files)
    return (conf if not reasons else None), reasons


def parse(data: bytes | str | None) -> dict[str, Any] | None:
    """Parse run.json content; None when absent or not a JSON object."""
    if data is None:
        return None
    try:
        conf = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return None
    return conf if isinstance(conf, dict) else None


def stages(conf: dict[str, Any] | None) -> list[dict[str, Any]]:
    out = []
    for entry in (conf or {}).get("stages") or []:
        if isinstance(entry, dict) and isinstance(entry.get("n"), int):
            out.append(entry)
    return out


def stage(conf: dict[str, Any] | None, n: int) -> dict[str, Any] | None:
    for entry in stages(conf):
        if entry["n"] == n:
            return entry
    return None


def folder(conf: dict[str, Any] | None, n: int) -> str:
    """Stage folder name relative to the repository root; defaults to `stage-N`."""
    entry = stage(conf, n) or {}
    name = entry.get("folder")
    if isinstance(name, str) and name.strip().strip("/"):
        return name.strip().strip("/")
    return f"stage-{n}"


def open_stage(conf: dict[str, Any] | None, default: int = 1) -> int:
    value = (conf or {}).get("open_stage")
    return value if isinstance(value, int) and value >= 1 else default
