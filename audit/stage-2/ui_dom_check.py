#!/usr/bin/env python3
"""Strict DOM verification of the stage-2 dashboard contract (R-47..R-49).

usage: ui_dom_check.py URL

Runs headless Chromium against a service prepared by ui_fixture.py. Complements
factory/bin/ui-probe (which writes the committed ui/<sha>.json) with checks ui-probe
cannot express: visibility absence before open, wrong-token error with zero fleet fields,
exact data-testid attributes/order, select option values, row package/version/due/state
priority, live ecosystem filtering, refresh keeping token/filter, and no external requests.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "/Users/Shared/dark-factory/ms-playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
OPS = "ui-ops-token"
RESULTS: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else " :: " + str(detail)[:260]))


def api(method, path, token=OPS, body=None, idem=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if idem:
        req.add_header("Idempotency-Key", idem)
    try:
        with OPENER.open(req, timeout=10) as resp:
            text = resp.read().decode()
            status = resp.status
    except urllib.error.HTTPError as exc:
        text = exc.read().decode()
        status = exc.code
    return status, json.loads(text) if text else None


VISIBLE_FLEET_JS = """
() => [...document.querySelectorAll('[data-testid]')]
  .filter(el => /^(summary-|exposure-)/.test(el.getAttribute('data-testid')))
  .filter(el => {
    if (el.closest('[aria-hidden="true"]')) return false;
    const s = getComputedStyle(el);
    if (s.visibility === 'hidden' || s.display === 'none') return false;
    return el.getClientRects().length > 0;
  })
  .map(el => el.getAttribute('data-testid'))
"""

ERROR_STATE_JS = """
() => {
  const el = document.querySelector('[data-testid="dashboard-error"]');
  if (!el) return {present: false, visible: false, text: ''};
  const s = getComputedStyle(el);
  const visible = s.visibility !== 'hidden' && s.display !== 'none'
    && el.getClientRects().length > 0;
  return {present: true, visible, text: (el.textContent || '').trim()};
}
"""


def visible_fleet(page):
    return page.evaluate(VISIBLE_FLEET_JS)


def error_state(page):
    return page.evaluate(ERROR_STATE_JS)


def open_token(page, token):
    page.fill('[data-testid="dashboard-token"]', token)
    page.click('[data-testid="dashboard-open"]')
    page.wait_for_timeout(400)


def expected_rows(ecosystem=""):
    query = "limit=50" + (f"&ecosystem={ecosystem}" if ecosystem else "")
    st, body = api("GET", f"/exposures?{query}")
    assert st == 200, (st, body)
    out = []
    for row in body["exposures"]:
        state = "exploited" if row["exploited"] else ("overdue" if row["overdue"] else "open")
        out.append({
            "id": f"exposure-{row['deployment_id']}/{row['advisory_id']}",
            "package": f"{row['ecosystem']} {row['package']}",
            "version": row["version"],
            "due": str(row["fix_by"]),
            "state": state,
        })
    return out


def dom_rows(page):
    return page.evaluate("""
() => {
  const box = document.querySelector('[data-testid="exposures"]');
  if (!box) return null;
  return [...box.children].map(row => {
    const id = row.getAttribute('data-testid') || '';
    const get = suffix => {
      const el = document.querySelector(`[data-testid="${id}${suffix}"]`);
      return el ? (el.textContent || '').trim() : null;
    };
    return {id, package: get('-package'), version: get('-version'),
            due: get('-due'), state: get('-state')};
  });
}
""")


def main() -> int:
    external: list[str] = []
    console_success_errors: list[str] = []
    page_errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for viewport in ({"width": 390, "height": 844}, {"width": 1440, "height": 900}):
            tag = f"[{viewport['width']}]"
            context = browser.new_context(viewport=viewport)
            page = context.new_page()

            def on_request(req, _tag=tag):
                from urllib.parse import urlsplit
                base = urlsplit(BASE)
                url = urlsplit(req.url)
                if (url.scheme, url.hostname, url.port) != (base.scheme, base.hostname, base.port):
                    external.append(f"{_tag} {req.method} {req.url}")

            def on_pageerror(err):
                page_errors.append(f"{tag} {err}")

            def on_console(msg):
                if msg.type == "error":
                    console_success_errors.append(f"{tag} {msg.text}")

            page.on("request", on_request)
            page.on("pageerror", on_pageerror)
            page.on("console", on_console)
            resp = page.goto(BASE + "/dashboard", wait_until="load", timeout=30000)
            check(f"{tag} GET /dashboard 200 without auth", resp is not None and resp.status == 200)
            page.wait_for_timeout(300)
            check(f"{tag} initially no summary/exposure visible", visible_fleet(page) == [],
                  visible_fleet(page))
            check(f"{tag} initially dashboard-error absent/hidden",
                  not error_state(page)["visible"], error_state(page))
            # select options exactly five values
            opts = page.evaluate("""
() => { const s = document.querySelector('[data-testid="exposures-ecosystem"]');
  return s ? [...s.options].map(o => o.value) : null; }
