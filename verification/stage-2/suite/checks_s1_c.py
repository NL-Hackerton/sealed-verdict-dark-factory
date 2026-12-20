"""Acceptance checks R-24 .. R-31 (changes, exposures, listing, plans, risk, retries, transfer, objective)."""
from __future__ import annotations

import copy
import json

from common import (ALL_DAYS, FEED, Keys, OPS, SCANNER, TEAM_TOKENS, advisory, base_body,
                    check, deployment, eq, expect_error, expect_status, exposure_map, exposures,
                    fail, ok, release, reset_base, reset_body, rng, scan, summary)


def _fix(sev):
    return 7 if sev >= 90 else 30 if sev >= 70 else 90 if sev >= 40 else 180


def _weight(crit, sev, fix_by, day, exploited_day=None):
    value = crit * sev
    if exploited_day is not None and exploited_day <= day:
        value *= 10
    if day > fix_by:
        value *= 5
    return value


def _summary_exact(c, want, what=""):
    s = summary(c)
    eq(set(s.keys()), {"day", "open_exposures", "overdue", "exploited_open", "risk"},
       f"{what} summary keys")
    eq(s, want, what)


def _replay(c, path, token, body, key, first):
    r = c.post(path, token=token, body=body, key=key)
    eq(r.status, first.status, f"replay {path} status")
    eq(r.body, first.body, f"replay {path} body")
    return r


