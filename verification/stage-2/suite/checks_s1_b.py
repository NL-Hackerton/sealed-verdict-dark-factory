"""Acceptance checks R-14 .. R-22 (runtime contract, reset, callers, tokens, releases, advisories, scans)."""
from __future__ import annotations

import json

from common import (FEED, Keys, OPS, SCANNER, TEAM_TOKENS, advisory, base_body, check,
                    deployment, eq, expect_error, expect_status, exposure_map, exposures,
                    ok, release, reset_base, reset_body, rng, scan, summary)


@check("R-14_health_returns_200_once_ready")
def _(c, env):
    r = c.get("/health")
    expect_status(r, 200, "health")
    ok(r.elapsed <= 1.0, "health within 1s")


@check("R-15_error_envelope_and_validation")
def _(c, env):
    reset_base(c)
    k = Keys("r15")
    release(c, k, "p", "1.0.0", 0)
    expect_error(c.get("/summary", token=None), 401, "unauthenticated")
    r = c.post("/plans", token=TEAM_TOKENS["t1"], body={"day": 1, "slots": 1}, key=k())
    expect_error(r, 403, "forbidden")
    expect_error(c.get("/deployments/missing", token=OPS), 404, "not_found")
    r = c.post("/releases", token=FEED, body={"package": "p", "version": "bad", "day": 0}, key=k())
    expect_error(r, 422, "validation_failed")
    r = c.post("/releases", token=FEED, body={"package": "p", "version": "1.0.0", "day": 0}, key=k())
    expect_error(r, 409, "already_released")
    r = c.post("/releases", token=FEED, body={"package": "p", "version": "2.0.0", "day": -1}, key=k())
    expect_error(r, 422, "validation_failed")
    for path, token in [("/releases", FEED), ("/advisories", FEED),
                        ("/plans", OPS), ("/tokens", OPS)]:
        for raw in ["{", "", "[]", "null", '"x"']:
            expect_error(c.post(path, token=token, raw=raw, key=k()), 422, "validation_failed")
    cases = [
        ("/releases", FEED, {"package": "q", "day": 0}),
        ("/releases", FEED, {"package": "q", "version": "1.0.0", "day": 0, "extra": 1}),
        ("/releases", FEED, {"package": "q", "version": "1.0.0", "day": "0"}),
        ("/advisories", FEED, {"advisory_id": "A1", "package": "q",
                               "ranges": [rng("1.0.0", "2.0.0")],
                               "severity": 101, "likelihood": 10, "day": 0}),
        ("/plans", OPS, {"day": 1, "slots": 1, "extra": True}),
        ("/deployments/d1/changes", OPS, {"day": 1, "criticality": 4, "extra": 1}),
    ]
    for path, token, body in cases:
        expect_error(c.post(path, token=token, body=body, key=k()), 422, "validation_failed")
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    r = c.post("/advisories", token=FEED, body={
        "advisory_id": "A2", "package": "p",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0", "extra": 1}],
        "severity": 80, "likelihood": 100, "day": 0}, key=k())
    expect_error(r, 422, "validation_failed")
    r = c.post("/deployments/d1/scans", token=SCANNER, body={
        "day": 0, "packages": [{"package": "p", "version": "1.0.0", "extra": 1}]}, key=k())
    expect_error(r, 422, "validation_failed")
    for path, token in [("/deployments/nope", OPS), ("/advisories/nope", OPS)]:
        expect_error(c.get(path, token=token), 404, "not_found")


@check("R-15_validation_matrix_missing_fields")
def _(c, env):
    reset_base(c)
    k = Keys("r15b")
    release(c, k, "p", "1.0.0", 0)
    cases = [
        ("/releases", FEED, {"version": "1.0.0", "day": 0}),
        ("/releases", FEED, {"package": "q", "day": 0}),
        ("/advisories", FEED, {"package": "p", "ranges": [rng("1.0.0", "2.0.0")],
                               "severity": 50, "likelihood": 10, "day": 0}),
        ("/advisories", FEED, {"advisory_id": "B", "ranges": [rng("1.0.0", "2.0.0")],
                               "severity": 50, "likelihood": 10, "day": 0}),
        ("/advisories", FEED, {"advisory_id": "B", "package": "p",
                               "severity": 50, "likelihood": 10, "day": 0}),
        ("/advisories", FEED, {"advisory_id": "B", "package": "p",
                               "ranges": [rng("1.0.0", "2.0.0")], "likelihood": 10, "day": 0}),
        ("/advisories", FEED, {"advisory_id": "B", "package": "p",
                               "ranges": [rng("1.0.0", "2.0.0")], "severity": 50, "day": 0}),
        ("/deployments/d1/scans", SCANNER, {"packages": []}),
        ("/deployments/d1/scans", SCANNER, {"day": 0}),
        ("/deployments/d1/scans", SCANNER, {"day": 0, "packages": [{"package": "p"}]}),
        ("/deployments/d1/changes", OPS, {"day": 0}),
        ("/deployments/d1/changes", OPS, {"criticality": 2}),
        ("/plans", OPS, {"day": 0}),
        ("/plans", OPS, {"slots": 1}),
        ("/tokens", OPS, {"team_id": "t1", "day": 0}),
        ("/tokens", OPS, {"token": "tok-new", "day": 0}),
        ("/tokens", OPS, {"team_id": "t1", "token": "tok-new"}),
    ]
    for path, token, body in cases:
        expect_error(c.post(path, token=token, body=body, key=k()), 422, "validation_failed")


