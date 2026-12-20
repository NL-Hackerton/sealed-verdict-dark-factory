"""Drive UI scenarios in headless Chromium and record what a reviewer would flag.

Scenarios file: a JSON list (or ``{"scenarios": [...]}``) of objects::

    {"name": "...", "path": "/relative/path",
     "actions": [{"click": "<selector or text>"},
                 {"fill": "<selector or text>", "value": "..."},
                 {"press": "<key>"} | {"press": "<selector or text>", "value": "<key>"},
                 {"wait_for": "<selector or text>"}],
     "expect": {"text_present": ["..."], "no_console_errors": true},
     "timeout_ms": 5000}

A target is tried as a Playwright selector first and as visible text second. Every scenario
runs once per viewport (390x844, 768x1024, 1440x900) with a full-page screenshot each. Failures
recorded: navigation errors and HTTP >= 400 on the page itself, failed actions, missing
expected text, console errors and uncaught page errors (unless ``no_console_errors`` is
false), failed requests, any request to an origin other than ``--base`` (blocked and counted:
the service must not call out), images without alt, form fields without labels, buttons
without an accessible name, and Tab focus that moves to an element with no visible indicator
(the last three checks run at the widest viewport).

Writes ``<out>/result.json``: ``{"base", "scenarios": [{"name", "passed", "failures",
"screenshots"}], "failures": N}`` where N is the total failure count and screenshot paths are
relative to ``--out``. Exit 0 when N is 0, 1 otherwise, 3 for usage or environment errors
(including Playwright or its Chromium build being unavailable).
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import time
import urllib.parse

from .cli import Parser, fail_usage

VIEWPORTS = [(390, 844), (768, 1024), (1440, 900)]
DEFAULT_TIMEOUT_MS = 5000
NAV_TIMEOUT_MS = 30000
MAX_TAB_STOPS = 25
INSTALL_HINT = ("install it with: python3 -m pip install playwright && "
                "python3 -m playwright install chromium (or set PLAYWRIGHT_BROWSERS_PATH)")
DEFAULT_FACTORY_HOME = "/Users/Shared/dark-factory"


def use_factory_browsers() -> str | None:
    """Point Playwright at the factory's shared browser directory.

    An explicit PLAYWRIGHT_BROWSERS_PATH wins. Otherwise ``$FACTORY_HOME/ms-playwright`` (default
    FACTORY_HOME /Users/Shared/dark-factory) is used when that directory exists, so seats with
    isolated HOMEs find the browsers installed once for the machine. Returns the path in effect.
    """
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return os.environ["PLAYWRIGHT_BROWSERS_PATH"]
    shared = pathlib.Path(os.environ.get("FACTORY_HOME") or DEFAULT_FACTORY_HOME) / "ms-playwright"
    if shared.is_dir():
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(shared)
        return str(shared)
    return None


A11Y_JS = r"""
() => {
  const visible = el => {
    if (el.closest('[aria-hidden="true"]')) return false;
    const s = getComputedStyle(el);
    if (s.visibility === 'hidden' || s.display === 'none') return false;
    return el.getClientRects().length > 0;
  };
  const text = el => (el.textContent || '').replace(/\s+/g, ' ').trim();
  const describe = el => {
    let d = el.tagName.toLowerCase();
    if (el.id) return d + '#' + el.id;
    const name = el.getAttribute('name');
    if (name) d += '[name="' + name + '"]';
    const cls = typeof el.className === 'string' ? el.className.trim() : '';
    if (cls) d += '.' + cls.split(/\s+/).join('.');
    const src = el.getAttribute('src');
    if (src) d += '[src="' + src.slice(0, 80) + '"]';
    return d;
  };
  const named = el => {
    if ((el.getAttribute('aria-label') || '').trim()) return true;
    if ((el.getAttribute('title') || '').trim()) return true;
    const ids = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
    return ids.some(id => { const t = document.getElementById(id); return t && text(t); });
  };
  const issues = [];
  for (const img of document.querySelectorAll('img')) {
    const role = img.getAttribute('role');
    if (img.hasAttribute('alt') || named(img) || role === 'presentation' || role === 'none') continue;
    if (visible(img)) issues.push('image without alt: ' + describe(img));
  }
  for (const el of document.querySelectorAll('input, select, textarea')) {
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(type) || !visible(el)) continue;
    if (named(el)) continue;
    if (el.labels && [...el.labels].some(l => text(l))) continue;
    issues.push('form field without label: ' + describe(el));
  }
  const buttons = 'button, [role="button"], input[type="button"], input[type="submit"], ' +
                  'input[type="reset"], input[type="image"]';
  for (const el of document.querySelectorAll(buttons)) {
    if (!visible(el) || named(el)) continue;
    let name = '';
    if (el.tagName === 'INPUT') {
      const type = el.type;
      if (type === 'image') name = el.getAttribute('alt') || '';
      else name = el.value || ((type === 'submit' || type === 'reset') ? type : '');
    } else {
      name = text(el);
      if (!name) name = [...el.querySelectorAll('img[alt]')].map(i => i.alt).join('').trim();
    }
    if (!name.trim()) issues.push('button without accessible name: ' + describe(el));
  }
  return issues;
}
"""

FOCUSABLE_JS = r"""
() => [...document.querySelectorAll(
  'a[href], button, input:not([type="hidden"]), select, textarea, summary, ' +
  '[tabindex]:not([tabindex="-1"]), [contenteditable="true"]')]
  .filter(el => !el.disabled && el.getClientRects().length > 0 &&
                getComputedStyle(el).visibility !== 'hidden').length
