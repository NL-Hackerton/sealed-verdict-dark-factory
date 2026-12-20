#!/usr/bin/env python3
"""Auditor's HTTP probe for stage-2 requirements R-32..R-45 (ecosystems, version orders,
spellings, grouped slots, yanks, freezes, precedence, idempotency).

usage: stage2_probe.py http://127.0.0.1:PORT
Exit code 0 when no blocking failure was observed.
"""
from __future__ import annotations

import json
import sys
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


def call(method, path, token=None, body=None, idem=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode("utf-8")
                                       if body is not None else None)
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


def check(name: str, condition: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(condition), detail))
    print(("PASS " if condition else "FAIL ") + name
          + ("" if condition else " :: " + str(detail)[:240]))


def err(parsed, code: str) -> bool:
    return isinstance(parsed, dict) and isinstance(parsed.get("error"), dict) \
        and parsed["error"].get("code") == code


BASE_RESET = {
    "teams": [{"team_id": "t1", "token": "tt1"}, {"team_id": "t2", "token": "tt2"}],
    "deployments": [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 1,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
        {"deployment_id": "d3", "team_id": "t1", "criticality": 2,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
        {"deployment_id": "d4", "team_id": "t1", "criticality": 4,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
    ],
    "feed_token": "ff", "scanner_token": "ss", "ops_token": "oo",
}
T1, T2, FEED, SCANNER, OPS = "tt1", "tt2", "ff", "ss", "oo"


def reset(body=None):
    return call("POST", "/_test/reset", body=body or BASE_RESET)


def release(eco, package, version, day, token=FEED, k=None, omit_eco=False):
    body = {"package": package, "version": version, "day": day}
    if not omit_eco:
        body["ecosystem"] = eco
    return call("POST", "/releases", token, body, k or key("rel"))


def advisory(aid, eco, package, ranges, severity, likelihood, day, token=FEED, k=None):
    return call("POST", "/advisories", token,
                {"advisory_id": aid, "ecosystem": eco, "package": package,
                 "ranges": ranges, "severity": severity, "likelihood": likelihood, "day": day},
                k or key("adv"))


def scan(dep, packages, day, token=SCANNER, k=None):
    entries = [{"ecosystem": eco, "package": pkg, "version": ver} for eco, pkg, ver in packages]
    return call("POST", f"/deployments/{dep}/scans", token, {"day": day, "packages": entries},
                k or key("scan"))


def yank(eco, package, version, day, token=FEED, k=None, omit_eco=False):
    body = {"package": package, "version": version, "day": day}
    if not omit_eco:
        body["ecosystem"] = eco
    return call("POST", "/yanks", token, body, k or key("yank"))


def freeze(dep, frm, until, day, token=OPS, k=None):
    return call("POST", "/freezes", token,
                {"deployment_id": dep, "from": frm, "until": until, "day": day},
                k or key("frz"))


def plan(day, slots, token=OPS, k=None):
    return call("POST", "/plans", token, {"day": day, "slots": slots}, k or key("plan"))


def exposures(token=OPS, query=""):
    return call("GET", "/exposures" + (("?" + query) if query else ""), token)


def section_ecosystems():
    reset()
    st, p = release("plain", "libz", "1.0.0", 0, omit_eco=True)
    check("release without ecosystem -> 201 plain",
          st == 201 and p == {"release": {"ecosystem": "plain", "package": "libz",
                                          "version": "1.0.0", "day": 0}}, (st, p))
    st, p = release("plain", "libz", "1.0.0", 0, k="dup-plain")
    check("same plain release explicit ecosystem -> 409", st == 409 and err(p, "already_released"),
          (st, p))
    for bad in (None, "", "Wren", "npm", 1, True, []):
        st, p = release(bad, "pkg", "1.0.0", 0)
        check(f"release invalid ecosystem {bad!r} -> 422",
              st == 422 and err(p, "validation_failed"), (st, p))
    st, p = advisory("Abad", None, "pkg", [{"introduced": None, "fixed": None}], 1, 1, 0)
    check("advisory invalid ecosystem -> 422", st == 422 and err(p, "validation_failed"), (st, p))
    st, p = call("POST", "/deployments/d1/scans", SCANNER,
                 {"day": 0, "packages": [{"ecosystem": "Wren", "package": "libz",
                                          "version": "1.0.0"}]}, key())
    check("scan entry invalid ecosystem -> 422", st == 422 and err(p, "validation_failed"),
          (st, p))
    # independent packages across ecosystems
    for eco, ver in (("wren", "1.0.0"), ("heron", "1.0"), ("crane", "1.0")):
        st, p = release(eco, "libz", ver, 0)
        check(f"release {eco} libz -> 201 with ecosystem",
              st == 201 and p["release"]["ecosystem"] == eco and p["release"]["package"] == "libz"
              and p["release"]["version"] == ver, (st, p))
    for eco, ver in (("wren", "1.0.0"), ("heron", "1.0"), ("crane", "1.0")):
        st, _ = release(eco, "aaa", ver, 0)
        check(f"release {eco} aaa -> 201", st == 201, st)
    st, p = scan("d1", [("wren", "libz", "1.0.0"), ("plain", "libz", "1.0.0"),
                        ("crane", "libz", "1.0"), ("heron", "libz", "1.0"),
                        ("wren", "aaa", "1.0.0")], 0)
    check("scan mixed ecosystems -> 200", st == 200, (st, p))
    st, dep = call("GET", "/deployments/d1", OPS)
    pkgs = dep["deployment"]["packages"] if st == 200 else []
    got = [(x["ecosystem"], x["package"]) for x in pkgs]
    want = [("crane", "libz"), ("heron", "libz"), ("plain", "libz"),
            ("wren", "aaa"), ("wren", "libz")]
    check("deployment packages ordered by ecosystem then package",
          st == 200 and got == want and all("ecosystem" in x for x in pkgs), (st, got))
    # advisory in wren does not expose plain/crane/heron libz
    st, p = advisory("Aw", "wren", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}],
                     50, 10, 0)
    check("wren advisory -> 201 with ecosystem",
          st == 201 and p["advisory"]["ecosystem"] == "wren"
          and p["advisory"]["published_day"] == 0, (st, p))
    st, ex = exposures()
    rows = ex.get("exposures", []) if isinstance(ex, dict) else []
    check("only wren exposure opened",
          len(rows) == 1 and rows[0]["ecosystem"] == "wren"
          and rows[0]["package"] == "libz" and rows[0]["version"] == "1.0.0"
          and rows[0]["deployment_id"] == "d1" and rows[0]["advisory_id"] == "Aw",
          (st, rows))
    # ecosystem query filter
    for eco, n in (("wren", 1), ("plain", 0), ("heron", 0), ("crane", 0)):
        st, ex = exposures(query=f"ecosystem={eco}")
        check(f"exposures ecosystem={eco} -> {n}",
              st == 200 and len(ex["exposures"]) == n, (st, ex))
    for bad in ("", "Bogus", "Wren", "PLAIN"):
        st, p = exposures(query=f"ecosystem={bad}")
        check(f"exposures ecosystem={bad!r} -> 422", st == 422 and err(p, "validation_failed"),
              (st, p))
    st, p = exposures(query="ecosystem=wren&ecosystem=plain")
    check("repeated ecosystem param -> 422", st == 422 and err(p, "validation_failed"), (st, p))
    st, p = exposures(query="ecosystem=wren&deployment_id=d1&limit=10")
    check("ecosystem combines with deployment_id/limit",
          st == 200 and len(p["exposures"]) == 1, (st, p))
    st, p = exposures(token=T1, query="ecosystem=wren")
    check("team own exposure visible with filter", st == 200 and len(p["exposures"]) == 1,
          (st, p))
    # d2 team 2 exposure same wren package
    scan("d2", [("wren", "libz", "1.0.0")], 0)
    st, p = exposures(token=T1, query="ecosystem=wren")
    check("team sees only own wren exposure",
          st == 200 and [r["deployment_id"] for r in p["exposures"]] == ["d1"], (st, p))
    st, p = exposures(token=T1, query="ecosystem=wren&deployment_id=d2")
    check("team other deployment with ecosystem -> 404", st == 404 and err(p, "not_found"),
          (st, p))
    st, p = exposures(query="ecosystem=wren&deployment_id=ghost")
    check("unknown deployment with ecosystem -> 404", st == 404 and err(p, "not_found"),
          (st, p))


