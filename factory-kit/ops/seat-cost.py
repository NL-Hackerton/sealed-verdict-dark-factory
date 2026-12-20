#!/usr/bin/env python3
"""Measure token use and estimated cost per seat for one run from the seats' session logs.

usage: seat-cost.py --run RUN_ID [--factory-home DIR] [--prices prices.json] [--json]

Claude Code seats log every model response with its usage in
<seat home>/.claude/projects/<cwd-slug>/*.jsonl; the run id is part of the slug. OpenCode
seats store sessions under <seat home>/.local/share/opencode/; their message files carry
token counts as well. Prices are list prices per million tokens and are estimates.
"""
import argparse
import json
import pathlib
import sys

DEFAULT_PRICES = {
    # USD per million tokens: input, output, cache_read, cache_write
    "claude-sonnet-5-5": [2.0, 10.0, 0.1, 2.5],
    "claude-opus-5-5": [4.0, 20.0, 0.2, 5.0],
    "claude-haiku-5-5": [0.1, 0.5, 0.01, 0.125],
    # DeepSeek peak rates (off-peak is half); cache writes bill as cache-miss input
    "deepseek-flash": [0.30, 1.20, 0.006, 0.30],
    "deepseek-v4-pro": [1.32, 3.96, 0.044, 1.32],
}


def claude_usage(seat_home: pathlib.Path, run_id: str) -> dict:
    totals: dict[str, dict[str, int]] = {}
    seen: set[str] = set()
    for f in (seat_home / ".claude" / "projects").glob(f"*-runs-{run_id}-seat-*/*.jsonl"):
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            m = d.get("message")
            if not isinstance(m, dict) or not m.get("usage"):
                continue
            key = m.get("id") or d.get("uuid")
            if key in seen:
                continue
            seen.add(key)
            u = m["usage"]
            t = totals.setdefault(m.get("model", "unknown"), {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "calls": 0})
            t["input"] += u.get("input_tokens", 0) or 0
            t["output"] += u.get("output_tokens", 0) or 0
            t["cache_read"] += u.get("cache_read_input_tokens", 0) or 0
            t["cache_write"] += u.get("cache_creation_input_tokens", 0) or 0
            t["calls"] += 1
    return totals


def opencode_usage(seat_home: pathlib.Path, run_id: str) -> dict:
    totals: dict[str, dict[str, int]] = {}
    db = seat_home / ".local" / "share" / "opencode" / "opencode.db"
    if not db.exists():
        return totals
    import sqlite3
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = con.execute("select data from message").fetchall()
    finally:
        con.close()
    for (raw,) in rows:
        try:
            d = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(d, dict) or d.get("role") != "assistant":
            continue
        cwd = str((d.get("path") or {}).get("cwd", ""))
        if f"/runs/{run_id}/" not in cwd + "/":
            continue
        tok = d.get("tokens") or {}
        model = d.get("modelID", "unknown")
        t = totals.setdefault(model, {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "calls": 0})
        t["input"] += tok.get("input", 0) or 0
        t["output"] += (tok.get("output", 0) or 0) + (tok.get("reasoning", 0) or 0)
        cache = tok.get("cache") or {}
        t["cache_read"] += cache.get("read", 0) or 0
        t["cache_write"] += cache.get("write", 0) or 0
        t["calls"] += 1
    return totals


def cost(model: str, t: dict, prices: dict) -> float | None:
    p = prices.get(model)
    if not p:
        return None
    return (t["input"] * p[0] + t["output"] * p[1] + t["cache_read"] * p[2] + t["cache_write"] * p[3]) / 1e6


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", required=True)
    ap.add_argument("--factory-home", default="/Users/Shared/dark-factory")
    ap.add_argument("--prices")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    prices = dict(DEFAULT_PRICES)
    if a.prices:
        prices.update(json.loads(pathlib.Path(a.prices).read_text()))
    seats_dir = pathlib.Path(a.factory_home) / "seats"
    report = []
    for seat_dir in sorted(p for p in seats_dir.iterdir() if p.is_dir()):
        home = seat_dir / "home"
        for kind, usage in (("claude", claude_usage(home, a.run)), ("opencode", opencode_usage(home, a.run))):
            for model, t in usage.items():
                report.append({"seat": seat_dir.name, "harness": kind, "model": model, **t, "usd": cost(model, t, prices)})
    if a.json:
        print(json.dumps(report, indent=1))
        return 0
    print(f"{'seat':10} {'model':40} {'calls':>6} {'input':>10} {'output':>9} {'cache_rd':>11} {'cache_wr':>10} {'usd':>8}")
    total = 0.0
    for r in report:
        usd = "n/a" if r["usd"] is None else f"{r['usd']:.2f}"
        total += r["usd"] or 0.0
        print(f"{r['seat']:10} {r['model'][:40]:40} {r['calls']:6d} {r['input']:10d} {r['output']:9d} {r['cache_read']:11d} {r['cache_write']:10d} {usd:>8}")
    print(f"estimated priced total: ${total:.2f} (list prices; unpriced models shown as n/a)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