@check("R-16_check_precedence_order")
def _(c, env):
    reset_base(c)
    k = Keys("r16")
    release(c, k, "p", "1.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    release(c, k, "p", "2.0.0", 5)  # high-water day 5
    r = c.post("/deployments/nope/scans", token=None, body={"bogus": 1}, key=None)
    expect_error(r, 401, "unauthenticated")
    r = c.post("/deployments/nope/scans", token=TEAM_TOKENS["t1"], body={"bogus": 1}, key=None)
    expect_error(r, 403, "forbidden")
    r = c.post("/deployments/nope/scans", token=SCANNER, body={"bogus": 1}, key=None)
    expect_error(r, 404, "not_found")
    r = c.post("/deployments/d1/scans", token=SCANNER,
               body={"day": 4, "packages": "bad"}, key=None)
    expect_error(r, 422, "validation_failed")
    r = c.post("/deployments/d1/scans", token=SCANNER,
               body={"day": 4, "packages": [{"package": "p", "version": "1.0.0", "extra": 1}]},
               key=None)
    expect_error(r, 422, "validation_failed")
    r = c.post("/deployments/d1/scans", token=SCANNER,
               body={"day": 4, "packages": [{"package": "p", "version": "1.0.0"}]}, key=None)
    expect_error(r, 422, "validation_failed")
    r = c.post("/deployments/d1/scans", token=SCANNER,
               body={"day": 4, "packages": [{"package": "z", "version": "9.9.9"}]}, key=k())
    expect_error(r, 409, "stale_time")
    r = c.post("/deployments/d1/scans", token=SCANNER,
               body={"day": 6, "packages": [{"package": "z", "version": "9.9.9"}]}, key=k())
    expect_error(r, 409, "unknown_release")
    kk = "prec-key-1"
    r = c.post("/releases", token=FEED,
               body={"package": "q", "version": "1.0.0", "day": 6}, key=kk)
    expect_status(r, 201, "release for precedence")
    r = c.post("/releases", token=FEED,
               body={"package": "q", "version": "2.0.0", "day": 4}, key=kk)
    expect_error(r, 409, "idempotency_key_reuse")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "ghost", "token": "brand-new-1", "day": 4}, key=k())
    expect_error(r, 409, "stale_time")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "ghost", "token": "brand-new-1", "day": 6}, key=k())
    expect_error(r, 404, "not_found")
    r = c.post("/advisories/ghost/exploited", token=FEED, body={"bogus": 1}, key=None)
    expect_error(r, 404, "not_found")
    r = c.post("/advisories/A1/exploited", token=FEED,
               body={"day": 6, "bogus": 1}, key=k())
    expect_error(r, 422, "validation_failed")
    r = c.post("/advisories/A1/exploited", token=FEED, body={"day": 4}, key=k())
    expect_error(r, 409, "stale_time")
    r = c.post("/advisories/A1/exploited", token=FEED, body={"day": 6}, key=k())
    expect_status(r, 200, "exploit")
    r = c.post("/advisories/A1/exploited", token=FEED, body={"day": 7}, key=k())
    expect_error(r, 409, "already_exploited")
    r = c.get("/exposures", token=OPS, params={"deployment_id": "ghost", "limit": "0"})
    expect_error(r, 422, "validation_failed")
    r = c.get("/exposures", token=OPS, params={"deployment_id": "ghost"})
    expect_error(r, 404, "not_found")
    r = c.get("/exposures", token=None, params={"limit": "0"})
    expect_error(r, 401, "unauthenticated")
    r = c.get("/exposures", token=FEED, params={"limit": "0"})
    expect_error(r, 403, "forbidden")


