"""Stage-2 acceptance checks R-32 .. R-42 (ecosystems, version orders, records)."""
from __future__ import annotations

from common import (ALL_DAYS, FEED, Keys, OPS, SCANNER, TEAM_TOKENS, advisory, check,
                    deployment, eco_advisory, eco_plan, eco_release, eco_scan, eq,
                    expect_error, expect_status, exposure_map, exposures, ok, release,
                    reset_base, rng, scan, summary)


def _inside(c, k, eco, pkg, version, ranges):
    """True when scanning `version` under one advisory with `ranges` opens an exposure."""
    reset_base(c)
    rel = eco_release(c, k, eco, pkg, version, 0)
    expect_status(rel, 201, "variation release")
    a = eco_advisory(c, k, "A1", eco, pkg, ranges, 50, 10, 0)
    expect_status(a, 201, "variation advisory")
    eco_scan(c, k, "d1", 0, [(eco, pkg, version)])
    return ("d1", "A1") in exposure_map(c)


@check("R-32_same_name_distinct_ecosystems")
def _(c, env):
    reset_base(c)
    k = Keys("r32")
    eco_release(c, k, "wren", "libz", "1.4.0", 0)
    eco_release(c, k, "crane", "libz", "1.4-1", 0, expect=201)
    # the same version text may be released in another ecosystem without already_released
    eco_release(c, k, "heron", "libz", "1.4", 0)
    eco_release(c, k, "plain", "libz", "1.4.0", 0, expect=201)
    eco_advisory(c, k, "AW", "wren", "libz", [rng("1.4.0", "2.0.0")], 80, 100, 0)
    eco_advisory(c, k, "AC", "crane", "libz", [rng("1.4-1", "2.0-1")], 60, 100, 0)
    eco_scan(c, k, "d1", 0, [("wren", "libz", "1.4.0"), ("crane", "libz", "1.4-1")])
    em = exposure_map(c)
    eq(set(em), {("d1", "AW"), ("d1", "AC")}, "independent exposures per ecosystem")
    eq((em[("d1", "AW")]["ecosystem"], em[("d1", "AW")]["package"]), ("wren", "libz"),
       "wren exposure identity")
    eq((em[("d1", "AC")]["ecosystem"], em[("d1", "AC")]["package"]), ("crane", "libz"),
       "crane exposure identity")
    # a newer wren release closes only the wren exposure
    eco_release(c, k, "wren", "libz", "2.0.0", 1)
    eco_scan(c, k, "d1", 1, [("wren", "libz", "2.0.0"), ("crane", "libz", "1.4-1")])
    em = exposure_map(c)
    eq(set(em), {("d1", "AC")}, "wren upgrade does not close crane exposure")
    # crane release in another ecosystem is not known in crane
    r = c.post("/deployments/d1/scans", token=SCANNER, key=k(), body={
        "day": 2, "packages": [{"ecosystem": "crane", "package": "libz", "version": "1.4.0"}]})
    expect_error(r, 409, "unknown_release")


