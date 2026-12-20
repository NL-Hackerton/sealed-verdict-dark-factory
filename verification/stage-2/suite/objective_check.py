#!/usr/bin/env python3
"""Measure the stage-2 quarter-loss objective (spec stage-2, world_2) against a baseline."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

KIT_TEST = os.environ.get(
    "EXPOSURE_TEST_DIR",
    "/Users/Shared/dark-factory/kits/starfield-buildathon-2026/challenges/exposure/test")


def _load_world():
    if KIT_TEST not in sys.path:
        sys.path.insert(0, KIT_TEST)
    import world_2  # pylint: disable=import-outside-toplevel
    return world_2


def _play(world_2, base_url, quarter):
    service = world_2.Http(base_url)
    started = time.monotonic()
    try:
        played = world_2.World(quarter, service, 2)
        played.play()
        world_2.audit(played)
        return {"loss": played.result.loss, "ok": True,
                "seconds": round(time.monotonic() - started, 3), "calls": service.calls}
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return {"loss": None, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:500],
                "seconds": round(time.monotonic() - started, 3), "calls": service.calls}
    finally:
        try:
            service.close()
        except Exception:
            pass


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--baseline-url", required=True)
    parser.add_argument("--seeds", default="5001,5002,5003")
    parser.add_argument("--deployments", type=int, default=60)
    parser.add_argument("--teams", type=int, default=6)
    parser.add_argument("--packages", type=int, default=40)
    parser.add_argument("--advisories", type=int, default=160)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    world_2 = _load_world()
    seeds = [int(s.strip()) for s in args.seeds.split(",") if s.strip()]
    inputs = []
    cand_losses, base_losses = [], []
    all_ok = True
    for seed in seeds:
        quarter = world_2.make_quarter(
            seed, deployments=args.deployments, teams=args.teams,
            packages=args.packages, advisories=args.advisories, days=args.days)
        cand = _play(world_2, args.base_url, quarter)
        base = _play(world_2, args.baseline_url, quarter)
        if not cand["ok"] or not base["ok"]:
            all_ok = False
        inputs.append({
            "seed": str(seed), "value": cand["loss"], "baseline": base["loss"],
            "candidate_ok": cand["ok"], "baseline_ok": base["ok"],
            "candidate_error": cand.get("error"), "baseline_error": base.get("error"),
            "candidate_seconds": cand["seconds"], "baseline_seconds": base["seconds"],
        })
        if cand["ok"]:
            cand_losses.append(cand["loss"])
        if base["ok"]:
            base_losses.append(base["loss"])
        print(f"seed {seed}: candidate={cand['loss']} baseline={base['loss']} "
              f"ok={cand['ok']}/{base['ok']}", flush=True)
    mean_cand = sum(cand_losses) / len(cand_losses) if len(cand_losses) == len(seeds) else None
    mean_base = sum(base_losses) / len(base_losses) if len(base_losses) == len(seeds) else None
    better = bool(all_ok and mean_cand is not None and mean_base is not None
                  and mean_cand < mean_base)
    report = {
        "name": "stage2_mean_quarter_loss_vs_starting_policy",
        "baseline": mean_base,
        "inputs": inputs,
        "mean": mean_cand,
        "lower_is_better": True,
        "better": better,
        "seeds": seeds,
        "parameters": {"deployments": args.deployments, "teams": args.teams,
                       "packages": args.packages, "advisories": args.advisories,
                       "days": args.days},
    }
    text = json.dumps(report, indent=2)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return 0 if better else 1


if __name__ == "__main__":
    sys.exit(main())