@check("R-17_reset_valid_replaces_all_state")
def _(c, env):
    reset_base(c)
    k = Keys("r17")
    release(c, k, "p", "1.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    release(c, k, "p", "2.0.0", 3)
    c.post("/deployments/d1/changes", token=OPS, body={"day": 4, "criticality": 4}, key=k())
    c.post("/plans", token=OPS, body={"day": 4, "slots": 2}, key=k())
    eq(summary(c)["day"], 4, "pre-reset high day")
    new = {
        "teams": [{"team_id": "nt1", "token": "new-team-token"}],
        "deployments": [{"deployment_id": "nd1", "team_id": "nt1",
                         "criticality": 2, "windows": [1, 4]}],
        "feed_token": "new-feed", "scanner_token": "new-scanner", "ops_token": "new-ops",
    }
    r = c.post("/_test/reset", body=new, timeout=10.0)
    expect_status(r, 204, "reset")
    eq(r.raw, b"", "204 reset body empty")
    for old in [OPS, FEED, SCANNER, TEAM_TOKENS["t1"]]:
        expect_error(c.get("/summary", token=old), 401, "unauthenticated")
    expect_status(c.get("/summary", token="new-ops"), 200)
    eq(summary(c, token="new-ops")["day"], 0, "highest accepted day reset to 0")
    nd = deployment(c, "nd1", token="new-ops")
    eq(nd["packages"], [], "no packages after reset")
    eq(nd["last_scan_day"], None, "last_scan_day null")
    eq(nd["criticality"], 2, "criticality from reset body")
    eq(nd["windows"], [1, 4], "windows from reset body")
    eq(nd["team_id"], "nt1", "team_id")
    eq(exposures(c, token="new-ops")["exposures"], [], "no exposures after reset")
    expect_error(c.get("/advisories/A1", token="new-ops"), 404, "not_found")
    r = c.post("/releases", token="new-feed",
               body={"package": "p", "version": "1.0.0", "day": 0}, key=k())
    expect_status(r, 201, "release wiped and re-creatable")
    r = c.post("/plans", token="new-ops", body={"day": 0, "slots": 0}, key=k())
    expect_status(r, 201, "plan wiped and re-creatable")
    r = c.post("/_test/reset", token="garbage", body=new, timeout=10.0)
    expect_status(r, 204, "reset ignores auth")


@check("R-17_reset_invalid_body_atomic")
def _(c, env):
    reset_base(c)
    k = Keys("r17b")
    release(c, k, "p", "1.0.0", 0)
    good = base_body()

    def mutate(fn):
        b = json.loads(json.dumps(good))
        fn(b)
        return b

    def del_top(key):
        return lambda b: b.pop(key)

    def set_team(field, val):
        return lambda b: b["teams"][0].__setitem__(field, val)

    def set_dep(field, val):
        return lambda b: b["deployments"][0].__setitem__(field, val)

    invalids = [
        mutate(del_top("teams")), mutate(del_top("deployments")),
        mutate(del_top("feed_token")), mutate(del_top("scanner_token")),
        mutate(del_top("ops_token")),
        mutate(lambda b: b.__setitem__("extra", 1)),
        mutate(lambda b: b["teams"][0].__setitem__("extra", 1)),
        mutate(lambda b: b["deployments"][0].__setitem__("extra", 1)),
        mutate(set_team("team_id", "")), mutate(set_team("team_id", "bad id")),
        mutate(set_team("team_id", 5)), mutate(set_team("token", "")),
        mutate(set_team("token", 5)),
        mutate(lambda b: b.__setitem__("teams", "no")),
        mutate(lambda b: b.__setitem__("deployments", "no")),
        mutate(lambda b: b["teams"].append({"team_id": "t1", "token": "other"})),
        mutate(lambda b: b["teams"].append({"team_id": "t9", "token": TEAM_TOKENS["t1"]})),
        mutate(lambda b: b.__setitem__("feed_token", TEAM_TOKENS["t1"])),
        mutate(lambda b: b.__setitem__("scanner_token", FEED)),
        mutate(lambda b: b.__setitem__("ops_token", SCANNER)),
        mutate(lambda b: b.__setitem__("feed_token", "")),
        mutate(lambda b: b.__setitem__("scanner_token", 7)),
        mutate(lambda b: b.__setitem__("ops_token", None)),
        mutate(set_dep("team_id", "ghost")),
        mutate(set_dep("deployment_id", "")),
        mutate(set_dep("deployment_id", "bad id")),
        mutate(lambda b: b["deployments"].append(dict(b["deployments"][0]))),
    ]
    for crit in [0, 6, True, 1.5, "3", None]:
        invalids.append(mutate(set_dep("criticality", crit)))
    for wins in [[], [0, 0], [-1], [7], [True], "0", None,
                 [0, 1, 2, 3, 4, 5, 6, 7], [1.5]]:
        invalids.append(mutate(set_dep("windows", wins)))
    for body in invalids:
        r = c.post("/_test/reset", body=body, timeout=10.0)
        expect_error(r, 422, "validation_failed")
    for raw in ["{", "", "[]", "null"]:
        r = c.post("/_test/reset", raw=raw, timeout=10.0)
        expect_error(r, 422, "validation_failed")
    expect_status(c.get("/summary", token=OPS), 200)
    r = c.post("/releases", token=FEED,
               body={"package": "p", "version": "1.0.0", "day": 0}, key=k())
    expect_error(r, 409, "already_released")


@check("R-18_auth_401_403_every_endpoint")
def _(c, env):
    reset_base(c)
    k = Keys("r18")
    release(c, k, "p", "1.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    all_tokens = [("ops", OPS), ("feed", FEED), ("scanner", SCANNER),
                  ("t1", TEAM_TOKENS["t1"]), ("t2", TEAM_TOKENS["t2"]),
                  ("t3", TEAM_TOKENS["t3"])]
    endpoints = [
        ("POST", "/tokens", {"ops"}, True),
        ("POST", "/releases", {"feed"}, True),
        ("POST", "/advisories", {"feed"}, True),
        ("GET", "/advisories/A1", {"ops"}, False),
        ("POST", "/advisories/A1/exploited", {"feed"}, True),
        ("POST", "/deployments/d1/scans", {"scanner"}, True),
        ("GET", "/deployments/d1", {"ops", "t1"}, False),
        ("POST", "/deployments/d1/changes", {"ops"}, True),
        ("POST", "/plans", {"ops"}, True),
        ("GET", "/exposures", {"ops", "t1", "t2", "t3"}, False),
        ("GET", "/summary", {"ops"}, False),
    ]
    for method, path, allowed, is_post in endpoints:
        for headers in [{}, {"Authorization": "Bearer"},
                        {"Authorization": "Bearer nope"},
                        {"Authorization": "Basic abc"}, {"Authorization": "nope"}]:
            if is_post:
                r = c.request(method, path, headers=headers, body={}, key=k())
            else:
                r = c.request(method, path, headers=headers)
            expect_error(r, 401, "unauthenticated")
        for name, token in all_tokens:
            if name in allowed:
                continue
            if is_post:
                r = c.post(path, token=token, body={}, key=k())
            else:
                r = c.get(path, token=token)
            if method == "GET" and path.startswith("/deployments/") and name.startswith("t"):
                expect_error(r, 404, "not_found")
            else:
                expect_error(r, 403, "forbidden")
        name, token = next((n, t) for n, t in all_tokens if n in allowed)
        if is_post:
            r = c.post(path, token=token, body={}, key=k())
        else:
            r = c.get(path, token=token)
        ok(r.status not in (401, 403), f"{name} may call {path}, got {r.status}")


@check("R-18_team_scope_other_team_is_404")
def _(c, env):
    reset_base(c)
    k = Keys("r18b")
    release(c, k, "p", "1.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    scan(c, k, "d2", 0, [("p", "1.0.0")])
    expect_status(c.get("/deployments/d1", token=TEAM_TOKENS["t1"]), 200)
    expect_error(c.get("/deployments/d2", token=TEAM_TOKENS["t1"]), 404, "not_found")
    expect_status(c.get("/deployments/d2", token=TEAM_TOKENS["t2"]), 200)
    expect_status(c.get("/deployments/d2", token=OPS), 200)
    t1 = exposures(c, token=TEAM_TOKENS["t1"])
    eq({e["deployment_id"] for e in t1["exposures"]}, {"d1"}, "team sees own exposures")
    t2 = exposures(c, token=TEAM_TOKENS["t2"])
    eq({e["deployment_id"] for e in t2["exposures"]}, {"d2"}, "team 2 sees own")
    ops = exposures(c, token=OPS)
    eq({e["deployment_id"] for e in ops["exposures"]}, {"d1", "d2"}, "ops sees all")
    r = c.get("/exposures", token=TEAM_TOKENS["t1"], params={"deployment_id": "d2"})
    expect_error(r, 404, "not_found")
    r = c.get("/exposures", token=TEAM_TOKENS["t1"], params={"deployment_id": "ghost"})
    expect_error(r, 404, "not_found")
    r = c.get("/exposures", token=OPS, params={"deployment_id": "d1"})
    expect_status(r, 200, "ops filter")
    eq({e["deployment_id"] for e in r.body["exposures"]}, {"d1"}, "ops filter d1")


@check("R-19_token_team_rotation")
def _(c, env):
    reset_base(c)
    k = Keys("r19")
    old = TEAM_TOKENS["t1"]
    new = "fresh-team-t1"
    r = c.post("/tokens", token=OPS, body={"team_id": "t1", "token": new, "day": 1}, key=k())
    expect_status(r, 200, "team token rotation")
    eq(r.body, {"token": {"team_id": "t1", "day": 1}}, "team token response exact")
    ok(new.encode() not in r.raw, "response must not repeat token")
    expect_error(c.get("/deployments/d1", token=old), 401, "unauthenticated")
    expect_status(c.get("/deployments/d1", token=new), 200)
    expect_error(c.get("/deployments/d2", token=new), 404, "not_found")
    expect_error(c.get("/summary", token=new), 403, "forbidden")
    newest = "fresh-team-t1-2"
    r = c.post("/tokens", token=OPS, body={"team_id": "t1", "token": newest, "day": 2}, key=k())
    expect_status(r, 200, "second rotation")
    expect_error(c.get("/deployments/d1", token=new), 401, "unauthenticated")
    expect_status(c.get("/deployments/d1", token=newest), 200)


@check("R-19_token_feed_scanner_role_forms")
def _(c, env):
    reset_base(c)
    k = Keys("r19b")
    r = c.post("/tokens", token=OPS, body={"role": "feed", "token": "fresh-feed", "day": 0}, key=k())
    expect_status(r, 200, "rotate feed via role")
    eq(r.body, {"token": {"role": "feed", "day": 0}}, "feed role response exact")
    ok(b"fresh-feed" not in r.raw, "no token echo")
    expect_error(c.post("/releases", token=FEED,
                        body={"package": "p", "version": "1.0.0", "day": 0}, key=k()),
                 401, "unauthenticated")
    expect_status(c.post("/releases", token="fresh-feed",
                         body={"package": "p", "version": "1.0.0", "day": 0}, key=k()), 201)
    r = c.post("/tokens", token=OPS,
               body={"role": "scanner", "token": "fresh-scanner", "day": 0}, key=k())
    expect_status(r, 200, "rotate scanner via role")
    eq(r.body, {"token": {"role": "scanner", "day": 0}}, "scanner role response exact")
    expect_error(c.post("/deployments/d1/scans", token=SCANNER,
                        body={"day": 0, "packages": []}, key=k()), 401, "unauthenticated")
    expect_status(c.post("/deployments/d1/scans", token="fresh-scanner",
                         body={"day": 0, "packages": []}, key=k()), 200)
    r = c.post("/tokens", token=OPS, body={"feed": True, "token": "fresh-feed-2", "day": 0}, key=k())
    expect_status(r, 200, "rotate feed via feed:true")
    eq(r.body, {"token": {"role": "feed", "day": 0}}, "feed true response")
    expect_error(c.post("/releases", token="fresh-feed",
                        body={"package": "q", "version": "1.0.0", "day": 0}, key=k()),
                 401, "unauthenticated")
    expect_status(c.post("/releases", token="fresh-feed-2",
                         body={"package": "q", "version": "1.0.0", "day": 0}, key=k()), 201)
    r = c.post("/tokens", token=OPS, body={"scanner": True, "team_id": "t1",
                                           "token": "fresh-scanner-2", "day": 0}, key=k())
    expect_status(r, 200, "rotate scanner with team_id")
    eq(r.body, {"token": {"role": "scanner", "team_id": "t1", "day": 0}}, "echoed team_id")
    expect_error(c.post("/deployments/d1/scans", token="fresh-scanner",
                        body={"day": 0, "packages": []}, key=k()), 401, "unauthenticated")
    expect_status(c.post("/deployments/d1/scans", token="fresh-scanner-2",
                         body={"day": 0, "packages": []}, key=k()), 200)
    r = c.post("/tokens", token=OPS, body={"role": "feed", "team_id": "t2",
                                           "token": "fresh-feed-3", "day": 0}, key=k())
    expect_status(r, 200, "role feed with team_id")
    eq(r.body, {"token": {"role": "feed", "team_id": "t2", "day": 0}}, "role+team_id echo")


@check("R-19_token_validation_and_taken")
def _(c, env):
    reset_base(c)
    k = Keys("r19c")
    invalid_bodies = [
        {"token": "x1", "day": 0},
        {"role": "feed", "feed": True, "token": "x2", "day": 0},
        {"feed": True, "scanner": True, "token": "x3", "day": 0},
        {"role": "ops", "token": "x4", "day": 0},
        {"role": "team", "token": "x5", "day": 0},
        {"role": 5, "token": "x6", "day": 0},
        {"feed": False, "token": "x7", "day": 0},
        {"scanner": "true", "token": "x8", "day": 0},
        {"team_id": "t1", "token": "x9", "day": 0, "extra": 1},
        {"role": "feed", "token": "x10", "day": 0, "extra": 1},
        {"team_id": "t1", "token": "", "day": 0},
        {"team_id": "t1", "token": 5, "day": 0},
        {"team_id": "t1", "token": None, "day": 0},
        {"role": "feed", "token": "", "day": 0},
        {"team_id": "t1", "token": "x11", "day": -1},
        {"role": "feed", "token": "x12", "day": True},
        {"team_id": "t1", "token": "x13", "day": 1.5},
    ]
    for body in invalid_bodies:
        expect_error(c.post("/tokens", token=OPS, body=body, key=k()), 422, "validation_failed")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t1", "token": "x14", "day": 0}, key=None)
    expect_error(r, 422, "validation_failed")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "ghost", "token": "x15", "day": 0}, key=k())
    expect_error(r, 404, "not_found")
    for used in [OPS, FEED, SCANNER, TEAM_TOKENS["t1"]]:
        r = c.post("/tokens", token=OPS,
                   body={"team_id": "t1", "token": used, "day": 0}, key=k())
        expect_error(r, 409, "token_taken")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t1", "token": "rotate-once", "day": 0}, key=k())
    expect_status(r, 200, "first rotation")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t1", "token": "rotate-twice", "day": 0}, key=k())
    expect_status(r, 200, "second rotation")
    for used in ["rotate-once", "rotate-twice"]:
        r = c.post("/tokens", token=OPS,
                   body={"role": "feed", "token": used, "day": 0}, key=k())
        expect_error(r, 409, "token_taken")


