# FACTORY.md — a four-seat dark factory with sealed verification on one open-weight model

This factory turns written, staged requirements into a running service with one human
message: the dispatch. Four seats in one Band Desktop room plan, build, verify and audit
the work. All four seats run the same open-weight model, DeepSeek V4.1 Flash, so the
independence of every verdict cannot come from a second model family; it comes from rules
that are enforced by tools, not only by instructions: the judging seats write their checks
from the requirement text before they may open the code, seal them by hash, and the builder
can neither read nor run them.

**Submitted run:** one dispatch, two of four stages accepted within 3 h 00 min (stage 1 after
2 h 08 min, stage 2 after another 52 min, by the room log), both folders passing the organizer's shipped
checks in isolated mode (stage 1: 8/8; stage 2: 8/8 regression and 12/12), one BLOCK per
stage that changed the code, four planted faults caught per stage, one human message, about
1.16 USD of model spend. The run stopped early in stage 3 when the paid provider account
ran out of balance (section 6).

## 1. Seats

| Seat | Harness | Model | Owns | Never does |
|---|---|---|---|---|
| `lead` | Claude Code | `deepseek-flash` (DeepSeek V4.1 Flash, DeepSeek API, effort high) | requirement map, work split, rulings, handoffs, acceptance gate, final report | write or fix product code |
| `builder` | OpenCode, then Claude Code | `opencode/deepseek-v4.1-flash-free` (OpenCode Zen), then `deepseek-flash` (DeepSeek API, effort high) | the open stage folder: source, container build, run instructions | judge its own work; read the sealed suite or shipped check sources |
| `verifier` | OpenCode, then Claude Code | as builder | sealed acceptance suite, isolated runs, planted faults, PASS/BLOCK | open the new stage's code before its suite is sealed; fix code |
| `auditor` | OpenCode, then Claude Code | as builder | requirement-gap audit, screen and error-state probes, maintainability review, PASS/BLOCK | fix code |

Every seat ran the same open-weight model (MIT) for the whole run. The three non-lead
seats started on OpenCode with OpenCode Zen's free tier and moved to Claude Code on the
paid DeepSeek API when the free tier's daily limit stopped them (section 6). Both
harnesses carry the same guard policy: a Claude Code `PreToolUse` hook and an OpenCode
`tool.execute.before` plugin. The factory was designed and rehearsed with writers and
judges on different model families (section 7); the submitted run used one model because
the other providers' accounts were unavailable on the run date. `setup/seats.json` switches
seats between providers without any change to mandates or tools.

Mandates are composed by `setup/build-mandates.py` from one role file per seat and a
shared `protocol.md` (message types, autonomy rules, repository discipline, evidence rules).
Nothing in a mandate names a task.

## 2. How a stage runs

1. **Dispatch.** The human posts one message to `@lead`: the requirement files, the hub
   repository, the check command. Nothing else is typed into the room.
2. **Map.** `lead` writes `plan/run.json` (it drives the guards) and turns the open stage's
   requirement text into a numbered acceptance map (`plan/stage-N/map.md`), each item quoted
   verbatim and marked when no shipped check observes it.
3. **Handoff.** One self-contained `HANDOFF` per seat carrying the complete requirement
   text, the map, owned paths and commands. Long handoffs go in numbered parts, each
   acknowledged.
4. **Three tracks in parallel.** `builder` builds and commits early. `verifier` writes a
   black-box suite from the text and the map only, dry-runs it against the previous stage
   and seals it (SHA-256 of every file). `auditor` writes the requirement-gap list and the
   screen scenarios.
5. **Candidate.** `builder` posts `CANDIDATE` with an exact commit.
6. **Verdicts.** `verifier` checks out that commit in its own clone, builds it in a
   container with no outbound network, runs the sealed suite, every earlier suite and the
   shipped checks in isolated mode, restarts the service abruptly, sends hostile input and
   plants at least three faults in a scratch copy to prove the suite catches them.
   `auditor` runs the screen probes and reviews the code. Each posts `PASS` or `BLOCK` with
   evidence files committed to the hub.
7. **Gate.** `lead` runs `accept-check`; only `ACCEPTABLE` lets it record the stage in
   `plan/ACCEPTED`, freeze the folder and open the next stage.

