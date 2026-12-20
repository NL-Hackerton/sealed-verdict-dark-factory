#!/usr/bin/env python3
"""Objective probe for stage 2 (R-51): candidate loss vs the stage-2 starting policy on
fresh seeds, measured with world_2.make_quarter / World / audit.

The baseline is simulated directly from the spec's stage-2 starting policy (ecosystem order,
grouped slots, no frozen deployment on the plan day, no yanked release). The candidate is
played through world_2.World over HTTP and audited; any WorldError/audit failure or >1s
request disqualifies that seed.

usage: objective2_probe.py URL SEED [SEED ...]
"""
from __future__ import annotations

import importlib
import sys

TEST_DIR = ("/Users/Shared/dark-factory/kits/starfield-buildathon-2026/"
            "challenges/exposure/test")
sys.path.insert(0, TEST_DIR)

import world_2 as W2  # noqa: E402
W1 = importlib.import_module("world_1")


def key_parts(key: str) -> tuple[str, str]:
    ecosystem, package = key.split("/", 1)
    return ecosystem, package


def windowed(settings, day):
    return day % 7 in [w for d, c, w in settings if d <= day][-1]


def criticality(settings, day):
    return [c for d, c, w in settings if d <= day][-1]


def plan_cost(upgrades):
    grouped = {(u["ecosystem"], u["package"], W2.order(u["ecosystem"], u["version"]))
               for u in upgrades if u["ecosystem"] != "plain"}
    return len(grouped) + sum(u["ecosystem"] == "plain" for u in upgrades)


def is_yanked(ecosystem, version, yanked):
    return any(W2.same(ecosystem, version, y) for y in yanked)


