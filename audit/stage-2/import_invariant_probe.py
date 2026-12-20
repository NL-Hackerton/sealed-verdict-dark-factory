#!/usr/bin/env python3
"""Probe stage-2 import validation of derived invariants (R-46, R-30, A-3).

usage: import_invariant_probe.py URL

Builds a valid stage-2 state, exports it, then imports documents whose checksum has been
recomputed after mutating derived invariants the service can never produce. Each must be
rejected with 422 validation_failed and must change nothing; exit code 1 if any is accepted.
"""
from __future__ import annotations

import copy
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_seq = [0]
FAILURES: list[str] = []


def key(prefix="iv"):
    _seq[0] += 1
    return f"{prefix}-{_seq[0]}-{time.monotonic_ns()}"


def call(method, path, token=None, body=None, idem=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if idem:
        req.add_header("Idempotency-Key", idem)
    try:
        with OPENER.open(req, timeout=15) as resp:
            text = resp.read().decode()
            status = resp.status
    except urllib.error.HTTPError as exc:
        text = exc.read().decode()
        status = exc.code
    return status, (json.loads(text) if text else None)


def canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def seal(state):
    return {"format": "exposure-stage2-export", "version": 2,
            "checksum": hashlib.sha256(canon(state).encode()).hexdigest(), "state": state}


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else " :: " + str(detail)[:260]))
    if not ok:
        FAILURES.append(name)


def post(path, token, body):
    return call("POST", path, token, body, key())


def main() -> int:
    reset = {
        "teams": [{"team_id": "t1", "token": "iv-team"}],
        "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                         "windows": [0, 1, 2, 3, 4, 5, 6]}],
        "feed_token": "iv-feed", "scanner_token": "iv-scan", "ops_token": "iv-ops",
    }
    F, S, O = "iv-feed", "iv-scan", "iv-ops"
    check("reset", call("POST", "/_test/reset", body=reset)[0] == 204)
    for eco, pkg, ver in (("plain", "libz", "1.0.0"), ("plain", "libz", "2.0.0"),
                          ("wren", "wlib", "1.0.0+aaa"), ("wren", "wlib", "2.0.0"),
                          ("plain", "extra", "1.0.0")):
        check(f"release {eco} {pkg} {ver}",
              post("/releases", F, {"ecosystem": eco, "package": pkg, "version": ver,
                                    "day": 0})[0] == 201)
    check("advisory A1", post("/advisories", F, {
        "advisory_id": "A1", "ecosystem": "plain", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 50, "likelihood": 0, "day": 0})[0] == 201)
    check("scan d1", post("/deployments/d1/scans", S, {
        "day": 0, "packages": [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"},
                               {"ecosystem": "wren", "package": "wlib",
                                "version": "1.0.0+aaa"}]})[0] == 200)
    check("advisory A2 day1", post("/advisories", F, {
        "advisory_id": "A2", "ecosystem": "plain", "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 60, "likelihood": 0, "day": 1})[0] == 201)
    check("exploit A1 day1", post("/advisories/A1/exploited", F, {"day": 1})[0] == 200)
    st, plan = post("/plans", O, {"day": 1, "slots": 2})
    check("plan day1 -> 201 with plain libz upgrade",
          st == 201 and any(u["ecosystem"] == "plain" and u["package"] == "libz"
                            and u["version"] == "2.0.0"
                            for u in plan["plan"]["upgrades"]), (st, plan))
    st, _ = post("/releases", F, {"ecosystem": "plain", "package": "dummy",
                                  "version": "1.0.0", "day": 2})
    check("release dummy day2 (highest day 2)", st == 201, st)
    check("yank wren wlib 2.0.0 day2",
          post("/yanks", F, {"ecosystem": "wren", "package": "wlib", "version": "2.0.0",
                             "day": 2})[0] == 200)
    check("freeze d1 day4..5 day2",
          post("/freezes", O, {"deployment_id": "d1", "from": 4, "until": 5,
                               "day": 2})[0] == 201)
    st, doc = call("GET", "/_test/export")
    check("base export", st == 200 and doc["format"] == "exposure-stage2-export", st)
    base = doc

    def test_mutant(name, mutate):
        d = copy.deepcopy(base)
        mutate(d["state"])
        payload = seal(d["state"])
        before = call("GET", "/_test/export")[1]
        st, body = call("POST", "/_test/import", body=payload)
        after = call("GET", "/_test/export")[1]
        ok = st == 422 and isinstance(body, dict) and \
            body.get("error", {}).get("code") == "validation_failed" and before == after
        check(f"crafted import rejected 422 ({name})", ok,
              f"status={st} body={str(body)[:120]} unchanged={before == after}")
        if st == 204:
            call("POST", "/_test/import", body=base)

    def m_drop_exposures(s):
        s["exposures"] = []

    def m_drop_one_open_exposure(s):
        for i, exp in enumerate(s["exposures"]):
            if exp["closed_day"] is None and exp["advisory_id"] == "A2":
                del s["exposures"][i]
                return
        raise AssertionError("A2 open exposure not found")

    def m_plan_older(s):
        for u in s["plans"][0]["upgrades"]:
            if u["ecosystem"] == "plain" and u["package"] == "libz":
                u["version"] = "1.0.0"  # released stored spelling, but not newer than running
                return
        raise AssertionError("plan upgrade not found")

    def m_open_before_published(s):
        for exp in s["exposures"]:
            if exp["advisory_id"] == "A2" and exp["closed_day"] is None:
                exp["opened_day"] = 0
                exp["fix_by"] = 90  # opened 0 + severity 60 band 90
                return
        raise AssertionError("A2 exposure not found")

    def m_exploited_before_published(s):
        for adv in s["advisories"]:
            if adv["advisory_id"] == "A2":
                adv["exploited_day"] = 0  # published_day 1
                return
        raise AssertionError("A2 not found")

    def m_yank_before_release(s):
        s["highest_day"] = 3
        for rel in s["releases"]:
            if rel["ecosystem"] == "wren" and rel["package"] == "wlib" \
                    and rel["version"] == "2.0.0":
                rel["day"] = 3
        # yank stays at day 2 (< release day 3)

    for name, fn in (("open exposures omitted", m_drop_exposures),
                     ("one open exposure omitted", m_drop_one_open_exposure),
                     ("plan upgrade to running/older version", m_plan_older),
                     ("exposure opened before advisory published", m_open_before_published),
                     ("advisory exploited before published", m_exploited_before_published),
                     ("yank before release day", m_yank_before_release)):
        test_mutant(name, fn)
    print(f"\n{len(FAILURES)} invariant finding(s)")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())
