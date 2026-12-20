"""Stage-2 acceptance checks R-43 .. R-46, R-50, R-51 and carry-forward A-1..A-7."""
from __future__ import annotations

import copy
import gzip
import json
import os
import socket
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from common import (ALL_DAYS, FEED, Keys, OPS, SCANNER, TEAM_TOKENS, Client, Failure,
                    advisory, base_body, check, deployment, eco_advisory, eco_plan,
                    eco_release, eco_scan, eq, expect_error, expect_status, exposure_map,
                    exposures, fail, ok, release, reset_base, reset_body, rng, scan, summary)

HERE = os.path.dirname(os.path.abspath(__file__))
if not os.path.isdir(os.path.join(HERE, "fixtures")):
    HERE = os.path.dirname(HERE)


def _fixture(name):
    with gzip.open(os.path.join(HERE, "fixtures", name), "rt", encoding="utf-8") as fh:
        return json.load(fh)


def _custom(c, teams=None, deps=None):
    if teams is None:
        teams = [{"team_id": "t1", "token": TEAM_TOKENS["t1"]},
                 {"team_id": "t2", "token": TEAM_TOKENS["t2"]}]
    if deps is None:
        deps = [{"deployment_id": f"d{i}", "team_id": "t1", "criticality": 3,
                 "windows": list(ALL_DAYS)} for i in range(1, 8)]
    reset_body(c, {"teams": teams, "deployments": deps, "feed_token": FEED,
                   "scanner_token": SCANNER, "ops_token": OPS}, 204)


def _slot_cost(upgrades):
    cost = 0
    seen = set()
    for u in upgrades:
        if u["ecosystem"] == "plain":
            cost += 1
        else:
            key = (u["ecosystem"], u["package"], u["version"])
            if key not in seen:
                seen.add(key)
                cost += 1
    return cost