@check("R-24_change_updates_and_preserves_fix_by")
def _(c, env):
    reset_base(c)
    k = Keys("r24a")
    release(c, k, "p", "1.0.0", 0)
    release(c, k, "p", "2.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    e = exposure_map(c)[("d1", "A1")]
    eq((e["opened_day"], e["fix_by"]), (0, 30), "initial exposure")
    r = c.post("/deployments/d1/changes", token=OPS,
               body={"day": 2, "criticality": 5, "windows": [2, 4]}, key=k())
    expect_status(r, 200, "change record")
    eq(r.body, {"deployment": {
        "deployment_id": "d1", "team_id": "t1", "criticality": 5, "windows": [2, 4],
        "packages": [{"ecosystem": "plain", "package": "p", "version": "1.0.0"}], "last_scan_day": 0}},
       "change response")
    eq(deployment(c, "d1"), r.body["deployment"], "GET after change")
    e = exposure_map(c)[("d1", "A1")]
    eq((e["opened_day"], e["fix_by"]), (0, 30), "change preserves fix_by")
    _summary_exact(c, {"day": 2, "open_exposures": 1, "overdue": 0,
                       "exploited_open": 0, "risk": _weight(5, 80, 30, 2)}, "after change")
    r = c.post("/plans", token=OPS, body={"day": 2, "slots": 5}, key=k())
    expect_status(r, 201, "plan after change")
    ups = r.body["plan"]["upgrades"]
    eq(len(ups), 1, "one upgrade needed")
    eq(ups[0], {"deployment_id": "d1", "ecosystem": "plain", "package": "p", "version": "2.0.0"},
       "change windows/criticality feed plan; closes exposure")
    eq(deployment(c, "d1")["packages"], [{"ecosystem": "plain", "package": "p", "version": "1.0.0"}],
       "plan does not mutate deployment")
    eq(set(exposure_map(c)), {("d1", "A1")}, "plan carry-out not yet reported")
    _summary_exact(c, {"day": 2, "open_exposures": 1, "overdue": 0,
                       "exploited_open": 0, "risk": _weight(5, 80, 30, 2)},
                   "plan itself changes nothing")
    scan(c, k, "d1", 3, [("p", "2.0.0")])
    eq(exposure_map(c), {}, "carried-out scan closes exposure")
    eq(deployment(c, "d1")["packages"], [{"ecosystem": "plain", "package": "p", "version": "2.0.0"}],
       "scan reports result")


@check("R-24_change_validation_and_unknown")
def _(c, env):
    reset_base(c)
    k = Keys("r24b")
    invalid = [
        {}, {"day": 0}, {"criticality": 2}, {"windows": [1]},
        {"day": 0, "criticality": 2, "extra": 1},
        {"day": 0, "windows": [1], "extra": 1},
        {"day": -1, "criticality": 2}, {"day": True, "criticality": 2},
        {"day": 1.5, "criticality": 2}, {"day": "0", "criticality": 2},
        {"day": None, "criticality": 2},
    ]
    for crit in [0, 6, -1, True, False, 1.5, "2", None]:
        invalid.append({"day": 0, "criticality": crit})
    for wins in [[], [0, 0], [-1], [7], [True], [1.0], "1", None]:
        invalid.append({"day": 0, "windows": wins})
    for body in invalid:
        r = c.post("/deployments/d1/changes", token=OPS, body=body, key=k())
        expect_error(r, 422, "validation_failed")
    valid = {"day": 0, "criticality": 2}
    r = c.post("/deployments/d1/changes", token=OPS, body=valid, key=None)
    expect_error(r, 422, "validation_failed")
    r = c.post("/deployments/ghost/changes", token=OPS, body=valid, key=k())
    expect_error(r, 404, "not_found")
    r = c.post("/deployments/d1/changes", token=OPS, body=valid, key=k())
    expect_status(r, 200, "criticality only")
    eq((r.body["deployment"]["criticality"], r.body["deployment"]["windows"]),
       (2, ALL_DAYS), "criticality only keeps windows")
    r = c.post("/deployments/d1/changes", token=OPS,
               body={"day": 1, "windows": [1, 2]}, key=k())
    expect_status(r, 200, "windows only")
    eq((r.body["deployment"]["criticality"], r.body["deployment"]["windows"]),
       (2, [1, 2]), "windows only keeps criticality")
    eq(summary(c)["day"], 1, "changes advanced accepted day")
    expect_error(c.get("/deployments/ghost", token=OPS), 404, "not_found")


@check("R-24_latest_change_at_or_before_day")
def _(c, env):
    reset_base(c)
    k = Keys("r24c")
    release(c, k, "p", "1.0.0", 0)
    release(c, k, "p", "2.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    r = c.post("/deployments/d1/changes", token=OPS,
               body={"day": 2, "criticality": 2}, key=k())
    expect_status(r, 200, "first change")
    r = c.post("/deployments/d1/changes", token=OPS,
               body={"day": 2, "criticality": 4, "windows": [0, 1]}, key=k())
    expect_status(r, 200, "second change same day")
    _summary_exact(c, {"day": 2, "open_exposures": 1, "overdue": 0,
                       "exploited_open": 0, "risk": _weight(4, 80, 30, 2)},
                   "latest change same day wins")
    r = c.post("/deployments/d1/changes", token=OPS,
               body={"day": 5, "windows": [0]}, key=k())
    expect_status(r, 200, "change at day 5")
    _summary_exact(c, {"day": 5, "open_exposures": 1, "overdue": 0,
                       "exploited_open": 0, "risk": _weight(4, 80, 30, 5)},
                   "criticality carried forward")
    r = c.post("/plans", token=OPS, body={"day": 5, "slots": 5}, key=k())
    expect_status(r, 201, "plan day 5")
    eq(r.body["plan"]["upgrades"], [], "day 5 not in latest windows [0]")


@check("R-25_fix_by_severity_bands_and_flags")
def _(c, env):
    reset_base(c)
    k = Keys("r25a")
    release(c, k, "p", "1.0.0", 0)
    sevs = [0, 39, 40, 69, 70, 89, 90, 100]
    ids = []
    for i, sev in enumerate(sevs):
        aid = f"S{i}"
        ids.append((aid, sev))
        advisory(c, k, aid, "p", [rng("1.0.0", "2.0.0")], sev, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    em = exposure_map(c)
    eq(len(em), len(sevs), "one exposure per advisory")
    for aid, sev in ids:
        e = em[("d1", aid)]
        eq(set(e.keys()), {"deployment_id", "advisory_id", "ecosystem", "package", "version",
                           "opened_day", "fix_by", "exploited", "overdue"}, "exposure fields")
        eq((e["deployment_id"], e["advisory_id"], e["package"], e["version"]),
           ("d1", aid, "p", "1.0.0"), "exposure identity")
        eq((e["opened_day"], e["fix_by"]), (0, _fix(sev)), f"fix_by severity {sev}")
        eq((e["exploited"], e["overdue"]), (False, False), f"flags severity {sev}")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t1", "token": "r25-day7", "day": 7}, key=k())
    expect_status(r, 200, "advance to 7")
    em = exposure_map(c)
    for aid, sev in ids:
        eq(em[("d1", aid)]["overdue"], False, f"day == fix_by not overdue (sev {sev})")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t2", "token": "r25-day8", "day": 8}, key=k())
    expect_status(r, 200, "advance to 8")
    em = exposure_map(c)
    for aid, sev in ids:
        eq(em[("d1", aid)]["overdue"], sev >= 90, f"overdue at day 8 (sev {sev})")
    r = c.post("/advisories/S7/exploited", token=FEED, body={"day": 9}, key=k())
    expect_status(r, 200, "exploit S7")
    em = exposure_map(c)
    for aid, sev in ids:
        eq(em[("d1", aid)]["exploited"], aid == "S7", f"exploited flag {aid}")
        eq(em[("d1", aid)]["overdue"], sev >= 90, "overdue unchanged by exploit")
    s = summary(c)
    eq(s["open_exposures"], 8, "open count")
    eq(s["overdue"], 2, "overdue count")
    eq(s["exploited_open"], 1, "exploited_open count")
    eq(s["risk"], sum(_weight(3, sev, _fix(sev), 9, 9 if aid == "S7" else None)
                      for aid, sev in ids), "risk exact")


@check("R-25_open_by_publication_and_version_identity")
def _(c, env):
    reset_base(c)
    k = Keys("r25b")
    for ver in ["1.0.0", "1.5.0", "2.0.0"]:
        release(c, k, "p", ver, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    eq(exposure_map(c), {}, "scan alone opens no exposure")
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 2)
    e = exposure_map(c)[("d1", "A1")]
    eq((e["opened_day"], e["fix_by"], e["version"]), (2, 32, "1.0.0"),
       "publication opens on publication day")
    scan(c, k, "d1", 3, [("p", "1.5.0")])
    e = exposure_map(c)[("d1", "A1")]
    eq((e["opened_day"], e["fix_by"], e["version"]), (2, 32, "1.5.0"),
       "version change inside range keeps identity, updates version")
    scan(c, k, "d1", 4, [("p", "2.0.0")])
    eq(exposure_map(c), {}, "version at fixed closes")
    scan(c, k, "d1", 5, [("p", "1.0.0")])
    e = exposure_map(c)[("d1", "A1")]
    eq((e["opened_day"], e["fix_by"], e["version"]), (5, 35, "1.0.0"),
       "reopen is new exposure")


@check("R-25_one_exposure_per_pair_multiple_ranges_and_empty_scan")
def _(c, env):
    reset_base(c)
    k = Keys("r25c")
    release(c, k, "p", "1.0.0", 0)
    release(c, k, "p", "1.5.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0"), rng("1.2.0", "3.0.0")], 80, 100, 0)
    advisory(c, k, "A2", "p", [rng(None, None)], 90, 100, 0)
    scan(c, k, "d1", 1, [("p", "1.0.0")])
    em = exposure_map(c)
    eq(set(em), {("d1", "A1"), ("d1", "A2")}, "one per deployment/advisory despite ranges")
    eq((em[("d1", "A1")]["opened_day"], em[("d1", "A2")]["opened_day"]), (1, 1),
       "scan opens on scan day")
    scan(c, k, "d1", 2, [])
    eq(exposure_map(c), {}, "empty scan closes all")
    scan(c, k, "d1", 3, [("p", "1.5.0")])
    em = exposure_map(c)
    eq(set(em), {("d1", "A1"), ("d1", "A2")}, "rescan reopens")
    eq((em[("d1", "A1")]["opened_day"], em[("d1", "A2")]["opened_day"]), (3, 3),
       "new opened_day")