@check("R-33_ecosystem_default_and_validation")
def _(c, env):
    reset_base(c)
    k = Keys("r33")
    # omission means plain, explicit plain is the same package
    r = c.post("/releases", token=FEED,
               body={"package": "p", "version": "1.0.0", "day": 0}, key=k())
    expect_status(r, 201, "default plain release")
    eq(r.body["release"]["ecosystem"], "plain", "default ecosystem echoed plain")
    r = c.post("/releases", token=FEED,
               body={"ecosystem": "plain", "package": "p", "version": "1.0.1", "day": 0}, key=k())
    expect_status(r, 201, "explicit plain release")
    for eco in ("wren", "heron", "crane"):
        r = c.post("/releases", token=FEED,
                   body={"ecosystem": eco, "package": "p", "version":
                         {"wren": "1.0.0", "heron": "1.0", "crane": "1.0-1"}[eco],
                         "day": 0}, key=k())
        expect_status(r, 201, f"{eco} release")
        eq(r.body["release"]["ecosystem"], eco, f"{eco} echoed")
    bad = ["Plain", "WREN", "rust", "", None, 5, True, ["plain"]]
    for bi, eco in enumerate(bad):
        body = {"package": "q", "version": "1.0.0", "day": 0}
        body["ecosystem"] = eco
        r = c.post("/releases", token=FEED, body=body, key=k())
        expect_error(r, 422, "validation_failed")
        body = {"advisory_id": f"BAD{bi}", "package": "q",
                "ranges": [rng("1.0.0", "2.0.0")], "severity": 50, "likelihood": 10,
                "day": 0, "ecosystem": eco}
        r = c.post("/advisories", token=FEED, body=body, key=k())
        expect_error(r, 422, "validation_failed")
        r = c.post("/deployments/d1/scans", token=SCANNER, key=k(), body={
            "day": 0, "packages": [{"ecosystem": eco, "package": "p", "version": "1.0.0"}]})
        expect_error(r, 422, "validation_failed")
    # advisory and scan default plain
    eco_release(c, k, "plain", "d", "1.0.0", 0, explicit=True)
    r = c.post("/advisories", token=FEED, body={
        "advisory_id": "AD", "package": "d", "ranges": [rng("1.0.0", "2.0.0")],
        "severity": 50, "likelihood": 10, "day": 0}, key=k())
    expect_status(r, 201, "default plain advisory")
    eq(r.body["advisory"]["ecosystem"], "plain", "advisory default plain")
    r = c.post("/deployments/d1/scans", token=SCANNER, key=k(), body={
        "day": 0, "packages": [{"package": "d", "version": "1.0.0"}]})
    expect_status(r, 200, "default plain scan entry")
    eq(r.body["deployment"]["packages"],
       [{"ecosystem": "plain", "package": "d", "version": "1.0.0"}], "scan default plain")
    eq(set(exposure_map(c)), {("d1", "AD")}, "default plain exposure")


@check("R-34_records_carry_ecosystem")
def _(c, env):
    reset_base(c)
    k = Keys("r34")
    r = c.post("/releases", token=FEED, body={
        "ecosystem": "heron", "package": "libz", "version": "2.0", "day": 0}, key=k())
    expect_status(r, 201, "release")
    eq(r.body, {"release": {"ecosystem": "heron", "package": "libz", "version": "2.0",
                            "day": 0}}, "release record")
    r = c.post("/releases", token=FEED, body={
        "ecosystem": "heron", "package": "libz", "version": "1.9", "day": 0}, key=k())
    expect_status(r, 201, "older release")
    r = c.post("/advisories", token=FEED, body={
        "advisory_id": "A1", "ecosystem": "heron", "package": "libz",
        "ranges": [rng("1.9", "2.0")], "severity": 80, "likelihood": 100, "day": 0}, key=k())
    expect_status(r, 201, "advisory")
    eq(r.body["advisory"]["ecosystem"], "heron", "advisory record")
    r = c.get("/advisories/A1", token=OPS)
    expect_status(r, 200, "GET advisory")
    eq(r.body["advisory"]["ecosystem"], "heron", "GET advisory record")
    r = c.post("/deployments/d1/scans", token=SCANNER, key=k(), body={
        "day": 0, "packages": [{"ecosystem": "heron", "package": "libz", "version": "1.9"}]})
    expect_status(r, 200, "scan")
    eq(r.body["deployment"]["packages"],
       [{"ecosystem": "heron", "package": "libz", "version": "1.9"}],
       "scan response package record")
    d = deployment(c, "d1")
    eq(d["packages"], [{"ecosystem": "heron", "package": "libz", "version": "1.9"}],
       "GET deployment package record")
    rows = exposures(c)["exposures"]
    eq(rows[0]["ecosystem"], "heron", "exposure row ecosystem")
    eq(rows[0]["package"], "libz", "exposure row package")
    r = c.post("/plans", token=OPS, body={"day": 0, "slots": 5}, key=k())
    expect_status(r, 201, "plan")
    ups = r.body["plan"]["upgrades"]
    eq(len(ups), 1, "one upgrade")
    eq(ups[0], {"deployment_id": "d1", "ecosystem": "heron", "package": "libz",
                "version": "2.0"}, "upgrade record")
    # yank response also carries ecosystem
    r = c.post("/yanks", token=FEED, body={
        "ecosystem": "heron", "package": "libz", "version": "2.0", "day": 1}, key=k())
    expect_status(r, 200, "yank")
    eq(r.body, {"yank": {"ecosystem": "heron", "package": "libz", "version": "2.0",
                         "day": 1}}, "yank record")