@check("R-43_grouped_slots")
def _(c, env):
    k = Keys("r43a")
    _custom(c)
    eco_release(c, k, "heron", "libz", "1.0", 0)
    eco_release(c, k, "heron", "libz", "2.0", 0)
    eco_advisory(c, k, "AH", "heron", "libz", [rng("1.0", "2.0")], 80, 100, 0)
    for d in ("d1", "d2", "d3"):
        eco_scan(c, k, d, 0, [("heron", "libz", "1.0")])
    r = eco_plan(c, k, 0, 2)
    ups = r.body["plan"]["upgrades"]
    eq(len(ups), 3, "slots=2, cost 1: rule 4 requires all three deployments upgraded")
    eq(_slot_cost(ups), 1, "same non-plain package/version takes one slot")
    eq({(u["ecosystem"], u["package"], u["version"]) for u in ups},
       {("heron", "libz", "2.0")}, "grouped upgrades share package and version")
    eq(len({u["deployment_id"] for u in ups}), 3, "three distinct deployments")

    # different versions of the same non-plain package cost separate slots
    reset_base(c)
    k = Keys("r43b")
    _custom(c)
    eco_release(c, k, "heron", "libz", "1.0", 0)
    eco_release(c, k, "heron", "libz", "2.0", 0)
    eco_release(c, k, "heron", "libz", "2.1", 0)
    eco_advisory(c, k, "AH1", "heron", "libz",
                 [rng("1.0", "2.0"), rng("2.1", None)], 80, 100, 0)
    eco_advisory(c, k, "AH2", "heron", "libz", [rng("2.0", "2.1")], 80, 100, 0)
    eco_scan(c, k, "d1", 0, [("heron", "libz", "1.0")])
    eco_scan(c, k, "d2", 0, [("heron", "libz", "1.0")])
    eco_scan(c, k, "d3", 0, [("heron", "libz", "2.0")])
    r = eco_plan(c, k, 0, 1)
    ups = r.body["plan"]["upgrades"]
    ok(ups and _slot_cost(ups) <= 1, "one slot holds one version group and is used")
    eq(len({u["version"] for u in ups}), 1, "at most one version group fits one slot")
    r = eco_plan(c, k, 1, 3)
    ups = r.body["plan"]["upgrades"]
    eq(_slot_cost(ups), 2, "two versions take two slots")
    eq({u["version"] for u in ups}, {"2.0", "2.1"}, "both versions present with three slots")
    eq({(u["deployment_id"], u["version"]) for u in ups},
       {("d1", "2.0"), ("d2", "2.0"), ("d3", "2.1")},
       "rule 4 forces every open pair while slots remain")

    # different ecosystems with the same package and version text cost separate slots
    reset_base(c)
    k = Keys("r43c")
    _custom(c)
    eco_release(c, k, "heron", "libz", "1.0", 0)
    eco_release(c, k, "heron", "libz", "2.0", 0)
    eco_release(c, k, "crane", "libz", "1.0-1", 0)
    eco_release(c, k, "crane", "libz", "2.0", 0)
    eco_advisory(c, k, "AH", "heron", "libz", [rng("1.0", "2.0")], 80, 100, 0)
    eco_advisory(c, k, "AC", "crane", "libz", [rng("1.0-1", "2.0")], 80, 100, 0)
    eco_scan(c, k, "d1", 0, [("heron", "libz", "1.0")])
    eco_scan(c, k, "d2", 0, [("crane", "libz", "1.0-1")])
    r = eco_plan(c, k, 0, 1)
    ups = r.body["plan"]["upgrades"]
    eq(len(ups), 1, "different ecosystems do not share a slot")
    eq(_slot_cost(ups), 1, "one slot used")
    r = eco_plan(c, k, 1, 2)
    ups = r.body["plan"]["upgrades"]
    eq({u["ecosystem"] for u in ups}, {"heron", "crane"}, "both ecosystems with two slots")
    eq(_slot_cost(ups), 2, "one slot per ecosystem package")

    # plain upgrades each cost a slot even for the same package and version
    reset_base(c)
    k = Keys("r43d")
    _custom(c)
    release(c, k, "p", "1.0.0", 0)
    release(c, k, "p", "2.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    scan(c, k, "d2", 0, [("p", "1.0.0")])
    r = eco_plan(c, k, 0, 1)
    ups = r.body["plan"]["upgrades"]
    eq(len(ups), 1, "plain upgrades do not group")
    eq(_slot_cost(ups), 1, "one plain upgrade one slot")
    r = eco_plan(c, k, 1, 2)
    ups = r.body["plan"]["upgrades"]
    eq(len(ups), 2, "two plain upgrades with two slots")
    eq(_slot_cost(ups), 2, "plain upgrades cost two slots")


@check("R-44_yanks")
def _(c, env):
    reset_base(c)
    k = Keys("r44")
    eco_release(c, k, "heron", "libz", "2.0", 0)
    eco_release(c, k, "heron", "libz", "1.0", 0)
    eco_advisory(c, k, "A1", "heron", "libz", [rng("1.0", "2.0")], 80, 100, 0)
    eco_scan(c, k, "d1", 0, [("heron", "libz", "1.0")])
    before_exp = exposure_map(c)
    eq(("d1", "A1") in before_exp, True, "exposure before yank")
    ykey = "yk-1"
    r = c.post("/yanks", token=FEED, key=ykey, body={
        "ecosystem": "heron", "package": "libz", "version": "2.0.0", "day": 1})
    expect_status(r, 200, "yank")
    eq(r.body, {"yank": {"ecosystem": "heron", "package": "libz", "version": "2.0",
                         "day": 1}}, "yank response names stored release spelling")
    eq(summary(c)["day"], 1, "accepted yank raises accepted day")
    r2 = c.post("/yanks", token=FEED, key=ykey, body={
        "ecosystem": "heron", "package": "libz", "version": "2.0.0", "day": 1})
    eq(r2.body, r.body, "yank replay exact")
    r = c.post("/yanks", token=FEED, key=k(), body={
        "ecosystem": "heron", "package": "libz", "version": "0!2.0.0", "day": 1})
    expect_error(r, 409, "already_yanked")
    r = c.post("/yanks", token=FEED, key=k(), body={
        "ecosystem": "heron", "package": "libz", "version": "9.0", "day": 1})
    expect_error(r, 409, "unknown_release")
    r = c.post("/yanks", token=FEED, key=k(), body={
        "ecosystem": "plain", "package": "libz", "version": "1.0.0", "day": 1})
    expect_error(r, 409, "unknown_release")
    r = c.post("/yanks", token=FEED, key=k(), body={
        "package": "ghost", "version": "1.0.0", "day": 1})
    expect_error(r, 409, "unknown_release")
    # existing exposure unchanged by yank
    eq(exposure_map(c), before_exp, "yank does not alter exposures")
    # auth matrix
    for tok in (OPS, TEAM_TOKENS["t1"], SCANNER):
        r = c.post("/yanks", token=tok, key=k(), body={
            "ecosystem": "heron", "package": "libz", "version": "1.0", "day": 1})
        expect_error(r, 403, "forbidden")
    r = c.post("/yanks", key=k(), body={
        "ecosystem": "heron", "package": "libz", "version": "1.0", "day": 1})
    expect_error(r, 401, "unauthenticated")
    # validation
    bad_bodies = [
        {"ecosystem": "heron", "package": "libz", "day": 1},
        {"ecosystem": "heron", "package": "libz", "version": "1.0"},
        {"ecosystem": "Heron", "package": "libz", "version": "1.0", "day": 1},
        {"ecosystem": "heron", "package": "libz", "version": "1.0-1", "day": 1},
        {"ecosystem": "heron", "package": "libz", "version": "1.0", "day": -1},
        {"ecosystem": "heron", "package": "libz", "version": "1.0", "day": "1"},
        {"ecosystem": "heron", "package": "libz", "version": "1.0", "day": 1, "extra": 1},
    ]
    for body in bad_bodies:
        r = c.post("/yanks", token=FEED, key=k(), body=body)
        expect_error(r, 422, "validation_failed")
    for key in (None, "", "k" * 201):
        r = c.post("/yanks", token=FEED, key=key, body={
            "ecosystem": "heron", "package": "libz", "version": "1.0", "day": 1})
        expect_error(r, 422, "validation_failed")
    r = c.post("/yanks", token=FEED, key=ykey, body={
        "ecosystem": "heron", "package": "libz", "version": "1.0", "day": 1})
    expect_error(r, 409, "idempotency_key_reuse")
    # refusal replay before stale_time
    bad_key = "yk-bad"
    bad_body = {"ecosystem": "heron", "package": "libz", "version": "8.0", "day": 2}
    first = c.post("/yanks", token=FEED, key=bad_key, body=bad_body)
    expect_error(first, 409, "unknown_release")
    r = c.post("/tokens", token=OPS, body={"team_id": "t1", "token": "r44-t2", "day": 3}, key=k())
    expect_status(r, 200, "advance day 3")
    replay = c.post("/yanks", token=FEED, key=bad_key, body=bad_body)
    eq(replay.status, first.status, "refusal replay status")
    eq(replay.body, first.body, "refusal replay body before stale")
    stale = c.post("/yanks", token=FEED, key=k(), body={
        "ecosystem": "heron", "package": "libz", "version": "1.0", "day": 1})
    expect_error(stale, 409, "stale_time")
    r = c.post("/yanks", token=FEED, key=k(), body={
        "ecosystem": "heron", "package": "libz", "version": "1.0", "day": 3})
    expect_status(r, 200, "yank lower release day 3")

    # plans never choose a yanked release, but scans may report it
    reset_base(c)
    k = Keys("r44b")
    eco_release(c, k, "heron", "libz", "1.0", 0)
    eco_release(c, k, "heron", "libz", "2.0", 0)
    eco_release(c, k, "heron", "libz", "3.0", 0)
    eco_advisory(c, k, "A1", "heron", "libz", [rng("1.0", "2.0")], 80, 100, 0)
    eco_release(c, k, "heron", "solo", "1.0", 0)
    eco_release(c, k, "heron", "solo", "2.0", 0)
    eco_advisory(c, k, "A2", "heron", "solo", [rng("1.0", "2.0")], 80, 100, 0)
    eco_scan(c, k, "d1", 0, [("heron", "libz", "1.0"), ("heron", "solo", "1.0")])
    r = c.post("/yanks", token=FEED, key=k(), body={
        "ecosystem": "heron", "package": "libz", "version": "3.0", "day": 0})
    expect_status(r, 200, "yank newest")
    r = c.post("/yanks", token=FEED, key=k(), body={
        "ecosystem": "heron", "package": "solo", "version": "2.0", "day": 0})
    expect_status(r, 200, "yank only closer")
    r = eco_plan(c, k, 0, 5)
    ups = r.body["plan"]["upgrades"]
    eq([(u["package"], u["version"]) for u in ups], [("libz", "2.0")],
       "plan avoids yanked newest and yanked-only package")
    r = c.post("/deployments/d1/scans", token=SCANNER, key=k(), body={
        "day": 0, "packages": [{"ecosystem": "heron", "package": "libz", "version": "3.0"}]})
    expect_status(r, 200, "scan may report yanked release")
    eq(deployment(c, "d1")["packages"],
       [{"ecosystem": "heron", "package": "libz", "version": "3.0"}],
       "scan stores yanked release")


@check("R-45_freezes")
def _(c, env):
    reset_base(c)
    k = Keys("r45")
    fkey = "fz-1"
    r = c.post("/freezes", token=OPS, key=fkey, body={
        "deployment_id": "d1", "from": 2, "until": 4, "day": 1})
    expect_status(r, 201, "ops freeze")
    eq(r.body, {"freeze": {"deployment_id": "d1", "from": 2, "until": 4, "day": 1}},
       "freeze response")
    eq(summary(c)["day"], 1, "freeze raises accepted day")
    r2 = c.post("/freezes", token=OPS, key=fkey, body={
        "deployment_id": "d1", "from": 2, "until": 4, "day": 1})
    eq(r2.body, r.body, "freeze replay exact")
    r = c.post("/freezes", token=OPS, key=fkey, body={
        "deployment_id": "d1", "from": 2, "until": 5, "day": 1})
    expect_error(r, 409, "idempotency_key_reuse")
    # team own deployment, additive overlapping freezes
    r = c.post("/freezes", token=TEAM_TOKENS["t1"], key=k(), body={
        "deployment_id": "d1", "from": 4, "until": 6, "day": 1})
    expect_status(r, 201, "team freeze own deployment")
    r = c.post("/freezes", token=TEAM_TOKENS["t1"], key=k(), body={
        "deployment_id": "d1", "from": 5, "until": 5, "day": 1})
    expect_status(r, 201, "overlapping single-day freeze")
    # another team's deployment is 404 to a team; unknown is 404 (valid body)
    r = c.post("/freezes", token=TEAM_TOKENS["t2"], key=k(), body={
        "deployment_id": "d1", "from": 2, "until": 3, "day": 1})
    expect_error(r, 404, "not_found")
    r = c.post("/freezes", token=TEAM_TOKENS["t1"], key=k(), body={
        "deployment_id": "ghost", "from": 2, "until": 3, "day": 1})
    expect_error(r, 404, "not_found")
    r = c.post("/freezes", token=OPS, key=k(), body={
        "deployment_id": "ghost", "from": 2, "until": 3, "day": 1})
    expect_error(r, 404, "not_found")
    # auth
    for tok in (FEED, SCANNER):
        r = c.post("/freezes", token=tok, key=k(), body={
            "deployment_id": "d1", "from": 2, "until": 3, "day": 1})
        expect_error(r, 403, "forbidden")
    r = c.post("/freezes", key=k(), body={
        "deployment_id": "d1", "from": 2, "until": 3, "day": 1})
    expect_error(r, 401, "unauthenticated")
    # validation
    bad = [
        {"deployment_id": "d1", "from": 2, "until": 3},
        {"deployment_id": "d1", "from": 2, "day": 1},
        {"deployment_id": "d1", "until": 3, "day": 1},
        {"from": 2, "until": 3, "day": 1},
        {"deployment_id": "d1", "from": 0, "until": 3, "day": 1},
        {"deployment_id": "d1", "from": 3, "until": 2, "day": 1},
        {"deployment_id": "d1", "from": -1, "until": 2, "day": 1},
        {"deployment_id": "d1", "from": 2, "until": 3, "day": -1},
        {"deployment_id": "d1", "from": True, "until": 3, "day": 1},
        {"deployment_id": "d1", "from": 2.0, "until": 3, "day": 1},
        {"deployment_id": "d1", "from": "2", "until": 3, "day": 1},
        {"deployment_id": "d1", "from": 2, "until": 3, "day": 1, "extra": 1},
        {"deployment_id": "bad id", "from": 2, "until": 3, "day": 1},
    ]
    for body in bad:
        r = c.post("/freezes", token=OPS, key=k(), body=body)
        expect_error(r, 422, "validation_failed")
    for key in (None, "", "k" * 201):
        r = c.post("/freezes", token=OPS, key=key, body={
            "deployment_id": "d1", "from": 2, "until": 3, "day": 1})
        expect_error(r, 422, "validation_failed")
    # validation before state, stale before state
    r = c.post("/freezes", token=OPS, key=k(), body={
        "deployment_id": "ghost", "from": 0, "until": 3, "day": 1})
    expect_error(r, 422, "validation_failed")
    r = c.post("/freezes", token=OPS, key=k(), body={
        "deployment_id": "ghost", "from": 2, "until": 3, "day": 0})
    expect_error(r, 409, "stale_time")

    # plan effect: d1 frozen on days 2..6 inclusive, eligible on day 1 and 7
    reset_base(c)
    k = Keys("r45b")
    release(c, k, "p", "1.0.0", 0)
    release(c, k, "p", "2.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    scan(c, k, "d2", 0, [("p", "1.0.0")])
    before_exp = exposure_map(c)
    r = c.post("/freezes", token=OPS, key=k(), body={
        "deployment_id": "d1", "from": 2, "until": 4, "day": 0})
    expect_status(r, 201, "freeze d1 day 2..4")
    eq(exposure_map(c), before_exp, "freeze does not change exposures")
    r = eco_plan(c, k, 1, 5)
    deps = {u["deployment_id"] for u in r.body["plan"]["upgrades"]}
    eq(deps, {"d1", "d2"}, "day before freeze both eligible")
    r = eco_plan(c, k, 2, 5)
    ups = r.body["plan"]["upgrades"]
    eq({u["deployment_id"] for u in ups}, {"d2"}, "frozen on from day")
    r = eco_plan(c, k, 3, 5)
    eq({u["deployment_id"] for u in r.body["plan"]["upgrades"]}, {"d2"},
       "frozen inside range even with windows")
    r = eco_plan(c, k, 4, 5)
    eq({u["deployment_id"] for u in r.body["plan"]["upgrades"]}, {"d2"},
       "frozen on until day inclusive")
    r = eco_plan(c, k, 5, 5)
    eq({u["deployment_id"] for u in r.body["plan"]["upgrades"]}, {"d1", "d2"},
       "eligible again after until day")


@check("R-46_stage1_import")
def _(c, env):
    rich = _fixture("stage1_rich_export.json.gz")
    exp_doc = rich["export"]
    expect = rich["expect"]
    tok = rich["tokens"]
    reset_base(c)
    r = c.post("/_test/import", body=exp_doc, timeout=10.0)
    expect_status(r, 204, "import stage-1 export")
    eq(r.raw, b"", "import 204 empty body")
    s = c.get("/summary", token=tok["ops"])
    expect_status(s, 200, "summary after stage-1 import")
    eq(s.body, {"day": 5, "open_exposures": 1, "overdue": 0, "exploited_open": 1,
                "risk": 3200}, "summary restored from stage-1 document")
    r = c.get("/deployments/d1", token=tok["ops"])
    expect_status(r, 200, "deployment after import")
    eq(r.body["deployment"], {
        "deployment_id": "d1", "team_id": "t1", "criticality": 4,
        "windows": list(ALL_DAYS),
        "packages": [{"ecosystem": "plain", "package": "p", "version": "1.0.0"}],
        "last_scan_day": 2}, "deployment record migrated to plain")
    r = c.get("/advisories/A1", token=tok["ops"])
    expect_status(r, 200, "advisory after import")
    eq(r.body["advisory"], {
        "advisory_id": "A1", "ecosystem": "plain", "package": "p",
        "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
        "severity": 80, "likelihood": 100, "published_day": 1, "exploited_day": 5},
       "advisory record migrated to plain")
    rows = exposures(c, token=tok["ops"])["exposures"]
    eq(len(rows), 1, "one exposure restored")
    eq(rows[0], {"deployment_id": "d1", "advisory_id": "A1", "ecosystem": "plain",
                 "package": "p", "version": "1.0.0", "opened_day": 2, "fix_by": 32,
                 "exploited": True, "overdue": False}, "exposure migrated to plain")
    eq(exposures(c, token=tok["t1_new"])["exposures"], rows, "rotated team sees its rows")
    r = c.get("/deployments/d2", token=tok["t2_new"])
    expect_status(r, 200, "rotated t2 token works")
    r = c.get("/deployments/d1", token=tok["t2_new"])
    expect_error(r, 404, "not_found")
    r = c.get("/deployments/d1", token=tok["t1_old"])
    expect_error(r, 401, "unauthenticated")
    # stored §12 responses replay verbatim (no ecosystem injected)
    reqs = rich["requests"]
    for name in ("rel1", "rel_dup", "plan1", "stale_ref"):
        path, token, body, key = reqs[name]
        rr = c.post(path, token=token, body=body, key=key)
        eq(rr.status, expect[name]["status"], f"{name} replay status")
        eq(rr.body, expect[name]["body"], f"{name} replay verbatim body")
    # continue in stage-2: plain and new ecosystem work, plan includes ecosystem
    k = Keys("r46b")
    r = eco_release(c, k, "wren", "libz", "1.0.0", 5, token=tok["feed"])
    expect_status(r, 201, "new wren release day 5")
    r = eco_plan(c, k, 6, 5, token=tok["ops"])
    ups = r.body["plan"]["upgrades"]
    eq(len(ups), 1, "plan after import finds the carried-over exposure")
    eq(ups[0], {"deployment_id": "d1", "ecosystem": "plain", "package": "p",
                "version": "2.0.0"}, "plan upgrade in stage-2 shape")
    r = c.post("/deployments/d1/scans", token=tok["scanner"], key=k(), body={
        "day": 6, "packages": [{"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
                               {"package": "p", "version": "2.0.0"}]})
    expect_status(r, 200, "scan after import")
    eq(r.body["deployment"]["packages"],
       [{"ecosystem": "plain", "package": "p", "version": "2.0.0"},
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0"}],
       "stage-2 scan works after stage-1 import")
    eq(exposures(c, token=tok["ops"])["exposures"], [], "exposure closed by scan")
    # stage-2 export of migrated state round-trips
    r = c.get("/_test/export", timeout=10.0)
    expect_status(r, 200, "stage-2 export after import")
    doc2 = r.body
    s_before = c.get("/summary", token=tok["ops"]).body
    reset_base(c)
    r = c.post("/_test/import", body=doc2, timeout=10.0)
    expect_status(r, 204, "re-import stage-2 export")
    eq(c.get("/summary", token=tok["ops"]).body, s_before, "stage-2 roundtrip state")
    # foreign documents rejected atomically
    snap = c.get("/_test/export", timeout=10.0).body
    for bad in ({"hello": "world"}, {"format": "other", "state": {}}, []):
        r = c.post("/_test/import", raw=json.dumps(bad), timeout=10.0)
        expect_error(r, 422, "validation_failed")
    r = c.post("/_test/import", raw="{", timeout=10.0)
    expect_error(r, 422, "validation_failed")
    eq(c.get("/_test/export", timeout=10.0).body, snap, "failed imports changed nothing")


@check("R-50_stage1_contract_regression")
def _(c, env):
    reset_base(c)
    k = Keys("r50")
    release(c, k, "libz", "1.0.0", 0)
    release(c, k, "libz", "2.0.0", 0)
    advisory(c, k, "A1", "libz", [rng("1.0.0", "2.0.0")], 85, 100, 0)
    r = c.post("/deployments/d1/scans", token=SCANNER, key=k(),
               body={"day": 1, "packages": [{"package": "libz", "version": "1.0.0"}]})
    expect_status(r, 200, "scan")
    eq(r.body["deployment"]["packages"],
       [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}], "scan response")
    em = exposure_map(c)
    eq(("d1", "A1") in em, True, "exposure open")
    eq((em[("d1", "A1")]["opened_day"], em[("d1", "A1")]["fix_by"]), (1, 31),
       "fix_by sev 85 band +30")
    eq(summary(c), {"day": 1, "open_exposures": 1, "overdue": 0, "exploited_open": 0,
                    "risk": 3 * 85}, "summary exact")
    r = eco_plan(c, k, 2, 1)
    ups = r.body["plan"]["upgrades"]
    eq(ups, [{"deployment_id": "d1", "ecosystem": "plain", "package": "libz",
              "version": "2.0.0"}], "plan upgrade")
    eq(deployment(c, "d1")["packages"][0]["version"], "1.0.0", "plan changes nothing")
    scan(c, k, "d1", 3, [("libz", "2.0.0")])
    eq(exposure_map(c), {}, "carry-out scan closes exposure")
    eq(summary(c)["open_exposures"], 0, "no open exposures")
    r = c.get("/_test/export", timeout=10.0)
    expect_status(r, 200, "export")
    doc = r.body
    before = c.get("/summary", token=OPS).body
    reset_base(c)
    r = c.post("/_test/import", body=doc, timeout=10.0)
    expect_status(r, 204, "import")
    eq(c.get("/summary", token=OPS).body, before, "import restores state")
    rr = eco_plan(c, k, 2, 1, expect=None)
    expect_error(rr, 409, "stale_time")


@check("R-51_plan_rules_with_ecosystems_freeze_yank")
def _(c, env):
    _custom(c, deps=[
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": list(ALL_DAYS)},
        {"deployment_id": "d2", "team_id": "t1", "criticality": 3, "windows": list(ALL_DAYS)}])
    k = Keys("r51")
    eco_release(c, k, "heron", "libz", "1.0", 0)
    eco_release(c, k, "heron", "libz", "2.0", 0)
    release(c, k, "p", "1.0.0", 0)
    release(c, k, "p", "2.0.0", 0)
    eco_advisory(c, k, "AH", "heron", "libz", [rng("1.0", "2.0")], 80, 100, 0)
    advisory(c, k, "AP", "p", [rng("1.0.0", "2.0.0")], 50, 100, 0)
    eco_scan(c, k, "d1", 0, [("heron", "libz", "1.0")])
    eco_scan(c, k, "d2", 0, [("plain", "p", "1.0.0")])
    r = eco_plan(c, k, 1, 2)
    ups = r.body["plan"]["upgrades"]
    eq(len(ups), 2, "rule 4 fills both slots with the two closing upgrades")
    eq(_slot_cost(ups), 2, "heron group one slot and plain one slot")
    eq({(u["deployment_id"], u["ecosystem"], u["package"], u["version"]) for u in ups},
       {("d1", "heron", "libz", "2.0"), ("d2", "plain", "p", "2.0.0")},
       "exact upgrades")
    # freeze d1 on day 2; rule 4 cannot upgrade it; d2 still upgraded
    r = c.post("/freezes", token=OPS, key=k(), body={
        "deployment_id": "d1", "from": 2, "until": 2, "day": 1})
    expect_status(r, 201, "freeze d1 on day 2")
    r = eco_plan(c, k, 2, 2)
    ups = r.body["plan"]["upgrades"]
    eq(ups, [{"deployment_id": "d2", "ecosystem": "plain", "package": "p",
              "version": "2.0.0"}], "frozen deployment excluded even below slots")
    ok(_slot_cost(ups) <= 2, "slot budget respected")
    # day 3: d1 eligible again, plain target yanked -> only heron upgrade
    r = c.post("/yanks", token=FEED, key=k(), body={
        "ecosystem": "plain", "package": "p", "version": "2.0.0", "day": 2})
    expect_status(r, 200, "yank plain target on day 2")
    r = eco_plan(c, k, 3, 2)
    ups = r.body["plan"]["upgrades"]
    eq([(u["deployment_id"], u["ecosystem"], u["package"], u["version"]) for u in ups],
       [("d1", "heron", "libz", "2.0")], "yanked release cannot be chosen; rule 4 satisfied")
    ok(_slot_cost(ups) <= 2, "slot budget respected after yank")


@check("A-2_planner_concentrated_volume_under_1s")
def _(c, env):
    conc = _fixture("stage1_concentrated_export.json.gz")
    tok = conc["tokens"]
    r = c.post("/_test/import", body=conc["export"], timeout=10.0)
    expect_status(r, 204, "import concentrated fixture")
    client = Client(env["base_url"], timeout=1.0)
    try:
        t0 = time.monotonic()
        r = client.post("/plans", token=tok["ops"], key="conc-plan",
                        body={"day": conc["next_day"], "slots": 36})
        elapsed = time.monotonic() - t0
        ok(elapsed <= 1.0, f"concentrated planner request took {elapsed:.3f}s")
        expect_status(r, 201, "concentrated plan")
        ups = r.body["plan"]["upgrades"]
        ok(isinstance(ups, list) and _slot_cost(ups) <= 36, "plan within slots")
    finally:
        client.close()


@check("A-1_concurrent_reads_during_plan_under_1s")
def _(c, env):
    conc = _fixture("stage1_concentrated_export.json.gz")
    tok = conc["tokens"]
    r = c.post("/_test/import", body=conc["export"], timeout=10.0)
    expect_status(r, 204, "import concentrated fixture")

    def call(item):
        kind, base = item
        cl = Client(base, timeout=2.5)
        try:
            t0 = time.monotonic()
            if kind == "plan":
                rr = cl.post("/plans", token=tok["ops"], key="conc-conc-plan",
                             body={"day": conc["next_day"], "slots": 36})
                ok(rr.status == 201, f"concurrent plan status {rr.status}")
            elif kind == "exposures":
                rr = cl.get("/exposures", token=tok["ops"], params={"limit": "50"})
                ok(rr.status == 200, f"concurrent exposures status {rr.status}")
            else:
                rr = cl.get("/summary", token=tok["ops"])
                ok(rr.status == 200, f"concurrent summary status {rr.status}")
            return time.monotonic() - t0
        finally:
            cl.close()

    jobs = [("plan", env["base_url"])]
    for i in range(50):
        jobs.append(("exposures" if i % 2 == 0 else "summary", env["base_url"]))
    with ThreadPoolExecutor(max_workers=51) as pool:
        times = list(pool.map(call, jobs))
    slowest = max(times)
    ok(slowest <= 1.0, f"concurrent request under plan took {slowest:.3f}s")


def _raw_request(base_url, payload):
    u = urllib.parse.urlparse(base_url)
    host, port = u.hostname or "127.0.0.1", u.port or 80
    sock = socket.create_connection((host, port), timeout=2)
    try:
        sock.sendall(payload)
        chunks = []
        while True:
            try:
                data = sock.recv(65536)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
        raw = b"".join(chunks)
    finally:
        sock.close()
    head = raw.split(b"\r\n\r\n", 1)[0].decode("latin-1", "replace")
    status = int(head.split(" ")[1]) if " " in head and len(head.split(" ")) > 1 \
        and head.split(" ")[1].isdigit() else 0
    return status, raw


@check("A-7_chunked_body_hardening")
def _(c, env):
    reset_base(c)
    k = Keys("a7")
    body = '{"package":"cp","version":"1.0.0","day":0}'
    part1, part2 = body[:10], body[10:]
    bad_body = '{"package":"cp","version":"1.0.1","day":0}'
    b1, b2 = bad_body[:10], bad_body[10:]
    chunked = (f"POST /releases HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {FEED}\r\n"
               f"Idempotency-Key: a7-ok\r\nContent-Type: application/json\r\n"
               f"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
               f"{len(part1):x}\r\n{part1}\r\n{len(part2):x}\r\n{part2}\r\n0\r\n\r\n")
    status, _ = _raw_request(env["base_url"], chunked.encode())
    eq(status, 201, "valid chunked request accepted")
    # malformed chunk terminator (XX instead of CRLF) must be rejected and not applied
    bad = (f"POST /releases HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {FEED}\r\n"
           f"Idempotency-Key: a7-bad\r\nContent-Type: application/json\r\n"
           f"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
           f"{len(b1):x}\r\n{b1}XX{len(b2):x}\r\n{b2}\r\n0\r\n\r\n")
    status, _ = _raw_request(env["base_url"], bad.encode())
    ok(status == 0 or 400 <= status < 500,
       f"bad chunk CRLF rejected without acceptance, got {status}")
    r = c.post("/releases", token=FEED, key=k(),
               body={"package": "cp", "version": "1.0.1", "day": 0})
    expect_status(r, 201, "malformed chunked body did not create the release")
    # malformed chunk size line
    bad_size = (f"POST /releases HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {FEED}\r\n"
                f"Idempotency-Key: a7-size\r\nContent-Type: application/json\r\n"
                f"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                f"ZZZ\r\n{part1}\r\n0\r\n\r\n")
    status, _ = _raw_request(env["base_url"], bad_size.encode())
    ok(status == 0 or 400 <= status < 500,
       f"bad chunk size rejected without response or 4xx, got {status}")
    r = c.get("/health")
    expect_status(r, 200, "server healthy after malformed chunked requests")


@check("A-3_import_tampered_state_rejected")
def _(c, env):
    reset_base(c)
    k = Keys("a3")
    release(c, k, "p", "1.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    r = c.get("/_test/export", timeout=10.0)
    expect_status(r, 200, "export")
    doc = r.body
    snap = c.get("/_test/export", timeout=10.0).body
    # tamper a derived field in the exported state and try to replay the checksum
    crafted = copy.deepcopy(doc)

    def find_exposure(node):
        if isinstance(node, dict):
            if "fix_by" in node and isinstance(node.get("fix_by"), int):
                return node
            for v in node.values():
                found = find_exposure(v)
                if found is not None:
                    return found
        elif isinstance(node, list):
            for v in node:
                found = find_exposure(v)
                if found is not None:
                    return found
        return None

    exp = find_exposure(crafted)
    if exp is not None:
        exp["fix_by"] = exp["fix_by"] + 1
        # if the document carries a plain sha256 checksum of its state, refresh it
        import hashlib

        def refresh(node):
            if not isinstance(node, dict):
                return
            for key in list(node.keys()):
                val = node[key]
                if isinstance(val, str) and len(val) == 64 and \
                        all(ch in "0123456789abcdef" for ch in val.lower()) and \
                        "checksum" in key.lower():
                    state = {kk: vv for kk, vv in node.items() if kk != key}
                    canon = json.dumps(state, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False).encode()
                    node[key] = hashlib.sha256(canon).hexdigest()
        refresh(crafted)
        if isinstance(crafted, dict) and isinstance(crafted.get("state"), dict):
            # also try checksum computed over the state object only
            for key in ("checksum", "sha256", "digest"):
                val = crafted.get(key)
                if isinstance(val, str) and len(val) == 64:
                    canon = json.dumps(crafted["state"], sort_keys=True,
                                       separators=(",", ":"), ensure_ascii=False).encode()
                    crafted[key] = hashlib.sha256(canon).hexdigest()
        rr = c.post("/_test/import", raw=json.dumps(crafted), timeout=10.0)
        expect_error(rr, 422, "validation_failed")
        eq(c.get("/_test/export", timeout=10.0).body, snap,
           "tampered import changed nothing")
    else:
        ok(True, "no derived day field located in export format; skipped")
