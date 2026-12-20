# Factory kit contract

This document fixes the interfaces every factory component shares. It is generic: nothing
here names a task, an endpoint, a field or an error code. Task detail arrives only in the
dispatch message posted to the room.

## 1. Directories

```text
FACTORY_HOME=/Users/Shared/dark-factory        # outside any user home; no parent instruction files
$FACTORY_HOME/kit/                             # copy of factory-kit/ (tools, mandates, wrappers)
$FACTORY_HOME/seats/<seat>/home/               # isolated HOME per seat (git identity, tool configs)
$FACTORY_HOME/runs/<run-id>/hub.git            # bare hub repository every seat pushes to
$FACTORY_HOME/runs/<run-id>/result/            # operator checkout of the hub (submission repo)
$FACTORY_HOME/runs/<run-id>/seat/<seat>/       # each seat's own clone of the hub (its working dir)
$FACTORY_HOME/runs/<run-id>/input/             # dispatch material: specs, shipped checks (read-only)
$FACTORY_HOME/runs/<run-id>/checks/            # harness/offline/ui outputs (never committed)
```

Seats: `lead`, `builder`, `verifier`, `auditor`. Handles are `<owner>/<seat>`.

## 2. Result repository layout (hub `main`)

```text
README.md  FACTORY.md  mandates/<seat>.md  factory/   (operator-owned, committed before dispatch)
plan/run.json                       lead: run configuration (see §4)
plan/stage-N/map.md                 lead: numbered acceptance map (R-1, R-2, ...) from the spec
plan/stage-N/OWNERS                 lead: path globs -> seat, one per line "glob seat"
plan/ACCEPTED                       lead: lines "stage-N <sha>" appended at gate
stage-N/                            builder: complete service (Dockerfile, RUN.md, source)
verification/stage-N/suite/         verifier: acceptance tests written from spec + map
verification/stage-N/seal           verifier: sealed manifest (see §5)
verification/stage-N/verdicts/<sha>.json   verifier: verdict (see §6)
verification/stage-N/faults.json    verifier: planted-fault record (see §6)
audit/stage-N/gaps.md               auditor: requirements the shipped checks do not exercise
audit/stage-N/ui/<sha>.json         auditor: ui_probe result (see §7)
audit/stage-N/review/<sha>.md       auditor: review verdict PASS/BLOCK with findings
room.json                           operator: room download after the run
```

Default ownership (the lead may narrow, never widen, in `plan/stage-N/OWNERS`):

| Paths | Owner |
|---|---|
| `plan/**` | lead |
| `stage-*/**` | builder |
| `verification/**` | verifier |
| `audit/**` | auditor |
| `README.md`, `FACTORY.md`, `LICENSE`, `mandates/**`, `factory/**`, `room.json`, `room-*.json`, `dispatch/**`, `media/**` | operator (pushes rejected from seats) |

## 3. Message protocol (room)

Every message starts with one type word on its first line, then fields as `key: value`
lines, then free text. Types:

- `HANDOFF part i/n` — self-contained: goal, complete requirement text (verbatim), acceptance
  map revision, repository path, owned paths, commands to run, definition of done. Split at
  12,000 characters; the receiver replies `ACK part i/n` before the next part is sent.
- `ACK` — receipt; may carry questions to another seat (never to the human).
- `CANDIDATE` — `sha:` full commit id on hub main, `scope: partial|complete`, `items:` list.
- `PASS` / `BLOCK` — `sha:`, `stage:`, `evidence:` paths of verdict files; BLOCK adds
  `repro:` exact commands and observed vs expected.
- `RULING` — lead's decision on an ambiguity, quoting the requirement text it interprets.
- `SEAL` — verifier: `stage:`, `seal_sha256:`, `commit:`.
- `FINAL` — lead: stage outcome, accepted sha, evidence paths, blockers if any.

## 4. `plan/run.json`

```json
{
  "run_id": "string",
  "stages": [{"n": 1, "spec": "/abs/path/spec-1.md", "folder": "stage-1", "ui": false}],
  "open_stage": 1,
  "held_paths": ["/abs/path/to/held/or/shipped/test/sources/**"],
  "check_cmd": "command template with {stage} and {repo} placeholders, or null",
  "service": {"port_env": "PORT", "port": 8080, "health": "relative health path or null"}
}
```

`open_stage` is advanced only by the lead after `plan/ACCEPTED` has the previous stage. `ui` is set by the lead when a stage that describes screens opens. The hub rejects a `plan/run.json` that is not valid (held paths must be a list of absolute paths, specs existing files without wildcards, folders `stage-N`).

## 5. Seal

`verification/stage-N/seal` is JSON: `{"stage": N, "files": [{"path": "...", "sha256": "..."}],
"sealed_at": "ISO-8601"}`. Its own SHA-256 is announced in the `SEAL` message. Once pushed, the
seal and every file it lists may not change (ownership hook). Corrections go to new files under
`verification/stage-N/suite/added/` with a `withdrawn` list in `verification/stage-N/added.json`.

## 6. Verdicts and faults

`verification/stage-N/verdicts/<sha>.json`:

```json
{"sha": "...", "stage": N, "verdict": "PASS|BLOCK", "suite_seal_sha256": "...",
 "isolated": true, "regression_stages": [1, 2], "checks": {"passed": 0, "failed": 0},
 "harness": {"claimed_stage": N, "report": "relative path or null"},
 "objective": {"name": "...", "baseline": 0.0, "inputs": [{"seed": "...", "value": 0.0, "baseline": 0.0}], "mean": 0.0, "lower_is_better": true} or null,
 "findings": [{"id": "F-1", "requirement": "R-3", "repro": "...", "observed": "...", "expected": "..."}]}
```

`verification/stage-N/faults.json`: `[{"id": "M-1", "description": "...", "caught_by": ["check id"], "sha": "..."}]`,
at least 3 entries before the first PASS on a complete candidate.

## 7. Tools (`factory/`)

| Tool | Invocation | Exit codes |
|---|---|---|
| `guard` | Claude Code PreToolUse hook (`factory/guard/claude_hook.py`), OpenCode plugin (`factory/guard/opencode-guard.js`); both read `plan/run.json`, the seat name from `FACTORY_SEAT`, and `$FACTORY_HOME/runs/<run>/` | hook protocol |
| `ownership` | hub `pre-receive` hook (`factory/ownership/pre_receive.py`) | 0 accept, 1 reject with reason |
| `offline_check` | `factory/bin/offline-check <stage-folder> [--port N] [--health PATH] [--timeout S] [--keep]`, `--stop <id>` | 0 healthy in no-network container, 1 build fail, 2 start/health fail, 3 usage or environment error |
| `ui_probe` | `factory/bin/ui-probe --base URL --scenarios FILE --out DIR` | 0 no failures, 1 failures |
| `accept_check` | `factory/bin/accept-check --repo PATH --stage N --sha SHA` | 0 ACCEPTABLE, 1 refused with reasons |
| `mandate_lint` | `factory/bin/mandate-lint --mandates DIR --spec FILE...` | 0 clean, 1 task vocabulary found |
| `room_scan` | `factory/bin/room-scan PATH... [--secrets-dir DIR] [--redact OUT]` (directories are walked) | 0 clean, 1 credential-like strings or known secrets |
| `room_stats` | `factory/bin/room-stats --room FILE --repo PATH` | 0, prints distribution |

All tools are Python 3.12 standard library unless noted (ui_probe uses Playwright when present).
