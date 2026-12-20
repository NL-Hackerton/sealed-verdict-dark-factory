#!/usr/bin/env python3
"""Objective probe (R-31): candidate loss vs the §14 starting policy on fresh seeds.

The baseline is simulated directly from `world_1`'s arithmetic (no HTTP) using the
starting policy quoted in §14. The candidate is played through `world_1.World` over
HTTP and audited. A quarter where the candidate breaks a rule scores nothing.

usage: objective_probe.py URL SEED [SEED ...]
"""
from __future__ import annotations

import sys

TEST_DIR = ("/Users/Shared/dark-factory/kits/starfield-buildathon-2026/"
            "challenges/exposure/test")
sys.path.insert(0, TEST_DIR)

import world_1 as W  # noqa: E402


def windowed(settings, day):
    return day % 7 in [w for d, c, w in settings if d <= day][-1]


def criticality(settings, day):
    return [c for d, c, w in settings if d <= day][-1]


def recompute(open_exposures, truth, advisories, by_package, day):
    for dep, running in truth.items():
        held = open_exposures.setdefault(dep, {})
        now = {}
        for package, version in running.items():
            for aid in by_package.get(package, ()):
                adv = advisories[aid]
                if W.inside(version, adv["ranges"]):
                    now[aid] = (package, version)
        for aid in [a for a in held if a not in now]:
            del held[aid]
        for aid, (package, version) in now.items():
            if aid in held:
                held[aid]["version"] = version
            else:
                held[aid] = {"package": package, "version": version, "opened_day": day}


def exposure_weight(criticality_value, adv, exposure, day):
    due = W.fix_by(exposure["opened_day"], adv["severity"])
    return W.weight(criticality_value, adv["severity"], adv["exploited_day"], day, due)


def baseline_loss(seed: int):
    quarter = W.make_quarter(seed)
    releases: dict[str, set[str]] = {}
    advisories: dict[str, dict] = {}
    by_package: dict[str, list[str]] = {}
    truth = {d: dict(p) for d, p in quarter["initial"].items()}
    settings = {d: [(0, row["criticality"], list(row["windows"]))]
                for d, row in ((x["deployment_id"], x) for x in quarter["reset"]["deployments"])}
    open_exposures: dict[str, dict] = {d: {} for d in truth}
    loss = 0
    for day, events in enumerate(quarter["days"]):
        for row in events["releases"]:
            releases.setdefault(row["package"], set()).add(row["version"])
        for adv in events["advisories"]:
            advisories[adv["advisory_id"]] = {**adv, "exploited_day": None}
            by_package.setdefault(adv["package"], []).append(adv["advisory_id"])
        for aid in events["exploited"]:
            advisories[aid]["exploited_day"] = day
        for change in events.get("changes", ()):
            row = settings[change["deployment_id"]]
            crit = change.get("criticality", row[-1][1])
            wins = change.get("windows", row[-1][2])
            row.append((day, crit, wins))
        for change in events["deploys"]:
            running = truth[change["deployment_id"]]
            for package, version in change["packages"].items():
                if version is None:
                    running.pop(package, None)
                else:
                    running[package] = version
        recompute(open_exposures, truth, advisories, by_package, day)
        slots = events["slots"]
        ranked = []
        for dep, held in open_exposures.items():
            if not windowed(settings[dep], day):
                continue
            for aid, exposure in held.items():
                adv = advisories[aid]
                running = truth[dep].get(exposure["package"])
                if running is None:
                    continue
                closers = [v for v in releases.get(exposure["package"], ())
                           if W.version(v) > W.version(running)
                           and not W.inside(v, adv["ranges"])]
                if closers:
                    ranked.append((exposure_weight(criticality(settings[dep], day), adv,
                                                   exposure, day), dep, aid, exposure))
        ranked.sort(key=lambda item: (-item[0], item[1], item[2]))
        plan, done = [], set()
        for _, dep, aid, exposure in ranked:
            if len(plan) >= slots:
                break
            pair = (dep, exposure["package"])
            if pair in done:
                continue
            adv = advisories[aid]
            running = truth[dep][exposure["package"]]
            closers = sorted((v for v in releases.get(exposure["package"], ())
                              if W.version(v) > W.version(running)
                              and not W.inside(v, adv["ranges"])), key=W.version)
            if not closers:
                continue
            plan.append((dep, exposure["package"], closers[0]))
            done.add(pair)
        for dep, package, version in plan:
            truth[dep][package] = version
        recompute(open_exposures, truth, advisories, by_package, day)
        for dep, held in open_exposures.items():
            for aid, exposure in held.items():
                loss += exposure_weight(criticality(settings[dep], day), advisories[aid],
                                        exposure, day)
    return loss


def candidate(seed: int, base_url: str):
    service = W.Http(base_url)
    try:
        quarter = W.make_quarter(seed)
        played = W.World(quarter, service)
        played.play()
        W.audit(played)
        return played.result.loss, service.slowest, service.calls, None
    except Exception as error:  # noqa: BLE001
        return None, service.slowest, service.calls, f"{type(error).__name__}: {error}"[:400]
    finally:
        service.close()


def main() -> int:
    base_url = sys.argv[1]
    seeds = [int(s) for s in sys.argv[2:]] or [101, 202, 303]
    failures = 0
    for seed in seeds:
        start = baseline_loss(seed)
        loss, slowest, calls, error = candidate(seed, base_url)
        if error:
            print(f"seed {seed}: CANDIDATE FAILED {error} (baseline loss {start})")
            failures += 1
            continue
        better = loss < start
        print(f"seed {seed}: baseline {start} candidate {loss} "
              f"{'BETTER' if better else 'NOT BETTER'} "
              f"(slowest {slowest:.3f}s, {calls} calls)")
        if not better:
            failures += 1
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
