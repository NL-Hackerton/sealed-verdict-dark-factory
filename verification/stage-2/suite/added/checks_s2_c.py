"""Stage-2 acceptance checks R-47 .. R-49 (dashboard page, DOM contract, states)."""
from __future__ import annotations

import os
import re
import time

from common import (ALL_DAYS, FEED, Keys, OPS, SCANNER, TEAM_TOKENS, check, eco_advisory,
                    eco_release, eco_scan, eq, expect_status, fail, ok, reset_body, rng)

REQUIRED_TESTIDS = [
    "dashboard-token", "dashboard-open", "dashboard-refresh", "dashboard-error",
    "summary-day", "summary-open-exposures", "summary-overdue",
    "summary-exploited-open", "summary-risk", "exposures-ecosystem", "exposures",
]

JS_STATE = r"""
() => {
  const txt = el => el ? (el.textContent || '').replace(/\s+/g, ' ').trim() : null;
  const byId = id => document.querySelector('[data-testid="' + id + '"]');
  const visible = el => {
    if (!el) return false;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    if (el.closest('[hidden]')) return false;
    return el.getClientRects().length > 0;
  };
  const fleetVisible = [...document.querySelectorAll('[data-testid]')].filter(el => {
    const id = el.getAttribute('data-testid') || '';
    return (id.startsWith('summary-') || id.startsWith('exposure-')) && visible(el);
  }).length;
  const cont = byId('exposures');
  const children = cont ? [...cont.children].map(el => el.getAttribute('data-testid')) : null;
  const rows = {};
  if (children) {
    for (const id of children) {
      if (!id) continue;
      const row = byId(id);
      rows[id] = {
        package: txt(byId(id + '-package')),
        version: txt(byId(id + '-version')),
        due: txt(byId(id + '-due')),
        state: txt(byId(id + '-state')),
        rowText: txt(row),
        rowVisible: visible(row),
      };
    }
  }
  const summary = {};
  for (const f of ['day', 'open-exposures', 'overdue', 'exploited-open', 'risk'])
    summary[f] = txt(byId('summary-' + f));
  const err = byId('dashboard-error');
  const sel = byId('exposures-ecosystem');
  const tok = byId('dashboard-token');
  return {
    fleetVisible, children, rows, summary,
    errVisible: visible(err), errText: txt(err),
    selectTag: sel ? sel.tagName : null,
    selectValue: sel ? sel.value : null,
    selectOptions: sel ? [...sel.options].map(o => o.value) : null,
    tokenTag: tok ? tok.tagName : null,
    tokenType: tok ? (tok.getAttribute('type') || 'text') : null,
    tokenValue: tok ? tok.value : null,
    present: Object.fromEntries(
      ['dashboard-token','dashboard-open','dashboard-refresh','dashboard-error',
       'exposures-ecosystem','exposures'].map(id => [id, !!byId(id)])),
    summaryPresent: Object.fromEntries(
      ['summary-day','summary-open-exposures','summary-overdue',
       'summary-exploited-open','summary-risk'].map(id => [id, !!byId(id)])),
  };
}
"""


def _seed(c, n, exploit=True):
    deps = [{"deployment_id": f"d{i:03}", "team_id": "t1",
             "criticality": 2 + (i % 3), "windows": list(ALL_DAYS)}
            for i in range(1, n + 1)]
    reset_body(c, {"teams": [{"team_id": "t1", "token": TEAM_TOKENS["t1"]}],
                   "deployments": deps, "feed_token": FEED,
                   "scanner_token": SCANNER, "ops_token": OPS}, 204)
    k = Keys("dash")
    eco_release(c, k, "plain", "p", "1.0.0", 0)
    eco_release(c, k, "wren", "p", "1.0.0", 0)
    eco_release(c, k, "heron", "p", "1.0", 0)
    eco_release(c, k, "crane", "p", "1.0-1", 0)
    eco_advisory(c, k, "Aplain", "plain", "p", [rng("1.0.0", "2.0.0")], 50, 10, 0)
    eco_advisory(c, k, "Awren", "wren", "p", [rng("1.0.0", "2.0.0")], 95, 10, 0)
    eco_advisory(c, k, "Aheron", "heron", "p", [rng("1.0", "2.0")], 75, 10, 0)
    eco_advisory(c, k, "Acrane", "crane", "p", [rng("1.0-1", "2.0-1")], 30, 10, 0)
    pkgs = [("plain", "p", "1.0.0"), ("wren", "p", "1.0.0"),
            ("heron", "p", "1.0"), ("crane", "p", "1.0-1")]
    for i in range(1, n + 1):
        eco_scan(c, k, f"d{i:03}", 0, pkgs)
    team_token = TEAM_TOKENS["t1"]
    if exploit:
        r = c.post("/advisories/Awren/exploited", token=FEED, body={"day": 1}, key=k())
        expect_status(r, 200, "exploit Awren")
        team_token = "dash-t1-live"
        r = c.post("/tokens", token=OPS, body={"team_id": "t1", "token": team_token,
                                                "day": 100}, key=k())
        expect_status(r, 200, "advance to day 100")
    return {"team_token": team_token}


