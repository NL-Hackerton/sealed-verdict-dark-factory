"""Argument parsing shared by the check tools."""
from __future__ import annotations

import argparse
import sys

USAGE_ERROR = 3


class Parser(argparse.ArgumentParser):
    """ArgumentParser that exits with USAGE_ERROR instead of argparse's 2.

    Several tools give exit code 2 a meaning of its own, so usage errors use 3.
    """

    def error(self, message: str):  # type: ignore[override]
        self.print_usage(sys.stderr)
        self.exit(USAGE_ERROR, f"{self.prog}: error: {message}\n")


def fail_usage(message: str) -> int:
    """Print a usage or environment error and return its exit code."""
    print(f"error: {message}", file=sys.stderr)
    return USAGE_ERROR