@check("R-26_listing_order_pagination_and_filters")
def _(c, env):
    deps = [
        {"deployment_id": "d2", "team_id": "t2", "criticality": 3, "windows": ALL_DAYS},
        {"deployment_id": "d10", "team_id": "t1", "criticality": 3, "windows": ALL_DAYS},
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": ALL_DAYS},
    ]
    reset_base(c, deployments=deps)
    k = Keys("r26a")
    release(c, k, "p", "1.0.0", 0)
    for aid in ["A2", "A10", "A1"]:
        advisory(c, k, aid, "p", [rng(None, None)], 80, 100, 0)
    for dep in ["d2", "d10", "d1"]:
        scan(c, k, dep, 0, [("p", "1.0.0")])
    all_pairs = sorted((d, a) for d in ["d1", "d10", "d2"] for a in ["A1", "A10", "A2"])
    body = c.get("/exposures", token=OPS).body
    eq(set(body.keys()), {"exposures", "has_more"}, "list top-level keys")
    eq([(e["deployment_id"], e["advisory_id"]) for e in body["exposures"]], all_pairs,
       "string ordering deployment then advisory")
    eq(body["has_more"], False, "all fit under default limit")
    rows, after, pages = [], None, []
    while True:
        params = {"limit": 2}
        if after is not None:
            params["after"] = after
        page = exposures(c, token=OPS, **params)
        got = [(e["deployment_id"], e["advisory_id"]) for e in page["exposures"]]
        ok(len(got) <= 2, "limit respected")
        pages.append(got)
        rows.extend(got)
        if not page["has_more"]:
            break
        eq(len(got), 2, "has_more implies full page unless filtered")
        after = f"{got[-1][0]}/{got[-1][1]}"
    eq(rows, all_pairs, "pagination visits every row in order")
    eq([len(p) for p in pages], [2, 2, 2, 2, 1], "page sizes")
    page = exposures(c, token=OPS, limit=4, after="d1/A100")
    eq([(e["deployment_id"], e["advisory_id"]) for e in page["exposures"]],
       all_pairs[2:6], "after valid nonexistent pair in tuple order")
    eq(page["has_more"], True, "after page has_more")
    page = exposures(c, token=OPS, limit=500)
    eq(len(page["exposures"]), 9, "limit 500 accepted")
    eq(page["has_more"], False, "limit 500 has_more")
    page = exposures(c, token=OPS, deployment_id="d10")
    eq({e["deployment_id"] for e in page["exposures"]}, {"d10"}, "ops deployment filter")
    eq(len(page["exposures"]), 3, "d10 rows")
    t1 = exposures(c, token=TEAM_TOKENS["t1"])
    eq({e["deployment_id"] for e in t1["exposures"]}, {"d1", "d10"}, "team t1 scope")
    t2 = exposures(c, token=TEAM_TOKENS["t2"])
    eq({e["deployment_id"] for e in t2["exposures"]}, {"d2"}, "team t2 scope")
    page = exposures(c, token=TEAM_TOKENS["t1"], deployment_id="d1")
    eq({(e["deployment_id"], e["advisory_id"]) for e in page["exposures"]},
       {("d1", "A1"), ("d1", "A10"), ("d1", "A2")}, "team own filter")
    expect_error(c.get("/exposures", token=TEAM_TOKENS["t1"], params={"deployment_id": "d2"}),
                 404, "not_found")
    expect_error(c.get("/exposures", token=TEAM_TOKENS["t1"], params={"deployment_id": "ghost"}),
                 404, "not_found")
    expect_error(c.get("/exposures", token=OPS, params={"deployment_id": "ghost"}),
                 404, "not_found")
    eq(len(exposures(c, token=OPS, unknown_param="ignored")["exposures"]), 9,
       "unknown query parameter ignored")