@check("R-19_token_key_survives_rotation")
def _(c, env):
    reset_base(c)
    k = Keys("r19d")
    key = "feed-release-key"
    body = {"package": "p", "version": "1.0.0", "day": 0}
    r1 = c.post("/releases", token=FEED, body=body, key=key)
    expect_status(r1, 201, "release")
    r = c.post("/tokens", token=OPS,
               body={"role": "feed", "token": "feed-rotated", "day": 1}, key=k())
    expect_status(r, 200, "rotate feed")
    r = c.post("/releases", token=FEED, body=body, key=key)
    expect_error(r, 401, "unauthenticated")
    r = c.post("/releases", token="feed-rotated", body=body, key=key)
    expect_status(r, 201, "key scoped to caller not token")
    eq(r.body, r1.body, "stored first response returned")
    r = c.post("/releases", token="feed-rotated",
               body={"package": "p", "version": "1.0.0", "day": 1}, key=k())
    expect_error(r, 409, "already_released")
    r = c.post("/releases", token="feed-rotated",
               body={"package": "p", "version": "1.0.0", "day": 1}, key=key)
    expect_error(r, 409, "idempotency_key_reuse")


@check("R-19_token_rotation_replay_and_stale")
def _(c, env):
    reset_base(c)
    k = Keys("r19e")
    body = {"team_id": "t1", "token": "replay-new-token", "day": 2}
    key = "token-replay-key"
    r1 = c.post("/tokens", token=OPS, body=body, key=key)
    expect_status(r1, 200, "rotation")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t2", "token": "other-new", "day": 5}, key=k())
    expect_status(r, 200, "advance day")
    r2 = c.post("/tokens", token=OPS, body=body, key=key)
    expect_status(r2, 200, "replay token rotation")
    eq(r2.body, r1.body, "same response")
    eq(r1.body, {"token": {"team_id": "t1", "day": 2}}, "body")
    expect_status(c.get("/deployments/d1", token="replay-new-token"), 200)
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t1", "token": "too-late-token", "day": 4}, key=k())
    expect_error(r, 409, "stale_time")
    expect_error(c.get("/deployments/d1", token="too-late-token"), 401, "unauthenticated")