```mermaid
sequenceDiagram
    participant H as Human (one dispatch)
    participant L as lead
    participant B as builder
    participant V as verifier
    participant A as auditor
    participant G as hub (ownership hook)
    H->>L: dispatch: requirement files, hub, check command
    L->>G: plan/run.json, plan/stage-N/map.md
    L->>B: HANDOFF (full requirement text, map, owned paths)
    L->>V: HANDOFF
    L->>A: HANDOFF
    par build
        B->>G: stage-N/ commits
    and blind suite
        V->>G: verification/stage-N/suite + seal
        V-->>L: SEAL
    and gap audit
        A->>G: audit/stage-N/gaps.md, ui-scenarios.json
    end
    B->>V: CANDIDATE sha
    B->>A: CANDIDATE sha
    V->>G: verdicts/sha.json, faults.json
    V-->>B: BLOCK sha + repro (requirement id)
    B->>G: fix commits
    B->>V: CANDIDATE sha2
    V-->>L: PASS sha2
    A-->>L: PASS sha2 (review, ui probe)
    L->>G: accept-check ACCEPTABLE, plan/ACCEPTED
    L-->>H: FINAL stage N, open stage N+1
```


## 3. Rules enforced in code

| Mechanism | Where | What it refuses |
|---|---|---|
| `factory/guard` | Claude Code `PreToolUse` hook and OpenCode `tool.execute.before` plugin, one shared policy | reading a later stage's requirements; reading shipped check sources; the verifier opening the open stage's folder before its seal is on the hub; commands that print credentials; force pushes |
| `factory/ownership` | `pre-receive` hook on the hub | pushes touching paths the author seat does not own; any change to an accepted stage folder; changing a seal or a sealed file; non-fast-forward pushes; nested repositories and oversized files |
| `factory/bin/accept-check` | run by `lead` at the gate | no PASS on exactly this commit; seal missing, changed or newer than the verdict; fewer than three caught planted faults; regression stages not run; isolated run not claiming the stage; auditor review missing or not PASS; screen probe failures |
| `factory/bin/offline-check` | builder self-check, verifier, auditor | a service that does not build or does not answer its health check in a container with no outbound network |
| `factory/bin/ui-probe` | auditor | console and page errors, calls to outside origins, missing accessible names, invisible focus, at three viewport sizes |
| `factory/bin/heavy` | wraps builds, suites and browser runs | two heavy jobs at once on one machine |
| `factory/bin/mandate-lint` | before submission | any task vocabulary (paths, identifiers, error codes taken from the requirement files) inside a mandate |
| `factory/bin/room-scan`, `room-stats` | before submission | credential-shaped strings in the room export; work concentrated in one seat |

## 4. Isolation of the seats

Each seat runs through a wrapper (`setup/make-seat.sh`) with its own `HOME`, tool
configuration and git identity (`<seat>@factory.local`, which the ownership hook reads).
Provider keys are read at seat launch into that seat's process environment only; no key is
written to the seat's files. Seats therefore never load the operator's personal instruction
files, skills, plugins or memory, and the working tree lives outside the operator's home so
no parent directory contributes instructions. Seats cannot post as the human: the Band grant
`send_as_owner` is off for every seat.

## 5. Standing it up

Requirements: macOS or Linux, Band Desktop signed in, Docker, Python 3.12, git, `uv` or
`venv`, Claude Code (tested with 2.1.197), and a key for the model provider each seat uses
in `setup/seats.json`. OpenCode 1.x (tested with 1.19.6; the guard plugin uses the 1.x
plugin API) is needed only for seats configured with the `opencode` runtime.

A provider with `anthropic_base_url` points Claude Code seats at an Anthropic-compatible
gateway (the submitted run: `https://api.deepseek.com/anthropic`). Its key is read at seat
launch by `key_command` into that seat's process environment only and is never written to
disk. If the host cannot reach the provider directly, `https_proxy` names an HTTP CONNECT
relay; `ops/connect-relay.py` is one, run on a host that can reach the provider and reached
through an SSH forward (TLS stays end to end, the relay sees only encrypted bytes).