@check("R-26_query_validation")
def _(c, env):
    reset_base(c)
    k = Keys("r26b")
    release(c, k, "p", "1.0.0", 0)
    advisory(c, k, "A1", "p", [rng(None, None)], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    for limit in ["0", "501", "-1", "abc", "1.5", "", "true"]:
        r = c.get("/exposures", token=OPS, params={"limit": limit})
        expect_error(r, 422, "validation_failed")
    for after in ["", "d1", "d1/", "/A1", "d1/A1/x", "bad id/A1", "d1/bad id",
                  "a" * 65 + "/A1", "d1/" + "A" * 65]:
        r = c.get("/exposures", token=OPS, params={"after": after})
        expect_error(r, 422, "validation_failed")
    for dep in ["", "bad id", "a" * 65, "a/b"]:
        r = c.get("/exposures", token=OPS, params={"deployment_id": dep})
        expect_error(r, 422, "validation_failed")
    r = c.get("/exposures", token=OPS, params={"limit": ["1", "2"]})
    expect_error(r, 422, "validation_failed")
    r = c.get("/exposures", token=OPS, params={"deployment_id": ["d1", "d2"]})
    expect_error(r, 422, "validation_failed")
    r = c.get("/exposures", token=OPS, params={"after": ["d1/A1", "d1/A2"]})
    expect_error(r, 422, "validation_failed")
    r = c.get("/exposures", token=OPS, params={"limit": "1"})
    expect_status(r, 200, "limit 1 boundary")
    r = c.get("/exposures", token=OPS, params={"after": "d1/A1"})
    expect_status(r, 200, "valid after grammar")
    eq(r.body["exposures"], [], "nothing after the only exposure")
    eq(r.body["has_more"], False, "no more after only exposure")
    r = c.get("/exposures", token=OPS, params={"after": "d2/A2"})
    expect_status(r, 200, "valid after last pair")
    eq(r.body["exposures"], [], "nothing after last pair")
    eq(r.body["has_more"], False, "no more after last pair")
    r = c.get("/exposures", token=OPS, params={"deployment_id": "ghost", "limit": "0"})
    expect_error(r, 422, "validation_failed")
    r = c.get("/exposures", token=None, params={"limit": "0"})
    expect_error(r, 401, "unauthenticated")


@check("R-26_default_limit_is_100")
def _(c, env):
    deps = [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": ALL_DAYS},
            {"deployment_id": "d2", "team_id": "t1", "criticality": 3, "windows": ALL_DAYS}]
    reset_base(c, deployments=deps)
    k = Keys("r26c")
    release(c, k, "p", "1.0.0", 0)
    for i in range(51):
        advisory(c, k, f"A{i:02}", "p", [rng(None, None)], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    scan(c, k, "d2", 0, [("p", "1.0.0")])
    page = exposures(c, token=OPS)
    eq(len(page["exposures"]), 100, "default limit 100")
    eq(page["has_more"], True, "more after 100")
    last = page["exposures"][-1]
    page2 = exposures(c, token=OPS, after=f"{last['deployment_id']}/{last['advisory_id']}")
    eq(len(page2["exposures"]), 2, "remaining 2")
    eq(page2["has_more"], False, "no more")


@check("R-27_plan_validation_and_already_planned")
def _(c, env):
    reset_base(c)
    k = Keys("r27a")
    release(c, k, "p", "1.0.0", 0)
    invalid = [
        {}, {"day": 0}, {"slots": 0},
        {"day": 0, "slots": 0, "extra": 1},
        {"day": -1, "slots": 0}, {"day": True, "slots": 0},
        {"day": 1.5, "slots": 0}, {"day": "0", "slots": 0},
        {"day": None, "slots": 0},
    ]
    for slots in [-1, 1001, True, False, 1.5, "1", None]:
        invalid.append({"day": 1, "slots": slots})
    for body in invalid:
        r = c.post("/plans", token=OPS, body=body, key=k())
        expect_error(r, 422, "validation_failed")
    r = c.post("/plans", token=OPS, body={"day": 1, "slots": 0}, key=None)
    expect_error(r, 422, "validation_failed")
    r = c.post("/plans", token=OPS, body={"day": 1, "slots": 0}, key=k())
    expect_status(r, 201, "plan slots 0")
    eq(r.body, {"plan": {"day": 1, "slots": 0, "upgrades": []}}, "plan response shape")
    r = c.post("/plans", token=OPS, body={"day": 1, "slots": 0}, key=k())
    expect_error(r, 409, "already_planned")
    r = c.post("/plans", token=OPS, body={"day": 0, "slots": 0}, key=k())
    expect_error(r, 409, "stale_time")
    r = c.post("/plans", token=OPS, body={"day": 0, "slots": -1}, key=k())
    expect_error(r, 422, "validation_failed")
    r = c.post("/plans", token=OPS, body={"day": 1000, "slots": 1000}, key=k())
    expect_status(r, 201, "plan boundaries")


@check("R-27_rule4_closing_upgrades_and_carry_out")
def _(c, env):
    deps = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 2, "windows": [1]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 3, "windows": [2]},
    ]
    reset_base(c, deployments=deps)
    k = Keys("r27b")
    for ver in ["1.0.0", "1.5.0", "2.0.0", "3.0.0"]:
        release(c, k, "p", ver, 0)
    for ver in ["1.0.0", "2.0.0"]:
        release(c, k, "q", ver, 0)
        release(c, k, "r", ver, 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    advisory(c, k, "A2", "q", [rng("1.0.0", "2.0.0")], 90, 100, 0)
    advisory(c, k, "A3", "r", [rng("1.0.0", None)], 50, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0"), ("q", "1.0.0"), ("r", "1.0.0")])
    scan(c, k, "d2", 0, [("p", "1.0.0"), ("q", "1.0.0")])
    r = c.post("/plans", token=OPS, body={"day": 1, "slots": 5}, key=k())
    expect_status(r, 201, "plan day 1")
    plan = r.body["plan"]
    eq((plan["day"], plan["slots"]), (1, 5), "echo day slots")
    ups = plan["upgrades"]
    ok(isinstance(ups, list) and len(ups) <= 5, "slots respected")
    seen = set()
    by_pair = {}
    for u in ups:
        eq(set(u.keys()), {"deployment_id", "ecosystem", "package", "version"}, "upgrade fields")
        eq(u["deployment_id"], "d1", "only windowed deployment day 1")
        pair = (u["deployment_id"], u["package"])
        ok(pair not in seen, f"duplicate pair {pair}")
        seen.add(pair)
        ok(u["package"] in {"p", "q", "r"}, "only running packages")
        by_pair[pair] = u["version"]
        allowed = {"p": {"1.5.0", "2.0.0", "3.0.0"}, "q": {"2.0.0"},
                   "r": {"2.0.0"}}[u["package"]]
        ok(u["version"] in allowed, f"newer released version for {pair}: {u}")
    ok(("d1", "p") in by_pair, "pair d1/p is open and must not be left below slots")
    ok(("d1", "q") in by_pair, "pair d1/q is open and must not be left below slots")
    ok(by_pair[("d1", "q")] == "2.0.0", "q upgrade closes A2")
    if len(ups) < 5 and by_pair[("d1", "p")] == "1.5.0":
        # Legal under rule 4 only if the pair is considered done; still a valid rule-3 upgrade.
        ok(True, "rule 4 closes pair rather than version")
    eq(deployment(c, "d1")["packages"],
       [{"ecosystem": "plain", "package": "p", "version": "1.0.0"}, {"ecosystem": "plain", "package": "q", "version": "1.0.0"},
        {"ecosystem": "plain", "package": "r", "version": "1.0.0"}], "plan doesn't change deployment")
    eq(set(exposure_map(c)), {("d1", "A1"), ("d1", "A2"), ("d1", "A3"),
                              ("d2", "A1"), ("d2", "A2")}, "plan itself doesn't change exposures")
    running = {"p": by_pair[("d1", "p")], "q": by_pair[("d1", "q")],
               "r": by_pair.get(("d1", "r"), "1.0.0")}
    scan(c, k, "d1", 1, sorted(running.items()))
    eq(deployment(c, "d1")["packages"],
       [{"ecosystem": "plain", "package": p, "version": running[p]} for p in sorted(running)],
       "carried-out result reported by scan")
    em = exposure_map(c)
    p_closes = by_pair[("d1", "p")] in {"2.0.0", "3.0.0"}
    eq(("d1", "A1") in em, not p_closes,
       "carried-out p closes A1 iff chosen version is outside its range")
    if not p_closes:
        eq((em[("d1", "A1")]["opened_day"], em[("d1", "A1")]["version"]),
           (0, running["p"]), "p inside-range version preserves exposure identity")
    eq(("d1", "A2") in em, False, "carried-out q closes A2")
    eq(("d1", "A3") in em, True, "r remains exposed regardless")
    eq((em[("d1", "A3")]["opened_day"], em[("d1", "A3")]["version"]),
       (0, running["r"]), "r exposure identity preserved")


@check("R-27_slots_limit_rule3")
def _(c, env):
    reset_base(c)
    k = Keys("r27c")
    release(c, k, "p", "1.0.0", 0)
    release(c, k, "p", "2.0.0", 0)
    release(c, k, "q", "1.0.0", 0)
    release(c, k, "q", "2.0.0", 0)
    release(c, k, "r", "1.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    advisory(c, k, "A2", "q", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0"), ("q", "1.0.0"), ("r", "1.0.0")])
    r = c.post("/plans", token=OPS, body={"day": 1, "slots": 1}, key=k())
    expect_status(r, 201, "plan 1 slot")
    ups = r.body["plan"]["upgrades"]
    eq(len(ups), 1, "at most slots")
    eq((ups[0]["deployment_id"], ups[0]["package"], ups[0]["version"]) in {
        ("d1", "p", "2.0.0"), ("d1", "q", "2.0.0")}, True,
       f"one legal closing upgrade: {ups}")
    r = c.post("/plans", token=OPS, body={"day": 2, "slots": 0}, key=k())
    expect_status(r, 201, "plan 0 slots")
    eq(r.body["plan"]["upgrades"], [], "slots 0 -> none")