@check("R-20_release_create_shape_and_duplicate")
def _(c, env):
    reset_base(c)
    k = Keys("r20")
    r = c.post("/releases", token=FEED,
               body={"package": "libz", "version": "1.2.0", "day": 0}, key=k())
    expect_status(r, 201, "release")
    eq(r.body, {"release": {"ecosystem": "plain", "package": "libz", "version": "1.2.0", "day": 0}}, "release response")
    r = c.post("/releases", token=FEED,
               body={"package": "libz", "version": "1.2.0", "day": 0}, key=k())
    expect_error(r, 409, "already_released")
    r = c.post("/releases", token=FEED,
               body={"package": "libz", "version": "1.2.1", "day": 0}, key=k())
    expect_status(r, 201, "new version of same package")
    r = c.post("/releases", token=FEED,
               body={"package": "other", "version": "1.2.0", "day": 0}, key=k())
    expect_status(r, 201, "same version different package")
    r = c.post("/releases", token=FEED,
               body={"package": "libz", "version": "1.2.0", "day": 3}, key=k())
    expect_error(r, 409, "already_released")
    expect_status(c.post("/tokens", token=OPS,
                         body={"team_id": "t1", "token": "r20-late", "day": 4}, key=k()), 200)
    r = c.post("/releases", token=FEED,
               body={"package": "libz", "version": "1.2.0", "day": 2}, key=k())
    expect_error(r, 409, "stale_time")


