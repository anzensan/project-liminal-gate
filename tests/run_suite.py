"""Run the full test suite across worker processes.

The suite is the gate every change must pass: ~31s of sequential wall time
(112 modules, 1755 tests) on the dev machine, and CI pays it per push per
Python version. Every test uses per-test tempdirs and binds port 0, so test
modules are mutually independent and can be sharded across processes without
changing what is verified. The sequential path (`python -m unittest discover
-s tests`) remains the source of truth; .auto/checks.sh runs it after every
kept result, and `--workers 1` reproduces single-process behavior for
debugging.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RAN_RE = re.compile(r"^Ran (\d+) tests", re.M)


def module_names() -> list[str]:
    """Every test module, sorted, as dotted names importable from the root."""
    return sorted(f"tests.{p.stem}" for p in (REPO_ROOT / "tests").glob("test_*.py"))


def run_chunk(chunk: list[str]) -> tuple[int, str]:
    """One worker process; the environment is inherited untouched so CI's
    PYTHONWARNINGS gate propagates to every worker."""
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", *chunk],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    return proc.returncode, proc.stderr


def main() -> int:
    parser = argparse.ArgumentParser(description="Parallel test-suite runner.")
    parser.add_argument(
        "--workers",
        type=int,
        default=os.cpu_count() or 4,
        help="worker processes; 1 reproduces a single-process run",
    )
    args = parser.parse_args()
    modules = module_names()
    workers = max(1, min(args.workers, len(modules)))
    chunks = [modules[i::workers] for i in range(workers)]
    started = time.monotonic()
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(run_chunk, chunks))
    wall = time.monotonic() - started
    total = 0
    failed: list[tuple[list[str], str]] = []
    for chunk, (rc, err) in zip(chunks, results):
        match = RAN_RE.search(err)
        total += int(match.group(1)) if match else 0
        if rc != 0:
            failed.append((chunk, err))
    for chunk, err in failed:
        print(f"--- chunk failed: {' '.join(chunk)} ---")
        print(err)
    print(f"Ran {total} tests in {wall:.3f}s")
    if failed:
        print(f"FAILED ({len(failed)} of {workers} chunks)")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