def baseline_loss(seed: int) -> int:
    quarter = W2.make_quarter(seed)
    reset = quarter["reset"]
    deployments = [row["deployment_id"] for row in reset["deployments"]]
    settings = {row["deployment_id"]: [(0, row["criticality"], list(row["windows"]))]
                for row in reset["deployments"]}
    truth = {dep: dict(quarter["initial"].get(dep, {})) for dep in deployments}
    reported: dict[str, dict] = {dep: {} for dep in deployments}
    releases: dict[str, list[str]] = {}       # key -> stored spellings
    released_orders: dict[str, set] = {}      # key -> orders (dedupe equivalent releases)
    advisories: dict[str, dict] = {}
    by_package: dict[str, list[str]] = {}
    open_exposures: dict[str, dict] = {dep: {} for dep in deployments}
    yanked: dict[str, list[str]] = {}
    frozen: dict[str, list[tuple[int, int]]] = {}
    began: dict[tuple[str, str], int] = {}
    loss = 0

    def open_advisory(aid, day):
        adv = advisories[aid]
        eco, pkg = adv["ecosystem"], adv["package"]
        key = f"{eco}/{pkg}"
        for dep in deployments:
            running = reported[dep].get(key)
            if running is not None and W2.inside(eco, running, adv["ranges"]):
                held = open_exposures[dep]
                if aid not in held:
                    held[aid] = {"key": key, "version": running, "opened_day": day}

    def rescan(dep, day):
        running_map = reported[dep]
        now = {}
        for key, version in running_map.items():
            eco, _ = key_parts(key)
            for aid in by_package.get(key, ()):
                adv = advisories[aid]
                if W2.inside(eco, version, adv["ranges"]):
                    now[aid] = (key, version)
        held = open_exposures[dep]
        for aid in [a for a in held if a not in now]:
            del held[aid]
        for aid, (key, version) in now.items():
            if aid in held:
                held[aid]["version"] = version
            else:
                held[aid] = {"key": key, "version": version, "opened_day": day}

    def day_plan(day, slots):
        crit = {dep: criticality(settings[dep], day) for dep in deployments}
        ranked = []
        for dep in deployments:
            if not windowed(settings[dep], day):
                continue
            if any(start <= day <= until for start, until in frozen.get(dep, ())):
                continue
            for aid, exp in open_exposures[dep].items():
                adv = advisories[aid]
                eco, pkg = key_parts(exp["key"])
                running = reported[dep].get(exp["key"])
                if running is None:
                    continue
                due = W2.fix_by(exp["opened_day"], adv["severity"])
                weight = W2.weight(crit[dep], adv["severity"], adv["exploited_day"], day, due)
                ranked.append((weight, dep, aid, exp))
        ranked.sort(key=lambda item: (-item[0], item[1], item[2]))
        chosen = []
        done = set()
        for _, dep, aid, exp in ranked:
            eco, pkg = key_parts(exp["key"])
            if (dep, eco, pkg) in done:
                continue
            adv = advisories[aid]
            running = reported[dep][exp["key"]]
            closers = [v for v in releases.get(exp["key"], ())
                       if not is_yanked(eco, v, yanked.get(exp["key"], ()))
                       and W2.order(eco, v) > W2.order(eco, running)
                       and not W2.inside(eco, v, adv["ranges"])]
            closers.sort(key=lambda v: W2.order(eco, v))
            picked = None
            for version in closers:
                candidate = {"deployment_id": dep, "ecosystem": eco, "package": pkg,
                             "version": version}
                if plan_cost(chosen + [candidate]) <= slots:
                    picked = candidate
                    break
            if picked is None:
                continue
            chosen.append(picked)
            done.add((dep, eco, pkg))
        return chosen

    for day, events in enumerate(quarter["days"]):
        for row in events["releases"]:
            eco = row.get("ecosystem", "plain")
            key = f"{eco}/{row['package']}"
            order = W2.order(eco, row["version"])
            if order not in released_orders.setdefault(key, set()):
                released_orders[key].add(order)
                releases.setdefault(key, []).append(row["version"])
        for adv in events["advisories"]:
            aid = adv["advisory_id"]
            advisories[aid] = {**adv, "exploited_day": None}
            key = f"{adv['ecosystem']}/{adv['package']}"
            by_package.setdefault(key, []).append(aid)
            open_advisory(aid, day)
        for aid in events["exploited"]:
            advisories[aid]["exploited_day"] = day
        for yank in events.get("yanks", ()):
            eco = yank.get("ecosystem", "plain")
            key = f"{eco}/{yank['package']}"
            yanked.setdefault(key, []).append(yank["version"])
        for frz in events.get("freezes", ()):
            frozen.setdefault(frz["deployment_id"], []).append((frz["from"], frz["until"]))
        for change in events.get("changes", ()):
            dep = change["deployment_id"]
            row = settings[dep][-1]
            crit = change.get("criticality", row[1])
            wins = change.get("windows", row[2])
            settings[dep].append((day, crit, wins))
        for change in events["deploys"]:
            running = truth[change["deployment_id"]]
            for key, version in change["packages"].items():
                if version is None:
                    running.pop(key, None)
                else:
                    running[key] = version
        for dep in deployments:
            if truth[dep] != reported[dep]:
                reported[dep] = dict(truth[dep])
                rescan(dep, day)
        chosen = day_plan(day, events["slots"])
        for upgrade in chosen:
            key = f"{upgrade['ecosystem']}/{upgrade['package']}"
            truth[upgrade["deployment_id"]][key] = upgrade["version"]
        held_pairs = []
        for dep in deployments:
            for key, version in truth[dep].items():
                eco, _ = key_parts(key)
                for aid in by_package.get(key, ()):
                    if W2.inside(eco, version, advisories[aid]["ranges"]):
                        held_pairs.append((dep, aid))
        began = {pair: began.get(pair, day) for pair in held_pairs}
        for dep, aid in held_pairs:
            adv = advisories[aid]
            due = W2.fix_by(began[(dep, aid)], adv["severity"])
            loss += W2.weight(criticality(settings[dep], day), adv["severity"],
                              adv["exploited_day"], day, due)
    return loss


def candidate(seed: int, base_url: str):
    service = W2.Http(base_url)
    try:
        quarter = W2.make_quarter(seed)
        played = W2.World(quarter, service, 2)
        played.play()
        W2.audit(played)
        return played.result.loss, service.slowest, service.calls, None
    except Exception as error:  # noqa: BLE001
        return None, service.slowest, service.calls, f"{type(error).__name__}: {error}"[:500]
    finally:
        service.close()


def main() -> int:
    base_url = sys.argv[1]
    seeds = [int(s) for s in sys.argv[2:]] or [101, 202, 303]
    failures = 0
    losses = []
    for seed in seeds:
        start = baseline_loss(seed)
        loss, slowest, calls, error = candidate(seed, base_url)
        if error:
            print(f"seed {seed}: CANDIDATE FAILED {error} (baseline loss {start})")
            failures += 1
            continue
        better = loss < start
        losses.append((loss, start))
        print(f"seed {seed}: baseline {start} candidate {loss} "
              f"{'BETTER' if better else 'NOT BETTER'} "
              f"(slowest {slowest:.3f}s, {calls} calls)")
        if not better:
            failures += 1
    if losses:
        mean_loss = sum(x for x, _ in losses) / len(losses)
        mean_base = sum(y for _, y in losses) / len(losses)
        print(f"mean: baseline {mean_base:.0f} candidate {mean_loss:.0f}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
