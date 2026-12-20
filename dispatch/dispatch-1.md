@lead You are the lead of this factory. Build every stage of the task below, in order, with the band. This message is the only human input for the whole run: do not ask me anything and do not wait for me; resolve everything inside the band and report blockers with evidence in your FINAL.

Task: Exposure (Starfield x BAND Dark Factory, all four stages)
Hub repository (every seat pushes here): /Users/Shared/dark-factory/runs/submit5/hub.git
Your clone: /Users/Shared/dark-factory/runs/submit5/seat/lead   Builder: /Users/Shared/dark-factory/runs/submit5/seat/builder   Verifier: /Users/Shared/dark-factory/runs/submit5/seat/verifier   Auditor: /Users/Shared/dark-factory/runs/submit5/seat/auditor
Operator checkout (do not use): /Users/Shared/dark-factory/runs/submit5/result

Stages (open each requirement file only when its stage opens; never read a later one early):
1. /Users/Shared/dark-factory/kits/starfield-buildathon-2026/challenges/exposure/spec/stage-1.md -> stage-1/
2. /Users/Shared/dark-factory/kits/starfield-buildathon-2026/challenges/exposure/spec/stage-2.md -> stage-2/
3. /Users/Shared/dark-factory/kits/starfield-buildathon-2026/challenges/exposure/spec/stage-3.md -> stage-3/
4. /Users/Shared/dark-factory/kits/starfield-buildathon-2026/challenges/exposure/spec/stage-4.md -> stage-4/
Stage N's simulator and quarter generator are challenges/exposure/test/world_N.py, and challenges/exposure/test/held.py turns a quarter's loss into a score; how they are used is in /Users/Shared/dark-factory/kits/starfield-buildathon-2026/docs/participant-guide.md, section "The Exposure score". They are stage material: open world_N.py only when stage N opens.

Each stage lives in its own folder stage-N/ with its own container build file, RUN.md and complete source. Stage N+1 starts as an unchanged copy of the accepted stage-N and extends it; accepted folders never change.

Shipped checks (a partial sample of the judges' tests; no seat reads their sources, the verifier and auditor run them): /Users/Shared/dark-factory/kits/starfield-buildathon-2026/challenges/exposure/test/stage_*/** and /Users/Shared/dark-factory/kits/starfield-buildathon-2026/challenges/exposure/test/conftest.py
Check command for stage N (run it in isolated mode for final verdicts): cd /Users/Shared/dark-factory/kits/starfield-buildathon-2026 && .venv/bin/python -m harness run --track exposure --repo {repo} --stage {stage} --mode isolated --out <a new folder under /Users/Shared/dark-factory/runs/submit5/checks/>
Service contract: everything the service must do is in the requirement files; it must build from its own folder and start in a container with no outbound network

Write plan/run.json from this message first, then open stage 1. Stop after the last stage is accepted or when no stage can progress, and post the run FINAL.
