#!/usr/bin/env python3
"""Kill -9 restart durability probe for stage-2 state (ecosystems, yanks, freezes, huge days,
rotated tokens, idempotent responses).

usage: restart_probe2.py URL CONTAINER
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
CONTAINER = sys.argv[2]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
FAILED: list[str] = []


def call(method, path, token=None, body=None, key=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token is not None:
        req.add_header("Authorization", "Bearer " + token)
    if key is not None:
        req.add_header("Idempotency-Key", key)
    try:
        with OPENER.open(req, timeout=15) as resp:
            text = resp.read().decode()
            status = resp.status
    except urllib.error.HTTPError as exc:
        text = exc.read().decode()
        status = exc.code
    return status, json.loads(text) if text else None


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else " :: " + str(detail)[:240]))
    if not ok:
        FAILED.append(name)


def main() -> int:
    reset = {"teams": [{"team_id": "t1", "token": "rt1"}],
             "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 4,
                              "windows": [0, 1, 2, 3, 4, 5, 6]}],
             "feed_token": "rf", "scanner_token": "rs", "ops_token": "ro"}
    check("reset", call("POST", "/_test/reset", body=reset)[0] == 204)
    check("rel heron hlib 1.0", call("POST", "/releases", "rf",
          {"ecosystem": "heron", "package": "hlib", "version": "1.0", "day": 0}, "r1")[0] == 201)
    check("rel heron hlib 2.0", call("POST", "/releases", "rf",
          {"ecosystem": "heron", "package": "hlib", "version": "2.0", "day": 0}, "r2")[0] == 201)
    check("rel crane clib 1.0", call("POST", "/releases", "rf",
          {"ecosystem": "crane", "package": "clib", "version": "1.0", "day": 0}, "r3")[0] == 201)
    check("rel crane clib 2.0", call("POST", "/releases", "rf",
          {"ecosystem": "crane", "package": "clib", "version": "2.0", "day": 0}, "r4")[0] == 201)
    check("advisory heron", call("POST", "/advisories", "rf",
          {"advisory_id": "Ah", "ecosystem": "heron", "package": "hlib",
           "ranges": [{"introduced": "1.0", "fixed": "2.0"}],
           "severity": 90, "likelihood": 10, "day": 0}, "a1")[0] == 201)
    st, scan1 = call("POST", "/deployments/d1/scans", "rs",
                     {"day": 0, "packages": [
                         {"ecosystem": "heron", "package": "hlib", "version": "1.0"},
                         {"ecosystem": "crane", "package": "clib", "version": "1.0"}]}, "s1")
    check("scan mixed ecosystems", st == 200, (st, scan1))
    st, yank1 = call("POST", "/yanks", "rf",
                     {"ecosystem": "crane", "package": "clib", "version": "2.0-0", "day": 0},
                     "yank-key")
    check("yank crane clib 2.0 (equivalent spelling) -> 200",
          st == 200 and yank1 == {"yank": {"ecosystem": "crane", "package": "clib",
                                           "version": "2.0", "day": 0}}, (st, yank1))
    big = 2 ** 63
    st, freeze1 = call("POST", "/freezes", "ro",
                       {"deployment_id": "d1", "from": big + 5, "until": big + 5, "day": 0},
                       "freeze-key")
    check("huge-day freeze -> 201",
          st == 201 and freeze1 == {"freeze": {"deployment_id": "d1", "from": big + 5,
                                               "until": big + 5, "day": 0}}, (st, freeze1))
    st, plan1 = call("POST", "/plans", "ro", {"day": 0, "slots": 1}, "plan-key")
    check("plan day0 upgrades heron hlib to 2.0",
          st == 201 and plan1["plan"]["upgrades"] ==
          [{"deployment_id": "d1", "ecosystem": "heron", "package": "hlib",
            "version": "2.0"}], (st, plan1))
    check("rotate team token", call("POST", "/tokens", "ro",
          {"team_id": "t1", "token": "rt2", "day": 0}, "tok-key")[0] == 200)
    st, bigrel = call("POST", "/releases", "rf",
                      {"ecosystem": "plain", "package": "bigp", "version": "1.0.0",
                       "day": big}, "big-key")
    check("huge day release day 2^63 -> 201", st == 201, (st, bigrel))
    check("huge day release replay exact", call("POST", "/releases", "rf",
          {"ecosystem": "plain", "package": "bigp", "version": "1.0.0", "day": big},
          "big-key") == (st, bigrel))
    st, export_before = call("GET", "/_test/export")
    check("export before kill", st == 200)
    summary_before = call("GET", "/summary", "ro")
    exposures_before = call("GET", "/exposures?limit=500", "ro")
    dep_before = call("GET", "/deployments/d1", "rt2")

    subprocess.run(["docker", "kill", "-s", "KILL", CONTAINER], check=True, capture_output=True)
    time.sleep(0.5)
    subprocess.run(["docker", "start", CONTAINER], check=True, capture_output=True)
    healthy = False
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if call("GET", "/health")[0] == 200:
                healthy = True
                break
        except Exception:
            pass
        time.sleep(0.3)
    check("healthy after kill -9 restart", healthy)
    check("export identical after kill -9",
          call("GET", "/_test/export")[1] == export_before)
    check("summary identical", call("GET", "/summary", "ro") == summary_before,
          (summary_before, call("GET", "/summary", "ro")))
    check("exposures identical", call("GET", "/exposures?limit=500", "ro") == exposures_before)
    check("deployment identical", call("GET", "/deployments/d1", "rt2") == dep_before)
    check("yank replay identical after kill -9",
          call("POST", "/yanks", "rf",
               {"ecosystem": "crane", "package": "clib", "version": "2.0-0", "day": 0},
               "yank-key") == (200, yank1))
    check("freeze replay identical after kill -9",
          call("POST", "/freezes", "ro",
               {"deployment_id": "d1", "from": big + 5, "until": big + 5, "day": 0},
               "freeze-key") == (201, freeze1))
    check("plan replay identical after kill -9",
          call("POST", "/plans", "ro", {"day": 0, "slots": 1}, "plan-key") == (201, plan1))
    st, p = call("POST", "/yanks", "rf",
                 {"ecosystem": "crane", "package": "clib", "version": "2.0", "day": big},
                 "yank-again")
    check("yanked state persisted -> already_yanked 409",
          st == 409 and isinstance(p, dict) and p.get("error", {}).get("code") == "already_yanked",
          (st, p))
    st, p = call("POST", "/plans", "ro", {"day": big + 5, "slots": 5}, "plan-bigfrozen")
    check("frozen state persisted: plan on frozen huge day excludes d1",
          st == 201 and p["plan"]["upgrades"] == [], (st, p))
    check("old team token 401 / new 200",
          call("GET", "/deployments/d1", "rt1")[0] == 401
          and call("GET", "/deployments/d1", "rt2")[0] == 200)
    print(f"\n{'ALL PASS' if not FAILED else 'FAILED: ' + ', '.join(FAILED)}")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