def section_versions():
    reset()
    valid = {
        "plain": ["0.0.0", "1.0.0", "1.9.0", "1.10.0", "999999999.999999999.999999999"],
        "wren": ["1.4.0", "1.4.0-rc.2", "1.4.0+exp.7", "1.4.0-rc.2+exp.7", "1.0.0-0",
                 "1.0.0-alpha-1", "1.0.0-01a", "1.0.0+01", "1.0.0-rc.1+sha.abc"],
        "heron": ["1", "2.0", "1.4.2", "1!0.3", "2.0rc1", "2.0.post3", "3.1.dev0",
                  "1.0.0.0.0", "0!1.0", "999999999!999999999.1"],
        "crane": ["1.2", "1.2-3", "2:0.9~rc1-1", "1.10+dfsg.1", "1.02", "1.2-00",
                  "1.2-abcdef", "1.2-3.4+~", "0:1.2", "1.123456789"],
    }
    invalid = {
        "plain": ["1.0", "1.0.0.0", "01.0.0", "1.00.0", "1000000000.0.0", "1.0.0-rc1",
                  "1.0.0+2", "-1.0.0", " 1.0.0", "1.0.0 ", "1.0.0\n", "", "1.0.0é"],
        "wren": ["1.0", "1.4.0-", "1.4.0+", "1.4.0-rc..1", "1.4.0-.rc1", "1.4.0-rc.01",
                 "1.4.0-a_b", "1.4.0-a+b+c", "1.4.0+a..b", "01.0.0", "1.0.0-1000000000",
                 "1.4.0-é", "1.4.0-foo+bar.", "1.4.0+a_b"],
        "heron": ["1.", ".1", "1.0.0.0.0.0", "1!", "!1.0", "01!1.0", "1.0a", "1.0alpha1",
                  "1.0-rc1", "1.0.post", "1.0rc01", "1.0.0.text", "1.0.dev-1",
                  "1000000000.0", "1.0.a1", "1.0.post1a", "1.0a1.post1"],
        "crane": ["", "a1", "1.2-", "1.2-3-4", "1:1:2", ":1.2", "01:1.2", "1234567890",
                  "1.1234567890", "1.2-1234567890", "1.2_3", "1.2@1", "1.2 ", "1.2-é",
                  "2:1.2:3", "1.2é"],
    }
    for eco, versions in valid.items():
        for i, ver in enumerate(versions):
            st, p = release(eco, f"v{i}", ver, 0)
            check(f"{eco} valid version {ver!r} -> 201",
                  st == 201 and p["release"]["version"] == ver
                  and p["release"]["ecosystem"] == eco, (st, p))
    for eco, versions in invalid.items():
        for i, ver in enumerate(versions):
            st, p = release(eco, f"bad{i}", ver, 0)
            check(f"{eco} invalid version {ver!r} -> 422",
                  st == 422 and err(p, "validation_failed"), (st, p))
    # >64 chars and non-ascii
    long_wren = "1.0.0+" + "a" * 60
    long_crane = "1" + "a" * 64
    st, p = release("wren", "longw", long_wren, 0)
    check("wren version >64 chars -> 422", st == 422 and err(p, "validation_failed"), (st, p))
    st, p = release("crane", "longc", long_crane, 0)
    check("crane version >64 chars -> 422", st == 422 and err(p, "validation_failed"), (st, p))
    st, p = release("heron", "nonascii", "1.0é", 0)
    check("heron non-ASCII version -> 422", st == 422 and err(p, "validation_failed"), (st, p))
    # range bounds validated in advisory ecosystem
    st, p = advisory("Ar1", "wren", "libz", [{"introduced": "1.2", "fixed": "2.0.0"}], 1, 1, 0)
    check("wren advisory plain-only bound -> 422", st == 422 and err(p, "validation_failed"),
          (st, p))
    st, p = advisory("Ar2", "heron", "libz", [{"introduced": "1.0", "fixed": "1.0.0"}], 1, 1, 0)
    check("heron range equal-order bounds -> 422", st == 422 and err(p, "validation_failed"),
          (st, p))
    st, p = advisory("Ar3", "crane", "libz", [{"introduced": "1.2", "fixed": "1.2-0"}], 1, 1, 0)
    check("crane range equal-order bounds -> 422", st == 422 and err(p, "validation_failed"),
          (st, p))
    st, p = advisory("Ar4", "plain", "libz", [{"introduced": "1.9.0", "fixed": "1.10.0"}],
                     1, 1, 0)
    check("plain range 1.9.0 < 1.10.0 valid", st == 201, (st, p))
    st, p = advisory("Ar5", "plain", "libz", [{"introduced": "1.10.0", "fixed": "1.9.0"}],
                     1, 1, 0)
    check("plain range 1.10.0 vs 1.9.0 invalid", st == 422, (st, p))
    # order oracle: introduced=a fixed=b accepted iff a < b
    pairs = {
        "plain": [("1.9.0", "1.10.0", True), ("1.10.0", "1.9.0", False),
                  ("1.0.0", "1.0.0", False)],
        "wren": [("1.0.0-alpha", "1.0.0-alpha.1", True),
                 ("1.0.0-alpha.1", "1.0.0-alpha.beta", False),
                 ("1.0.0-beta.2", "1.0.0-beta.11", True),
                 ("1.0.0-rc.1", "1.0.0", True),
                 ("1.0.0-alpha", "1.0.0-1", True),
                 ("1.0.0-2", "1.0.0-10", True),
                 ("1.0.0+a", "1.0.0+b", False),
                 ("1.0.0-rc.1+a", "1.0.0-rc.1", False),
                 ("1.0.0-rc.1", "1.0.0-rc.2", True),
                 ("1.0.0-aa", "1.0.0-b", True),
                 ("1.0.0-1", "1.0.0-alpha", False)],
        "heron": [("2!0.1", "1!999999999.9", False),
                  ("1.0", "1.0.0", False),
                  ("1.0.0.1", "1.0.1", True),
                  ("1.0.0.1", "1.0", False),
                  ("1.0.dev0", "1.0.dev1", True),
                  ("1.0.dev9", "1.0a0", True),
                  ("1.0a9", "1.0b0", True),
                  ("1.0b9", "1.0rc0", True),
                  ("1.0rc9", "1.0", True),
                  ("1.0", "1.0.post0", True),
                  ("1.0.post0", "1.0.post1", True),
                  ("0!1.0", "1.0", False),
                  ("1!0.1", "2!0.0", True)],
        "crane": [("1.2", "1.2-0", False),
                  ("1.2", "1.2-00", False),
                  ("0:1.2", "1.2", False),
                  ("1.02", "1.2", False),
                  ("1.2", "1.10", True),
                  ("1.0~", "1.0", True),
                  ("1.0", "1.0a", True),
                  ("1.0a", "1.0.1", True),
                  ("1.0.0", "1.0+dfsg", True),
                  ("1.0A", "1.0a", True),
                  ("1.0a", "1.0A", False),
                  ("1.0-2", "1.0-10", True),
                  ("1.0-2a", "1.0-2b", True),
                  ("1.0~rc1", "1.0", True),
                  ("2:0.9", "1:99.9", False)],
    }
    n = 0
    for eco, items in pairs.items():
        for a, b, expect_ok in items:
            n += 1
            st, p = advisory(f"Ord{n}", eco, "ordpkg",
                             [{"introduced": a, "fixed": b}], 1, 1, 0)
            if expect_ok:
                check(f"{eco} order {a!r} < {b!r}", st == 201, (st, p))
            else:
                check(f"{eco} order not {a!r} < {b!r} -> 422",
                      st == 422 and err(p, "validation_failed"), (st, p))
    # exposure boundaries in ecosystem order
    reset()
    release("heron", "hx", "1.0", 0)
    release("heron", "hx", "2.0", 0)
    release("heron", "hx", "1.0.0", 0, k="dup-hx")
    st, p = release("heron", "hy", "1.0.0", 0)
    check("heron 1.0 vs 1.0.0 duplicate -> 409", call("POST", "/releases", FEED,
          {"ecosystem": "heron", "package": "hx", "version": "1.0.0", "day": 0}, key())[0] == 409)
    release("crane", "cx", "1.02", 0)
    release("crane", "cx", "2.0", 0)
    release("wren", "wx", "1.0.0+exp.7", 0)
    release("wren", "wx", "2.0.0-rc.1", 0)
    release("wren", "wx", "2.0.0", 0)
    advisory("Ah", "heron", "hx", [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, 0)
    advisory("Ac", "crane", "cx", [{"introduced": "1.02", "fixed": "2.0"}], 50, 0, 0)
    advisory("Aw", "wren", "wx", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0, 0)
    st, p = scan("d1", [("heron", "hx", "1.0.0"), ("crane", "cx", "1.2"),
                        ("wren", "wx", "1.0.0+other")], 0)
    check("scan with equivalent spellings of released versions -> 200", st == 200, (st, p))
    st, dep = call("GET", "/deployments/d1", OPS)
    got = [(x["ecosystem"], x["package"], x["version"]) for x in dep["deployment"]["packages"]]
    check("deployment echoes latest scan spellings",
          got == [("crane", "cx", "1.2"), ("heron", "hx", "1.0.0"), ("wren", "wx", "1.0.0+other")],
          got)
    st, ex = exposures()
    rows = {r["advisory_id"]: r for r in ex.get("exposures", [])}
    check("exposures echo scan spelling and ecosystem",
          set(rows) == {"Ah", "Ac", "Aw"}
          and rows["Ah"]["version"] == "1.0.0" and rows["Ac"]["version"] == "1.2"
          and rows["Aw"]["version"] == "1.0.0+other"
          and rows["Ac"]["ecosystem"] == "crane", rows)
    # newer in ecosystem order closes: heron 2.0 > 1.0; crane 2.0 > 1.2; wren 2.0.0-rc.1 > 1.0.0
    st, p = scan("d1", [("heron", "hx", "2.0"), ("crane", "cx", "2.0"),
                        ("wren", "wx", "2.0.0")], 0)
    st, ex = exposures()
    check("newer versions close exposures in ecosystem order",
          st == 200 and ex.get("exposures") == [], ex)


def section_spelling_plan_yank():
    reset()
    # plan upgrade uses stored release spelling (heron 2.0.0), scan spelling differs
    release("heron", "hlib", "1.0", 0)
    release("heron", "hlib", "2.0.0", 0)
    advisory("A1", "heron", "hlib", [{"introduced": "1.0", "fixed": "2.0.0"}], 50, 0, 0)
    scan("d1", [("heron", "hlib", "1.0.0")], 0)
    st, p = plan(0, 1)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    check("plan upgrade echoes stored release spelling and ecosystem",
          st == 201 and ups == [{"deployment_id": "d1", "ecosystem": "heron",
                                 "package": "hlib", "version": "2.0.0"}], (st, p))
    # yank by equivalent spelling returns stored spelling
    st, p = yank("heron", "hlib", "2.0", 0, k="yank-spell")
    check("yank equivalent spelling -> 200 with stored release spelling",
          st == 200 and p == {"yank": {"ecosystem": "heron", "package": "hlib",
                                        "version": "2.0.0", "day": 0}}, (st, p))
    st2, p2 = yank("heron", "hlib", "2.0", 0, k="yank-spell")
    check("yank idempotent replay identical", (st2, p2) == (st, p), (st2, p2))
    st, p = yank("heron", "hlib", "2.0.0", 0, k="yank-again")
    check("second yank any spelling -> 409 already_yanked",
          st == 409 and err(p, "already_yanked"), (st, p))
    # scan may report yanked release
    st, p = scan("d2", [("heron", "hlib", "2.0.0")], 0)
    check("scan may report yanked release -> 200", st == 200, (st, p))
    # crane equivalence duplicate
    reset()
    release("crane", "clib", "1.2", 0)
    for dup in ("1.2-0", "1.2-00", "0:1.2", "1.02"):
        st, p = release("crane", "clib", dup, 0)
        check(f"crane duplicate spelling {dup!r} -> 409 already_released",
              st == 409 and err(p, "already_released"), (st, p))
    st, p = release("crane", "clib", "1.2-1", 0)
    check("crane 1.2-1 distinct -> 201", st == 201, (st, p))
    release("wren", "wlib", "1.4.0+exp.7", 0)
    for dup in ("1.4.0", "1.4.0+other"):
        st, p = release("wren", "wlib", dup, 0)
        check(f"wren duplicate spelling {dup!r} -> 409", st == 409
              and err(p, "already_released"), (st, p))
    st, p = release("wren", "wlib", "1.4.0+exp.7-beta? ", 0)
    check("wren invalid variant -> 422", st == 422, (st, p))
    st, p = release("wren", "wlib", "1.4.0-rc.1", 0)
    check("wren prerelease distinct -> 201", st == 201, (st, p))


def section_yanks():
    reset()
    release("heron", "ylib", "1.0", 0)
    release("heron", "ylib", "2.0", 0)
    release("heron", "ylib", "3.0", 0)
    advisory("Ay", "heron", "ylib", [{"introduced": "1.0", "fixed": "3.0"}], 50, 0, 0)
    scan("d1", [("heron", "ylib", "1.0")], 0)
    # auth matrix
    st, p = call("POST", "/yanks", None, {"ecosystem": "heron", "package": "ylib",
                                          "version": "2.0", "day": 0}, key())
    check("yank no token -> 401", st == 401 and err(p, "unauthenticated"), (st, p))
    st, p = call("POST", "/yanks", "nope", {"package": "ylib", "version": "2.0", "day": 0},
                 key())
    check("yank unknown token -> 401", st == 401 and err(p, "unauthenticated"), (st, p))
    for tok, who in ((T1, "team"), (SCANNER, "scanner"), (OPS, "ops")):
        st, p = yank("heron", "ylib", "2.0", 0, token=tok)
        check(f"yank {who} -> 403", st == 403 and err(p, "forbidden"), (st, p))
    # validation
    for body, label in (
        ({"ecosystem": "heron", "package": "ylib", "version": "2.0"}, "missing day"),
        ({"ecosystem": "heron", "package": "ylib", "day": 0}, "missing version"),
        ({"ecosystem": "heron", "version": "2.0", "day": 0}, "missing package"),
        ({"ecosystem": "heron", "package": "ylib", "version": "2.0", "day": 0, "x": 1},
         "extra key"),
        ({"ecosystem": "npm", "package": "ylib", "version": "2.0", "day": 0}, "bad ecosystem"),
        ({"ecosystem": "heron", "package": "ylib", "version": "1.0-rc1", "day": 0},
         "invalid heron version"),
        ({"ecosystem": "heron", "package": "ylib", "version": "2.0", "day": -1},
         "negative day"),
        ({"ecosystem": "heron", "package": "ylib", "version": "2.0", "day": True},
         "bool day"),
    ):
        st, p = call("POST", "/yanks", FEED, body, key())
        check(f"yank {label} -> 422", st == 422 and err(p, "validation_failed"), (st, p))
    st, p = call("POST", "/yanks", FEED, {"ecosystem": "heron", "package": "ylib",
                                          "version": "2.0", "day": 0})
    check("yank missing Idempotency-Key -> 422", st == 422 and err(p, "validation_failed"),
          (st, p))
    st, p = call("POST", "/yanks", FEED, {"ecosystem": "heron", "package": "ylib",
                                          "version": "2.0", "day": 0}, "x" * 201)
    check("yank 201-char key -> 422", st == 422 and err(p, "validation_failed"), (st, p))
    # precedence
    st, p = call("POST", "/yanks", T1, {"package": "ylib", "version": "1.2", "day": 0}, None)
    check("yank wrong role wins over bad body/key -> 403", st == 403 and err(p, "forbidden"),
          (st, p))
    st, p = call("POST", "/yanks", "nope", {"package": "ylib", "version": "1.2", "day": 0},
                 None)
    check("yank bad token wins -> 401", st == 401, (st, p))
    st, p = call("POST", "/yanks", FEED, {"package": "ylib", "version": "1.2", "day": 0},
                 "prec-key-1")
    check("yank bad body wins over stale/before state -> 422", st == 422, (st, p))
    # state errors
    st, p = yank("heron", "ylib", "9.0", 0)
    check("yank unreleased version -> 409 unknown_release",
          st == 409 and err(p, "unknown_release"), (st, p))
    st, p = yank("heron", "nope", "1.0", 0)
    check("yank unknown package -> 409 unknown_release",
          st == 409 and err(p, "unknown_release"), (st, p))
    st, p = yank("crane", "ylib", "1.0", 0)
    check("yank wrong ecosystem -> 409 unknown_release",
          st == 409 and err(p, "unknown_release"), (st, p))
    # acceptance and refusal replay
    st, p = yank("heron", "ylib", "2.0", 0, k="yk-ok")
    check("yank heron 2.0 -> 200 stored spelling", st == 200
          and p == {"yank": {"ecosystem": "heron", "package": "ylib", "version": "2.0",
                             "day": 0}}, (st, p))
    st, p = yank("heron", "ylib", "2.0", 0, k="yk-refuse1")
    check("yank again -> 409 already_yanked refusal", st == 409
          and err(p, "already_yanked"), (st, p))
    st, p = yank("heron", "ylib", "2.0", 0, k="yk-refuse1")
    check("yank refusal replay identical", st == 409 and err(p, "already_yanked"), (st, p))
    st, p = yank("heron", "ylib", "9.0", 0, k="yk-refuse2")
    check("yank unknown_release refusal", st == 409 and err(p, "unknown_release"), (st, p))
    st, p = yank("heron", "ylib", "9.0", 0, k="yk-refuse2")
    check("yank unknown_release replay identical", st == 409 and err(p, "unknown_release"),
          (st, p))
    st, p = yank("heron", "ylib", "3.0", 0, k="yk-ok")
    check("yank key reuse different body -> 409 idempotency_key_reuse",
          st == 409 and err(p, "idempotency_key_reuse"), (st, p))
    st, p = call("POST", "/releases", FEED,
                 {"ecosystem": "heron", "package": "ylib", "version": "3.0", "day": 0}, "yk-ok")
    check("yank key reuse different path -> 409 idempotency_key_reuse",
          st == 409 and err(p, "idempotency_key_reuse"), (st, p))
    # high-water raised by yank; replay before stale
    st, _ = call("POST", "/releases", FEED,
                 {"ecosystem": "heron", "package": "ylib", "version": "4.0", "day": 10}, key())
    check("release day10 -> 201", st == 201, st)
    st, p = yank("heron", "ylib", "2.0", 0, k="yk-ok")
    check("yank replay before stale_time -> stored 200",
          st == 200 and p == {"yank": {"ecosystem": "heron", "package": "ylib",
                                       "version": "2.0", "day": 0}}, (st, p))
    st, p = yank("heron", "ylib", "3.0", 5, k="yk-stale")
    check("new yank stale day -> 409 stale_time", st == 409 and err(p, "stale_time"), (st, p))
    st, p = yank("heron", "ylib", "9.0", 5, k="yk-stale-state")
    check("stale day before unknown_release state -> 409 stale_time",
          st == 409 and err(p, "stale_time"), (st, p))
    # yanked versions excluded from plans (including rule 4)
    reset()
    release("heron", "p", "1.0", 0)
    release("heron", "p", "2.0", 0)
    release("heron", "p", "3.0", 0)
    advisory("Ap", "heron", "p", [{"introduced": "1.0", "fixed": "3.0"}], 50, 0, 0)
    scan("d1", [("heron", "p", "1.0")], 0)
    before = exposures()[1]
    st, p = yank("heron", "p", "2.0", 0, k="yank-p-2")
    check("yank p 2.0 -> 200", st == 200, (st, p))
    after = exposures()[1]
    check("yank does not change exposures", before == after, (before, after))
    st, p = plan(0, 1)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    check("plan skips yanked release and picks 3.0",
          st == 201 and ups == [{"deployment_id": "d1", "ecosystem": "heron",
                                 "package": "p", "version": "3.0"}], (st, p))
    reset()
    release("heron", "q", "1.0", 0)
    release("heron", "q", "2.0", 0)
    advisory("Aq", "heron", "q", [{"introduced": "1.0", "fixed": "3.0"}], 50, 0, 0)
    scan("d1", [("heron", "q", "1.0")], 0)
    st, p = yank("heron", "q", "2.0", 0)
    check("yank only closer -> 200", st == 200, (st, p))
    st, p = plan(0, 1)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    check("plan has no upgrade when only closer yanked (rule 4 satisfied)",
          st == 201 and ups == [], (st, p))
    st, p = scan("d2", [("heron", "q", "2.0")], 0)
    check("scan can still report yanked 2.0", st == 200, (st, p))
    st, ex = exposures(token=OPS, query="deployment_id=d2")
    check("yanked release still opens exposure on scan",
          st == 200 and len(ex["exposures"]) == 1 and ex["exposures"][0]["version"] == "2.0",
          (st, ex))


def section_freezes():
    reset()
    release("plain", "fp", "1.0.0", 0)
    release("plain", "fp", "2.0.0", 0)
    advisory("Af", "plain", "fp", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0, 0)
    for dep in ("d1", "d2", "d3", "d4"):
        scan(dep, [("plain", "fp", "1.0.0")], 0)
    before_sum = call("GET", "/summary", OPS)[1]
    before_exp = exposures()[1]
    # auth & validation
    st, p = call("POST", "/freezes", None, {"deployment_id": "d1", "from": 0, "until": 0,
                                            "day": 0}, key())
    check("freeze no token -> 401", st == 401 and err(p, "unauthenticated"), (st, p))
    for tok, who in ((FEED, "feed"), (SCANNER, "scanner")):
        st, p = freeze("d1", 0, 0, 0, token=tok)
        check(f"freeze {who} -> 403", st == 403 and err(p, "forbidden"), (st, p))
    for body, label in (
        ({"deployment_id": "d1", "from": 0, "until": 0, "day": 1}, "from < day"),
        ({"deployment_id": "d1", "from": 3, "until": 2, "day": 0}, "until < from"),
        ({"deployment_id": "d1", "from": -1, "until": 2, "day": 0}, "negative from"),
        ({"deployment_id": "d1", "from": True, "until": 2, "day": 0}, "bool from"),
        ({"deployment_id": "d1", "from": 0, "until": 2}, "missing day"),
        ({"deployment_id": "d1", "from": 0, "until": 2, "day": 0, "x": 1}, "extra key"),
        ({"from": 0, "until": 2, "day": 0}, "missing deployment"),
    ):
        st, p = call("POST", "/freezes", OPS, body, key())
        check(f"freeze invalid ({label}) -> 422", st == 422 and err(p, "validation_failed"),
              (st, p))
    st, p = call("POST", "/freezes", OPS, {"deployment_id": "d1", "from": 0, "until": 0,
                                           "day": 0})
    check("freeze missing Idempotency-Key -> 422", st == 422 and err(p, "validation_failed"),
          (st, p))
    st, p = call("POST", "/freezes", OPS, {"deployment_id": "d1", "from": 0, "until": 0,
                                           "day": 0}, "x" * 201)
    check("freeze 201-char key -> 422", st == 422 and err(p, "validation_failed"), (st, p))
    st, p = freeze("ghost", 0, 0, 0)
    check("freeze unknown deployment ops -> 404", st == 404 and err(p, "not_found"), (st, p))
    st, p = freeze("d2", 0, 0, 0, token=T1)
    check("freeze other team's deployment -> 404", st == 404 and err(p, "not_found"), (st, p))
    st, p = freeze("d1", 0, 0, 0, token=T1, k="frz-team")
    check("freeze own deployment by team -> 201",
          st == 201 and p == {"freeze": {"deployment_id": "d1", "from": 0, "until": 0,
                                         "day": 0}}, (st, p))
    st2, p2 = freeze("d1", 0, 0, 0, token=T1, k="frz-team")
    check("freeze idempotent replay identical", (st2, p2) == (st, p), (st2, p2))
    st, p = freeze("d1", 0, 0, 0, token=T1, k="frz-team")
    st, p = freeze("d2", 0, 0, 0, token=T1, k="frz-team")
    check("freeze key reuse different body -> 409 idempotency_key_reuse",
          st == 409 and err(p, "idempotency_key_reuse"), (st, p))
    st, p = call("POST", "/freezes", T1, {"deployment_id": "d1", "from": 1, "until": 0,
                                          "day": 0}, "frz-team")
    check("freeze key reuse on invalid body? body check first -> 422",
          st == 422 and err(p, "validation_failed"), (st, p))
    # error precedence
    st, p = freeze("d1", 0, 0, 0, token=FEED)
    check("freeze feed wrong role wins over state -> 403", st == 403, (st, p))
    st, p = freeze("d1", 5, 1, 0, token=OPS, k="frz-badbody")
    check("freeze bad body -> 422", st == 422, (st, p))
    # state refusal stored and replayed
    st, p = freeze("ghost", 0, 0, 0, k="frz-refuse404")
    st, p = freeze("ghost", 0, 0, 0, k="frz-refuse404")
    check("freeze 404 refusal replay identical", st == 404 and err(p, "not_found"), (st, p))
    # freeze does not change exposures/summary
    check("freeze does not change summary",
          call("GET", "/summary", OPS)[1] == before_sum,
          (before_sum, call("GET", "/summary", OPS)[1]))
    check("freeze does not change exposures", exposures()[1] == before_exp)
    # plan excludes frozen d1 on day 0; d2/d3/d4 upgraded (plain each own slot)
    st, p = plan(0, 10)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    deps = sorted(u["deployment_id"] for u in ups)
    check("plan day0 excludes frozen d1 and upgrades others",
          st == 201 and deps == ["d2", "d3", "d4"], (st, p))
    # day after until (day1) d1 eligible again
    st, p = plan(1, 10)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    check("plan day1 includes d1 again",
          st == 201 and sorted(u["deployment_id"] for u in ups) == ["d1", "d2", "d3", "d4"],
          (st, p))
    # inclusive range & multiple freezes union for d2
    st, p = freeze("d2", 2, 4, 1)
    check("freeze d2 day2..4 -> 201", st == 201 and p["freeze"]["from"] == 2
          and p["freeze"]["until"] == 4, (st, p))
    for day, expect_in in ((2, False), (3, False), (4, False), (5, True)):
        st, p = plan(day, 10)
        ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
        has = any(u["deployment_id"] == "d2" for u in ups)
        check(f"plan day{day} d2 included={expect_in}", st == 201 and has == expect_in,
              (st, ups))
    # multiple freezes union on d3
    st, _ = freeze("d3", 6, 7, 5)
    st, _ = freeze("d3", 8, 9, 5)
    for day, expect_in in ((6, False), (7, False), (8, False), (9, False), (10, True)):
        st, p = plan(day, 10)
        ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
        has = any(u["deployment_id"] == "d3" for u in ups)
        check(f"union freezes day{day} d3 included={expect_in}",
              st == 201 and has == expect_in, (st, ups))
    # stale precedence & replay before stale
    st, _ = call("POST", "/releases", FEED,
                 {"package": "fp", "version": "3.0.0", "day": 20}, key())
    check("release day20 -> 201", st == 201, st)
    st, p = freeze("d1", 0, 0, 0, token=T1, k="frz-team")
    check("freeze replay before stale_time -> stored 201",
          st == 201 and p == {"freeze": {"deployment_id": "d1", "from": 0, "until": 0,
                                         "day": 0}}, (st, p))
    st, p = freeze("d4", 5, 6, 4, k="frz-stale")
    check("new freeze stale day -> 409 stale_time", st == 409 and err(p, "stale_time"), (st, p))
    st, p = freeze("ghost", 20, 20, 1, k="frz-stale-ghost")
    check("freeze stale before unknown deployment -> 409 stale_time",
          st == 409 and err(p, "stale_time"), (st, p))
    # huge days freeze
    reset()
    release("plain", "hp", "1.0.0", 0)
    release("plain", "hp", "2.0.0", 0)
    advisory("Ahp", "plain", "hp", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0, 0)
    for dep in ("d1", "d2"):
        scan(dep, [("plain", "hp", "1.0.0")], 0)
    H = 10 ** 25
    st, p = freeze("d1", H, H + 2, H)
    check("huge-day freeze -> 201", st == 201 and p == {"freeze": {
        "deployment_id": "d1", "from": H, "until": H + 2, "day": H}}, (st, p))
    st, p = plan(H, 10)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    check("huge-day plan excludes frozen d1 day H",
          st == 201 and sorted(u["deployment_id"] for u in ups) == ["d2"], (st, p))
    st, p = plan(H + 3, 10)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    check("huge-day plan includes d1 day H+3",
          st == 201 and sorted(u["deployment_id"] for u in ups) == ["d1", "d2"], (st, p))


def section_grouped_slots():
    reset()
    # Grouped vs distinct versions on the same package:
    # releases 1.0, 1.4, 1.5, 2.0, 2.1.
    # AH1 ranges [1.0,1.3) U [2.0,None): d1..d3 running 1.0 exposed; 1.4/1.5 close AH1,
    #   2.0/2.1 are back inside the second range (do not close); 1.5 is also inside AH2.
    # AH2 range [1.5,2.1): d4 running 1.5 exposed; only 2.1 closes AH2 (and 2.1 opens AH1).
    release("heron", "libz", "1.0", 0)
    release("heron", "libz", "1.4", 0)
    release("heron", "libz", "1.5", 0)
    release("heron", "libz", "2.0", 0)
    release("heron", "libz", "2.1", 0)
    st, p = advisory("AH1", "heron", "libz",
                     [{"introduced": "1.0", "fixed": "1.3"},
                      {"introduced": "2.0", "fixed": None}], 50, 0, 0)
    check("AH1 multi-range advisory -> 201", st == 201, (st, p))
    st, p = advisory("AH2", "heron", "libz",
                     [{"introduced": "1.5", "fixed": "2.1"}], 90, 0, 0)
    check("AH2 advisory -> 201", st == 201, (st, p))
    scan("d1", [("heron", "libz", "1.0")], 0)
    scan("d2", [("heron", "libz", "1.0")], 0)
    scan("d3", [("heron", "libz", "1.0")], 0)
    scan("d4", [("heron", "libz", "1.5")], 0)
    st, p = plan(0, 3)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    by_dep = {u["deployment_id"]: u for u in ups}
    target123 = {u["version"] for d, u in by_dep.items() if d in ("d1", "d2", "d3")}
    check("grouped plan day0 contains all four deployments (rule 4 with slots=3)",
          st == 201 and set(by_dep) == {"d1", "d2", "d3", "d4"}, (st, p))
    check("d1..d3 share one target version closing AH1 (1.4)",
          len(target123) == 1 and list(target123)[0] == "1.4", (st, p))
    check("d4 upgrades to 2.1 (only closer for AH2)",
          by_dep.get("d4", {}).get("version") == "2.1"
          and by_dep.get("d4", {}).get("ecosystem") == "heron", (st, p))
    check("all upgrades carry deployment_id/ecosystem/package/version",
          all(set(u) == {"deployment_id", "ecosystem", "package", "version"} for u in ups),
          (st, p))
    distinct = {(u["ecosystem"], u["package"], u["version"]) for u in ups}
    check("slot count = 2 distinct non-plain versions", len(distinct) == 2, (st, p))
    # same version grouped takes one slot: simple case d1,d2,d3 only
    reset()
    release("heron", "g", "1.0", 0)
    release("heron", "g", "2.0", 0)
    advisory("Ag", "heron", "g", [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, 0)
    for dep in ("d1", "d2", "d3"):
        scan(dep, [("heron", "g", "1.0")], 0)
    st, p = plan(0, 1)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    check("three upgrades of heron g to 2.0 take one slot (slots=1)",
          st == 201 and len(ups) == 3
          and all(u["version"] == "2.0" and u["ecosystem"] == "heron" for u in ups),
          (st, p))
    # different ecosystems are separate package identities / separate slots
    reset()
    release("heron", "libz", "1.0", 0)
    release("heron", "libz", "2.0", 0)
    release("crane", "libz", "1.0", 0)
    release("crane", "libz", "2.0", 0)
    advisory("Ah", "heron", "libz", [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, 0)
    advisory("Ac", "crane", "libz", [{"introduced": "1.0", "fixed": "2.0"}], 80, 0, 0)
    scan("d1", [("heron", "libz", "1.0"), ("crane", "libz", "1.0")], 0)
    st, p1 = plan(0, 1)
    ups1 = p1.get("plan", {}).get("upgrades", []) if isinstance(p1, dict) else []
    check("same deployment two ecosystems to same version costs 2 slots -> slots=1 one upgrade",
          st == 201 and len(ups1) == 1, (st, p1))
    reset()
    release("heron", "libz", "1.0", 0)
    release("heron", "libz", "2.0", 0)
    release("crane", "libz", "1.0", 0)
    release("crane", "libz", "2.0", 0)
    advisory("Ah", "heron", "libz", [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, 0)
    advisory("Ac", "crane", "libz", [{"introduced": "1.0", "fixed": "2.0"}], 80, 0, 0)
    scan("d1", [("heron", "libz", "1.0"), ("crane", "libz", "1.0")], 0)
    st, p2 = plan(0, 2)
    ups2 = p2.get("plan", {}).get("upgrades", []) if isinstance(p2, dict) else []
    pairs = sorted((u["ecosystem"], u["package"]) for u in ups2)
    check("slots=2 upgrades both heron libz and crane libz on d1",
          st == 201 and pairs == [("crane", "libz"), ("heron", "libz")], (st, p2))
    # plain upgrades each take their own slot
    reset()
    release("plain", "pl", "1.0.0", 0)
    release("plain", "pl", "2.0.0", 0)
    advisory("Ap", "plain", "pl", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50, 0, 0)
    for dep in ("d1", "d2", "d3"):
        scan(dep, [("plain", "pl", "1.0.0")], 0)
    st, p = plan(0, 1)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    check("plain upgrades not grouped: slots=1 gives one upgrade", st == 201 and len(ups) == 1,
          (st, p))
    st, p = plan(1, 2)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    check("plain slots=2 gives two upgrades, rule 4 satisfied at slot cost 2",
          st == 201 and len(ups) == 2
          and all(u["ecosystem"] == "plain" and u["version"] == "2.0.0" for u in ups),
          (st, p))
    # rule 4 counts slots: two grouped targets cost 2 slots; slots=3 still must not skip
    reset()
    release("heron", "r4", "1.0", 0)
    release("heron", "r4", "2.0", 0)
    release("crane", "r4", "1.0", 0)
    release("crane", "r4", "2.0", 0)
    advisory("Arh", "heron", "r4", [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, 0)
    advisory("Arc", "crane", "r4", [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, 0)
    scan("d1", [("heron", "r4", "1.0")], 0)
    scan("d2", [("crane", "r4", "1.0")], 0)
    scan("d3", [("heron", "r4", "1.0")], 0)
    st, p = plan(0, 3)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    keys = sorted((u["deployment_id"], u["ecosystem"]) for u in ups)
    check("rule 4 with slots=3 covers all 3 exposures in 2 slots",
          st == 201 and keys == [("d1", "heron"), ("d2", "crane"), ("d3", "heron")],
          (st, p))
    # one upgrade per (deployment, ecosystem, package) when multiple advisories
    reset()
    release("heron", "m", "1.0", 0)
    release("heron", "m", "2.0", 0)
    release("heron", "m", "3.0", 0)
    advisory("Am1", "heron", "m", [{"introduced": "1.0", "fixed": "2.0"}], 50, 0, 0)
    advisory("Am2", "heron", "m", [{"introduced": "1.0", "fixed": "3.0"}], 80, 0, 0)
    scan("d1", [("heron", "m", "1.0")], 0)
    st, p = plan(0, 10)
    ups = p.get("plan", {}).get("upgrades", []) if isinstance(p, dict) else []
    check("one upgrade per (deployment, ecosystem, package)",
          st == 201 and len(ups) == 1 and ups[0]["deployment_id"] == "d1"
          and ups[0]["ecosystem"] == "heron" and ups[0]["package"] == "m"
          and ups[0]["version"] == "3.0", (st, p))


def section_yank_freeze_idempotency():
    # Cross-endpoint idempotency key reuse and precedence
    reset()
    release("plain", "x", "1.0.0", 0)
    st, p = yank("plain", "x", "1.0.0", 0, k="cross-1")
    check("yank plain x -> 200", st == 200 and p["yank"]["ecosystem"] == "plain", (st, p))
    st, p = call("POST", "/releases", FEED,
                 {"package": "x", "version": "1.0.0", "day": 0}, "cross-1")
    check("feed release reusing yank key -> 409 idempotency_key_reuse",
          st == 409 and err(p, "idempotency_key_reuse"), (st, p))
    st, p = freeze("d1", 0, 0, 0, k="ops-cross")
    check("ops freeze with key ops-cross -> 201", st == 201, (st, p))
    st, p = call("POST", "/plans", OPS, {"day": 0, "slots": 1}, "ops-cross")
    check("ops plan reusing freeze key -> 409 idempotency_key_reuse",
          st == 409 and err(p, "idempotency_key_reuse"), (st, p))
    st, p = freeze("d1", 0, 0, 0, k="cross-1")
    check("ops freeze with feed's key (caller-scoped) -> 201", st == 201, (st, p))


def main() -> int:
    for fn in (section_ecosystems, section_versions, section_spelling_plan_yank,
               section_yanks, section_freezes, section_grouped_slots,
               section_yank_freeze_idempotency):
        print(f"\n== {fn.__name__} ==")
        fn()
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} stage-2 checks passed")
    if failed:
        print("FAILED: " + "; ".join(failed))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
