#!/usr/bin/env python3
"""Build a deterministic fleet for the stage-2 dashboard UI probe.

usage: ui_fixture.py URL

Result: 60 deployments d001..d060 (team t1):
  d001..d020 run heron hlib 1.0 and crane clib 1.0  -> 40 exposures (Ah exploited+overdue, Ac overdue)
  d021..d040 run wren wlib 1.0.0+aaa               -> 20 exposures (Aw overdue)
  d041..d060 run plain plib 1.0.0                   -> 20 exposures (Ap open)
Highest accepted day is 100. GET /summary:
  day 100, open_exposures 80, overdue 60, exploited_open 20, risk 322200.
First 50 rows of GET /exposures (all ecosystems): d001/Ac .. d030/Aw (d001..d020 each Ac,Ah;
d021..d030 each Aw). In ecosystem plain: 20 rows d041..d060/Ap; heron: 20 rows d001..d020/Ah;
crane: 20 rows d001..d020/Ac; wren: 20 rows d021..d040/Aw.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
OPS = "ui-ops-token"
FEED = "ui-feed-token"
SCANNER = "ui-scanner-token"
TEAM = "ui-team-token"


def call(method, path, token=None, body=None, idem=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token is not None:
        req.add_header("Authorization", "Bearer " + token)
    if idem is not None:
        req.add_header("Idempotency-Key", idem)
    try:
        with OPENER.open(req, timeout=20) as resp:
            text = resp.read().decode()
            status = resp.status
    except urllib.error.HTTPError as exc:
        text = exc.read().decode()
        status = exc.code
    return status, json.loads(text) if text else None


def main() -> int:
    deps = [f"d{i:03d}" for i in range(1, 61)]
    reset = {
        "teams": [{"team_id": "t1", "token": TEAM}],
        "deployments": [{"deployment_id": d, "team_id": "t1", "criticality": 3,
                         "windows": [0, 1, 2, 3, 4, 5, 6]} for d in deps],
        "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS,
    }
    st, _ = call("POST", "/_test/reset", body=reset)
    assert st == 204, st
    n = [0]

    def post(path, token, body):
        n[0] += 1
        return call("POST", path, token, body, f"ui-{n[0]}")

    for eco, pkg, ver in (("heron", "hlib", "1.0"), ("heron", "hlib", "2.0"),
                          ("crane", "clib", "1.0"), ("crane", "clib", "2.0"),
                          ("wren", "wlib", "1.0.0+aaa"), ("wren", "wlib", "2.0.0"),
                          ("plain", "plib", "1.0.0"), ("plain", "plib", "2.0.0")):
        st, p = post("/releases", FEED, {"ecosystem": eco, "package": pkg,
                                         "version": ver, "day": 0})
        assert st == 201, (eco, pkg, ver, st, p)
    for aid, eco, pkg, ver, sev in (
            ("Ah", "heron", "hlib", "1.0", 95),
            ("Ac", "crane", "clib", "1.0", 75),
            ("Aw", "wren", "wlib", "1.0.0", 45),
            ("Ap", "plain", "plib", "1.0.0", 20)):
        st, p = post("/advisories", FEED, {
            "advisory_id": aid, "ecosystem": eco, "package": pkg,
            "ranges": [{"introduced": ver, "fixed": "2.0" if eco == "heron" else
                        ("2.0" if eco == "crane" else
                         ("2.0.0" if eco == "wren" else "2.0.0"))}],
            "severity": sev, "likelihood": 100, "day": 0})
        assert st == 201, (aid, st, p)
    for dep in deps[:20]:
        st, p = post(f"/deployments/{dep}/scans", SCANNER, {
            "day": 0, "packages": [{"ecosystem": "heron", "package": "hlib", "version": "1.0"},
                                   {"ecosystem": "crane", "package": "clib", "version": "1.0"}]})
        assert st == 200, (dep, st, p)
    for dep in deps[20:40]:
        st, p = post(f"/deployments/{dep}/scans", SCANNER, {
            "day": 0, "packages": [{"ecosystem": "wren", "package": "wlib",
                                    "version": "1.0.0+aaa"}]})
        assert st == 200, (dep, st, p)
    for dep in deps[40:60]:
        st, p = post(f"/deployments/{dep}/scans", SCANNER, {
            "day": 0, "packages": [{"ecosystem": "plain", "package": "plib",
                                    "version": "1.0.0"}]})
        assert st == 200, (dep, st, p)
    st, p = post("/advisories/Ah/exploited", FEED, {"day": 5})
    assert st == 200, (st, p)
    st, p = post("/releases", FEED, {"ecosystem": "plain", "package": "dummy",
                                     "version": "1.0.0", "day": 100})
    assert st == 201, (st, p)
    st, summ = call("GET", "/summary", OPS)
    print("summary", st, summ)
    assert summ == {"day": 100, "open_exposures": 80, "overdue": 60, "exploited_open": 20,
                    "risk": 322200}, summ
    st, ex = call("GET", "/exposures?limit=50", OPS)
    rows = [(r["deployment_id"], r["advisory_id"]) for r in ex["exposures"]]
    assert len(rows) == 50 and rows[0] == ("d001", "Ac") and rows[1] == ("d001", "Ah") \
        and rows[-1] == ("d030", "Aw"), rows[:4] + rows[-2:]
    print("fixture ready: 80 exposures, first 50 ends at", rows[-1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