"""

FOCUS_JS = r"""
() => {
  const el = document.activeElement;
  if (!el || el === document.body || el === document.documentElement) return null;
  let d = el.tagName.toLowerCase();
  if (el.id) d += '#' + el.id;
  else {
    const label = (el.getAttribute('aria-label') || el.textContent || el.getAttribute('name') || '')
      .replace(/\s+/g, ' ').trim().slice(0, 40);
    if (label) d += ' "' + label + '"';
  }
  if (el.tagName === 'IFRAME') return {desc: d, visible: true};
  const s = getComputedStyle(el);
  const outline = s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0;
  const shadow = !!s.boxShadow && s.boxShadow !== 'none';
  if (outline || shadow) return {desc: d, visible: true};
  const snap = () => {
    const c = getComputedStyle(el);
    return [c.outlineStyle, c.outlineWidth, c.outlineColor, c.boxShadow, c.borderTopColor,
            c.borderBottomColor, c.borderTopWidth, c.borderBottomWidth, c.backgroundColor,
            c.color, c.textDecorationLine].join('|');
  };
  const focused = snap();
  el.blur();
  const blurred = snap();
  el.focus({focusVisible: true});
  return {desc: d, visible: focused !== blurred};
}
"""


class ActionError(Exception):
    """A scenario action could not be performed."""


def origin(url: str) -> tuple[str, str, int] | None:
    """(scheme, host, port) of an http(s)/ws(s) URL, else None (data:, blob:, about:)."""
    parts = urllib.parse.urlsplit(url)
    scheme = {"ws": "http", "wss": "https"}.get(parts.scheme, parts.scheme)
    if scheme not in ("http", "https") or not parts.hostname:
        return None
    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError:
        return None
    return scheme, parts.hostname.lower(), port


def page_url(base: str, path: str) -> str:
    if re.match(r"^[a-z][a-z0-9+.-]*://", path, re.IGNORECASE):
        return path
    return base.rstrip("/") + "/" + path.lstrip("/")


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-")[:60] or "scenario"


def load_scenarios(path: pathlib.Path) -> list[dict]:
    data = json.loads(path.read_text())
    if isinstance(data, dict):
        data = data.get("scenarios")
    if not isinstance(data, list) or not all(isinstance(s, dict) for s in data):
        raise ValueError("scenarios file must be a JSON list of objects")
    for index, scenario in enumerate(data):
        scenario.setdefault("name", f"scenario-{index + 1}")
        scenario.setdefault("path", "/")
        if not isinstance(scenario.get("actions", []), list):
            raise ValueError(f"scenario {scenario['name']!r}: actions must be a list")
        if not isinstance(scenario.get("expect", {}), dict):
            raise ValueError(f"scenario {scenario['name']!r}: expect must be an object")
    return data


class Failures:
    """Ordered, de-duplicated failure messages."""

    def __init__(self) -> None:
        self.items: dict[str, None] = {}

    def add(self, message: str) -> None:
        self.items.setdefault(message, None)

    def list(self) -> list[str]:
        return list(self.items)


class Probe:
    """Runs scenarios against one base URL with one browser."""

    def __init__(self, browser, base: str, out: pathlib.Path, pw_error, timeout_ms: int) -> None:
        self.browser = browser
        self.base = base
        self.base_origin = origin(base)
        self.out = out
        self.pw_error = pw_error
        self.timeout_ms = timeout_ms

    def external(self, url: str) -> bool:
        found = origin(url)
        return found is not None and found != self.base_origin

    def locate(self, page, target: str, timeout_ms: int):
        """First element matching ``target`` as a selector, else as visible text."""
        deadline = time.monotonic() + timeout_ms / 1000
        while True:
            for make in (lambda: page.locator(target), lambda: page.get_by_text(target)):
                try:
                    locator = make()
                    if locator.count() > 0:
                        return locator.first
                except self.pw_error:
                    continue
            if time.monotonic() >= deadline:
                raise ActionError(f"no element matches {target!r}")
            page.wait_for_timeout(100)

    def act(self, page, action: dict, timeout_ms: int) -> None:
        kinds = [k for k in ("click", "fill", "press", "wait_for") if k in action]
        if len(kinds) != 1:
            raise ActionError(f"action must have exactly one of click/fill/press/wait_for: {action}")
        kind = kinds[0]
        target = str(action[kind])
        try:
            if kind == "press" and "value" not in action:
                page.keyboard.press(target)
                return
            locator = self.locate(page, target, timeout_ms)
            if kind == "click":
                locator.click(timeout=timeout_ms)
            elif kind == "fill":
                locator.fill(str(action.get("value", "")), timeout=timeout_ms)
            elif kind == "press":
                locator.press(str(action["value"]), timeout=timeout_ms)
            else:
                locator.wait_for(state="visible", timeout=timeout_ms)
        except self.pw_error as exc:
            raise ActionError(f"{kind} {target!r} failed: {str(exc).splitlines()[0]}") from exc
        try:
            page.wait_for_load_state("load", timeout=timeout_ms)
        except self.pw_error:
            pass

    def run_viewport(self, scenario: dict, index: int, viewport: tuple[int, int],
                     failures: Failures, deep: bool) -> str:
        width, height = viewport
        tag = f"[{width}x{height}]"
        timeout_ms = int(scenario.get("timeout_ms") or self.timeout_ms)
        expect = scenario.get("expect") or {}
        check_console = expect.get("no_console_errors", True) is not False
        context = self.browser.new_context(viewport={"width": width, "height": height})

        def route(route_obj) -> None:
            url = route_obj.request.url
            if self.external(url):
                failures.add(f"external request blocked: {route_obj.request.method} {url}")
                route_obj.abort()
            else:
                route_obj.continue_()

        context.route("**/*", route)
        page = context.new_page()

        def on_console(message) -> None:
            if message.type != "error" or not check_console:
                return
            source = (message.location or {}).get("url", "")
            if message.text.startswith("Failed to load resource") and self.external(source):
                return   # the blocked external request is already recorded
            failures.add(f"console error: {message.text}")

        def on_page_error(error) -> None:
            if check_console:
                failures.add(f"page error: {getattr(error, 'message', None) or error}")

        def on_request_failed(request) -> None:
            if not self.external(request.url):
                failures.add(f"request failed: {request.method} {request.url} ({request.failure})")

        def on_websocket(socket) -> None:
            if self.external(socket.url):
                failures.add(f"external websocket: {socket.url}")

        page.on("console", on_console)
        page.on("pageerror", on_page_error)
        page.on("requestfailed", on_request_failed)
        page.on("websocket", on_websocket)
        shot = f"{index:02d}-{slug(scenario['name'])}-{width}x{height}.png"
        try:
            url = page_url(self.base, str(scenario["path"]))
            try:
                response = page.goto(url, wait_until="load", timeout=NAV_TIMEOUT_MS)
                if response is not None and response.status >= 400:
                    failures.add(f"{tag} GET {scenario['path']} -> HTTP {response.status}")
                try:
                    page.wait_for_load_state("networkidle", timeout=3000)
                except self.pw_error:
                    pass
                for number, action in enumerate(scenario.get("actions") or [], 1):
                    try:
                        self.act(page, action if isinstance(action, dict) else {}, timeout_ms)
                    except ActionError as exc:
                        failures.add(f"{tag} action {number}: {exc}")
                        break
                for text in expect.get("text_present") or []:
                    try:
                        page.wait_for_function(
                            "t => document.body && document.body.innerText.includes(t)",
                            arg=str(text), timeout=timeout_ms)
                    except self.pw_error:
                        failures.add(f"{tag} expected text not present: {text!r}")
            except self.pw_error as exc:
                failures.add(f"{tag} navigation to {scenario['path']} failed: "
                             f"{str(exc).splitlines()[0]}")
            page.screenshot(path=str(self.out / shot), full_page=True)
            if deep:
                for issue in page.evaluate(A11Y_JS):
                    failures.add(f"accessibility: {issue}")
                self.check_focus(page, failures)
            page.wait_for_timeout(200)   # let late console errors and request failures arrive
        finally:
            context.close()
        return shot

    def check_focus(self, page, failures: Failures) -> None:
        count = page.evaluate(FOCUSABLE_JS)
        if not count:
            return
        page.evaluate("() => document.activeElement && document.activeElement.blur()")
        seen: list[str] = []
        moved = False
        for _ in range(min(count, MAX_TAB_STOPS)):
            page.keyboard.press("Tab")
            state = page.evaluate(FOCUS_JS)
            if state is None:
                continue
            moved = True
            if seen and state["desc"] == seen[0]:
                break
            seen.append(state["desc"])
            if not state["visible"]:
                failures.add(f"keyboard focus not visible on {state['desc']}")
        if not moved:
            failures.add("Tab does not move keyboard focus to any element")

    def run(self, scenario: dict, index: int) -> dict:
        failures = Failures()
        shots = []
        for number, viewport in enumerate(VIEWPORTS):
            try:
                shots.append(self.run_viewport(scenario, index, viewport, failures,
                                               deep=number == len(VIEWPORTS) - 1))
            except self.pw_error as exc:
                failures.add(f"[{viewport[0]}x{viewport[1]}] browser error: "
                             f"{str(exc).splitlines()[0]}")
        found = failures.list()
        return {"name": scenario["name"], "passed": not found, "failures": found,
                "screenshots": shots}


def main(argv: list[str] | None = None) -> int:
    parser = Parser(prog="ui-probe",
                    description="Run UI scenarios in headless Chromium at three viewports and "
                                "record failures. Exit 0 no failures, 1 failures, 3 usage or "
                                "environment error.")
    parser.add_argument("--base", required=True, help="base URL of the running service")
    parser.add_argument("--scenarios", required=True, type=pathlib.Path,
                        help="JSON scenarios file")
    parser.add_argument("--out", required=True, type=pathlib.Path,
                        help="output directory for screenshots and result.json")
    parser.add_argument("--timeout-ms", type=int, default=DEFAULT_TIMEOUT_MS,
                        help=f"default action and expectation timeout (default {DEFAULT_TIMEOUT_MS})")
    args = parser.parse_args(argv)
    if origin(args.base) is None:
        return fail_usage(f"--base must be an http(s) URL: {args.base!r}")
    try:
        scenarios = load_scenarios(args.scenarios)
    except (OSError, ValueError) as exc:
        return fail_usage(f"cannot read scenarios: {exc}")
    use_factory_browsers()
    try:
        from playwright.sync_api import Error as PlaywrightError  # pylint: disable=import-outside-toplevel
        from playwright.sync_api import sync_playwright  # pylint: disable=import-outside-toplevel
    except ImportError:
        return fail_usage(f"Playwright is not installed; {INSTALL_HINT}")
    args.out.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True)
        except PlaywrightError as exc:
            return fail_usage(f"cannot launch Chromium ({str(exc).splitlines()[0]}); {INSTALL_HINT}")
        try:
            probe = Probe(browser, args.base, args.out, PlaywrightError, args.timeout_ms)
            for index, scenario in enumerate(scenarios, 1):
                result = probe.run(scenario, index)
                results.append(result)
                status = "PASS" if result["passed"] else f"FAIL ({len(result['failures'])})"
                print(f"ui-probe: {scenario['name']}: {status}")
                for failure in result["failures"]:
                    print(f"  - {failure}")
        finally:
            browser.close()
    total = sum(len(r["failures"]) for r in results)
    report = {"base": args.base, "scenarios": results, "failures": total}
    (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"ui-probe: {total} failure(s); result in {args.out / 'result.json'}")
    return 0 if total == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
