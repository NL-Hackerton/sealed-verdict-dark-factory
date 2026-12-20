"""Acceptance checks R-1 .. R-13 (scope rules, resource limits, days, versions, names)."""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from common import (ALL_DAYS, FEED, Keys, OPS, SCANNER, TEAM_TOKENS, Client, Failure,
                    advisory, base_body, check, deployment, eq, expect_error,
                    expect_status, exposure_map, exposures, fail, ok, release,
                    reset_base, reset_body, rng, scan, summary)


@check("R-1_scan_is_only_change_to_running_packages")
def _(c, env):
    reset_base(c)
    k = Keys("r1")
    for ver in ["1.0.0", "1.5.0", "2.0.0"]:
        release(c, k, "p", ver, 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 1, [("p", "1.0.0")])
    eq(deployment(c, "d1")["packages"], [{"ecosystem": "plain", "package": "p", "version": "1.0.0"}], "scan sets packages")
    r = c.post("/plans", token=OPS, body={"day": 1, "slots": 5}, key=k())
    expect_status(r, 201, "plan")
    eq(deployment(c, "d1")["packages"], [{"ecosystem": "plain", "package": "p", "version": "1.0.0"}], "plan changes nothing")
    eq(len(exposure_map(c)), 1, "exposure open before carry-out")
    ch = c.post("/deployments/d1/changes", token=OPS,
                body={"day": 2, "criticality": 4, "windows": [2]}, key=k())
    expect_status(ch, 200, "change")
    eq(deployment(c, "d1")["packages"], [{"ecosystem": "plain", "package": "p", "version": "1.0.0"}], "change changes nothing")
    tok = c.post("/tokens", token=OPS,
                 body={"team_id": "t1", "token": "new-t1-r1", "day": 3}, key=k())
    expect_status(tok, 200, "token")
    eq(deployment(c, "d1")["packages"], [{"ecosystem": "plain", "package": "p", "version": "1.0.0"}], "token changes nothing")
    ex = c.post("/advisories/A1/exploited", token=FEED, body={"day": 3}, key=k())
    expect_status(ex, 200, "exploited")
    eq(deployment(c, "d1")["packages"], [{"ecosystem": "plain", "package": "p", "version": "1.0.0"}], "flag changes nothing")
    scan(c, k, "d1", 4, [("p", "2.0.0")])
    eq(deployment(c, "d1")["packages"], [{"ecosystem": "plain", "package": "p", "version": "2.0.0"}], "scan changes")