@check("R-35_packages_order_ecosystem_then_name")
def _(c, env):
    reset_base(c)
    k = Keys("r35")
    names = [("wren", "a"), ("wren", "b"), ("plain", "a"), ("heron", "z"),
             ("crane", "z"), ("crane", "a-b"), ("crane", "a"), ("heron", "a"),
             ("wren", "a-b"), ("plain", "a0")]
    for eco, pkg in names:
        ver = {"plain": "1.0.0", "wren": "1.0.0", "heron": "1.0", "crane": "1.0-1"}[eco]
        eco_release(c, k, eco, pkg, ver, 0)
    pkgs = []
    for eco, pkg in names:
        pkgs.append((eco, pkg, {"plain": "1.0.0", "wren": "1.0.0",
                                "heron": "1.0", "crane": "1.0-1"}[eco]))
    eco_scan(c, k, "d1", 0, pkgs)
    got = [(p["ecosystem"], p["package"]) for p in deployment(c, "d1")["packages"]]
    want = sorted([(e, p) for e, p in names])
    eq(got, want, "packages ordered by ecosystem then package string order")


@check("R-36_exposures_ecosystem_filter")
def _(c, env):
    reset_base(c)
    k = Keys("r36")
    for eco, pkg, ver in [("plain", "p", "1.0.0"), ("wren", "p", "1.0.0"),
                          ("heron", "p", "1.0"), ("crane", "p", "1.0-1")]:
        eco_release(c, k, eco, pkg, ver, 0)
        eco_release(c, k, eco, pkg, "2.0.0" if eco in ("plain", "wren") else
                    ("2.0" if eco == "heron" else "2.0-1"), 0)
        aid = f"A{eco}"
        eco_advisory(c, k, aid, eco, pkg,
                     [rng(ver, "2.0.0" if eco in ("plain", "wren") else
                          ("2.0" if eco == "heron" else "2.0-1"))], 50, 10, 0)
    pkgs = [("plain", "p", "1.0.0"), ("wren", "p", "1.0.0"),
            ("heron", "p", "1.0"), ("crane", "p", "1.0-1")]
    eco_scan(c, k, "d1", 0, pkgs)
    eco_scan(c, k, "d2", 0, [("wren", "p", "1.0.0"), ("heron", "p", "1.0")])
    all_rows = exposures(c, token=OPS)["exposures"]
    eq(len(all_rows), 6, "all exposures without filter")
    for eco in ("plain", "wren", "heron", "crane"):
        rows = exposures(c, token=OPS, ecosystem=eco)["exposures"]
        ok(rows, f"rows for {eco}")
        eq({r["ecosystem"] for r in rows}, {eco}, f"only {eco}")
        eq([(r["deployment_id"], r["advisory_id"]) for r in rows],
           sorted((r["deployment_id"], r["advisory_id"]) for r in all_rows
                  if r["ecosystem"] == eco), f"{eco} order")
    eq(exposures(c, token=OPS, ecosystem="wren", deployment_id="d1")["exposures"][0]
       ["advisory_id"], "Awren", "filter combined with deployment_id")
    t2 = exposures(c, token=TEAM_TOKENS["t2"], ecosystem="heron")["exposures"]
    eq({(r["deployment_id"], r["ecosystem"]) for r in t2}, {("d2", "heron")},
       "team scope with ecosystem filter")
    # unknown deployment stays 404, bad ecosystem 422 (validated before state)
    expect_error(c.get("/exposures", token=OPS, params={"ecosystem": "wren", "deployment_id": "ghost"}),
                 404, "not_found")
    for bad in ["", "Wren", "rust", "PLAIN", "plain "]:
        r = c.get("/exposures", token=OPS, params={"ecosystem": bad})
        expect_error(r, 422, "validation_failed")
    r = c.get("/exposures", token=OPS, params={"ecosystem": ["wren", "heron"]})
    expect_error(r, 422, "validation_failed")
    r = c.get("/exposures", token=TEAM_TOKENS["t1"], params={"ecosystem": "crane", "limit": "1"})
    expect_status(r, 200, "team limit filter")