@check("R-20_release_validation")
def _(c, env):
    reset_base(c)
    k = Keys("r20b")
    cases = [
        {}, {"package": "p", "version": "1.0.0"},
        {"package": "p", "version": "1.0.0", "day": 0, "extra": 1},
        {"package": "Bad", "version": "1.0.0", "day": 0},
        {"package": "p", "version": "01.0.0", "day": 0},
        {"package": "p", "version": "1.0.0", "day": -1},
        {"package": "p", "version": "1.0.0", "day": "0"},
        {"package": 5, "version": "1.0.0", "day": 0},
        {"package": None, "version": "1.0.0", "day": 0},
        {"package": "p", "version": None, "day": 0},
        {"package": "p", "version": "1.0.0", "day": None},
    ]
    for body in cases:
        expect_error(c.post("/releases", token=FEED, body=body, key=k()), 422, "validation_failed")
    expect_error(c.post("/releases", token=FEED, raw="{bad json", key=k()), 422, "validation_failed")
    expect_error(c.post("/releases", token=FEED, raw="", key=k()), 422, "validation_failed")


@check("R-21_advisory_create_get_exploit")
def _(c, env):
    reset_base(c)
    k = Keys("r21")
    body = {"advisory_id": "A1", "package": "libz",
            "ranges": [rng("1.0.0", "1.2.0"), rng(None, "0.5.0")],
            "severity": 75, "likelihood": 120, "day": 3}
    r = c.post("/advisories", token=FEED, body=body, key=k())
    expect_status(r, 201, "create advisory")
    want = {"advisory": {"advisory_id": "A1", "ecosystem": "plain", "package": "libz",
                         "ranges": [rng("1.0.0", "1.2.0"), rng(None, "0.5.0")],
                         "severity": 75, "likelihood": 120,
                         "published_day": 3, "exploited_day": None}}
    eq(r.body, want, "advisory response")
    r = c.get("/advisories/A1", token=OPS)
    expect_status(r, 200, "GET advisory")
    eq(r.body, want, "GET advisory body")
    r = c.post("/advisories", token=FEED, body={**body, "package": "other"}, key=k())
    expect_error(r, 409, "already_exists")
    r = c.post("/advisories", token=FEED, body={
        "advisory_id": "A2", "package": "never-released",
        "ranges": [rng("0.0.0", "1.0.0")], "severity": 0, "likelihood": 0, "day": 3}, key=k())
    expect_status(r, 201, "advisory for unreleased package")
    r = c.post("/advisories/A1/exploited", token=FEED, body={"day": 9}, key=k())
    expect_status(r, 200, "exploit flag")
    want_exp = json.loads(json.dumps(want))
    want_exp["advisory"]["exploited_day"] = 9
    eq(r.body, want_exp, "exploited response")
    eq(c.get("/advisories/A1", token=OPS).body, want_exp, "GET after flag")
    r = c.post("/advisories/A1/exploited", token=FEED, body={"day": 10}, key=k())
    expect_error(r, 409, "already_exploited")
    expect_error(c.get("/advisories/ghost", token=OPS), 404, "not_found")
    r = c.post("/advisories/ghost/exploited", token=FEED, body={"day": 10}, key=k())
    expect_error(r, 404, "not_found")