""")
            check(f"{tag} ecosystem select options exact",
                  opts == ["", "plain", "wren", "heron", "crane"], opts)
            # wrong tokens hide all fleet fields and show error
            for bad in ("", "nope", "ui-team-token", "ui-feed-token", "ui-scanner-token",
                        "UI-OPS-TOKEN"):
                open_token(page, bad)
                err = error_state(page)
                check(f"{tag} wrong token {bad!r} -> error visible with text",
                      err["present"] and err["visible"] and len(err["text"]) > 0, err)
                check(f"{tag} wrong token {bad!r} -> no fleet visible",
                      visible_fleet(page) == [], visible_fleet(page))
            # correct ops token
            console_success_errors.clear()
            open_token(page, OPS)
            page.wait_for_selector('[data-testid="summary-risk"]', timeout=5000)
            err = error_state(page)
            check(f"{tag} ops token hides error", not err["visible"], err)
            st, summary = api("GET", "/summary")
            summary_dom = page.evaluate("""
() => Object.fromEntries(['day','open-exposures','overdue','exploited-open','risk']
  .map(k => [k, (document.querySelector(`[data-testid="summary-${k}"]`) || {}).textContent]))
""")
            want_summary = {"day": str(summary["day"]),
                            "open-exposures": str(summary["open_exposures"]),
                            "overdue": str(summary["overdue"]),
                            "exploited-open": str(summary["exploited_open"]),
                            "risk": str(summary["risk"])}
            check(f"{tag} summary fields match GET /summary as plain integers",
                  {k: (v or "").strip() for k, v in summary_dom.items()} == want_summary,
                  (summary_dom, want_summary))
            want = expected_rows("")
            rows = dom_rows(page)
            check(f"{tag} 50 rows in GET /exposures order with exact row fields",
                  rows == want and len(rows) == 50,
                  (len(rows or []), (rows or [])[:2], want[:2]))
            check(f"{tag} row d001/Ac package/version/due/state",
                  any(r == {"id": "exposure-d001/Ac", "package": "crane clib",
                            "version": "1.0", "due": "30", "state": "overdue"}
                      for r in (rows or [])),
                  (rows or [])[:3])
            check(f"{tag} row d001/Ah exploited beats overdue priority",
                  any(r == {"id": "exposure-d001/Ah", "package": "heron hlib",
                            "version": "1.0", "due": "7", "state": "exploited"}
                      for r in (rows or [])),
                  (rows or [])[:4])
            check(f"{tag} 51st row not rendered",
                  page.locator('[data-testid="exposure-d031/Aw"]').count() == 0)
            # ecosystem filtering without manual refresh
            for eco in ("heron", "crane", "wren", "plain", ""):
                page.select_option('[data-testid="exposures-ecosystem"]', eco)
                page.wait_for_timeout(400)
                rows = dom_rows(page)
                want = expected_rows(eco)
                check(f"{tag} ecosystem {eco!r} updates rows to GET /exposures order",
                      rows == want, (len(rows or []), len(want), (rows or [])[:1], want[:1]))
            # refresh keeps token and current filter, picks up server change
            page.select_option('[data-testid="exposures-ecosystem"]', "wren")
            page.wait_for_timeout(400)
            st, _ = api("POST", "/releases", "ui-feed-token",
                        {"ecosystem": "plain", "package": "dummy",
                         "version": f"1.0.{viewport['width']}", "day": 101}, f"dom-day-101-{viewport['width']}")
            check(f"{tag} server mutation day 101 ok", st == 201, st)
            page.fill('[data-testid="dashboard-token"]', OPS)
            page.click('[data-testid="dashboard-refresh"]')
            page.wait_for_timeout(500)
            day_dom = page.locator('[data-testid="summary-day"]').inner_text().strip()
            check(f"{tag} refresh picks up server day 101", day_dom == "101", day_dom)
            check(f"{tag} refresh keeps token value",
                  page.input_value('[data-testid="dashboard-token"]') == OPS)
            check(f"{tag} refresh keeps ecosystem selection",
                  page.input_value('[data-testid="exposures-ecosystem"]') == "wren",
                  page.input_value('[data-testid="exposures-ecosystem"]'))
            rows = dom_rows(page)
            check(f"{tag} refresh keeps wren rows",
                  rows == expected_rows("wren") and len(rows) == 20, len(rows or []))
            # wrong token on refresh hides fleet again
            page.fill('[data-testid="dashboard-token"]', "bad-refresh")
            page.click('[data-testid="dashboard-refresh"]')
            page.wait_for_timeout(500)
            err = error_state(page)
            check(f"{tag} wrong token refresh -> error visible, fleet hidden",
                  err["visible"] and visible_fleet(page) == [], (err, visible_fleet(page)))
            # restore ops token and check fleet returns
            page.fill('[data-testid="dashboard-token"]', OPS)
            page.click('[data-testid="dashboard-open"]')
            page.wait_for_timeout(400)
            check(f"{tag} re-open with ops token restores fleet",
                  len(visible_fleet(page)) > 0 and not error_state(page)["visible"],
                  (len(visible_fleet(page)), error_state(page)))
            context.close()
        browser.close()
    check("no request to any external host", not external, external[:5])
    check("no uncaught page errors", not page_errors, page_errors[:5])
    check("no console errors during successful ops flows",
          not console_success_errors, console_success_errors[:5])
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} DOM checks passed")
    if failed:
        print("FAILED: " + "; ".join(failed))
    out = pathlib.Path("/tmp/ui-dom-check.json")
    out.write_text(json.dumps({"checks": len(RESULTS), "failed": failed}, indent=1))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