@check("R-37_version_text_per_ecosystem_validation")
def _(c, env):
    reset_base(c)
    k = Keys("r37")
    valid = {
        "plain": ["0.0.0", "1.2.3", "999999999.999999999.999999999"],
        "wren": ["1.4.0", "1.4.0-rc.2", "1.4.0+exp.7", "1.4.0-rc.2+exp.7", "1.4.0-0"],
        "heron": ["2.0", "1.4.2", "1!0.3", "2.0rc1", "2.0.post3", "3.1.dev0",
                  "1.2.3.4.5"],
        "crane": ["1.2", "1.2-3", "2:0.9~rc1-1", "1.10+dfsg.1", "1.002-03"],
    }
    invalid = {
        "plain": ["1.0", "1.0.0.0", "01.0.0", "1.0.0-rc1", "1.0.0+1", "1.0.0a"],
        "wren": ["1.4", "1.4.0-rc.01", "1.4.0-", "1.4.0-rc..1", "1.4.0-rc_1",
                 "1.4.0+exp_1", "01.4.0", "1.4.0-1.01", "1.4.0rc1"],
        "heron": ["1.4.2.3.4.5", "1.0a", "1.0rc", "1.0.post", "1.0-1", "01!1.0",
                  "1!01.0", "1.0rc1a1", "1.0post1"],
        "crane": ["v1.2", "1.2-", "-1.2", "1.2-1-2", "1:2:3", "01:1.2",
                  "1.1234567890", "1.2-1234567890", "1.2_1", "1.2 "],
    }
    for eco in ("plain", "wren", "heron", "crane"):
        for i, ver in enumerate(valid[eco]):
            pkg = f"ok{eco}{i}"
            r = eco_release(c, k, eco, pkg, ver, 0, expect=None)
            expect_status(r, 201, f"{eco} valid {ver}")
            # advisory range bounds validated in advisory's ecosystem
            r = eco_advisory(c, k, f"V{eco}{i}", eco, pkg,
                             [rng(ver, None)], 50, 10, 0, expect=None)
            expect_status(r, 201, f"{eco} valid range {ver}")
        for i, ver in enumerate(invalid[eco]):
            r = eco_release(c, k, eco, f"bad{eco}{i}", ver, 0, expect=None)
            expect_error(r, 422, "validation_failed")
            r = eco_advisory(c, k, f"B{eco}{i}", eco, "ok" + eco + "0",
                             [rng(ver, None)], 50, 10, 0, expect=None)
            expect_error(r, 422, "validation_failed")
        # scan of invalid text for this ecosystem
        r = c.post("/deployments/d1/scans", token=SCANNER, key=k(), body={
            "day": 0, "packages": [{"ecosystem": eco, "package": f"ok{eco}0",
                                    "version": invalid[eco][0]}]})
        expect_error(r, 422, "validation_failed")
    # >64 characters rejected even if otherwise grammatical
    long_wren = "1.0.0-" + "a" * 58  # 64 characters valid
    r = eco_release(c, k, "wren", "len64", long_wren, 0, expect=None)
    expect_status(r, 201, "64-char wren version accepted")
    too_long = "1.0.0-" + "a" * 59  # 65 characters invalid
    r = eco_release(c, k, "wren", "len65", too_long, 0, expect=None)
    expect_error(r, 422, "validation_failed")
    too_long_crane = "1." + "0" * 64
    r = eco_release(c, k, "crane", "len65", too_long_crane, 0, expect=None)
    expect_error(r, 422, "validation_failed")


