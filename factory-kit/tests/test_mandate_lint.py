"""mandate-lint on temporary specs and mandates."""
import pathlib
import subprocess
import sys

KIT = pathlib.Path(__file__).resolve().parent.parent
TOOL = KIT / "factory" / "bin" / "mandate-lint"
sys.path.insert(0, str(KIT / "factory"))

from checks import mandate_lint  # noqa: E402

SPEC = """# Widget ledger

Expose `GET /widgets/{widget_id}/parts` and `POST /widgets`.
A missing widget returns 404 Not Found with code WIDGET_MISSING; a duplicate returns
409 Conflict. The field "serialTag" is required and the response carries widget_count.
Use the `/health` endpoint for readiness on the port in PORT.

```json
{"zorblex": "string", "status": "ok"}
```
"""

HEADER = "Harness: claude-code\nModel: some-model\nEffort: high\n"


def write(root: pathlib.Path, name: str, text: str) -> pathlib.Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def run(*args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True,
                          text=True, check=False)


def vocabulary(tmp_path) -> dict:
    spec = write(tmp_path, "spec-1.md", SPEC)
    terms: dict = {}
    mandate_lint.extract(spec, set(), terms)
    return {t.text: t.kind for t in terms.values()}


def test_extracts_task_vocabulary_and_skips_generic_words(tmp_path):
    found = vocabulary(tmp_path)
    assert found["/widgets"] == "URL path"
    assert found["WIDGET_MISSING"] == "UPPER_SNAKE code"
    assert found["widget_id"] == "snake_case identifier"
    assert found["widget_count"] == "snake_case identifier"
    assert found["serialTag"] == "camelCase identifier"
    assert found["zorblex"] == "JSON key"
    assert found["404 Not Found"] == "HTTP status"
    assert found["409 Conflict"] == "HTTP status"
    lowered = {k.lower() for k in found}
    for generic in ("/health", "status", "ok", "port", "string", "json"):
        assert generic not in lowered


def test_clean_mandates_pass(tmp_path):
    spec = write(tmp_path, "spec-1.md", SPEC)
    mandates = tmp_path / "mandates"
    write(mandates, "builder.md", HEADER + "Build the service in stage-N/. Keep /health fast.\n"
          "Return JSON and honour the PORT variable. Status ok.\n")
    proc = run("--mandates", mandates, "--spec", spec)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_leaks_reported_with_file_and_line(tmp_path):
    spec = write(tmp_path, "spec-1.md", SPEC)
    mandates = tmp_path / "mandates"
    path = write(mandates, "verifier.md", HEADER + "Generic text.\n"
                 "Check GET /widgets/7 and that 409   conflict appears.\n"
                 "Watch Widget_Count and the zorblex value.\n")
    proc = run("--mandates", mandates, "--spec", spec)
    assert proc.returncode == 1
    out = proc.stdout
    assert f"{path}:5: '/widgets' (URL path; spec-1.md:3)" in out
    assert f"{path}:5: '409 Conflict'" in out
    assert f"{path}:6: 'widget_count'" in out
    assert f"{path}:6: 'zorblex' (JSON key" in out


def test_header_lines_are_not_scanned_but_required(tmp_path):
    spec = write(tmp_path, "spec-1.md", SPEC)
    mandates = tmp_path / "mandates"
    write(mandates, "lead.md", "Harness: widget_id\nModel: x\nEffort: low\nPlain words.\n")
    assert run("--mandates", mandates, "--spec", spec).returncode == 0
    bad = write(mandates, "auditor.md", "Model: x\nHarness: y\nPlain words.\n")
    proc = run("--mandates", mandates, "--spec", spec)
    assert proc.returncode == 1
    assert f"{bad}:1: line 1 must be 'Harness: <value>'" in proc.stdout
    assert f"{bad}:2: line 2 must be 'Model: <value>'" in proc.stdout


def test_allow_list_and_usage_errors(tmp_path):
    spec = write(tmp_path, "spec-1.md", SPEC)
    mandates = tmp_path / "mandates"
    write(mandates, "builder.md", HEADER + "mention zorblex here\n")
    assert run("--mandates", mandates, "--spec", spec).returncode == 1
    assert run("--mandates", mandates, "--spec", spec, "--allow", "zorblex").returncode == 0
    assert run("--mandates", tmp_path / "absent", "--spec", spec).returncode == 3
    assert run("--mandates", mandates, "--spec", tmp_path / "absent.md").returncode == 3
    assert run("--mandates", mandates).returncode == 3


COMMON_SPEC = """# Stage
Each seat keeps its "own" copy; a job is 'done' or `failed`; the `Kind` field is set.
Retries are "throttled" and 'rebuilding' is allowed.
Call `POST /counter/increment`; a held counter returns COUNTER_LOCKED and the `lockOwner`.

```json
{"state": "open", "zorblex": 1, "lock-token": "x"}
```
"""


def extract_with_words(tmp_path, monkeypatch, words: str | None) -> dict:
    words_file = tmp_path / "words"
    if words is not None:
        words_file.write_text(words)
    monkeypatch.setattr(mandate_lint, "WORDS_FILE", words_file)
    mandate_lint.dictionary.cache_clear()
    try:
        spec = write(tmp_path, "spec.md", COMMON_SPEC)
        terms: dict = {}
        mandate_lint.extract(spec, set(), terms)
        return {t.text: t.kind for t in terms.values()}
    finally:
        mandate_lint.dictionary.cache_clear()


def test_common_english_words_are_not_task_vocabulary(tmp_path, monkeypatch):
    found = extract_with_words(tmp_path, monkeypatch,
                               "own\ndo\ndone\nfail\nkind\nthrottle\nrebuild\nstate\ncounter\n")
    for word in ("own", "done", "failed", "Kind", "throttled", "rebuilding", "state"):
        assert word not in found, word
    assert found["/counter/increment"] == "URL path"
    assert found["COUNTER_LOCKED"] == "UPPER_SNAKE code"
    assert found["lockOwner"] == "camelCase identifier"
    assert found["lock-token"] == "JSON key"
    assert found["zorblex"] == "JSON key"


def test_without_word_list_only_the_stoplist_applies(tmp_path, monkeypatch):
    found = extract_with_words(tmp_path, monkeypatch, None)
    assert found["failed"] == "quoted identifier"
    assert found["state"] == "JSON key"
    assert "done" in found


def test_planted_task_line_is_caught_and_exits_one(tmp_path):
    spec = write(tmp_path, "spec.md", COMMON_SPEC)
    mandates = tmp_path / "mandates"
    write(mandates, "builder.md", HEADER + "Own the work and report when done.\n")
    planted = write(mandates, "planted.md",
                    HEADER + "call /counter/increment and return COUNTER_LOCKED\n")
    proc = run("--mandates", mandates, "--spec", spec)
    assert proc.returncode == 1
    assert f"{planted}:4: '/counter/increment' (URL path" in proc.stdout
    assert f"{planted}:4: 'COUNTER_LOCKED' (UPPER_SNAKE code" in proc.stdout