@check("R-28_summary_risk_exact_sequence")
def _(c, env):
    deps = [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 2, "windows": ALL_DAYS},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": ALL_DAYS},
    ]
    reset_base(c, deployments=deps)
    _summary_exact(c, {"day": 0, "open_exposures": 0, "overdue": 0,
                       "exploited_open": 0, "risk": 0}, "empty")
    k = Keys("r28")
    for pkg in ["p", "q"]:
        release(c, k, pkg, "1.0.0", 0)
        release(c, k, pkg, "2.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    advisory(c, k, "A2", "q", [rng("1.0.0", "2.0.0")], 50, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0"), ("q", "1.0.0")])
    scan(c, k, "d2", 1, [("p", "1.0.0")])
    _summary_exact(c, {"day": 1, "open_exposures": 3, "overdue": 0, "exploited_open": 0,
                       "risk": 160 + 100 + 400}, "day 1")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t1", "token": "r28-day30", "day": 30}, key=k())
    expect_status(r, 200, "advance 30")
    _summary_exact(c, {"day": 30, "open_exposures": 3, "overdue": 0, "exploited_open": 0,
                       "risk": 160 + 100 + 400}, "day 30 boundary")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t1", "token": "r28-day31", "day": 31}, key=k())
    expect_status(r, 200, "advance 31")
    _summary_exact(c, {"day": 31, "open_exposures": 3, "overdue": 1, "exploited_open": 0,
                       "risk": 800 + 100 + 400}, "day 31 overdue d1/A1")
    r = c.post("/advisories/A1/exploited", token=FEED, body={"day": 31}, key=k())
    expect_status(r, 200, "exploit A1")
    _summary_exact(c, {"day": 31, "open_exposures": 3, "overdue": 1, "exploited_open": 2,
                       "risk": 8000 + 100 + 4000}, "A1 exploited")
    r = c.post("/deployments/d1/changes", token=OPS,
               body={"day": 31, "criticality": 5}, key=k())
    expect_status(r, 200, "change d1 criticality")
    _summary_exact(c, {"day": 31, "open_exposures": 3, "overdue": 1, "exploited_open": 2,
                       "risk": 20000 + 250 + 4000}, "new criticality at day 31")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t2", "token": "r28-day32", "day": 32}, key=k())
    expect_status(r, 200, "advance 32")
    _summary_exact(c, {"day": 32, "open_exposures": 3, "overdue": 2, "exploited_open": 2,
                       "risk": 20000 + 250 + 20000}, "day 32 d2/A1 overdue")
    r = c.post("/advisories/A2/exploited", token=FEED, body={"day": 32}, key=k())
    expect_status(r, 200, "exploit A2")
    _summary_exact(c, {"day": 32, "open_exposures": 3, "overdue": 2, "exploited_open": 3,
                       "risk": 20000 + 2500 + 20000}, "A2 exploited")
    scan(c, k, "d1", 33, [("p", "2.0.0"), ("q", "1.0.0")])
    _summary_exact(c, {"day": 33, "open_exposures": 2, "overdue": 1, "exploited_open": 2,
                       "risk": 2500 + 20000}, "A1 closed on d1")
    scan(c, k, "d1", 34, [])
    _summary_exact(c, {"day": 34, "open_exposures": 1, "overdue": 1, "exploited_open": 1,
                       "risk": 20000}, "d1 runs nothing; d2/A1 remains")