@check("R-21_advisory_bounds_and_validation")
def _(c, env):
    reset_base(c)
    k = Keys("r21b")
    base = {"advisory_id": "B1", "package": "p", "ranges": [rng("1.0.0", "2.0.0")],
            "severity": 50, "likelihood": 10, "day": 0}
    for i, sev in enumerate([0, 100]):
        r = c.post("/advisories", token=FEED, body={
            **base, "advisory_id": f"S{i}", "severity": sev,
            "likelihood": 0 if i == 0 else 1000}, key=k())
        expect_status(r, 201, f"severity/likelihood boundary {sev}")
    for sev in [-1, 101, True, False, 50.0, "50", None]:
        r = c.post("/advisories", token=FEED, body={**base, "advisory_id": "SB", "severity": sev}, key=k())
        expect_error(r, 422, "validation_failed")
    for like in [-1, 1001, True, 10.0, "10", None]:
        r = c.post("/advisories", token=FEED, body={**base, "advisory_id": "LB", "likelihood": like}, key=k())
        expect_error(r, 422, "validation_failed")
    for missing in ["advisory_id", "package", "ranges", "severity", "likelihood", "day"]:
        b = dict(base)
        b.pop(missing)
        expect_error(c.post("/advisories", token=FEED, body=b, key=k()), 422, "validation_failed")
    expect_error(c.post("/advisories", token=FEED, body={**base, "extra": 1}, key=k()),
                 422, "validation_failed")
    expect_error(c.post("/advisories", token=FEED, body={**base, "day": -1}, key=k()),
                 422, "validation_failed")
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    for body in [{}, {"day": -1}, {"day": 0, "extra": 1}, {"day": "1"}]:
        r = c.post("/advisories/A1/exploited", token=FEED, body=body, key=k())
        expect_error(r, 422, "validation_failed")