@check("R-2_exposure_exact_range_membership")
def _(c, env):
    reset_base(c)
    k = Keys("r2")
    for ver in ["1.0.0", "1.9.0", "2.0.0", "2.5.0", "3.0.0", "3.5.0", "4.0.0"]:
        release(c, k, "p", ver, 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0"), rng("3.0.0", "4.0.0")], 80, 100, 0)
    day = 0
    for ver, inside in [("1.0.0", True), ("2.0.0", False), ("1.9.0", True),
                        ("2.5.0", False), ("3.0.0", True), ("4.0.0", False),
                        ("3.5.0", True)]:
        scan(c, k, "d1", day, [("p", ver)])
        eq(("d1", "A1") in exposure_map(c), inside, f"version {ver} inside range")
        day += 1
    reset_base(c)
    k = Keys("r2b")
    release(c, k, "p", "1.0.0", 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    eq(exposure_map(c), {}, "no advisory yet")
    advisory(c, k, "A2", "p", [rng("0.5.0", None)], 80, 100, 1)
    em = exposure_map(c)
    eq(set(em), {("d1", "A2")}, "publication opens exposure")
    eq(em[("d1", "A2")]["opened_day"], 1, "opened on publication day")
    eq(em[("d1", "A2")]["version"], "1.0.0", "version running")


@check("R-2_scan_removal_closes_and_reopen_is_new")
def _(c, env):
    reset_base(c)
    k = Keys("r2c")
    release(c, k, "p", "1.0.0", 0)
    release(c, k, "p", "2.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    eq(set(exposure_map(c)), {("d1", "A1")}, "open")
    scan(c, k, "d1", 1, [])
    eq(exposure_map(c), {}, "empty scan closes")
    scan(c, k, "d1", 2, [("p", "1.0.0")])
    eq(exposure_map(c)[("d1", "A1")]["opened_day"], 2, "reopened exposure gets new opened day")
    scan(c, k, "d1", 3, [("p", "2.0.0")])
    eq(exposure_map(c), {}, "version at fixed boundary is outside range")


@check("R-3_plan_legality_windows_packages_releases_one_per_pair")
def _(c, env):
    reset_base(c, deployments=[
        {"deployment_id": "d1", "team_id": "t1", "criticality": 2, "windows": [2]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 3, "windows": [3]},
    ])
    k = Keys("r3")
    for pkg, ver in [("p", "1.0.0"), ("p", "1.5.0"), ("p", "2.0.0"),
                     ("q", "1.0.0"), ("q", "2.0.0")]:
        release(c, k, pkg, ver, 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    scan(c, k, "d2", 0, [("p", "1.0.0")])
    r = c.post("/plans", token=OPS, body={"day": 2, "slots": 5}, key=k())
    expect_status(r, 201, "plan")
    plan = r.body["plan"]
    eq(plan["day"], 2, "day")
    eq(plan["slots"], 5, "slots")
    ups = plan["upgrades"]
    ok(isinstance(ups, list) and len(ups) <= 5, "at most slots upgrades")
    seen = set()
    for u in ups:
        eq(set(u.keys()), {"deployment_id", "ecosystem", "package", "version"}, "upgrade fields")
        pair = (u["deployment_id"], u["package"])
        ok(pair not in seen, f"duplicate pair {pair}")
        seen.add(pair)
        eq(u["deployment_id"], "d1", "only windowed deployment that runs package")
        eq(u["package"], "p", "only running package")
        ok(u["version"] in {"1.5.0", "2.0.0"}, f"released newer version, got {u['version']}")
    eq(len(ups), 1, "must include an upgrade for the open exposure's pair")
    ok(ups[0]["version"] in {"1.5.0", "2.0.0"}, "newer released version")


@check("R-3_slots_zero_and_slot_limit")
def _(c, env):
    reset_base(c)
    k = Keys("r3b")
    for pkg, ver in [("p", "1.0.0"), ("p", "2.0.0"), ("q", "1.0.0"), ("q", "2.0.0")]:
        release(c, k, pkg, ver, 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    advisory(c, k, "A2", "q", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    scan(c, k, "d2", 0, [("q", "1.0.0")])
    r = c.post("/plans", token=OPS, body={"day": 1, "slots": 0}, key=k())
    expect_status(r, 201, "plan slots 0")
    eq(r.body["plan"]["upgrades"], [], "slots 0 makes no upgrades")
    r = c.post("/plans", token=OPS, body={"day": 2, "slots": 1}, key=k())
    expect_status(r, 201, "plan slots 1")
    ups = r.body["plan"]["upgrades"]
    eq(len(ups), 1, "one slot, one upgrade")
    u = ups[0]
    ok((u["deployment_id"], u["package"], u["version"]) in {
        ("d1", "p", "2.0.0"), ("d2", "q", "2.0.0")}, f"legal single upgrade, got {u}")


@check("R-3_one_upgrade_per_deployment_and_package")
def _(c, env):
    reset_base(c)
    k = Keys("r3c")
    for ver in ["1.0.0", "2.0.0", "3.0.0"]:
        release(c, k, "p", ver, 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    advisory(c, k, "A2", "p", [rng("1.0.0", "3.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    r = c.post("/plans", token=OPS, body={"day": 1, "slots": 5}, key=k())
    expect_status(r, 201, "plan")
    ups = r.body["plan"]["upgrades"]
    pairs = [(u["deployment_id"], u["package"]) for u in ups]
    eq(len(pairs), len(set(pairs)), "at most one upgrade per deployment/package")
    eq(len(pairs), 1, "one pair can only take one upgrade")
    ok(ups[0]["version"] in {"2.0.0", "3.0.0"}, "newer released version")


@check("R-4_plan_fills_closing_upgrades_when_below_slots")
def _(c, env):
    reset_base(c)
    k = Keys("r4")
    for pkg in ["p", "q"]:
        release(c, k, pkg, "1.0.0", 0)
        release(c, k, pkg, "2.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    advisory(c, k, "A2", "q", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    scan(c, k, "d2", 0, [("q", "1.0.0")])
    r = c.post("/plans", token=OPS, body={"day": 1, "slots": 5}, key=k())
    expect_status(r, 201, "plan")
    ups = r.body["plan"]["upgrades"]
    got = {(u["deployment_id"], u["package"], u["version"]) for u in ups}
    eq(got, {("d1", "p", "2.0.0"), ("d2", "q", "2.0.0")},
       "both closing upgrades required while slots remain")


@check("R-4_plan_no_upgrade_when_no_closing_upgrade_exists")
def _(c, env):
    reset_base(c, deployments=[
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [1]},
        {"deployment_id": "d2", "team_id": "t1", "criticality": 3, "windows": [2]},
    ])
    k = Keys("r4b")
    for ver in ["1.0.0", "1.5.0", "2.0.0"]:
        release(c, k, "p", ver, 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", None)], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    scan(c, k, "d2", 0, [("p", "1.0.0")])
    r = c.post("/plans", token=OPS, body={"day": 1, "slots": 5}, key=k())
    expect_status(r, 201, "plan no closing version")
    for u in r.body["plan"]["upgrades"]:
        ok(u["deployment_id"] == "d1" and u["package"] == "p" and
           u["version"] in {"1.5.0", "2.0.0"}, f"only legal non-closing upgrade: {u}")
        eq(set(u.keys()), {"deployment_id", "ecosystem", "package", "version"}, "upgrade fields")
    ok(len(r.body["plan"]["upgrades"]) <= 1, "at most one per pair")
    r = c.post("/plans", token=OPS, body={"day": 2, "slots": 5}, key=k())
    expect_status(r, 201, "plan non-windowed")
    for u in r.body["plan"]["upgrades"]:
        ok(u["deployment_id"] == "d2" and u["package"] == "p" and
           u["version"] in {"1.5.0", "2.0.0"}, f"only legal day-2 upgrade: {u}")
    ok(len(r.body["plan"]["upgrades"]) <= 1, "at most one per pair")


@check("R-5_fix_by_set_at_open_never_changes")
def _(c, env):
    reset_base(c)
    k = Keys("r5")
    for ver in ["1.0.0", "1.5.0", "2.0.0"]:
        release(c, k, "p", ver, 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 90, 100, 0)
    scan(c, k, "d1", 2, [("p", "1.0.0")])
    e = exposure_map(c)[("d1", "A1")]
    eq((e["opened_day"], e["fix_by"]), (2, 9), "initial fix_by")
    ch = c.post("/deployments/d1/changes", token=OPS, body={"day": 4, "criticality": 5}, key=k())
    expect_status(ch, 200, "change")
    e = exposure_map(c)[("d1", "A1")]
    eq((e["opened_day"], e["fix_by"]), (2, 9), "change does not move fix_by")
    scan(c, k, "d1", 5, [("p", "1.5.0")])
    e = exposure_map(c)[("d1", "A1")]
    eq((e["opened_day"], e["fix_by"], e["version"]), (2, 9, "1.5.0"),
       "version moves inside range, identity and fix_by stay")
    ex = c.post("/advisories/A1/exploited", token=FEED, body={"day": 6}, key=k())
    expect_status(ex, 200, "exploit")
    e = exposure_map(c)[("d1", "A1")]
    eq((e["opened_day"], e["fix_by"], e["exploited"]), (2, 9, True), "exploit keeps fix_by")
    scan(c, k, "d1", 7, [("p", "2.0.0")])
    eq(exposure_map(c), {}, "closed")
    scan(c, k, "d1", 8, [("p", "1.0.0")])
    e = exposure_map(c)[("d1", "A1")]
    eq((e["opened_day"], e["fix_by"]), (8, 15), "reopen fixes new day")


@check("R-6_health_200_without_auth")
def _(c, env):
    r = c.get("/health")
    expect_status(r, 200, "GET /health")
    ok(r.elapsed <= 1.0, f"/health took {r.elapsed:.3f}s")


@check("R-7_runtime_health_no_auth")
def _(c, env):
    r = c.get("/health", headers={"Authorization": "Bearer not-a-token"})
    expect_status(r, 200, "GET /health ignores auth")


@check("R-8_single_requests_under_one_second")
def _(c, env):
    reset_base(c)
    k = Keys("r8a")
    calls = [
        lambda: c.get("/health"),
        lambda: c.get("/summary", token=OPS),
        lambda: c.get("/exposures", token=OPS),
        lambda: c.get("/deployments/d1", token=OPS),
    ]
    r = c.post("/releases", token=FEED,
               body={"package": "p", "version": "1.0.0", "day": 0}, key=k())
    expect_status(r, 201, "release")
    calls.append(lambda: c.get("/summary", token=OPS))
    for fn in calls:
        resp = fn()
        ok(resp.elapsed <= 1.0, f"request exceeded 1 s: {resp.elapsed:.3f}s")


@check("R-8_concurrency_50_in_flight")
def _(c, env):
    reset_base(c)
    k = Keys("r8b")
    release(c, k, "p", "1.0.0", 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    barrier = threading.Barrier(50)

    def one(i):
        cl = Client(env["base_url"], timeout=1.0)
        barrier.wait(timeout=5)
        r = cl.get("/summary", token=OPS)
        return r

    with ThreadPoolExecutor(max_workers=50) as pool:
        results = list(pool.map(one, range(50)))
    for i, r in enumerate(results):
        expect_status(r, 200, f"concurrent GET {i}")
        ok(r.elapsed <= 1.0, f"concurrent request took {r.elapsed:.3f}s")
        ok(isinstance(r.body, dict) and r.body.get("day") == 0, "consistent concurrent summary")


@check("R-8_concurrent_idempotent_retries_and_plans")
def _(c, env):
    reset_base(c)
    k = Keys("r8c")
    release(c, k, "p", "1.0.0", 0)
    release(c, k, "p", "2.0.0", 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    barrier = threading.Barrier(12)

    def same_release(i):
        cl = Client(env["base_url"], timeout=1.0)
        barrier.wait(timeout=5)
        return cl.post("/releases", token=FEED,
                       body={"package": "q", "version": "1.0.0", "day": 0}, key="same-rel-key")

    with ThreadPoolExecutor(max_workers=12) as pool:
        rs = list(pool.map(same_release, range(12)))
    for r in rs:
        expect_status(r, 201, "concurrent same-key release")
        eq(r.body, rs[0].body, "same stored response")
    expect_status(c.post("/releases", token=FEED,
                         body={"package": "q", "version": "1.0.0", "day": 0}, key=k()),
                  409, "only one release created")
    barrier = threading.Barrier(8)

    def plan_one(i):
        cl = Client(env["base_url"], timeout=1.0)
        barrier.wait(timeout=5)
        return cl.post("/plans", token=OPS, body={"day": 1, "slots": 3},
                       key=f"plan-concurrent-{i}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        ps = list(pool.map(plan_one, range(8)))
    statuses = sorted(r.status for r in ps)
    eq(statuses.count(201), 1, f"exactly one concurrent plan created: {statuses}")
    eq(statuses.count(409), 7, f"others already_planned: {statuses}")
    for r in ps:
        if r.status == 409:
            expect_error(r, 409, "already_planned")
    expect_status(c.post("/plans", token=OPS, body={"day": 1, "slots": 3}, key=k()),
                  409, "plan exists")


@check("R-8_max_data_volume")
def _(c, env):
    teams = [{"team_id": f"t{i:02}", "token": f"team-token-vol-{i:02}"} for i in range(20)]
    deps = [{"deployment_id": f"d{i:03}", "team_id": f"t{i % 20:02}",
             "criticality": 1 + (i % 5), "windows": [i % 7, (i + 3) % 7]}
            for i in range(300)]
    reset_body(c, {"teams": teams, "deployments": deps,
                   "feed_token": "feed-vol", "scanner_token": "scanner-vol",
                   "ops_token": "ops-vol"}, 204)
    k = Keys("vol")
    max_elapsed = 0.0

    def note(r):
        nonlocal max_elapsed
        if r.elapsed > max_elapsed:
            max_elapsed = r.elapsed
        ok(r.elapsed <= 1.0, f"volume request took {r.elapsed:.3f}s")

    pkgs = [f"pkg{i:03}" for i in range(100)]
    for p in pkgs:
        for j in range(30):
            r = c.post("/releases", token="feed-vol",
                       body={"package": p, "version": f"1.{j}.0", "day": 0}, key=k())
            expect_status(r, 201, f"volume release {p} {j}")
            note(r)
    for a in range(600):
        p = pkgs[a % 100]
        r = c.post("/advisories", token="feed-vol", body={
            "advisory_id": f"ADV-{a:04}", "package": p,
            "ranges": [rng("1.0.0", "1.10.0")], "severity": 30 + (a % 70),
            "likelihood": (a * 37) % 1000, "day": 0}, key=k())
        expect_status(r, 201, f"volume advisory {a}")
        note(r)
    for i, dep in enumerate(deps):
        chosen = [pkgs[(i * 7 + j * 3) % 100] for j in range(30)]
        r = c.post(f"/deployments/{dep['deployment_id']}/scans", token="scanner-vol",
                   body={"day": 0, "packages": [{"package": p, "version": "1.15.0"}
                                                for p in chosen]}, key=k())
        expect_status(r, 200, f"volume scan {i}")
        note(r)
    for day in range(180):
        r = c.post("/plans", token="ops-vol", body={"day": day, "slots": 12}, key=k())
        expect_status(r, 201, f"volume plan day {day}")
        note(r)
    r = c.get("/summary", token="ops-vol")
    expect_status(r, 200, "volume summary")
    note(r)
    eq(r.body.get("day"), 179, "180 days highest accepted day")
    r = c.get("/exposures", token="ops-vol", params={"limit": 500})
    expect_status(r, 200, "volume exposures")
    note(r)
    ok(max_elapsed <= 1.0, f"slowest volume request {max_elapsed:.3f}s")


@check("R-9_state_survives_kill_restart")
def _(c, env):
    import subprocess
    container = env.get("container")
    if not container:
        fail("restart check requires --container (service container to kill and restart)")
    reset_base(c)
    k = Keys("r9")
    for ver in ["1.0.0", "1.5.0", "2.0.0"]:
        release(c, k, "p", ver, 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 1, [("p", "1.0.0")])
    ch = c.post("/deployments/d1/changes", token=OPS,
                body={"day": 2, "criticality": 4}, key=k())
    expect_status(ch, 200, "change")
    krel = k("saved")
    r1 = c.post("/releases", token=FEED,
                body={"package": "q", "version": "1.0.0", "day": 3}, key=krel)
    expect_status(r1, 201, "saved release")
    kref = k("refused")
    rref = c.post("/deployments/d1/scans", token=SCANNER,
                  body={"day": 3, "packages": [{"package": "q", "version": "9.9.9"}]}, key=kref)
    expect_error(rref, 409, "unknown_release")
    ex = c.post("/advisories/A1/exploited", token=FEED, body={"day": 3}, key=k())
    expect_status(ex, 200, "exploit")
    tok = c.post("/tokens", token=OPS,
                 body={"team_id": "t1", "token": "fresh-t1-r9", "day": 3}, key=k())
    expect_status(tok, 200, "token rotation")
    plan = c.post("/plans", token=OPS, body={"day": 3, "slots": 6}, key=k())
    expect_status(plan, 201, "plan")
    before = {
        "summary": summary(c),
        "exposures": exposures(c),
        "d1": deployment(c, "d1"),
        "advisory": c.get("/advisories/A1", token=OPS).body,
    }
    rep_rel = c.post("/releases", token=FEED,
                     body={"package": "q", "version": "1.0.0", "day": 3}, key=krel)
    rep_ref = c.post("/deployments/d1/scans", token=SCANNER,
                     body={"day": 3, "packages": [{"package": "q", "version": "9.9.9"}]}, key=kref)
    c.close()
    subprocess.run(["docker", "kill", "-s", "KILL", container],
                   capture_output=True, timeout=30, check=False)
    subprocess.run(["docker", "start", container],
                   capture_output=True, timeout=60, check=False)
    deadline = time.monotonic() + 60
    healthy = False
    while time.monotonic() < deadline:
        try:
            r = c.get("/health")
            if r.status == 200:
                healthy = True
                break
        except Failure:
            pass
        time.sleep(0.5)
    if not healthy:
        fail("service did not become healthy within 60s after kill -9 restart")
    after = {
        "summary": summary(c),
        "exposures": exposures(c),
        "d1": deployment(c, "d1"),
        "advisory": c.get("/advisories/A1", token=OPS).body,
    }
    for name in ("summary", "exposures", "d1", "advisory"):
        eq(after[name], before[name], f"{name} survives crash restart")
    rr = c.post("/releases", token=FEED,
                body={"package": "q", "version": "1.0.0", "day": 3}, key=krel)
    expect_status(rr, 201, "idempotent release replay after restart")
    eq(rr.body, r1.body, "stored release response after restart")
    rf = c.post("/deployments/d1/scans", token=SCANNER,
                body={"day": 3, "packages": [{"package": "q", "version": "9.9.9"}]}, key=kref)
    expect_error(rf, 409, "unknown_release")
    eq(rf.body, rref.body, "stored refusal replay after restart")
    expect_status(c.get("/deployments/d1", token=TEAM_TOKENS["t1"]), 401,
                  "old team token stays dead after restart")
    expect_status(c.get("/deployments/d1", token="fresh-t1-r9"), 200,
                  "new team token works after restart")
    stale = c.post("/releases", token=FEED,
                   body={"package": "z", "version": "1.0.0", "day": 2}, key=k())
    expect_error(stale, 409, "stale_time")
    already = c.post("/plans", token=OPS, body={"day": 3, "slots": 6}, key=k())
    expect_error(already, 409, "already_planned")


@check("R-10_stale_time_refused_changes_nothing")
def _(c, env):
    reset_base(c)
    k = Keys("r10a")
    release(c, k, "p", "1.0.0", 5)
    r = release(c, k, "p", "2.0.0", 4, expect=None)
    expect_error(r, 409, "stale_time")
    release(c, k, "p", "2.0.0", 5)
    r = c.post("/advisories", token=FEED, body={
        "advisory_id": "A1", "package": "p", "ranges": [rng("1.0.0", "2.0.0")],
        "severity": 80, "likelihood": 100, "day": 4}, key=k())
    expect_error(r, 409, "stale_time")
    scan(c, k, "d1", 5, [("p", "1.0.0")])
    r = c.post("/deployments/d1/scans", token=SCANNER,
               body={"day": 4, "packages": []}, key=k())
    expect_error(r, 409, "stale_time")
    r = c.post("/deployments/d1/changes", token=OPS,
               body={"day": 4, "criticality": 2}, key=k())
    expect_error(r, 409, "stale_time")
    advisory(c, k, "A2", "p", [rng("1.0.0", "2.0.0")], 80, 100, 5)
    r = c.post("/advisories/A2/exploited", token=FEED, body={"day": 4}, key=k())
    expect_error(r, 409, "stale_time")
    r = c.post("/tokens", token=OPS,
               body={"team_id": "t1", "token": "stale-new-t1", "day": 4}, key=k())
    expect_error(r, 409, "stale_time")
    r = c.post("/plans", token=OPS, body={"day": 4, "slots": 1}, key=k())
    expect_error(r, 409, "stale_time")
    expect_error(c.get("/advisories/A1", token=OPS), 404, "not_found")
    eq(deployment(c, "d1")["last_scan_day"], 5, "stale scan not applied")
    expect_status(c.post("/plans", token=OPS, body={"day": 5, "slots": 0}, key=k()), 201)


@check("R-10_highest_day_rises_only_with_2xx")
def _(c, env):
    reset_base(c)
    k = Keys("r10b")
    bad = c.post("/releases", token=FEED,
                 body={"package": "p", "version": "bad", "day": 100}, key=k())
    expect_error(bad, 422, "validation_failed")
    wrong = c.post("/releases", token=TEAM_TOKENS["t1"],
                   body={"package": "p", "version": "1.0.0", "day": 100}, key=k())
    expect_error(wrong, 403, "forbidden")
    unknown = c.post("/deployments/nope/scans", token=SCANNER,
                     body={"day": 100, "packages": []}, key=k())
    expect_error(unknown, 404, "not_found")
    release(c, k, "p", "1.0.0", 1)
    dup = c.post("/releases", token=FEED,
                 body={"package": "p", "version": "1.0.0", "day": 100}, key=k())
    expect_error(dup, 409, "already_released")
    taken = c.post("/tokens", token=OPS,
                   body={"team_id": "t1", "token": OPS, "day": 100}, key=k())
    expect_error(taken, 409, "token_taken")
    release(c, k, "p", "2.0.0", 2)
    release(c, k, "p", "3.0.0", 3)
    expect_status(c.post("/releases", token=FEED,
                         body={"package": "p", "version": "4.0.0", "day": 100}, key=k()), 201)
    eq(summary(c)["day"], 100, "highest accepted day raised by 201")


@check("R-10_windows_follow_day_mod_7")
def _(c, env):
    for day, include in [(0, True), (1, False), (7, True), (8, False), (10, True), (11, False)]:
        reset_base(c, deployments=[
            {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]}])
        k = Keys(f"r10w{day}")
        release(c, k, "p", "1.0.0", 0)
        release(c, k, "p", "2.0.0", 0)
        advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
        scan(c, k, "d1", 0, [("p", "1.0.0")])
        if day > 0:
            r = c.post("/tokens", token=OPS,
                       body={"team_id": "t1", "token": f"win-t1-{day}", "day": day}, key=k())
            expect_status(r, 200, "advance day")
        r = c.post("/plans", token=OPS, body={"day": day, "slots": 5}, key=k())
        expect_status(r, 201, f"plan day {day}")
        ups = r.body["plan"]["upgrades"]
        if include:
            eq(len(ups), 1, f"day {day} mod 7 = {day % 7} is in windows")
            eq(ups[0]["version"], "2.0.0", "closing upgrade")
        else:
            eq(ups, [], f"day {day} mod 7 = {day % 7} is not in windows")


@check("R-10_day_validation_every_endpoint")
def _(c, env):
    reset_base(c)
    k = Keys("r10v")
    release(c, k, "p", "1.0.0", 0)
    advisory(c, k, "A1", "p", [rng("1.0.0", "2.0.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0")])
    bad_values = [None, -1, 1.5, "0", True, False]
    endpoints = [
        ("/releases", FEED, {"package": "q", "version": "1.0.0"}),
        ("/advisories", FEED, {"advisory_id": "A2", "package": "p",
                               "ranges": [rng("1.0.0", "2.0.0")], "severity": 50, "likelihood": 10}),
        ("/advisories/A1/exploited", FEED, {}),
        ("/deployments/d1/scans", SCANNER, {"packages": []}),
        ("/deployments/d1/changes", OPS, {"criticality": 2}),
        ("/tokens", OPS, {"team_id": "t1", "token": "new-token-r10"}),
        ("/plans", OPS, {"slots": 1}),
    ]
    for path, token, base in endpoints:
        for bad in bad_values:
            body = dict(base)
            body["day"] = bad
            r = c.post(path, token=token, body=body, key=k())
            expect_error(r, 422, "validation_failed")
        r = c.post(path, token=token, body=dict(base), key=k())
        expect_error(r, 422, "validation_failed")


@check("R-10_highest_day_not_changed_by_gets_or_replays")
def _(c, env):
    reset_base(c)
    k = Keys("r10g")
    k1 = k("first")
    body = {"package": "p", "version": "1.0.0", "day": 5}
    r1 = c.post("/releases", token=FEED, body=body, key=k1)
    expect_status(r1, 201, "release day 5")
    for _ in range(3):
        expect_status(c.get("/summary", token=OPS), 200)
    eq(summary(c)["day"], 5, "GET does not change highest day")
    release(c, k, "p", "2.0.0", 10)
    eq(summary(c)["day"], 10, "accepted day raises")
    r2 = c.post("/releases", token=FEED, body=body, key=k1)
    expect_status(r2, 201, "stale replay returns stored response")
    eq(r2.body, r1.body, "replayed body")
    eq(summary(c)["day"], 10, "replay does not change highest day")
    r = release(c, k, "p", "3.0.0", 9, expect=None)
    expect_error(r, 409, "stale_time")
    eq(summary(c)["day"], 10, "refusal does not change highest day")


@check("R-11_version_text_validation")
def _(c, env):
    reset_base(c)
    k = Keys("r11")
    invalid = ["", "1", "1.0", "1.0.0.0", "01.0.0", "1.01.0", "1.0.00", "-1.0.0",
               "1.-1.0", "1.0.0 ", " 1.0.0", "1.0.0\n", "1.0.0-rc1", "a.b.c",
               "1000000000.0.0", "1.1000000000.0", "1.0.1000000000", "0x1.0.0",
               "1..0", ".1.0", "1.0.", 100, None, True, ["1.0.0"]]
    for i, ver in enumerate(invalid):
        r = c.post("/releases", token=FEED,
                   body={"package": f"bad{i}", "version": ver, "day": 0}, key=k())
        expect_error(r, 422, "validation_failed")
    valid = ["0.0.0", "1.0.0", "1.9.0", "1.10.0", "999999999.999999999.999999999"]
    for i, ver in enumerate(valid):
        r = c.post("/releases", token=FEED,
                   body={"package": f"ok{i}", "version": ver, "day": 0}, key=k())
        expect_status(r, 201, f"valid version {ver}")
        eq(r.body["release"]["version"], ver, "version echoed")
    for bad in ["01.0.0", "1.0", "1000000000.0.0", "x"]:
        r = c.post("/advisories", token=FEED, body={
            "advisory_id": f"BAD-{bad}", "package": "ok0",
            "ranges": [rng(bad, None)], "severity": 50, "likelihood": 10, "day": 0}, key=k())
        expect_error(r, 422, "validation_failed")
    release(c, k, "p", "1.0.0", 0)
    r = c.post("/deployments/d1/scans", token=SCANNER,
               body={"day": 0, "packages": [{"package": "p", "version": "1.0"}]}, key=k())
    expect_error(r, 422, "validation_failed")


@check("R-11_version_numeric_not_lexical_order")
def _(c, env):
    reset_base(c)
    k = Keys("r11b")
    release(c, k, "p", "1.9.0", 0)
    release(c, k, "p", "1.10.0", 0)
    advisory(c, k, "A1", "p", [rng("1.9.0", "1.10.0")], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.9.0")])
    eq(("d1", "A1") in exposure_map(c), True, "1.9.0 inside [1.9.0,1.10.0)")
    scan(c, k, "d1", 1, [("p", "1.10.0")])
    eq(("d1", "A1") in exposure_map(c), False, "1.10.0 is newer than 1.9.0 and at fixed")


@check("R-12_range_validation")
def _(c, env):
    reset_base(c)
    k = Keys("r12")
    base = {"advisory_id": "A1", "package": "p",
            "ranges": [rng("1.0.0", "2.0.0")], "severity": 50, "likelihood": 10, "day": 0}
    invalids = [
        [], [rng("1.0.0", "2.0.0")] * 11,
        [{"introduced": "1.0.0"}], [{"fixed": "2.0.0"}],
        [{"introduced": "1.0.0", "fixed": "2.0.0", "extra": 1}],
        [rng("2.0.0", "1.0.0")], [rng("1.0.0", "1.0.0")],
        [rng("01.0.0", "2.0.0")], [rng("1.0.0", "bad")],
        [rng(1, "2.0.0")], [rng(None, True)], "not-a-list",
        {"introduced": "1.0.0", "fixed": "2.0.0"},
    ]
    for i, ranges in enumerate(invalids):
        r = c.post("/advisories", token=FEED,
                   body={**base, "advisory_id": f"BAD{i}", "ranges": ranges}, key=k())
        expect_error(r, 422, "validation_failed")
    for i, ranges in enumerate([
        [rng(None, None)], [rng(None, "1.0.0")], [rng("1.0.0", None)],
        [rng("0.0.0", "999999999.999999999.999999999")],
        [rng(f"{j}.0.0", f"{j}.1.0") for j in range(10)],
    ]):
        r = c.post("/advisories", token=FEED,
                   body={**base, "advisory_id": f"OK{i}", "ranges": ranges}, key=k())
        expect_status(r, 201, f"valid ranges {i}")


@check("R-12_range_boundaries_and_nulls")
def _(c, env):
    reset_base(c)
    k = Keys("r12b")
    for ver in ["1.0.0", "1.5.0", "9.0.0"]:
        for pkg in ["p", "q", "r"]:
            release(c, k, pkg, ver, 0)
    advisory(c, k, "AP", "p", [rng(None, "1.5.0")], 80, 100, 0)
    advisory(c, k, "AQ", "q", [rng("1.0.0", None)], 80, 100, 0)
    advisory(c, k, "AR", "r", [rng(None, None)], 80, 100, 0)
    scan(c, k, "d1", 0, [("p", "1.0.0"), ("q", "1.0.0"), ("r", "9.0.0")])
    eq(set(exposure_map(c)), {("d1", "AP"), ("d1", "AQ"), ("d1", "AR")}, "null bounds inclusive")
    scan(c, k, "d1", 1, [("p", "1.5.0"), ("q", "1.0.0"), ("r", "9.0.0")])
    eq(set(exposure_map(c)), {("d1", "AQ"), ("d1", "AR")},
       "version at fixed with null introduced is outside")
    scan(c, k, "d1", 2, [("p", "1.5.0"), ("q", "1.0.0"), ("r", "1.0.0")])
    eq(set(exposure_map(c)), {("d1", "AQ"), ("d1", "AR")}, "null fixed contains all >= introduced")


@check("R-13_names_and_ids_validation")
def _(c, env):
    reset_base(c)
    k = Keys("r13")
    valid_pkg = "a" * 64
    r = c.post("/releases", token=FEED,
               body={"package": valid_pkg, "version": "1.0.0", "day": 0}, key=k())
    expect_status(r, 201, "64-char package name valid")
    for pkg in ["", "A", "a_b", "-a", "a b", "a/b", "a" * 65, "\u00e9", "a.b", 5, None]:
        r = c.post("/releases", token=FEED,
                   body={"package": pkg, "version": "1.0.0", "day": 0}, key=k())
        expect_error(r, 422, "validation_failed")
    long_id = "A" * 64
    teams = [{"team_id": long_id, "token": "long-id-token"}]
    deps = [{"deployment_id": long_id, "team_id": long_id, "criticality": 3, "windows": [0]}]
    reset_body(c, {"teams": teams, "deployments": deps, "feed_token": "f-id",
                   "scanner_token": "s-id", "ops_token": "o-id"}, 204)
    r = c.post("/advisories", token="f-id", body={
        "advisory_id": long_id, "package": "p", "ranges": [rng("1.0.0", "2.0.0")],
        "severity": 50, "likelihood": 10, "day": 0}, key="id-adv")
    expect_status(r, 201, "64-char advisory id valid")
    for i, bid in enumerate(["", "a b", "a/b", "a$b", "a" * 65, "\u00e9", 5, None]):
        body = {"teams": [{"team_id": bid, "token": "tok"}], "deployments": [],
                "feed_token": "f2", "scanner_token": "s2", "ops_token": "o2"}
        r = c.post("/_test/reset", body=body, timeout=10.0)
        expect_error(r, 422, "validation_failed")
        r = c.post("/advisories", token="f-id", body={
            "advisory_id": bid, "package": "p", "ranges": [rng("1.0.0", "2.0.0")],
            "severity": 50, "likelihood": 10, "day": 0}, key=f"id-bad-{i}")
        expect_error(r, 422, "validation_failed")
    r = c.get("/exposures", token="o-id", params={"deployment_id": "bad id"})
    expect_error(r, 422, "validation_failed")
    for path in ["/advisories/bad%20id", "/deployments/bad%20id", "/advisories/a%24b"]:
        r = c.get(path, token="o-id")
        expect_error(r, 422, "validation_failed")
