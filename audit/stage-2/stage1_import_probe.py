#!/usr/bin/env python3
"""Auditor's stage-1 export import probe (R-46).

usage: stage1_import_probe.py URL
Loads audit/stage-2/stage1_fixture.json (export produced by the accepted stage-1 service at
7a1c759) and verifies the stage-2 service takes it over: plain migration, records, replays,
tokens, stage-2 export round-trip and atomic rejection of bad documents.
"""
from __future__ import annotations

import json
import pathlib
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
FIXTURE = json.loads((pathlib.Path(__file__).parent / "stage1_fixture.json").read_text())
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
RESULTS: list[tuple[str, bool, str]] = []
_seq = [0]


def key(prefix="ik"):
    _seq[0] += 1
    return f"{prefix}-{_seq[0]}-{time.monotonic_ns()}"


def call(method, path, token=None, body=None, idem=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token is not None:
        req.add_header("Authorization", "Bearer " + token)
    if idem is not None:
        req.add_header("Idempotency-Key", idem)
    try:
        with OPENER.open(req, timeout=15) as resp:
            text = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        status = exc.code
    try:
        parsed = json.loads(text) if text else None
    except ValueError:
        parsed = text
    return status, parsed


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name
          + ("" if cond else " :: " + str(detail)[:260]))


def err(p, code):
    return isinstance(p, dict) and isinstance(p.get("error"), dict) \
        and p["error"].get("code") == code