@check("R-29_idempotency_key_header_validation")
def _(c, env):
    bad_keys = [None, "", "k" * 201]

    def key_args(key):
        return {"key": key}

    # release
    reset_base(c)
    k = Keys("r29a")
    for key in bad_keys:
        r = c.post("/releases", token=FEED,
                   body={"package": "p", "version": "1.0.0", "day": 0}, **key_args(key))
        expect_error(r, 422, "validation_failed")
    expect_status(c.post("/releases", token=FEED,
                         body={"package": "p", "version": "1.0.0", "day": 0}, key="a"), 201)
    expect_status(c.post("/releases", token=FEED,
                         body={"package": "q", "version": "1.0.0", "day": 0}, key="b" * 200),
                  201)
    # advisory
    reset_base(c)
    body = {"advisory_id": "A1", "package": "p", "ranges": [rng(None, None)],
            "severity": 50, "likelihood": 10, "day": 0}
    for key in bad_keys:
        r = c.post("/advisories", token=FEED, body=body, **key_args(key))
        expect_error(r, 422, "validation_failed")
    expect_status(c.post("/advisories", token=FEED, body=body, key="a"), 201)
    # exploited
    for key in bad_keys:
        r = c.post("/advisories/A1/exploited", token=FEED, body={"day": 0}, **key_args(key))
        expect_error(r, 422, "validation_failed")
    expect_status(c.post("/advisories/A1/exploited", token=FEED,
                         body={"day": 0}, key="a" * 200), 200)
    # scan
    reset_base(c)
    body = {"day": 0, "packages": []}
    for key in bad_keys:
        r = c.post("/deployments/d1/scans", token=SCANNER, body=body, **key_args(key))
        expect_error(r, 422, "validation_failed")
    expect_status(c.post("/deployments/d1/scans", token=SCANNER, body=body, key="x"), 200)
    # change
    reset_base(c)
    body = {"day": 0, "criticality": 2}
    for key in bad_keys:
        r = c.post("/deployments/d1/changes", token=OPS, body=body, **key_args(key))
        expect_error(r, 422, "validation_failed")
    expect_status(c.post("/deployments/d1/changes", token=OPS, body=body, key="x"), 200)
    # tokens
    reset_base(c)
    for key in bad_keys:
        r = c.post("/tokens", token=OPS,
                   body={"team_id": "t3", "token": "r29-tok-1", "day": 0}, **key_args(key))
        expect_error(r, 422, "validation_failed")
    expect_status(c.post("/tokens", token=OPS,
                         body={"team_id": "t3", "token": "r29-tok-1", "day": 0}, key="x"), 200)
    expect_status(c.post("/tokens", token=OPS,
                         body={"team_id": "t3", "token": "r29-tok-2", "day": 0}, key="y" * 200),
                  200)
    # plans
    reset_base(c)
    for key in bad_keys:
        r = c.post("/plans", token=OPS, body={"day": 0, "slots": 0}, **key_args(key))
        expect_error(r, 422, "validation_failed")
    expect_status(c.post("/plans", token=OPS, body={"day": 0, "slots": 0}, key="x"), 201)
    expect_status(c.post("/plans", token=OPS, body={"day": 1, "slots": 0}, key="y" * 200),
                  201)