@check("R-22_scan_replaces_and_validation")
def _(c, env):
    reset_base(c)
    k = Keys("r22")
    for name in ["a", "b", "c"]:
        release(c, k, name, "1.0.0", 0)
    r = scan(c, k, "d1", 0, [("b", "1.0.0"), ("a", "1.0.0")])
    dep = r.body["deployment"]
    eq(dep["packages"], [{"ecosystem": "plain", "package": "a", "version": "1.0.0"},
                         {"ecosystem": "plain", "package": "b", "version": "1.0.0"}], "packages sorted in scan response")
    eq(dep["last_scan_day"], 0, "last_scan_day in response")
    eq(dep["deployment_id"], "d1", "response id")
    scan(c, k, "d1", 1, [("c", "1.0.0"), ("a", "1.0.0")])
    eq(deployment(c, "d1")["packages"],
       [{"ecosystem": "plain", "package": "a", "version": "1.0.0"}, {"ecosystem": "plain", "package": "c", "version": "1.0.0"}], "replacement")
    scan(c, k, "d1", 2, [])
    eq(deployment(c, "d1")["packages"], [], "empty scan runs nothing")
    cases = [
        {"day": 2, "packages": [{"package": "a", "version": "1.0.0"},
                                {"package": "a", "version": "1.0.0"}]},
        {"day": 2, "packages": [{"package": "a", "version": "9.9.9"}]},
        {"day": 2, "packages": [{"package": "ghost", "version": "1.0.0"}]},
        {"day": 2, "packages": [{"package": "a"}]},
        {"day": 2, "packages": [{"package": "a", "version": "1.0.0", "extra": 1}]},
        {"day": 2, "packages": [{"package": "Bad", "version": "1.0.0"}]},
        {"day": 2, "packages": [{"package": "a", "version": "1.0"}]},
        {"day": 2, "packages": "no"}, {"day": 2}, {"packages": []},
        {"day": 2, "packages": [], "extra": 1},
    ]
    for body in cases[:1] + cases[3:]:
        r = c.post("/deployments/d1/scans", token=SCANNER, body=body, key=k())
        expect_error(r, 422, "validation_failed")
    for body in [
        {"day": 2, "packages": [{"package": "a", "version": "9.9.9"}]},
        {"day": 2, "packages": [{"package": "ghost", "version": "1.0.0"}]},
    ]:
        r = c.post("/deployments/d1/scans", token=SCANNER, body=body, key=k())
        expect_error(r, 409, "unknown_release")
    r = c.post("/deployments/ghost/scans", token=SCANNER,
               body={"day": 2, "packages": []}, key=k())
    expect_error(r, 404, "not_found")
    r = c.post("/deployments/d1/scans", token=SCANNER,
               body={"day": 1, "packages": [{"package": "ghost", "version": "1.0.0"}]}, key=k())
    expect_error(r, 409, "stale_time")


@check("R-22_scan_replay_does_not_reapply")
def _(c, env):
    reset_base(c)
    k = Keys("r22b")
    release(c, k, "p", "1.0.0", 0)
    release(c, k, "q", "1.0.0", 0)
    key = "scan-replay"
    r1 = c.post("/deployments/d1/scans", token=SCANNER,
                body={"day": 0, "packages": [{"package": "p", "version": "1.0.0"}]}, key=key)
    expect_status(r1, 200, "first scan")
    scan(c, k, "d1", 1, [("q", "1.0.0")])
    r2 = c.post("/deployments/d1/scans", token=SCANNER,
                body={"day": 0, "packages": [{"package": "p", "version": "1.0.0"}]}, key=key)
    expect_status(r2, 200, "replay scan")
    eq(r2.body, r1.body, "first response returned")
    eq(deployment(c, "d1")["packages"], [{"ecosystem": "plain", "package": "q", "version": "1.0.0"}],
       "replay changed nothing")


@check("R-23_deployment_read_shape_and_scope")
def _(c, env):
    reset_base(c, teams=[{"team_id": "t1", "token": "team-token-1"},
                         {"team_id": "t2", "token": "team-token-2"}], deployments=[
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 2, "windows": [1]},
    ])
    k = Keys("r23")
    d = deployment(c, "d1")
    eq(d, {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3],
           "packages": [], "last_scan_day": None}, "fresh deployment shape")
    for name in ["z", "a", "a0", "a-b", "b"]:
        release(c, k, name, "1.0.0", 0)
    scan(c, k, "d1", 2, [("z", "1.0.0"), ("a-b", "1.0.0"), ("a", "1.0.0"),
                         ("a0", "1.0.0"), ("b", "1.0.0")])
    d = deployment(c, "d1")
    eq([p["package"] for p in d["packages"]], ["a", "a-b", "a0", "b", "z"],
       "packages sorted character by character")
    eq(d["last_scan_day"], 2, "last_scan_day")
    expect_status(c.get("/deployments/d1", token=TEAM_TOKENS["t1"]), 200)
    expect_error(c.get("/deployments/d1", token=TEAM_TOKENS["t2"]), 404, "not_found")
    expect_status(c.get("/deployments/d1", token=OPS), 200)
    expect_error(c.get("/deployments/ghost", token=OPS), 404, "not_found")
    expect_error(c.get("/deployments/ghost", token=TEAM_TOKENS["t1"]), 404, "not_found")
    expect_error(c.get("/deployments/bad%20id", token=OPS), 422, "validation_failed")