def main() -> int:
    tok = FIXTURE["tokens"]
    OPS, FEED2, SCANNER = tok["ops"], tok["feed_new"], tok["scanner"]
    # put some stage-2 state in place first to prove import replaces it
    reset = {"teams": [{"team_id": "zx", "token": "zxtok"}],
             "deployments": [{"deployment_id": "zd", "team_id": "zx", "criticality": 1,
                              "windows": [0]}],
             "feed_token": "zxf", "scanner_token": "zxs", "ops_token": "zxo"}
    st, _ = call("POST", "/_test/reset", body=reset)
    check("pre-import reset -> 204", st == 204, st)
    st, _ = call("POST", "/releases", "zxf", {"package": "old", "version": "1.0.0", "day": 0},
                 key())
    check("pre-import stage-2 release -> 201", st == 201, st)
    # import the stage-1 document without auth / idempotency key
    st, p = call("POST", "/_test/import", raw=json.dumps(FIXTURE["export"]).encode())
    check("import stage-1 export -> 204 without auth", st == 204, (st, p))
    st, summary = call("GET", "/summary", OPS)
    check("summary matches stage-1 export", st == 200 and summary == FIXTURE["summary"],
          (st, summary, FIXTURE["summary"]))
    # exposures: same rows plus ecosystem plain
    st, ex = call("GET", "/exposures?limit=500", OPS)
    want_rows = [dict(row, ecosystem="plain") for row in FIXTURE["exposures"]["exposures"]]
    got_rows = ex.get("exposures", []) if isinstance(ex, dict) else []
    check("exposures match stage-1 rows with ecosystem plain",
          st == 200 and got_rows == want_rows, (st, got_rows, want_rows))
    st, ex_plain = call("GET", "/exposures?limit=500&ecosystem=plain", OPS)
    check("imported exposures are plain",
          st == 200 and ex_plain == ex, (st, ex_plain))
    st, ex_wren = call("GET", "/exposures?ecosystem=wren", OPS)
    check("imported state has no wren exposures",
          st == 200 and ex_wren == {"exposures": [], "has_more": False}, (st, ex_wren))
    # deployments
    for dep_id, token in (("d1", tok["team_new"]), ("d2", tok["team2"])):
        st, dep = call("GET", f"/deployments/{dep_id}", token)
        want = json.loads(json.dumps(FIXTURE["deployments"][dep_id]))
        for item in want["deployment"]["packages"]:
            item["ecosystem"] = "plain"
        check(f"deployment {dep_id} matches stage-1 with plain ecosystem",
              st == 200 and dep == want, (st, dep, want))
    st, dep_old = call("GET", "/deployments/d1", tok["team_old"])
    check("old team token after import -> 401", st == 401 and err(dep_old, "unauthenticated"),
          (st, dep_old))
    st, _ = call("GET", "/deployments/d2", tok["team_new"])
    check("other team's deployment after import -> 404", st == 404, st)
    # advisory
    st, adv = call("GET", "/advisories/A1", OPS)
    want_adv = json.loads(json.dumps(FIXTURE["advisories"]["A1"]))
    want_adv["advisory"]["ecosystem"] = "plain"
    check("advisory A1 matches stage-1 with plain ecosystem",
          st == 200 and adv == want_adv, (st, adv, want_adv))
    # stored idempotent responses replay exactly (including refusals and before stale_time)
    for entry in FIXTURE["replays"]:
        r = entry["request"]
        st, body = call(r["method"], r["path"], r["token"], r["body"], r["key"])
        check(f"pre-export replay {r['key']} exact {entry['status']}",
              st == entry["status"] and body == entry["body"],
              (st, body, entry["status"], entry["body"]))
    # plan day already planned -> 409 already_planned (new key, day >= highest)
    big = FIXTURE["huge_day"]
    st, p = call("POST", "/plans", OPS, {"day": 3, "slots": 2}, key())
    check("plan day3 stale_time before already_planned (day3 < huge high-water)",
          st == 409 and err(p, "stale_time"), (st, p))
    st, p = call("POST", "/plans", OPS, {"day": big, "slots": 1}, key())
    check("new plan at imported highest day works",
          st == 201 and p["plan"]["day"] == big, (st, p))
    st, p = call("POST", "/plans", OPS, {"day": big, "slots": 1}, key())
    check("second plan same day -> 409 already_planned",
          st == 409 and err(p, "already_planned"), (st, p))
    # tokens continue: old feed 401, new feed/scanner/ops work; new stage-2 endpoints
    st, p = call("POST", "/releases", tok["feed_old"],
                 {"package": "postimp", "version": "1.0.0", "day": big}, key())
    check("old feed token after import -> 401", st == 401, (st, p))
    st, p = call("POST", "/releases", FEED2,
                 {"package": "postimp", "version": "1.0.0", "day": big}, key())
    check("new feed releases at imported high-water day -> 201 plain",
          st == 201 and p["release"]["ecosystem"] == "plain", (st, p))
    st, p = call("POST", "/deployments/d2/scans", SCANNER,
                 {"day": big, "packages": [{"package": "postimp", "version": "1.0.0"}]}, key())
    check("scanner token scans imported package -> 200",
          st == 200 and p["deployment"]["packages"] ==
          [{"ecosystem": "plain", "package": "postimp", "version": "1.0.0"}], (st, p))
    st, p = call("POST", "/yanks", FEED2,
                 {"package": "postimp", "version": "1.0.0", "day": big}, key())
    check("yank works on imported state -> 200 plain",
          st == 200 and p == {"yank": {"ecosystem": "plain", "package": "postimp",
                                       "version": "1.0.0", "day": big}}, (st, p))
    st, p = call("POST", "/freezes", tok["team_new"],
                 {"deployment_id": "d1", "from": big, "until": big, "day": big}, key())
    check("freeze works on imported state -> 201",
          st == 201 and p == {"freeze": {"deployment_id": "d1", "from": big,
                                         "until": big, "day": big}}, (st, p))
    # stage-2 export of migrated state round-trips
    st, sum2 = call("GET", "/summary", OPS)
    check("summary after new stage-2 writes", st == 200, (st, sum2))
    st, doc2 = call("GET", "/_test/export")
    check("stage-2 export of migrated state -> 200", st == 200 and isinstance(doc2, dict),
          (st, str(doc2)[:100]))
    st, _ = call("POST", "/_test/reset", body=reset)
    st, p = call("POST", "/_test/import", body=doc2)
    check("re-import own stage-2 export -> 204", st == 204, (st, p))
    st, doc3 = call("GET", "/_test/export")
    check("stage-2 export round-trip identical", st == 200 and doc3 == doc2, st)
    st, sum3 = call("GET", "/summary", OPS)
    check("summary preserved after stage-2 round-trip",
          st == 200 and sum3 == sum2, (st, sum3, sum2))
    # bad documents rejected atomically
    tampered = json.loads(json.dumps(FIXTURE["export"]))
    tampered["state"]["highest_day"] = 0
    bad_cases = [
        ("tampered stage-1 checksum", tampered),
        ("foreign {}", {}),
        ("foreign list", [1, 2]),
        ("stage-2 missing fields", {"format": doc2.get("format"), "version": 1,
                                    "checksum": "0", "state": {}}),
    ]
    for label, doc in bad_cases:
        st, p = call("POST", "/_test/import", body=doc)
        check(f"import {label} -> 422 validation_failed",
              st == 422 and err(p, "validation_failed"), (st, p))
    st, p = call("POST", "/_test/import", raw=b"{not json")
    check("import malformed JSON -> 422", st == 422 and err(p, "validation_failed"), (st, p))
    st, doc_after = call("GET", "/_test/export")
    check("failed imports changed nothing", st == 200 and doc_after == doc2, st)
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} stage-1 import checks passed")
    if failed:
        print("FAILED: " + "; ".join(failed))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