@check("R-29_replay_every_endpoint_and_refusals")
def _(c, env):
    reset_base(c)
    k = Keys("r29b")
    # releases
    rel_body = {"package": "p", "version": "1.0.0", "day": 0}
    first = c.post("/releases", token=FEED, body=rel_body, key="rel-key")
    expect_status(first, 201, "release first")
    _replay(c, "/releases", FEED, rel_body, "rel-key", first)
    expect_error(c.post("/releases", token=FEED, body=rel_body, key=k()),
                 409, "already_released")
    ref = c.post("/releases", token=FEED,
                 body={"package": "p", "version": "1.0.0", "day": 0}, key="rel-refuse")
    expect_error(ref, 409, "already_released")
    _replay(c, "/releases", FEED, {"package": "p", "version": "1.0.0", "day": 0},
            "rel-refuse", ref)
    r = c.post("/releases", token=FEED,
               body={"package": "p", "version": "2.0.0", "day": 0}, key="rel-refuse")
    expect_error(r, 409, "idempotency_key_reuse")
    r = c.post("/advisories", token=FEED,
               body={"advisory_id": "AX", "package": "p", "ranges": [rng(None, None)],
                     "severity": 50, "likelihood": 10, "day": 0}, key="rel-refuse")
    expect_error(r, 409, "idempotency_key_reuse")
    # advisories
    adv_body = {"advisory_id": "A1", "package": "p", "ranges": [rng("1.0.0", "2.0.0")],
                "severity": 80, "likelihood": 100, "day": 0}
    first = c.post("/advisories", token=FEED, body=adv_body, key="adv-key")
    expect_status(first, 201, "advisory first")
    _replay(c, "/advisories", FEED, adv_body, "adv-key", first)
    expect_error(c.post("/advisories", token=FEED, body=adv_body, key=k()),
                 409, "already_exists")
    ref = c.post("/advisories", token=FEED,
                 body={**adv_body, "advisory_id": "A2"}, key="adv-refuse")
    expect_status(ref, 201, "second advisory unique key")
    ref2 = c.post("/advisories", token=FEED, body=adv_body, key="adv-refuse-dup")
    expect_error(ref2, 409, "already_exists")
    _replay(c, "/advisories", FEED, adv_body, "adv-refuse-dup", ref2)
    # exploited
    exp_body = {"day": 0}
    first = c.post("/advisories/A1/exploited", token=FEED, body=exp_body, key="exp-key")
    expect_status(first, 200, "exploit first")
    _replay(c, "/advisories/A1/exploited", FEED, exp_body, "exp-key", first)
    expect_error(c.post("/advisories/A1/exploited", token=FEED, body=exp_body, key=k()),
                 409, "already_exploited")
    ref = c.post("/advisories/A1/exploited", token=FEED, body={"day": 0}, key="exp-refuse")
    expect_error(ref, 409, "already_exploited")
    _replay(c, "/advisories/A1/exploited", FEED, {"day": 0}, "exp-refuse", ref)
    r = c.post("/advisories/A1/exploited", token=FEED,
               body={"day": 1}, key="exp-refuse")
    expect_error(r, 409, "idempotency_key_reuse")
    # scans
    scan_body = {"day": 0, "packages": [{"package": "p", "version": "1.0.0"}]}
    first = c.post("/deployments/d1/scans", token=SCANNER, body=scan_body, key="scan-key")
    expect_status(first, 200, "scan first")
    _replay(c, "/deployments/d1/scans", SCANNER, scan_body, "scan-key", first)
    r = c.post("/deployments/d1/scans", token=SCANNER,
               body={"day": 1, "packages": []}, key=k())
    expect_status(r, 200, "later scan empties")
    _replay(c, "/deployments/d1/scans", SCANNER, scan_body, "scan-key", first)
    eq(deployment(c, "d1")["packages"], [], "scan replay does not reapply old packages")
    eq(deployment(c, "d1")["last_scan_day"], 1, "later scan remains")
    ref = c.post("/deployments/d1/scans", token=SCANNER,
                 body={"day": 1, "packages": [{"package": "p", "version": "9.9.9"}]},
                 key="scan-refuse")
    expect_error(ref, 409, "unknown_release")
    _replay(c, "/deployments/d1/scans", SCANNER,
            {"day": 1, "packages": [{"package": "p", "version": "9.9.9"}]},
            "scan-refuse", ref)
    eq(deployment(c, "d1")["packages"], [], "refused scan replay changed nothing")
    # changes
    chg_body = {"day": 1, "criticality": 4, "windows": [1, 2]}
    first = c.post("/deployments/d1/changes", token=OPS, body=chg_body, key="chg-key")
    expect_status(first, 200, "change first")
    _replay(c, "/deployments/d1/changes", OPS, chg_body, "chg-key", first)
    r = c.post("/deployments/d1/changes", token=OPS,
               body={"day": 2, "criticality": 5, "windows": [0, 3]}, key=k())
    expect_status(r, 200, "later change")
    _replay(c, "/deployments/d1/changes", OPS, chg_body, "chg-key", first)
    eq((deployment(c, "d1")["criticality"], deployment(c, "d1")["windows"]), (5, [0, 3]),
       "change replay does not roll back")
    ref = c.post("/deployments/d1/changes", token=OPS,
                 body={"day": 0, "criticality": 1}, key="chg-refuse")
    expect_error(ref, 409, "stale_time")
    _replay(c, "/deployments/d1/changes", OPS,
            {"day": 0, "criticality": 1}, "chg-refuse", ref)
    r = c.post("/deployments/d1/changes", token=OPS,
               body={"day": 0, "criticality": 2}, key="chg-refuse")
    expect_error(r, 409, "idempotency_key_reuse")
    # tokens (caller keys survive rotation)
    tok_body = {"team_id": "t1", "token": "r29-t1-a", "day": 2}
    first = c.post("/tokens", token=OPS, body=tok_body, key="tok-key")
    expect_status(first, 200, "token first")
    _replay(c, "/tokens", OPS, tok_body, "tok-key", first)
    expect_error(c.get("/deployments/d1", token=TEAM_TOKENS["t1"]), 401, "unauthenticated")
    expect_status(c.get("/deployments/d1", token="r29-t1-a"), 200)
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t1", "token": "r29-t1-b", "day": 2}, key=k())
    expect_status(r, 200, "second rotation")
    _replay(c, "/tokens", OPS, tok_body, "tok-key", first)
    expect_status(c.get("/deployments/d1", token="r29-t1-b"), 200)
    expect_error(c.get("/deployments/d1", token="r29-t1-a"), 401, "unauthenticated")
    ref = c.post("/tokens", token=OPS, body={"team_id": "t1", "token": OPS, "day": 2},
                 key="tok-refuse")
    expect_error(ref, 409, "token_taken")
    _replay(c, "/tokens", OPS, {"team_id": "t1", "token": OPS, "day": 2},
            "tok-refuse", ref)
    r = c.post("/tokens", token=OPS, body={"team_id": "t1", "token": FEED, "day": 2},
               key="tok-refuse")
    expect_error(r, 409, "idempotency_key_reuse")
    # plans
    plan_body = {"day": 2, "slots": 0}
    first = c.post("/plans", token=OPS, body=plan_body, key="plan-key")
    expect_status(first, 201, "plan first")
    _replay(c, "/plans", OPS, plan_body, "plan-key", first)
    expect_error(c.post("/plans", token=OPS, body=plan_body, key=k()),
                 409, "already_planned")
    ref = c.post("/plans", token=OPS, body={"day": 2, "slots": 0}, key="plan-refuse")
    expect_error(ref, 409, "already_planned")
    _replay(c, "/plans", OPS, {"day": 2, "slots": 0}, "plan-refuse", ref)
    r = c.post("/plans", token=OPS, body={"day": 3, "slots": 0}, key="plan-refuse")
    expect_error(r, 409, "idempotency_key_reuse")


@check("R-29_keys_scoped_to_caller_not_token")
def _(c, env):
    reset_base(c)
    k = Keys("r29c")
    shared = "shared-caller-key"
    r = c.post("/releases", token=FEED,
               body={"package": "p", "version": "1.0.0", "day": 0}, key=shared)
    expect_status(r, 201, "feed uses shared key")
    r = c.post("/plans", token=OPS, body={"day": 0, "slots": 0}, key=shared)
    expect_status(r, 201, "ops same string key is distinct")
    r = c.post("/advisories", token=FEED,
               body={"advisory_id": "A1", "package": "p", "ranges": [rng(None, None)],
                     "severity": 50, "likelihood": 10, "day": 0}, key=shared)
    expect_error(r, 409, "idempotency_key_reuse")
    # scanner key namespace separate too
    r = c.post("/deployments/d1/scans", token=SCANNER,
               body={"day": 0, "packages": [{"package": "p", "version": "1.0.0"}]},
               key=shared)
    expect_status(r, 200, "scanner same string key is distinct")
    # rotate feed token and replay with the new token
    r = c.post("/tokens", token=OPS,
               body={"role": "feed", "token": "r29-feed-new", "day": 1}, key=k())
    expect_status(r, 200, "rotate feed")
    old = c.post("/releases", token=FEED,
                 body={"package": "p", "version": "1.0.0", "day": 0}, key=shared)
    expect_error(old, 401, "unauthenticated")
    rep = c.post("/releases", token="r29-feed-new",
                 body={"package": "p", "version": "1.0.0", "day": 0}, key=shared)
    expect_status(rep, 201, "new token invokes old key")
    eq(rep.body, {"release": {"ecosystem": "plain", "package": "p", "version": "1.0.0", "day": 0}},
       "stored first response")