@check("R-38_same_version_equivalence")
def _(c, env):
    reset_base(c)
    k = Keys("r38")
    # wren build metadata ignored
    eco_release(c, k, "wren", "w", "1.4.0+exp.7", 0, explicit=True)
    r = eco_release(c, k, "wren", "w", "1.4.0+exp.8", 0, expect=None)
    expect_error(r, 409, "already_released")
    r = eco_release(c, k, "wren", "w", "1.4.0", 0, expect=None)
    expect_error(r, 409, "already_released")
    # heron trailing zeros / implicit epoch 0
    eco_release(c, k, "heron", "h", "2.0", 0)
    for dup in ["2.0.0", "0!2.0", "2.0.0.0"]:
        r = eco_release(c, k, "heron", "h", dup, 0, expect=None)
        expect_error(r, 409, "already_released")
    # crane missing revision is 0 and epoch 0 is implicit
    eco_release(c, k, "crane", "c", "1.2-3", 0)
    for dup in ["1.2-03", "0:1.2-3"]:
        r = eco_release(c, k, "crane", "c", dup, 0, expect=None)
        expect_error(r, 409, "already_released")
    eco_release(c, k, "crane", "c", "1.2", 0)
    for dup in ["1.2-0", "0:1.2-0"]:
        r = eco_release(c, k, "crane", "c", dup, 0, expect=None)
        expect_error(r, 409, "already_released")
    # scan may report an equivalent spelling of a released version
    eco_advisory(c, k, "AH", "heron", "h", [rng("1.0", "2.0")], 80, 100, 0)
    eco_release(c, k, "heron", "h", "1.0", 0)
    eco_scan(c, k, "d1", 0, [("heron", "h", "1.0.0")])
    em = exposure_map(c)
    eq(em[("d1", "AH")]["version"], "1.0.0", "scan spelling echoed in exposure")
    # version at fixed boundary in another spelling is outside the range
    eco_advisory(c, k, "AH2", "heron", "h2", [rng("1.0", "2.0")], 80, 100, 0)
    eco_release(c, k, "heron", "h2", "2.0", 0)
    eco_scan(c, k, "d1", 1, [("heron", "h2", "2.0.0")])
    eq(("d1", "AH2") in exposure_map(c), False,
       "2.0.0 is the same version as fixed 2.0 and outside")
    # wren build metadata ignored in range comparison
    eco_advisory(c, k, "AW", "wren", "w2", [rng("1.4.0-rc.2", "1.4.0")], 80, 100, 1)
    eco_release(c, k, "wren", "w2", "1.4.0-rc.2", 1)
    eco_release(c, k, "wren", "w2", "1.5.0", 1)
    eco_scan(c, k, "d1", 2, [("wren", "w2", "1.4.0-rc.2+exp.1")])
    eq(("d1", "AW") in exposure_map(c), True, "build metadata ignored inside range")


@check("R-39_spellings_preserved")
def _(c, env):
    reset_base(c)
    k = Keys("r39")
    r = eco_release(c, k, "wren", "w", "1.4.0-rc.2+exp.7", 0, explicit=True)
    expect_status(r, 201, "wren release")
    eq(r.body["release"]["version"], "1.4.0-rc.2+exp.7", "release spelling preserved")
    r = eco_release(c, k, "plain", "p", "1.0.0", 0)
    expect_status(r, 201, "plain release")
    r = eco_advisory(c, k, "AP", "plain", "p",
                     [rng("1.0.0", "2.0.0"), rng("3.0.0", "3.1.0")], 80, 100, 0)
    expect_status(r, 201, "plain advisory")
    eq(r.body["advisory"]["ranges"],
       [rng("1.0.0", "2.0.0"), rng("3.0.0", "3.1.0")], "range spelling preserved")
    # heron: release stored as 2.0; scan writes 1.0.0; plan uses released spelling 2.0
    eco_release(c, k, "heron", "libz", "1.0", 0)
    eco_release(c, k, "heron", "libz", "2.0", 0)
    eco_advisory(c, k, "AH", "heron", "libz", [rng("1.0", "2.0")], 80, 100, 0)
    eco_scan(c, k, "d1", 0, [("heron", "libz", "1.0.0")])
    r = eco_scan(c, k, "d1", 0, [("heron", "libz", "1.0.0.0")])
    expect_status(r, 200, "equivalent scan spelling accepted")
    eq(r.body["deployment"]["packages"],
       [{"ecosystem": "heron", "package": "libz", "version": "1.0.0.0"}],
       "deployment keeps latest scan spelling")
    e = exposure_map(c)[("d1", "AH")]
    eq(e["version"], "1.0.0.0", "exposure keeps latest scan spelling")
    r = eco_plan(c, k, 0, 5)
    ups = r.body["plan"]["upgrades"]
    eq(len(ups), 1, "one upgrade")
    eq(ups[0]["version"], "2.0", "upgrade names the release as released")


