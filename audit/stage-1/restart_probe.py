#!/usr/bin/env python3
"""Kill -9 restart durability probe for Exposure stage 1 (R-9, R-29).

usage: restart_probe.py URL CONTAINER

Builds state, records every read plus the export document, SIGKILLs the container
process, restarts the same container on the same disk, and checks that every
response already sent is still true and that an idempotent request still replays.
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
        with OPENER.open(req, timeout=10) as resp:
            text = resp.read().decode()
            status = resp.status
    except urllib.error.HTTPError as exc:
        text = exc.read().decode()
        status = exc.code
    return status, json.loads(text) if text else None


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else " :: " + str(detail)))
    if not ok:
        FAILED.append(name)


def main() -> int:
    reset = {
        "teams": [{"team_id": "t1", "token": "r-team-1"}],
        "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 4,
                         "windows": [0, 1, 2, 3, 4, 5, 6]}],
        "feed_token": "r-feed", "scanner_token": "r-scan", "ops_token": "r-ops",
    }
    check("reset", call("POST", "/_test/reset", body=reset)[0] == 204)
    check("release keyed", call("POST", "/releases", "r-feed",
                                {"package": "libz", "version": "1.0.0", "day": 0},
                                key="persist-key")[0] == 201)
    check("second release", call("POST", "/releases", "r-feed",
                                 {"package": "libz", "version": "2.0.0", "day": 0},
                                 key="persist-key-2")[0] == 201)
    check("advisory", call("POST", "/advisories", "r-feed",
                           {"advisory_id": "A1", "package": "libz",
                            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
                            "severity": 95, "likelihood": 10, "day": 0},
                           key="persist-key-3")[0] == 201)
    check("scan", call("POST", "/deployments/d1/scans", "r-scan",
                       {"day": 1, "packages": [{"package": "libz", "version": "1.0.0"}]},
                       key="persist-key-4")[0] == 200)
    check("change", call("POST", "/deployments/d1/changes", "r-ops",
                         {"day": 2, "criticality": 5}, key="persist-key-5")[0] == 200)
    status, plan = call("POST", "/plans", "r-ops", {"day": 3, "slots": 4}, key="persist-key-6")
    check("plan", status == 201, f"{status} {plan}")
    check("token rotation", call("POST", "/tokens", "r-ops",
                                 {"team_id": "t1", "token": "r-team-2", "day": 4},
                                 key="persist-key-7")[0] == 200)
    status, first_release = call("POST", "/releases", "r-feed",
                                 {"package": "libz", "version": "2.1.0", "day": 4},
                                 key="persist-key-8")
    check("keyed release before kill", status == 201, f"{status} {first_release}")

    status, export_before = call("GET", "/_test/export")
    check("export before kill", status == 200)
    summary_before = call("GET", "/summary", "r-ops")[1]
    exposures_before = call("GET", "/exposures", "r-ops")[1]
    dep_before = call("GET", "/deployments/d1", "r-team-2")[1]

    subprocess.run(["docker", "kill", "-s", "KILL", CONTAINER], check=True,
                   capture_output=True)
    time.sleep(0.5)
    subprocess.run(["docker", "start", CONTAINER], check=True, capture_output=True)

    healthy = False
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if call("GET", "/health")[0] == 200:
                healthy = True
                break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.3)
    check("healthy after kill -9 restart", healthy)

    status, export_after = call("GET", "/_test/export")
    check("export identical after kill -9", export_before == export_after,
          f"{status} {str(export_after)[:120]}")
    check("summary identical after kill -9", summary_before == call("GET", "/summary", "r-ops")[1],
          f"{summary_before} vs {call('GET', '/summary', 'r-ops')[1]}")
    check("exposures identical after kill -9",
          exposures_before == call("GET", "/exposures", "r-ops")[1])
    check("deployment identical after kill -9",
          dep_before == call("GET", "/deployments/d1", "r-team-2")[1])

    replay = call("POST", "/releases", "r-feed",
                  {"package": "libz", "version": "2.1.0", "day": 4}, key="persist-key-8")
    check("idempotent replay after kill -9 returns first response",
          replay == (201, first_release), f"{replay} vs {(201, first_release)}")
    check("replay caused no duplicate", call("GET", "/summary", "r-ops")[1] == summary_before)
    check("rotated old team token still 401",
          call("GET", "/deployments/d1", "r-team-1")[0] == 401)
    check("rotated new team token still 200",
          call("GET", "/deployments/d1", "r-team-2")[0] == 200)
    check("past idempotent refusal still replays",
          call("POST", "/releases", "r-feed",
               {"package": "libz", "version": "2.1.0", "day": 4}, key="persist-key-8")
          == call("POST", "/releases", "r-feed",
                  {"package": "libz", "version": "2.1.0", "day": 4}, key="persist-key-8"))
    print(f"\n{'ALL PASS' if not FAILED else 'FAILED: ' + ', '.join(FAILED)}")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