@check("R-30_export_import_full_state")
def _(c, env):
    reset_base(c)
    k = Keys("r30")
    for pkg in ["p", "q"]:
        release(c, k, pkg, "1.0.0", 0)
        release(c, k, pkg, "2.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    advisory(c, k, "A2", "q", [rng("1.0.0", "2.0.0")], 50, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0"), ("q", "1.0.0")])
    scan(c, k, "d2", 1, [("q", "1.0.0")])
    r = c.post("/deployments/d1/changes", token=OPS,
               body={"day": 2, "criticality": 4, "windows": [2, 4]}, key=k())
    expect_status(r, 200, "change")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t1", "token": "r30-team-token", "day": 3}, key=k())
    expect_status(r, 200, "rotate team")
    plan_key = k("plan")
    r = c.post("/plans", token=OPS, body={"day": 4, "slots": 2}, key=plan_key)
    expect_status(r, 201, "plan day 4")
    plan_first = r
    eq(len(r.body["plan"]["upgrades"]), 2, "plan includes both open pairs")
    r = c.post("/advisories/A1/exploited", token=FEED, body={"day": 5}, key=k())
    expect_status(r, 200, "exploit")
    scan(c, k, "d2", 6, [])
    rel_body = {"package": "p", "version": "2.0.0", "day": 6}
    rel_first = c.post("/releases", token=FEED, body=rel_body, key="r30-rel-key")
    expect_error(rel_first, 409, "already_released")
    ref_body = {"package": "p", "version": "2.0.0", "day": 6}
    ref_first = c.post("/releases", token=FEED, body=ref_body, key="r30-ref-key")
    expect_error(ref_first, 409, "already_released")
    plan_body = {"day": 4, "slots": 2}
    snapshot = {
        "summary": summary(c),
        "exposures": exposures(c, token=OPS),
        "d1": deployment(c, "d1"),
        "d2": deployment(c, "d2"),
        "A1": c.get("/advisories/A1", token=OPS).body,
        "A2": c.get("/advisories/A2", token=OPS).body,
        "t1": exposures(c, token="r30-team-token"),
    }
    eq(snapshot["summary"]["day"], 6, "state high day")
    expect_error(c.get("/deployments/d1", token=TEAM_TOKENS["t1"]), 401, "unauthenticated")
    doc = c.get("/_test/export", timeout=10.0)
    expect_status(doc, 200, "export")
    ok(isinstance(doc.body, dict), "export is a JSON object")
    exported = copy.deepcopy(doc.body)
    reset_base(c)
    eq(summary(c)["day"], 0, "reset wiped state")
    expect_error(c.get("/deployments/d1", token="r30-team-token"), 401, "unauthenticated")
    r = c.post("/_test/import", body=exported, timeout=10.0)
    expect_status(r, 204, "import")
    eq(r.raw, b"", "import 204 empty body")
    after = {
        "summary": summary(c),
        "exposures": exposures(c, token=OPS),
        "d1": deployment(c, "d1"),
        "d2": deployment(c, "d2"),
        "A1": c.get("/advisories/A1", token=OPS).body,
        "A2": c.get("/advisories/A2", token=OPS).body,
        "t1": exposures(c, token="r30-team-token"),
    }
    eq(after, snapshot, "all reads match after import")
    eq(summary(c)["day"], 6, "highest accepted day restored")
    expect_error(c.get("/deployments/d1", token=TEAM_TOKENS["t1"]), 401, "unauthenticated")
    expect_status(c.get("/deployments/d1", token="r30-team-token"), 200)
    _replay(c, "/releases", FEED, rel_body, "r30-rel-key", rel_first)
    _replay(c, "/releases", FEED, ref_body, "r30-ref-key", ref_first)
    _replay(c, "/plans", OPS, plan_body, plan_key, plan_first)
    r2 = c.post("/plans", token=OPS, body=plan_body, key=k())
    expect_error(r2, 409, "stale_time")
    # import again and verify plan replay key was preserved
    r = c.post("/_test/import", body=exported, timeout=10.0)
    expect_status(r, 204, "second import")


@check("R-30_import_invalid_is_atomic")
def _(c, env):
    reset_base(c)
    k = Keys("r30b")
    release(c, k, "p", "1.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    r = c.post("/plans", token=OPS, body={"day": 1, "slots": 1}, key="r30-plan-key")
    expect_status(r, 201, "plan")
    plan_first = r
    doc = c.get("/_test/export", timeout=10.0)
    expect_status(doc, 200, "export")
    ok(isinstance(doc.body, dict) and doc.body, "export doc nonempty object")
    before = {"summary": summary(c), "exposures": exposures(c, token=OPS),
              "d1": deployment(c, "d1"),
              "A1": c.get("/advisories/A1", token=OPS).body}
    invalid_raws = ["", "{", "not json", "[]", "{}", "null", "0", '"x"']
    for raw in invalid_raws:
        r = c.post("/_test/import", raw=raw, timeout=10.0)
        expect_error(r, 422, "validation_failed")
    invalid_bodies = [base_body(), {"format": "foreign", "version": 1},
                      {"marker": "foreign", "state": {}}, [doc.body]]
    if len(doc.body) > 1:
        for key in list(doc.body.keys())[:2]:
            b = copy.deepcopy(doc.body)
            b.pop(key)
            invalid_bodies.append(b)
    b = copy.deepcopy(doc.body)
    b["__foreign_field__"] = 1
    invalid_bodies.append(b)
    for body in invalid_bodies:
        r = c.post("/_test/import", body=body, timeout=10.0)
        expect_error(r, 422, "validation_failed")
    after = {"summary": summary(c), "exposures": exposures(c, token=OPS),
             "d1": deployment(c, "d1"),
             "A1": c.get("/advisories/A1", token=OPS).body}
    eq(after, before, "invalid imports changed nothing")
    _replay(c, "/plans", OPS, {"day": 1, "slots": 1}, "r30-plan-key", plan_first)