@check("R-40_number_rules")
def _(c, env):
    reset_base(c)
    k = Keys("r40")
    # 0 and 999999999 allowed, 10 digits or leading zero rejected
    for eco, pkg, good, bad in [
        ("plain", "p", ["0.0.0", "999999999.999999999.999999999"],
         ["01.0.0", "1000000000.0.0", "1.0000000000.0"]),
        ("wren", "w", ["0.0.0", "999999999.999999999.999999999", "1.0.0-0",
                       "1.0.0-999999999"],
         ["1.0.0-01", "1.0.0-1000000000", "1.0.0-alpha.01"]),
        ("heron", "h", ["0", "999999999!999999999.999999999",
                        "1.0a0", "1.0.post999999999"],
         ["01!1.0", "1!01.0", "1000000000!1.0", "1.0a01", "1.0a1000000000"]),
        ("crane", "c", ["0", "999999999:1.2-999999999", "1.000000000", "1.2-000000009"],
         ["01:1.2", "1000000000:1.2", "1.1234567890", "1.2-1234567890"]),
    ]:
        for i, v in enumerate(good):
            r = eco_release(c, k, eco, f"{pkg}g{i}", v, 0, expect=None)
            expect_status(r, 201, f"{eco} number ok {v}")
        for i, v in enumerate(bad):
            r = eco_release(c, k, eco, f"{pkg}b{i}", v, 0, expect=None)
            expect_error(r, 422, "validation_failed")


@check("R-41_wren_order_and_grammar")
def _(c, env):
    k = Keys("r41")
    cases = [
        ([rng("1.4.0-rc.2", "1.4.0")],
         ["1.4.0-rc.2", "1.4.0-rc.3", "1.4.0-rc.10", "1.4.0-rc.2+built.9",
          "1.4.0-rc.2.1"],
         ["1.4.0-rc.1", "1.4.0-rc.1.9", "1.4.0-beta", "1.4.0", "1.4.0+build",
          "1.3.9"]),
        ([rng("1.4.0-alpha", "1.4.0-1")],
         ["1.4.0-alpha", "1.4.0-alpha.1", "1.4.0-alpha.beta", "1.4.0-beta",
          "1.4.0-rc.1", "1.4.0-0", "1.4.0-0.1"],
         ["1.4.0-1", "1.4.0-2", "1.4.0-1.alpha"]),
        ([rng("1.4.0-alpha", "1.4.0-alpha.1")],
         ["1.4.0-alpha", "1.4.0-alpha.beta", "1.4.0-alpha.0"],
         ["1.4.0-alpha.1", "1.4.0-alpha.2", "1.4.0-alpha.1.0", "1.4.0-1"]),
        ([rng("1.0.0", "1.0.1")],
         ["1.0.0", "1.0.0+build", "1.0.1-rc.1"],
         ["1.0.1", "1.0.2"]),
    ]
    for ranges, ins, outs in cases:
        for v in ins:
            eq(_inside(c, k, "wren", "w", v, ranges), True, f"wren inside {v} {ranges}")
        for v in outs:
            eq(_inside(c, k, "wren", "w", v, ranges), False, f"wren outside {v} {ranges}")


