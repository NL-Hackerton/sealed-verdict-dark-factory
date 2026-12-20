#!/usr/bin/env python3
"""Run the sealed Exposure stage-1 acceptance suite against a running service.

Usage:
  python3 verification/stage-1/suite/run_suite.py --base-url http://127.0.0.1:8080 \
      [--container NAME] [--fail-fast] [--report PATH] [--list]
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
SUITE = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
if SUITE not in sys.path:
    sys.path.append(SUITE)


def load_checks():
    import common
    for module in ("checks_a", "checks_b", "checks_c"):
        importlib.import_module(module)
    return common.CHECKS


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=False,
                        help="service base URL, e.g. http://127.0.0.1:8080")
    parser.add_argument("--container", default=None,
                        help="docker container name for the crash-restart check")
    parser.add_argument("--timeout", type=float, default=1.0)
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument("--report", default=None, help="write JSON results here")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    checks = load_checks()
    if args.list:
        for cid, _ in checks:
            print(cid)
        return 0
    if not args.base_url:
        parser.error("--base-url is required unless --list is used")
    import common
    env = {"base_url": args.base_url, "container": args.container}
    results = []
    passed = failed = 0
    for cid, fn in checks:
        client = common.Client(args.base_url, timeout=args.timeout)
        started = time.monotonic()
        err = None
        try:
            fn(client, env)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            err = f"{type(exc).__name__}: {exc}"
            if not isinstance(exc, common.Failure):
                err += "\n" + traceback.format_exc()
        finally:
            try:
                client.close()
            except Exception:
                pass
        elapsed = round(time.monotonic() - started, 3)
        if err is None:
            passed += 1
            print(f"PASS {cid} ({elapsed:.3f}s)", flush=True)
        else:
            failed += 1
            print(f"FAIL {cid} ({elapsed:.3f}s): {err}", flush=True)
        results.append({"id": cid, "ok": err is None, "seconds": elapsed,
                        "error": err})
        if err is not None and args.fail_fast:
            break
    summary = {"passed": passed, "failed": failed, "checks": results}
    print(f"SUMMARY passed={passed} failed={failed}")
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=2)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
