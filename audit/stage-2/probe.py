#!/usr/bin/env python3
"""Auditor's HTTP regression probe for stage-1 requirements on the stage-2 service.

Runs against a service started by `factory/bin/offline-check stage-1 --keep`.
Covers the requirement gaps in audit/stage-1/gaps.md: error contract, precedence,
stale_time, auth/404 scoping, token rotation, idempotency, exposure lifecycle,
pagination, plan rules, summary arithmetic, export/import, concurrency and timing.

usage: probe.py http://127.0.0.1:PORT
Exit code 0 when no blocking failure was observed, 1 otherwise.
"""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8080"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
RESULTS: list[tuple[str, bool, str]] = []
_seq = [0]


def key(prefix: str = "k") -> str:
    _seq[0] += 1
    return f"{prefix}-{_seq[0]}-{time.monotonic_ns()}"


def call(method, path, token=None, body=None, idem=None, raw=None, headers=None):
    data = raw if raw is not None else (json.dumps(body).encode("utf-8")
                                       if body is not None else None)
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token is not None:
        req.add_header("Authorization", "Bearer " + token)
    if idem is not None:
        req.add_header("Idempotency-Key", idem)
    for name, value in (headers or {}).items():
        req.add_header(name, value)
    started = time.monotonic()
    try:
        with OPENER.open(req, timeout=10) as resp:
            text = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        status = exc.code
    elapsed = time.monotonic() - started
    try:
        parsed = json.loads(text) if text else None
    except ValueError:
        parsed = text
    return status, parsed, elapsed


def check(name: str, condition: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(condition), detail))
    print(("PASS " if condition else "FAIL ") + name + ("" if condition else " :: " + detail))


RESET = {
    "teams": [{"team_id": "t1", "token": "tok-team-1"},
              {"team_id": "t2", "token": "tok-team-2"}],
    "deployments": [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 1, "windows": [0, 1, 2, 3, 4, 5, 6]},
        {"deployment_id": "d3", "team_id": "t1", "criticality": 2, "windows": [1, 4]},
    ],
    "feed_token": "tok-feed", "scanner_token": "tok-scanner", "ops_token": "tok-ops",
}
T1, T2, FEED, SCANNER, OPS = ("tok-team-1", "tok-team-2", "tok-feed", "tok-scanner", "tok-ops")


def reset(body=None):
    status, parsed, _ = call("POST", "/_test/reset", body=body or RESET)
    return status, parsed


def envelope_error(parsed, code):
    return isinstance(parsed, dict) and isinstance(parsed.get("error"), dict) \
        and parsed["error"].get("code") == code


def release(package, version, day, token=FEED, k=None):
    return call("POST", "/releases", token, {"package": package, "version": version, "day": day},
                k or key("rel"))


def advisory(aid, package, ranges, severity, likelihood, day, token=FEED, k=None):
    return call("POST", "/advisories", token,
                {"advisory_id": aid, "package": package, "ranges": ranges,
                 "severity": severity, "likelihood": likelihood, "day": day}, k or key("adv"))


def scan(dep, packages, day, token=SCANNER, k=None):
    return call("POST", f"/deployments/{dep}/scans", token,
                {"day": day, "packages": packages}, k or key("scan"))


def change(dep, day, token=OPS, k=None, **kwargs):
    body = {"day": day, **kwargs}
    return call("POST", f"/deployments/{dep}/changes", token, body, k or key("chg"))


def summary():
    return call("GET", "/summary", OPS)


def exposures(token=OPS, **params):
    query = "&".join(f"{k}={v}" for k, v in params.items())
    return call("GET", "/exposures" + ("?" + query if query else ""), token)