def _expected(c, ecosystem=None):
    params = {"limit": "50"}
    if ecosystem:
        params["ecosystem"] = ecosystem
    r = c.get("/exposures", token=OPS, params=params)
    expect_status(r, 200, "expected exposures")
    rows = r.body["exposures"]
    s = c.get("/summary", token=OPS)
    expect_status(s, 200, "expected summary")
    return s.body, rows


def _row_id(row):
    return f"exposure-{row['deployment_id']}/{row['advisory_id']}"


def _expected_state(row):
    if row["exploited"]:
        return "exploited"
    if row["overdue"]:
        return "overdue"
    return "open"


def _wait_for(predicate, timeout=6.0, what="dashboard state"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.1)
    fail(f"timed out waiting for {what}")


def _assert_fleet(page, c, ecosystem=None, what=""):
    expected_summary, rows = _expected(c, ecosystem)

    want_ids = [_row_id(row) for row in rows]

    def ready():
        st = page.evaluate(JS_STATE)
        if st["children"] != want_ids:
            return None
        if st["summary"]["day"] != str(expected_summary["day"]):
            return None
        if st["summary"]["risk"] != str(expected_summary["risk"]):
            return None
        if st["errVisible"]:
            return None
        return st

    st = _wait_for(ready, what=f"{what} fleet rows/summary")
    ok(not st["errVisible"], f"{what}: dashboard-error hidden after success")
    fields = {"day": "day", "open-exposures": "open_exposures", "overdue": "overdue",
              "exploited-open": "exploited_open", "risk": "risk"}
    for tid, key in fields.items():
        eq(st["summary"][tid], str(expected_summary[key]),
           f"{what}: summary-{tid} plain decimal integer")
    eq(st["children"], want_ids, f"{what}: exposure rows are first 50 in GET order")
    for row in rows:
        rid = _row_id(row)
        got = st["rows"].get(rid)
        ok(got is not None, f"{what}: row {rid} present")
        eq(got["package"], f"{row['ecosystem']} {row['package']}",
           f"{what}: {rid} package text")
        eq(got["version"], row["version"], f"{what}: {rid} version")
        eq(got["due"], str(row["fix_by"]), f"{what}: {rid} due plain decimal")
        eq(got["state"], _expected_state(row), f"{what}: {rid} state priority")
    return st


def _run_browser(env, fn):
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "/Users/Shared/dark-factory/ms-playwright")
    from playwright.sync_api import sync_playwright  # pylint: disable=import-outside-toplevel

    base = env["base_url"].rstrip("/")
    external = []
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context()
        page = context.new_page()
        page.set_default_timeout(5000)

        def on_console(msg):
            if msg.type == "error":
                text = msg.text
                if "favicon.ico" in text or "Failed to load resource" in text:
                    return
                errors.append(text)

        page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
        page.on("console", on_console)

        def route_handler(route, request):
            url = request.url
            if url.startswith(base) or url.startswith("data:") or url.startswith("blob:"):
                route.continue_()
            else:
                external.append(url)
                route.abort()

        page.route("**/*", route_handler)
        try:
            page.goto(base + "/dashboard", wait_until="load")
            fn(page, base)
        finally:
            context.close()
            browser.close()
    ok(not external, f"dashboard requested external hosts: {external[:5]}")
    ok(not errors, f"dashboard console/page errors: {errors[:5]}")


@check("R-47_dashboard_page_self_contained")
def _(c, env):
    c.close()
    r = c.get("/dashboard")
    expect_status(r, 200, "GET /dashboard without token")
    ctype = ""
    raw = r.raw.decode("utf-8", "replace")
    ok(bool(raw.strip()), "dashboard page is not empty")
    for m in re.finditer(r'(?:src|href)\s*=\s*["\']([^"\']+)["\']', raw, re.IGNORECASE):
        ref = m.group(1).strip()
        low = ref.lower()
        if low.startswith(("http://", "https://", "//")):
            fail(f"external reference in dashboard: {ref}")
    for m in re.finditer(r'url\(\s*["\']?([^)"\']+)', raw, re.IGNORECASE):
        ref = m.group(1).strip().lower()
        if ref.startswith(("http://", "https://", "//")):
            fail(f"external url() in dashboard: {ref}")
    if "<html" in raw.lower():
        ctype = "html"
    ok(ctype == "html" or "<body" in raw.lower() or "<script" in raw.lower(),
       f"dashboard response is not an HTML page: {raw[:120]!r}")
    r2 = c.get("/dashboard", token="not-a-real-token")
    expect_status(r2, 200, "dashboard ignores unrelated bearer token")