```sh
export FACTORY_HOME=/Users/Shared/dark-factory          # any path outside your home
sh factory-kit/setup/install-kit.sh                     # copy the kit to $FACTORY_HOME/kit
sh "$FACTORY_HOME/kit/setup/bootstrap.sh"               # shared venv, Playwright Chromium, 700 perms
# keys: providers with key_command read the key at seat launch (nothing on disk);
#   seats without a provider read ~/.config/dark-factory/anthropic-<seat>.key (mode 600)
sh "$FACTORY_HOME/kit/setup/new-run.sh" my-run "My run"  # hub, clones, four seats, room
"$FACTORY_HOME/venv/bin/python3" "$FACTORY_HOME/kit/setup/dispatch.py" \
  --run "$FACTORY_HOME/runs/my-run" \
  --template "$FACTORY_HOME/kit/dispatch/all-stages.md.tmpl" --vars my-vars.json
```

`setup/seats.json` holds every seat's harness, model, effort and description and the
OpenAI-compatible providers (base URL, key file name, models). Change a seat's model or
provider there; mandates and seat configurations are rebuilt from it on every new run.
Runs read tools and guards only from the installed copy in `$FACTORY_HOME/kit`, so editing
the source tree never changes a run in progress.

## 6. The submitted run

| Item | Measured |
|---|---|
| Dispatch | 2026-12-20 16:32:52 UTC, one message to `@lead` with all four stages |
| Stage 1 accepted | lead FINAL at 18:41:00 UTC (2 h 08 min), sha `7a1c759`; verifier sealed suite 64/64 effective (after withdrawing five faulty sealed checks in the open and replacing them, `verification/stage-1/added.json`), shipped checks 8/8 isolated, 4/4 planted faults caught; auditor probes 117/117 |
| Stage 2 accepted | lead FINAL at 19:32:38 UTC (2 h 59 min 46 s), sha `5b4a14d`; sealed suite 88/88 (after withdrawing and replacing six faulty sealed checks, `verification/stage-2/added.json`), shipped checks 8/8 and 12/12 isolated, 4/4 planted faults caught, 11 crafted import mutants rejected; auditor feature probes 298/298 |
| Bad work caught | stage 1: auditor BLOCK on `a8f7352` (an oversized `limit` and an unbounded day value crashed requests with 500); stage 2: auditor BLOCK on `26b64d2` (import accepted crafted documents whose recomputed checksum hid violated invariants). Each fixed by the builder and re-judged before acceptance |
| Objective | verifier's fresh seeds, mean loss: stage 1 1,119,369 vs 1,617,125 for the starting policy; stage 2 1,187,372 vs 1,566,670 |
| Stage 3 | opened with the stage 2 FINAL; the run stopped at 19:36 UTC when the DeepSeek API returned `402 Insufficient Balance` to every paid seat. `stage-3/` was a copy of the accepted stage 2 with no stage-3 work and is not part of this submission |
| Human input | one message (the dispatch); `room-stats`: 1 human text message, commit shares builder 34 %, auditor 28 %, lead 19 %, verifier 19 %, no flags |
| Model spend | DeepSeek API, actual charge about 1.16 USD (account balance before and after, off-peak rate); 2.42 USD at peak list prices (`ops/seat-cost.py`). `usage.json` covers the Claude Code sessions (986,622 output tokens of `deepseek-flash`). OpenCode Zen free tier, not in `usage.json`: builder 63 calls (410 k input, 44 k output tokens), verifier 101 calls (746 k, 103 k), auditor 57 calls (202 k, 27 k), no charge |

Operator actions during the run, none of them in the room: at 18:08–18:13 UTC the
operator moved builder, verifier and auditor from OpenCode to Claude Code on the paid
DeepSeek API after the OpenCode Zen free tier stopped answering them (`Free usage limit
reached` at 17:14 UTC). OpenCode does not post that error to the room, so the stuck
OpenCode processes were ended and the seats restarted on the new runtime with
`ops/swap-seat.sh`. Each seat resumed from the room and the hub; no message, hint or
approval was added. The room recording shows these minutes as Band Desktop's agent
settings screen.

## 7. How the factory got here (development runs before kickoff and on the run date)

Development runs are not judged; they are listed because every rule in sections 3 and 4 was
added after a run showed why it was needed.

