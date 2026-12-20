# Sealed Verdict

A four-seat dark factory on BAND: one seat writes the code, two others judge it against sealed, fault-tested checks and an independent audit, and the rules that keep them independent are enforced by tools.

This repository is the **Sealed Verdict** submission to the Dark Factory Hackathon
(Starfield Labs × BAND). It holds the run our factory made from a single dispatch, the
factory itself, and the room it worked in.

| | |
|---|---|
| Team | Sealed Verdict (one participant) |
| Track | Exposure, stages 1 and 2 accepted (`stage-1/` claims 1, `stage-2/` claims 2) |
| Read first | `FACTORY.md`, then `room.json` and the stage folders |

## How to read this repository

| Path | What it is |
|---|---|
| `FACTORY.md` | the factory: seats, protocol, rules enforced in code, isolation, costs, failures, how to stand it up |
| `mandates/` | one generic mandate per seat (`lead.md`, `builder.md`, `verifier.md`, `auditor.md`), each starting with its harness, model and effort |
| `factory/` | the factory's tools: guard, ownership hook, acceptance gate, offline and screen checks, room scans |
| `factory-kit/` | the whole factory kit to stand it up again: setup scripts and seat table, mandate sources, dispatch templates, operations tools, tests (see `FACTORY.md` section 5) |
| `room.json` | the Band room of the submitted run, downloaded unchanged from the Band console |
| `usage.json` | model tokens of the Claude Code seat sessions (`harness usage`); OpenCode sessions are reported in `FACTORY.md` |
| `dispatch/` | the one human message of the run, exactly as sent |
| `stage-N/` | the service each stage produced: `Dockerfile`, `RUN.md`, source. Each folder builds and runs on its own in a container with no outbound network |
| `plan/` | the lead's run plan, acceptance maps, rulings and accepted revisions |
| `verification/` | the verifier's sealed acceptance suites, verdicts and planted-fault records |
| `audit/` | the auditor's requirement-gap audits, screen probes and reviews |

Every commit under `stage-N/`, `plan/`, `verification/` and `audit/` was made by a seat
(`<seat>@factory.local`). Operator commits (`operator@factory.local`) add the factory, the
mandates, this README, `FACTORY.md`, `factory-kit/`, `room.json`, `usage.json` and `dispatch/`.
After the run the operator also updated the first lines of each mandate to the harness and
model the seat ran at the end (the role text is unchanged) and removed `stage-3/`, which the
band had only copied from stage 2 before the run stopped; its history stays in git.

## Results of the submitted run

| Stage | Accepted | Time from dispatch | Organizer's shipped checks (isolated) | BLOCK rounds | Planted faults caught |
|---|---|---|---|---|---|
| 1 | `7a1c759` | 2 h 08 min | stage 1: 8/8 | 1 (auditor: crashes on an oversized limit and day value) | 4/4 |
| 2 | `5b4a14d` | 3 h 00 min | stage 1: 8/8, stage 2: 12/12 | 1 (auditor: import accepted crafted documents) | 4/4 |
| 3 | not reached | - | - | - | - |

One human message in the room (the dispatch, `dispatch/dispatch-1.md`). Outside the room, the operator
restarted three seats on the paid provider after the free tier stopped them; no message, hint or approval
was added (`FACTORY.md` section 6). Stage 3 opened with the stage 2 FINAL; four
minutes later the paid model account ran out of balance and the run stopped, so this repository
holds `stage-1/` and `stage-2/` only. Model spend: about 1.16 USD on the DeepSeek API plus the
OpenCode Zen free tier. Measurements, the operator's infrastructure actions during the run and
the reasons behind each rule are in `FACTORY.md`.

## Run a stage

```sh
cd stage-N
docker build -t stage-N .
docker run --rm --network none -e PORT=8080 -p 8080:8080 stage-N
```

Each `stage-N/RUN.md` has the exact instructions for that stage.

## Reused open source, models and tools

| Name | Version | License | How it was used |
|---|---|---|---|
| BAND Desktop / Band CLI | 0.5.2 | BAND terms | seats, rooms, handoffs (required technology) |
| Claude Code | 2.1.335 | Anthropic terms | harness of the lead for the whole run and of the other seats after the free tier ran out |
| OpenCode | 1.19.6 | MIT | harness of builder, verifier and auditor until the free tier ran out |
| DeepSeek V4.1 Flash | `deepseek-flash` (DeepSeek API) and `opencode/deepseek-v4.1-flash-free` (OpenCode Zen) | MIT | model of all four seats (open weights) |
| Playwright for Python, pytest, httpx | pinned in the factory venv | Apache-2.0, MIT, BSD-3-Clause | screen probes and acceptance suites |
| Organizer harness | band-ai/starfield-buildathon-2026 kickoff release | Apache-2.0 | stage checks (not included in this repository) |

The factory's own tools under `factory/` and the mandates were written for this factory
before kickoff, as the rules allow ("your own earlier tools are fine"); the service code
under `stage-N/` was written by the seats during the submitted run.

## License

MIT, see `LICENSE`.