@check("R-48_dashboard_dom_fleet_filter_refresh_browser")
def _(c, env):
    _seed(c, 60)
    expected_summary, _rows = _expected(c)

    def body(page, base):
        st0 = page.evaluate(JS_STATE)
        for tid in ("dashboard-token", "dashboard-open", "dashboard-refresh",
                    "exposures-ecosystem", "exposures"):
            ok(st0["present"].get(tid), f"data-testid {tid} present")
        eq(st0["fleetVisible"], 0, "no fleet visible before open")
        eq(st0["tokenTag"], "INPUT", "dashboard-token is an input")
        page.fill('[data-testid="dashboard-token"]', OPS)
        page.click('[data-testid="dashboard-open"]')
        st = _assert_fleet(page, c, None, "all ecosystems")
        for tid in REQUIRED_TESTIDS:
            if tid.startswith("summary-"):
                ok(st["summaryPresent"].get(tid), f"data-testid {tid} present after open")
        eq(st["selectTag"], "SELECT", "exposures-ecosystem is a select")
        eq(len(st["selectOptions"]), 5, "five ecosystem options")
        eq(set(st["selectOptions"]), {"", "plain", "wren", "heron", "crane"},
           "ecosystem option values")
        eq(st["summary"]["risk"], str(expected_summary["risk"]), "summary risk")
        for eco in ("plain", "wren", "heron", "crane"):
            page.select_option('[data-testid="exposures-ecosystem"]', eco)
            _assert_fleet(page, c, eco, f"ecosystem {eco}")
        # refresh keeps token and ecosystem filter and picks up server changes
        page.select_option('[data-testid="exposures-ecosystem"]', "wren")
        _assert_fleet(page, c, "wren", "before refresh")
        r = c.post("/deployments/d001/scans", token=SCANNER, key="dash-refresh-scan", body={
            "day": 100, "packages": [{"ecosystem": "plain", "package": "p",
                                      "version": "1.0.0"}]})
        expect_status(r, 200, "scan d001 to change fleet")
        page.click('[data-testid="dashboard-refresh"]')
        st = _assert_fleet(page, c, "wren", "after refresh")
        eq(st["tokenValue"], OPS, "refresh keeps token in input")
        eq(st["selectValue"], "wren", "refresh keeps ecosystem filter")
        ok(st["rows"] and st["children"] and st["children"][0] != "exposure-d001/Awren",
           "refresh shows updated rows")

    _run_browser(env, body)


@check("R-49_dashboard_initial_error_states_browser")
def _(c, env):
    info = _seed(c, 3)
    expected_summary, _rows = _expected(c)

    def body(page, base):
        st = page.evaluate(JS_STATE)
        eq(st["fleetVisible"], 0, "no summary/exposure element visible initially")
        ok(not st["errVisible"], "dashboard-error absent or hidden initially")
        wrong_tokens = [info["team_token"], FEED, SCANNER, "unknown-token", ""]
        for bad in wrong_tokens:
            page.fill('[data-testid="dashboard-token"]', bad)
            page.click('[data-testid="dashboard-open"]')
            deadline = time.monotonic() + 4
            last = None
            while time.monotonic() < deadline:
                last = page.evaluate(JS_STATE)
                if last["errVisible"]:
                    break
                time.sleep(0.1)
            ok(last["errVisible"], f"dashboard-error visible for token {bad!r}")
            ok(last["errText"], "dashboard-error has a message")
            eq(last["fleetVisible"], 0, "no fleet visible with error")
        page.fill('[data-testid="dashboard-token"]', OPS)
        page.click('[data-testid="dashboard-open"]')
        st = _assert_fleet(page, c, None, "after error then ops open")
        for tid in REQUIRED_TESTIDS:
            if tid.startswith("summary-"):
                ok(st["summaryPresent"].get(tid), f"data-testid {tid} present")
        # refresh with wrong token shows error and hides fleet, keeping control values
        page.select_option('[data-testid="exposures-ecosystem"]', "wren")
        page.fill('[data-testid="dashboard-token"]', "wrong-after-open")
        page.click('[data-testid="dashboard-refresh"]')
        deadline = time.monotonic() + 4
        last = None
        while time.monotonic() < deadline:
            last = page.evaluate(JS_STATE)
            if last["errVisible"]:
                break
            time.sleep(0.1)
        ok(last["errVisible"], "dashboard-error visible after failed refresh")
        ok(last["errText"], "refresh error has message")
        eq(last["fleetVisible"], 0, "no fleet visible after failed refresh")
        eq(last["tokenValue"], "wrong-after-open", "failed refresh keeps token input")
        eq(last["selectValue"], "wren", "failed refresh keeps ecosystem filter")
        # restore ops token and open again; current filter is kept and fleet shows
        page.fill('[data-testid="dashboard-token"]', OPS)
        page.click('[data-testid="dashboard-open"]')
        st = _assert_fleet(page, c, "wren", "after restoring ops token")
        eq(st["selectValue"], "wren", "selected ecosystem kept after open")
        page.select_option('[data-testid="exposures-ecosystem"]', "")
        st = _assert_fleet(page, c, None, "after selecting every ecosystem")
        eq(st["summary"]["day"], str(expected_summary["day"]), "summary day")

    _run_browser(env, body)
