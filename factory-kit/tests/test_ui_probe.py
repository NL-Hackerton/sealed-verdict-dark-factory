"""ui-probe against a local page; skipped when Playwright or its Chromium is unavailable."""
import functools
import http.server
import json
import pathlib
import subprocess
import sys
import threading

import pytest

KIT = pathlib.Path(__file__).resolve().parent.parent
TOOL = KIT / "factory" / "bin" / "ui-probe"
sys.path.insert(0, str(KIT / "factory"))

from checks import ui_probe  # noqa: E402

CLEAN = """<!doctype html><html lang="en"><head><title>clean</title></head><body>
<main>
  <img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt="logo">
  <label for="name">Name</label><input id="name">
  <button id="go" type="button">Greet</button>
  <p id="out"></p>
</main>
<script>
document.getElementById('go').addEventListener('click', () => {
  document.getElementById('out').textContent = 'Hello ' + document.getElementById('name').value;
});
</script>
</body></html>"""

BROKEN = """<!doctype html><html lang="en"><head><title>broken</title>
<style>a:focus { outline: none; }</style></head><body>
  <img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">
  <input id="q" placeholder="search">
  <button type="button"></button>
  <a href="#x" id="plain">plain link</a>
  <img alt="remote" src="http://example.invalid/pixel.png">
<script>console.error('broken widget failed');</script>
</body></html>"""


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("site")
    (root / "clean.html").write_text(CLEAN)
    (root / "broken.html").write_text(BROKEN)
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Handler, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def chromium_unavailable() -> str | None:
    browsers = ui_probe.use_factory_browsers()     # same lookup as the tool; children inherit it
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return "Playwright is not installed"
    try:
        with sync_playwright() as playwright:
            playwright.chromium.launch(headless=True).close()
    except Exception as exc:  # noqa: BLE001 - any launch failure means no usable browser
        return (f"Chromium cannot be launched (PLAYWRIGHT_BROWSERS_PATH={browsers}): "
                f"{str(exc).splitlines()[0]}")
    return None


SKIP = chromium_unavailable()
needs_browser = pytest.mark.skipif(SKIP is not None, reason=SKIP or "")


def probe(base: str, scenarios: list, out: pathlib.Path) -> tuple[int, dict]:
    spec = out.parent / f"{out.name}-scenarios.json"
    spec.write_text(json.dumps(scenarios))
    proc = subprocess.run([sys.executable, str(TOOL), "--base", base, "--scenarios", str(spec),
                           "--out", str(out)], capture_output=True, text=True, timeout=300,
                          check=False)
    assert proc.returncode in (0, 1), proc.stdout + proc.stderr
    return proc.returncode, json.loads((out / "result.json").read_text())


@needs_browser
def test_clean_page_with_actions_passes(site, tmp_path):
    scenarios = [{"name": "greet", "path": "/clean.html",
                  "actions": [{"fill": "#name", "value": "Ada"}, {"click": "Greet"},
                              {"wait_for": "#out"}],
                  "expect": {"text_present": ["Hello Ada"], "no_console_errors": True}}]
    code, result = probe(site, scenarios, tmp_path / "out")
    assert result["failures"] == 0, result
    assert code == 0
    scenario = result["scenarios"][0]
    assert scenario["passed"] is True
    assert len(scenario["screenshots"]) == 3
    for shot in scenario["screenshots"]:
        assert (tmp_path / "out" / shot).stat().st_size > 0


@needs_browser
def test_broken_page_failures_are_detected(site, tmp_path):
    scenarios = [{"name": "broken", "path": "/broken.html",
                  "expect": {"text_present": ["never shown"]}}]
    code, result = probe(site, scenarios, tmp_path / "out")
    assert code == 1
    failures = result["scenarios"][0]["failures"]
    text = "\n".join(failures)
    assert result["failures"] == len(failures)
    assert "console error: broken widget failed" in text
    assert "accessibility: image without alt" in text
    assert "accessibility: form field without label: input#q" in text
    assert "accessibility: button without accessible name" in text
    assert "external request blocked" in text and "example.invalid" in text
    assert "keyboard focus not visible on a#plain" in text
    assert "expected text not present: 'never shown'" in text


@needs_browser
def test_missing_target_and_console_toggle(site, tmp_path):
    scenarios = [{"name": "missing", "path": "/broken.html", "timeout_ms": 500,
                  "actions": [{"click": "#does-not-exist"}],
                  "expect": {"no_console_errors": False}}]
    _, result = probe(site, scenarios, tmp_path / "out")
    text = "\n".join(result["scenarios"][0]["failures"])
    assert "no element matches '#does-not-exist'" in text
    assert "console error" not in text


def test_origin_and_scenario_loading(tmp_path):
    assert ui_probe.origin("http://Host:80/a") == ui_probe.origin("http://host/b")
    assert ui_probe.origin("ws://host/s") == ("http", "host", 80)
    assert ui_probe.origin("data:text/plain,x") is None
    assert ui_probe.page_url("http://h:1/app/", "/x") == "http://h:1/app/x"
    spec = tmp_path / "s.json"
    spec.write_text(json.dumps({"scenarios": [{"path": "/"}]}))
    assert ui_probe.load_scenarios(spec)[0]["name"] == "scenario-1"
    spec.write_text("{}")
    with pytest.raises(ValueError):
        ui_probe.load_scenarios(spec)


def test_bad_base_is_usage_error(tmp_path):
    spec = tmp_path / "s.json"
    spec.write_text("[]")
    proc = subprocess.run([sys.executable, str(TOOL), "--base", "not-a-url", "--scenarios",
                           str(spec), "--out", str(tmp_path / "o")], capture_output=True,
                          check=False)
    assert proc.returncode == 3
