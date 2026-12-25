#!/usr/bin/env python3
"""Verify that every CC1-CC13 defect maps to a collected regression test.

Reads spec/cc-regressions.md and compares its test names against pytest's
collection of tests/test_spotless_regressions.py. Exit 0 when all mapped tests
are collected, 1 otherwise. Used as the AC-1 evidence check.
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    table = (ROOT / "spec" / "cc-regressions.md").read_text(encoding="utf-8")
    expected = re.findall(r"^\|\s*(CC\d+)\s*\|\s*`([^`]+)`\s*\|", table, re.M)
    if len(expected) != 13 or len({cc for cc, _ in expected}) != 13 \
            or len({name for _, name in expected}) != 13:
        print(f"ERROR: expected 13 unique CC->test mappings, found {len(expected)}",
              file=sys.stderr)
        return 1
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q",
         "tests/test_spotless_regressions.py"],
        cwd=ROOT, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        print(proc.stdout + proc.stderr, file=sys.stderr)
        return 1
    collected = set(re.findall(r"::(test_cc\d+[a-z0-9_]*)", proc.stdout))
    mapped = {name for _, name in expected}
    missing = [(cc, name) for cc, name in expected if name not in collected]
    extra = sorted(collected - mapped)
    if missing or extra:
        for cc, name in missing:
            print(f"MISSING: {cc} -> {name}", file=sys.stderr)
        for name in extra:
            print(f"UNMAPPED collected test: {name}", file=sys.stderr)
        return 1
    print(f"cc-regressions OK: {len(expected)}/{len(expected)} mapped tests collected")
    return 0


if __name__ == "__main__":
    sys.exit(main())