@check("R-42_heron_and_crane_order_grammar")
def _(c, env):
    k = Keys("r42")
    reset_base(c)
    heron_valid = ["2.0", "1.4.2", "1!0.3", "2.0rc1", "2.0.post3", "3.1.dev0",
                   "1.2.3.4.5", "0", "1", "999999999!999999999.999999999"]
    heron_invalid = ["1.", "1.0.0.0.0.0", "01!1.0", "1!01.0", "1.0a", "1.0rc",
                     "1.0.post", "1.0.0-1", "1.0post1", "1.0rc1a1", "1.0.dev-1",
                     "1.0x1", "1.0.0.0.0.0.0", "1.0é", "1.0" + "0" * 62]
    crane_valid = ["1.2", "1.2-3", "2:0.9~rc1-1", "1.10+dfsg.1", "0",
                   "1.002-03", "999999999:1.2-999999999"]
    crane_invalid = ["v1.2", "1.2-", "-1.2", "1.2-1-2", "1:2:3", "01:1.2",
                     "1.1234567890", "1.2-1234567890", "1.2_1", "1.2 ", "1:",
                     "1:2.3-", "1.2é", "1.2" + "0" * 62]
    for i, v in enumerate(heron_valid):
        expect_status(eco_release(c, k, "heron", f"hg{i}", v, 0, expect=None), 201,
                      f"heron grammar valid {v}")
    for i, v in enumerate(heron_invalid):
        expect_error(eco_release(c, k, "heron", f"hb{i}", v, 0, expect=None),
                     422, "validation_failed")
    for i, v in enumerate(crane_valid):
        expect_status(eco_release(c, k, "crane", f"cg{i}", v, 0, expect=None), 201,
                      f"crane grammar valid {v}")
    for i, v in enumerate(crane_invalid):
        expect_error(eco_release(c, k, "crane", f"cb{i}", v, 0, expect=None),
                     422, "validation_failed")
    heron_cases = [
        ([rng("2.0.dev5", "2.0a0")],
         ["2.0.dev5", "2.0.dev6", "2.0.dev99"],
         ["2.0.dev4", "2.0a0", "2.0a1", "2.0b1", "2.0rc1", "2.0"]),
        ([rng("2.0a1", "2.0b0")],
         ["2.0a1", "2.0a2", "2.0a99"],
         ["2.0a0", "2.0b0", "2.0b1", "2.0rc1", "2.0"]),
        ([rng("2.0b1", "2.0rc0")],
         ["2.0b1", "2.0b5"],
         ["2.0b0", "2.0rc0", "2.0rc1", "2.0"]),
        ([rng("2.0rc1", "2.0")],
         ["2.0rc1", "2.0rc2", "2.0rc10"],
         ["2.0rc0", "2.0", "2.0.post1"]),
        ([rng("2.0", "2.0.post1")],
         ["2.0", "2.0.post0"],
         ["2.0.post1", "2.0.post2", "2.0rc1", "2.0.1"]),
        ([rng("1!0.1", "1!1.0")],
         ["1!0.1", "1!0.9", "1!0.9.0.0.1"],
         ["0!9.9.9", "1!0.0", "1!1.0", "2!0.0", "2.0"]),
        ([rng("1.0", "2.0")],
         ["1.0", "1.0.0", "1.0.5", "1.0.0.0.1"],
         ["0!9.9.9", "2.0", "1!0.0"]),
    ]
    for ranges, ins, outs in heron_cases:
        for v in ins:
            eq(_inside(c, k, "heron", "h", v, ranges), True, f"heron inside {v} {ranges}")
        for v in outs:
            eq(_inside(c, k, "heron", "h", v, ranges), False, f"heron outside {v} {ranges}")
    crane_cases = [
        ([rng("1.0~rc1", "1.0")],
         ["1.0~rc1", "1.0~rc2", "1.0~zz", "1.0~rc1-1"],
         ["1.0~a", "1.0~rc0", "1.0", "1.0.1", "1.0-0"]),
        ([rng("1.0a", "1.0.a")],
         ["1.0a", "1.0b", "1.0z"],
         ["1.0.a", "1.0.b", "1.0+a", "1.0"]),
        ([rng("1.0.a", "1.0+a")],
         ["1.0.a", "1.0.b"],
         ["1.0+a", "1.0+b", "1.0a"]),
        ([rng("1.9", "1.10")],
         ["1.9", "1.09", "1.9.5"],
         ["1.10", "1.11", "1.2"]),
        ([rng("1:0.1", "1:1.0")],
         ["1:0.1", "1:0.9", "1:0.1-5"],
         ["0:9.9", "1:1.0", "2:0.0"]),
        ([rng("1.2-1", "1.2-3")],
         ["1.2-1", "1.2-2", "1.2-2.5"],
         ["1.2-3", "1.2-4", "1.2", "1.2-0"]),
        ([rng("1.2", "1.2-1")],
         ["1.2", "1.2-0", "0:1.2"],
         ["1.2-1", "1.2-2"]),
    ]
    for ranges, ins, outs in crane_cases:
        for v in ins:
            eq(_inside(c, k, "crane", "c", v, ranges), True, f"crane inside {v} {ranges}")
        for v in outs:
            eq(_inside(c, k, "crane", "c", v, ranges), False, f"crane outside {v} {ranges}")