| Run | Task | Result | What it changed |
|---|---|---|---|
| smoke | two seats, one file | handoff worked; both seats answered in the operator's personal tone, read from his global instruction files | isolated seat homes and a work tree outside the operator's home |
| iso-1..3 | isolation probe, four seats | auto-permission classifier unavailable on API keys; OpenCode ACP handshake timed out with a custom launcher | `bypassPermissions` behind the guard hook; `--spawn-arg acp`, explicit working directory; fresh seat memory per run |
| toy-r1 | prior-edition practice track, 4 stages, one dispatch | all 4 stages accepted unattended in 1 h 33 min (35, 20, 19, 19 min); organizer harness in isolated mode: every folder claims its stage at 100 %; auditor BLOCKed a candidate whose image missed a module, the builder fixed it, both judges passed the fix; commit shares 27/27/24/22 %; one human message; Claude seats about 7.4 USD at list prices, open-weight seats free | `heavy` time limit after a check ran a server in the foreground; full-handle mentions after short mentions were dropped; prompt messages and short turns after a 33-minute judging turn |
| dossier-r2 | prior-edition real task, stage 1 (40 requirements) | accepted after 1 h 58 min; verifier sealed 131 checks, passed the organizer's shipped stage-1 checks 122/122 in isolated mode, caught 4 planted faults, withdrew one wrong check after the seal and replaced it; auditor probes 42/42; Claude seats about 10.9 USD | fast dry-runs and a 30-minute seal target after the verifier spent 100 minutes debugging its suite against a hand-made fake; small visible builder steps; run-configuration validation, hub-enforced acceptance and builder blindness after a code review |
| Exposure, attempt 1 (12-15) | this task, all stages, one dispatch | the lead's first turn failed 41 s after the dispatch on a dropped provider connection, the runtime did not retry and no other seat woke; nothing was typed into the room | a new room and hub for the next attempt |
| Exposure, attempt 2 (12-15) | this task, all stages, one dispatch | stage 1 accepted after 33 min (one verifier BLOCK); in stage 2 the verifier and auditor hit the OpenCode Zen free-tier limit and the run made no further progress | seats moved to a paid provider |
| Exposure, Claude seats (12-15) | this task, all stages, one dispatch | stage 1 accepted after one BLOCK round; stopped in stage 2 when the Anthropic account ran out of credit | runs no longer depend on one provider account: providers are entries in `setup/seats.json` |
| Exposure, DeepSeek seats (12-20) | this task, all stages | stage 1 judged PASS twice, then stalled: an auditor on a free model addressed its PASS to the builder only, and the lead waited for a message that never came | the lead counts a committed verdict file on the hub as the verdict and polls the hub instead of ending its turn; PASS, BLOCK and CANDIDATE mention both lead and builder; no replies to messages that ask nothing |

## 8. Limits we know about

- OpenCode seats cannot post into the room from inside a turn; their messages leave when the
  turn ends. Mandates therefore ask every seat for short turns, and the hub carries their
  evidence (seal, verdicts, reviews) even when a message is late.
- OpenCode does not report a provider error (such as a free-tier limit) to the room; the
  seat simply goes quiet. `ops/watch-run.sh` watches the hub and the room for an hour of
  silence, and `ops/swap-seat.sh` moves a seat to another provider in place.
- All four seats depended on one provider account at the end of the run, and its balance
  decided how far the run got. Spreading seats over providers, as the development runs did,
  keeps the factory from stopping all at once.
- Band CLI 0.5 cannot change a seat's runtime transport; that step of a swap is done in
  Band Desktop's agent settings.
- In the submitted run the lead sent the second part of each builder handoff only after the
  builder acknowledged the first, and both times the second part arrived after the builder's
  first candidate; the builder had read the complete requirement file from its allowed path
  meanwhile. A handoff split into parts should be sent without waiting for each ACK.
- The operator's seat restarts in section 6 are outside the room but are human actions in
  the run; the rules make the dispatch the only human input, so they are reported here and
  in the presentation rather than left to the room log.
- The guard plugin targets the OpenCode 1.x plugin API; `make-seat.sh` refuses other major
  versions rather than run a judging seat without its guard.