def main() -> int:
    # ---- health, auth, scoping ------------------------------------------------------
    status, _, _ = call("GET", "/health")
    check("health 200 without auth", status == 200, str(status))
    status, parsed, _ = call("GET", "/summary")
    check("summary no token -> 401 envelope", status == 401 and envelope_error(parsed, "unauthenticated"),
          f"{status} {parsed}")
    status, parsed, _ = call("GET", "/summary", "nope")
    check("summary unknown token -> 401", status == 401 and envelope_error(parsed, "unauthenticated"),
          f"{status} {parsed}")
    status, _ = reset()
    check("valid reset -> 204", status == 204, str(status))
    for tok, who in ((T1, "team"), (FEED, "feed"), (SCANNER, "scanner")):
        status, parsed, _ = call("GET", "/summary", tok)
        check(f"summary {who} token -> 403", status == 403 and envelope_error(parsed, "forbidden"),
              f"{status} {parsed}")
    status, parsed, _ = call("GET", "/deployments/d2", T1)
    check("other team's deployment -> 404", status == 404 and envelope_error(parsed, "not_found"),
          f"{status} {parsed}")
    status, _, _ = call("GET", "/deployments/d2", OPS)
    check("ops reads any deployment", status == 200, str(status))
    status, parsed, _ = call("GET", "/deployments/zzz", OPS)
    check("unknown deployment -> 404", status == 404 and envelope_error(parsed, "not_found"),
          f"{status} {parsed}")
    status, parsed, _ = call("GET", "/advisories/A-none", OPS)
    check("unknown advisory -> 404", status == 404 and envelope_error(parsed, "not_found"),
          f"{status} {parsed}")
    status, _, _ = call("GET", "/advisories/A-none", T1)
    check("advisory read by team -> 403", status == 403, str(status))
    d = call("GET", "/deployments/d1", OPS)[1]["deployment"]
    check("fresh deployment last_scan_day null", d["last_scan_day"] is None, str(d))

    # ---- reset validation atomicity -------------------------------------------------
    before = call("GET", "/deployments/d1", OPS)[1]
    bad = {"teams": [{"team_id": "t1", "token": "x"}, {"team_id": "t2", "token": "x"}],
           "deployments": [], "feed_token": "f", "scanner_token": "s", "ops_token": "o"}
    status, parsed = reset(bad)
    check("reset duplicate token -> 422", status == 422 and envelope_error(parsed, "validation_failed"),
          f"{status} {parsed}")
    after = call("GET", "/deployments/d1", OPS)[1]
    check("invalid reset changed nothing", before == after, "state changed")
    status, parsed, _ = call("POST", "/_test/reset", raw=b"{not json")
    check("reset malformed JSON -> 422", status == 422
          and envelope_error(parsed, "validation_failed"), f"{status} {parsed}")
    bad2 = json.loads(json.dumps(RESET))
    bad2["deployments"][0]["team_id"] = "ghost"
    status, parsed = reset(bad2)
    check("reset unknown team -> 422", status == 422
          and envelope_error(parsed, "validation_failed"), f"{status} {parsed}")
    bad3 = json.loads(json.dumps(RESET))
    bad3["deployments"][0]["windows"] = [0, 0]
    status, parsed = reset(bad3)
    check("reset duplicate windows -> 422", status == 422
          and envelope_error(parsed, "validation_failed"), f"{status} {parsed}")

    # ---- stale_time and high-water mark ---------------------------------------------
    status, _, _ = release("libz", "1.0.0", 5)
    check("release day 5 -> 201", status == 201, str(status))
    status, parsed, _ = release("libz", "1.0.1", 4)
    check("day below high-water -> 409 stale_time",
          status == 409 and envelope_error(parsed, "stale_time"), f"{status} {parsed}")
    status, parsed, _ = call("GET", "/summary", OPS)
    check("summary day tracks high-water", parsed.get("day") == 5, str(parsed))
    status, _, _ = release("libz", "1.0.2", 5)
    check("equal day accepted", status == 201, str(status))
    status, parsed, _ = call("POST", "/releases", FEED,
                             {"package": "BadName", "version": "1.0.0", "day": 4}, key("r"))
    check("bad body wins over stale day (422)", status == 422
          and envelope_error(parsed, "validation_failed"), f"{status} {parsed}")
    status, parsed, _ = call("POST", "/releases", FEED,
                             {"package": "libz", "version": "1.0.3", "day": 4})
    check("missing idempotency key wins over stale (422)", status == 422
          and envelope_error(parsed, "validation_failed"), f"{status} {parsed}")
    status, parsed, _ = call("POST", "/releases", FEED,
                             {"package": "libz", "version": "1.0.3", "day": 4}, key("r"))
    check("stale after body/key -> 409 stale_time", status == 409
          and envelope_error(parsed, "stale_time"), f"{status} {parsed}")

    # ---- precedence ----------------------------------------------------------------
    status, parsed, _ = call("POST", "/releases", "bad-token",
                             {"package": "Bad", "version": "x", "day": 4}, key("r"))
    check("bad token precedes bad body -> 401", status == 401, f"{status} {parsed}")
    status, parsed, _ = call("POST", "/releases", SCANNER,
                             {"package": "Bad", "version": "x", "day": 4}, key("r"))
    check("wrong role precedes bad body -> 403", status == 403, f"{status} {parsed}")
    status, parsed, _ = call("POST", "/deployments/ghost/scans", SCANNER,
                             {"day": 4, "packages": "x"}, key("s"))
    check("unknown path id precedes bad body -> 404", status == 404, f"{status} {parsed}")
    status, parsed, _ = call("POST", "/deployments/ghost/scans", SCANNER,
                             {"day": 4, "packages": []}, None)
    check("unknown path id precedes missing key -> 404", status == 404, f"{status} {parsed}")
    status, parsed, _ = call("POST", "/deployments/bad%20id/scans", SCANNER,
                             {"day": 4, "packages": []}, key("s"))
    check("syntactically bad path id -> 422", status == 422
          and envelope_error(parsed, "validation_failed"), f"{status} {parsed}")
    status, parsed, _ = call("POST", "/releases", FEED,
                             {"package": "libz", "version": "1.0.4", "day": 4, "extra": 1},
                             key("r"))
    check("extra field -> 422", status == 422
          and envelope_error(parsed, "validation_failed"), f"{status} {parsed}")

    # ---- token rotation ------------------------------------------------------------
    status, parsed, _ = call("POST", "/tokens", OPS,
                             {"team_id": "t1", "token": "tok-team-1b", "day": 5}, key("tok"))
    check("team token rotation 200 and omits token",
          status == 200 and parsed == {"token": {"team_id": "t1", "day": 5}}, f"{status} {parsed}")
    status, _, _ = call("GET", "/deployments/d1", "tok-team-1")
    check("old team token -> 401", status == 401, str(status))
    status, _, _ = call("GET", "/deployments/d1", "tok-team-1b")
    check("new team token sees same team", status == 200, str(status))
    status, parsed, _ = call("POST", "/tokens", OPS,
                             {"team_id": "t1", "token": "tok-team-1", "day": 5}, key("tok"))
    check("reuse of held token -> 409 token_taken", status == 409
          and envelope_error(parsed, "token_taken"), f"{status} {parsed}")
    status, parsed, _ = call("POST", "/tokens", OPS,
                             {"role": "feed", "token": "tok-feed-2", "day": 5}, key("tok"))
    check("feed rotation -> 200 role body", status == 200
          and parsed == {"token": {"role": "feed", "day": 5}}, f"{status} {parsed}")
    status, _, _ = call("GET", "/summary", "tok-feed")
    check("old feed token -> 401", status == 401, str(status))
    status, _, _ = call("POST", "/tokens", OPS,
                        {"role": "feed", "feed": True, "token": "tok-x", "day": 5}, key("tok"))
    check("two selectors -> 422", status == 422, str(status))
    status, _, _ = call("POST", "/tokens", OPS,
                        {"role": "ops", "token": "tok-x", "day": 5}, key("tok"))
    check("unknown role -> 422", status == 422, str(status))
    status, _, _ = call("POST", "/tokens", OPS,
                        {"team_id": "ghost", "token": "tok-x2", "day": 5}, key("tok"))
    check("unknown team -> 404", status == 404, str(status))
    FEED2 = "tok-feed-2"

    # ---- validation sweep ----------------------------------------------------------
    for bad_version in ("1.02.3", "1.2", "1.2.3.4", "-1.0.0", "1000000000.0.0", " 1.2.3"):
        status, parsed, _ = release("libz", bad_version, 5, token=FEED2)
        check(f"invalid version {bad_version!r} -> 422", status == 422
              and envelope_error(parsed, "validation_failed"), f"{status} {parsed}")
    status, _, _ = release("libz", "1.10.0", 5, token=FEED2)
    check("valid version 1.10.0 -> 201", status == 201, str(status))
    for bad_pkg in ("Libz", "-a", "a_b", ""):
        status, parsed, _ = release(bad_pkg, "1.0.0", 5, token=FEED2)
        check(f"invalid package {bad_pkg!r} -> 422", status == 422, str(status))
    for ranges in ([], [{"introduced": "1.0.0"}] * 11,
                   [{"introduced": "1.0.0"}],
                   [{"introduced": "2.0.0", "fixed": "1.0.0"}],
                   [{"introduced": "1.0.0", "fixed": "1.0.0"}],
                   [{"introduced": "1.0.0", "fixed": "2.0.0", "x": 1}]):
        status, parsed, _ = advisory("A-bad", "libz", ranges, 50, 10, 5, token=FEED2)
        check(f"invalid ranges {ranges!r} -> 422", status == 422, f"{status} {parsed}")
    status, _, _ = advisory("A-bothnull", "libz", [{"introduced": None, "fixed": None}], 0, 0, 5,
                            token=FEED2)
    check("both-null range valid -> 201", status == 201, str(status))
    for sev, lik in ((-1, 10), (101, 10), (50, -1), (50, 1001)):
        status, _, _ = advisory("A-b", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}],
                                sev, lik, 5, token=FEED2)
        check(f"severity/likelihood out of range {(sev, lik)} -> 422", status == 422, str(status))
    status, _, _ = scan("d1", [{"package": "libz", "version": "1.0.0"},
                               {"package": "libz", "version": "1.10.0"}], 5)
    check("scan duplicate package -> 422", status == 422, str(status))
    status, parsed, _ = scan("d1", [{"package": "libz", "version": "9.9.9"}], 5)
    check("scan unreleased -> 409 unknown_release", status == 409
          and envelope_error(parsed, "unknown_release"), f"{status} {parsed}")
    status, _, _ = change("d1", 5)
    check("change with neither field -> 422", status == 422, str(status))
    status, _, _ = change("d1", 5, criticality=3, extra=1)
    check("change extra field -> 422", status == 422, str(status))
    for slots in (-1, 1001):
        status, _, _ = call("POST", "/plans", OPS, {"day": 5, "slots": slots}, key("pl"))
        check(f"plan slots {slots} -> 422", status == 422, str(status))

    # ---- exposure lifecycle, summary, pagination -----------------------------------
    reset()
    release("libz", "1.0.0", 0)
    release("libz", "1.5.0", 0)
    release("libz", "2.0.0", 0)
    advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 95, 400, 0)
    scan("d1", [{"package": "libz", "version": "1.0.0"}], 0)
    status, parsed, _ = exposures()
    row = parsed["exposures"][0] if parsed.get("exposures") else {}
    check("exposure opens on scan with fix_by=opened+7",
          row.get("opened_day") == 0 and row.get("fix_by") == 7 and row.get("version") == "1.0.0"
          and row.get("exploited") is False and row.get("overdue") is False, str(parsed))
    change("d1", 1, criticality=5, windows=[1])
    status, parsed, _ = exposures()
    row = parsed["exposures"][0]
    check("change does not move fix_by", row.get("fix_by") == 7, str(parsed))
    scan("d1", [{"package": "libz", "version": "1.5.0"}], 1)
    row = exposures()[1]["exposures"][0]
    check("scan updates version while exposure stays open",
          row.get("version") == "1.5.0" and row.get("opened_day") == 0, str(row))
    scan("d1", [], 2)
    check("empty scan closes exposure", exposures()[1]["exposures"] == [], str(exposures()[1]))
    scan("d1", [{"package": "libz", "version": "1.0.0"}], 3)
    row = exposures()[1]["exposures"][0]
    check("reopen is a new exposure", row.get("opened_day") == 3 and row.get("fix_by") == 10,
          str(row))
    status, parsed, _ = call("POST", "/advisories/A1/exploited", FEED, {"day": 3}, key("exp"))
    check("flag exploited -> 200", status == 200 and parsed["advisory"]["exploited_day"] == 3,
          f"{status} {parsed}")
    status, parsed, _ = call("POST", "/advisories/A1/exploited", FEED, {"day": 3}, key("exp"))
    check("flag twice -> 409 already_exploited", status == 409
          and envelope_error(parsed, "already_exploited"), f"{status} {parsed}")
    status, parsed, _ = summary()
    want_risk = 5 * 95 * 10 * 1
    check("summary arithmetic (exploited, criticality)",
          parsed == {"day": 3, "open_exposures": 1, "overdue": 0, "exploited_open": 1,
                     "risk": want_risk}, str(parsed))
    # overdue boundary
    release("libz", "2.0.1", 10)
    status, parsed, _ = summary()
    check("day == fix_by is not overdue", parsed["overdue"] == 0, str(parsed))
    release("libz", "2.0.2", 11)
    status, parsed, _ = summary()
    check("day == fix_by+1 is overdue and weight x5",
          parsed["overdue"] == 1 and parsed["risk"] == 5 * 95 * 10 * 5, str(parsed))
    # team scoping and pagination
    scan("d2", [{"package": "libz", "version": "1.0.0"}], 11)
    status, parsed, _ = exposures(token="tok-team-1")
    check("team sees only its own exposures",
          all(r["deployment_id"] == "d1" for r in parsed["exposures"]), str(parsed))
    status, parsed, _ = exposures(limit=1)
    check("limit=1 has_more true", len(parsed["exposures"]) == 1 and parsed["has_more"] is True,
          str(parsed))
    first = parsed["exposures"][0]
    status, parsed2, _ = exposures(limit=1, after=f"{first['deployment_id']}/{first['advisory_id']}")
    check("after pagination moves on", parsed2["exposures"] and parsed2["exposures"][0] != first,
          str(parsed2))
    status, _, _ = exposures(limit=0)
    check("limit 0 -> 422", status == 422, str(status))
    status, _, _ = exposures(limit=501)
    check("limit 501 -> 422", status == 422, str(status))
    status, _, _ = exposures(after="nope")
    check("malformed after -> 422", status == 422, str(status))
    status, _, _ = exposures(deployment_id="ghost")
    check("unknown deployment filter -> 404", status == 404, str(status))
    status, _, _ = exposures(token="tok-team-1", deployment_id="d2")
    check("other team's deployment filter -> 404", status == 404, str(status))
    status, _, _ = call("GET", "/exposures?limit=1&limit=2", OPS)
    check("repeated query parameter -> 422", status == 422, str(status))
    status, parsed, _ = call("GET", "/exposures?limit=" + "9" * 5000, OPS)
    check("huge out-of-range limit -> 422", status == 422
          and envelope_error(parsed, "validation_failed"), f"{status} {str(parsed)[:120]}")

    # ---- plans ---------------------------------------------------------------------
    reset()
    release("libz", "1.0.0", 0)
    release("libz", "1.5.0", 0)
    release("libz", "2.0.0", 0)
    advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 80, 10, 0)
    scan("d1", [{"package": "libz", "version": "1.0.0"}], 0)   # windows [0,3] -> day 0 in
    scan("d3", [{"package": "libz", "version": "1.0.0"}], 0)   # windows [1,4] -> day 0 out
    status, parsed, _ = call("POST", "/plans", OPS, {"day": 0, "slots": 10}, key("pl"))
    ups = parsed.get("plan", {}).get("upgrades", []) if isinstance(parsed, dict) else []
    check("plan upgrades windowed deployment only",
          status == 201 and any(u["deployment_id"] == "d1" for u in ups)
          and not any(u["deployment_id"] == "d3" for u in ups), f"{status} {parsed}")
    check("plan chooses a released newer closing version",
          all(u["version"] == "2.0.0" for u in ups if u["deployment_id"] == "d1"),
          str(ups))
    check("plan uses fewer than slots only when no closer remains", len(ups) == 1, str(ups))
    status, _, _ = call("POST", "/plans", OPS, {"day": 0, "slots": 1}, key("pl"))
    check("second plan same day -> 409 already_planned", status == 409, str(status))
    d = call("GET", "/deployments/d1", OPS)[1]["deployment"]
    check("plan did not change what runs",
          d["packages"] == [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}], str(d))
    status, parsed, _ = call("POST", "/plans", OPS, {"day": 7, "slots": 0}, key("pl"))
    check("slots 0 -> empty plan", status == 201 and parsed["plan"]["upgrades"] == [], str(parsed))

    # ---- idempotency ---------------------------------------------------------------
    status1, body1, _ = call("POST", "/releases", FEED,
                             {"package": "idem", "version": "1.0.0", "day": 7}, "idem-key-1")
    status2, body2, _ = call("POST", "/releases", FEED,
                             {"package": "idem", "version": "1.0.0", "day": 7}, "idem-key-1")
    check("same key same body replays first response",
          (status1, body1) == (status2, body2) and status1 == 201, f"{status1} {status2}")
    status, parsed, _ = call("POST", "/releases", FEED,
                             {"package": "idem", "version": "1.0.1", "day": 7}, "idem-key-1")
    check("same key different body -> 409 idempotency_key_reuse", status == 409
          and envelope_error(parsed, "idempotency_key_reuse"), f"{status} {parsed}")
    status, parsed, _ = call("POST", "/advisories", FEED,
                             {"advisory_id": "A-idem", "package": "idem",
                              "ranges": [{"introduced": None, "fixed": None}],
                              "severity": 1, "likelihood": 1, "day": 7}, "idem-key-1")
    check("same key different path -> 409 idempotency_key_reuse", status == 409
          and envelope_error(parsed, "idempotency_key_reuse"), f"{status} {parsed}")
    advisory("A-dup", "idem", [{"introduced": None, "fixed": None}], 1, 1, 7, k="create-dup")
    status1, body1, _ = advisory("A-dup", "idem", [{"introduced": None, "fixed": None}],
                                 1, 1, 7, k="idem-refusal")
    status2, body2, _ = advisory("A-dup", "idem", [{"introduced": None, "fixed": None}],
                                 1, 1, 7, k="idem-refusal")
    check("refusal replay returns same refusal",
          status1 == status2 == 409 and body1 == body2, f"{status1} {status2} {body1} {body2}")
    status, _, _ = call("POST", "/releases", FEED,
                        {"package": "idem", "version": "1.0.2", "day": 7})
    check("missing idempotency key -> 422", status == 422, str(status))
    status, _, _ = call("POST", "/releases", FEED,
                        {"package": "idem", "version": "1.0.2", "day": 7}, "x" * 201)
    check("over-long idempotency key -> 422", status == 422, str(status))
    # caller-scoped across token rotation
    status1, body1, _ = call("POST", "/releases", FEED,
                             {"package": "idem", "version": "1.0.3", "day": 7}, "idem-rot")
    call("POST", "/tokens", OPS, {"role": "feed", "token": "tok-feed-3", "day": 7}, key("tok"))
    status2, body2, _ = call("POST", "/releases", "tok-feed-3",
                             {"package": "idem", "version": "1.0.3", "day": 7}, "idem-rot")
    check("idempotency key survives token rotation",
          (status1, body1) == (status2, body2) and status1 == 201, f"{status1} {status2}")

    # ---- export / import -----------------------------------------------------------
    status, doc, _ = call("GET", "/_test/export")
    check("export 200 without auth", status == 200 and isinstance(doc, dict), str(status))
    status, parsed, _ = call("POST", "/_test/import", raw=b"null", )
    check("import null -> 422", status == 422
          and envelope_error(parsed, "validation_failed"), f"{status} {parsed}")
    status, parsed, _ = call("POST", "/_test/import", body={})
    check("import foreign {} -> 422", status == 422
          and envelope_error(parsed, "validation_failed"), f"{status} {parsed}")
    status, parsed, _ = call("POST", "/_test/import", body={"format": "exposure-stage1-export",
                                                           "version": 1, "checksum": "0",
                                                           "state": {}})
    check("import tampered -> 422", status == 422, f"{status} {parsed}")
    before = call("GET", "/summary", OPS)[1]
    exp_before = exposures()[1]
    dep_before = call("GET", "/deployments/d1", OPS)[1]
    adv_before = call("GET", "/advisories/A1", OPS)[1]
    release("mutated", "1.0.0", 7, token="tok-feed-3")
    check("mutation after export is visible", call("GET", "/_test/export")[1] != doc)
    status, _, _ = call("POST", "/_test/import", body=doc)
    check("import own export -> 204", status == 204, str(status))
    after = call("GET", "/summary", OPS)[1]
    check("import round-trip preserves summary", before == after, f"{before} {after}")
    check("import round-trip preserves exposures", exposures()[1] == exp_before)
    check("import round-trip preserves deployment",
          call("GET", "/deployments/d1", OPS)[1] == dep_before)
    check("import round-trip preserves advisory",
          call("GET", "/advisories/A1", OPS)[1] == adv_before)
    check("export after import equals exported document",
          call("GET", "/_test/export")[1] == doc)
    status, body, _ = call("POST", "/releases", "tok-feed-3",
                           {"package": "idem", "version": "1.0.0", "day": 7}, "idem-key-1")
    check("idempotent replay after import returns first response",
          status == 201 and body == {"release": {"ecosystem": "plain", "package": "idem", "version": "1.0.0",
                                                 "day": 7}}, f"{status} {body}")
    status, _, _ = call("POST", "/_test/import", body={})
    check("failed import leaves state unchanged",
          call("GET", "/summary", OPS)[1] == after, "state changed")

    # ---- concurrency and timing ----------------------------------------------------
    reset()
    release("libz", "1.0.0", 0)
    release("libz", "2.0.0", 0)
    advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 1, 0)
    for i in range(20):
        scan(f"d{1 + i % 3}", [{"package": "libz", "version": "1.0.0"}], 0)
    slow = []
    errors = []

    def worker(i):
        if i % 2:
            status, _, elapsed = call("GET", "/summary", OPS)
        else:
            status, _, elapsed = call("GET", "/exposures", OPS, headers={})
        if elapsed >= 1.0:
            slow.append((i, elapsed))
        if status != 200:
            errors.append((i, status))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(50)]
    started = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("50 concurrent reads all 200", not errors, str(errors[:3]))
    check("50 concurrent reads each under 1s", not slow, str(slow[:3]))
    # duplicate plan race
    outcomes = []

    def plan_worker():
        status, _, _ = call("POST", "/plans", OPS, {"day": 0, "slots": 1}, key("race-" + str(threading.get_ident())))
        outcomes.append(status)

    threads = [threading.Thread(target=plan_worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("concurrent duplicate plan: exactly one 201",
          outcomes.count(201) == 1 and outcomes.count(409) == 19, str(outcomes))

    # ---- report --------------------------------------------------------------------
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    if failed:
        print("FAILED: " + "; ".join(failed))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
