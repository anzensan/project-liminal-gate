"""Run the full test suite across worker processes.

The suite is the gate every change must pass: ~30s of sequential wall time
(112 modules, 1755 tests) on the dev machine, and CI pays it per push per
Python version. Every test uses per-test tempdirs and binds port 0, so test
modules are mutually independent and can be sharded across processes without
changing what is verified. The sequential path (`python -m unittest discover
-s tests`) remains the source of truth; .auto/checks.sh runs it after every
kept result, and `--workers 1` reproduces single-process behavior for
debugging.

Chunks are packed longest-processing-time-first against measured per-module
wall times (MEASURED_SECONDS below) instead of round-robin, and modules
heavy enough to matter are split at test-class granularity so one module's
runtime stops dominating the makespan. A module that cannot be enumerated
into two or more classes falls back to file granularity: a slow module runs
whole rather than risking dropped tests.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RAN_RE = re.compile(r"^Ran (\d+) tests", re.M)

# The coordinator imports heavy test modules to enumerate their classes, and
# running as `python tests/run_suite.py` puts tests/ — not the repo root — on
# sys.path; without this the dotted imports fail and every split silently
# degrades to file granularity.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Measured solo wall-clock seconds per test module, one process each, warm
# bytecode, 14-core dev machine (2026-12-15). Only modules at or above
# MIN_TABLE_SECONDS are listed; everything else is packed at
# DEFAULT_SECONDS, which is what a light module actually costs as its own
# process. File size is a poor proxy for test time here (the heaviest module
# is 300 lines), so the packing weights are measurements, not heuristics.
# The table goes stale as the suite grows; repack quality degrades gently
# and correctness never depends on it.
MIN_TABLE_SECONDS = 0.3
DEFAULT_SECONDS = 0.15

# Modules at or above this measured weight are split into per-class unittest
# targets (below SPLIT_ABOVE the classes would not repay the extra process
# startup each target drags along).
SPLIT_ABOVE_SECONDS = 1.5

# Cap on worker processes; see the --workers argument for the measurement.
MAX_WORKERS = 8

MEASURED_SECONDS: dict[str, float] = {
    "tests.test_full_story_progression": 8.55,
    "tests.test_ios_front_end": 3.18,
    "tests.test_secondary_worlds": 2.67,
    "tests.test_hunting_runtime": 2.64,
    "tests.test_event_runtime": 2.57,
    "tests.test_release_audit": 1.79,
    "tests.test_android_entrypoint": 1.73,
    "tests.test_bootstrap_server": 1.65,
    "tests.test_pact_draw": 1.33,
    "tests.test_apk_signer": 1.24,
    "tests.test_pact_job_response": 1.21,
    "tests.test_setup_rehearsal": 1.07,
    "tests.test_rebirth": 0.94,
    "tests.test_world_map_special": 0.83,
    "tests.test_server_setup": 0.66,
    "tests.test_message_lifecycle": 0.63,
    "tests.test_daily_quests": 0.60,
    "tests.test_setup_story_drops": 0.58,
    "tests.test_cavern_forest": 0.56,
    "tests.test_lucky_enemy_settlement": 0.56,
    "tests.test_doctor": 0.53,
    "tests.test_on_device_state": 0.52,
    "tests.test_outcome_evidence": 0.41,
    "tests.test_on_device_setup": 0.39,
    "tests.test_legacy_client_apk_plan": 0.39,
    "tests.test_toolchain": 0.38,
    "tests.test_luck_chest_settlement": 0.38,
    "tests.test_tester_setup": 0.37,
    "tests.test_statusup_item": 0.36,
    "tests.test_companion_strengthen": 0.36,
    "tests.test_exchange": 0.35,
    "tests.test_account_state": 0.34,
    "tests.test_resource_catalog": 0.34,
    "tests.test_tester_preflight": 0.32,
}


def module_names() -> list[str]:
    """Every test module, sorted, as dotted names importable from the root."""
    return sorted(f"tests.{p.stem}" for p in (REPO_ROOT / "tests").glob("test_*.py"))


def class_targets(module: str) -> list[str] | None:
    """Per-class dotted targets for a heavy module, or None when the module
    has fewer than two classes or does not load cleanly. Enumeration costs
    ~0.1s for all heavy modules together on warm bytecode; the loader import
    happens in the coordinator, never in a worker."""
    try:
        suite = unittest.defaultTestLoader.loadTestsFromName(module)
    except Exception:
        return None
    seen: dict[str, None] = {}
    for item in suite:
        if not isinstance(item, unittest.TestSuite):
            return None
        for case in item:
            seen.setdefault(f"{type(case).__module__}.{type(case).__qualname__}", None)
    if len(seen) < 2:
        return None
    return list(seen)


def build_units() -> list[tuple[str, float]]:
    """(unittest target, estimated seconds) pairs: whole modules, with heavy
    modules expanded into their classes sharing the module's weight."""
    units: list[tuple[str, float]] = []
    for module in module_names():
        weight = MEASURED_SECONDS.get(module, DEFAULT_SECONDS)
        targets = class_targets(module) if weight >= SPLIT_ABOVE_SECONDS else None
        if targets:
            units.extend((name, weight / len(targets)) for name in targets)
        else:
            units.append((module, weight))
    return units


def pack(units: list[tuple[str, float]], workers: int) -> list[list[str]]:
    """Longest-processing-time-first: each target joins the currently
    lightest chunk, so the heaviest unit lands alone if nothing else fits."""
    chunks: list[list[str]] = [[] for _ in range(workers)]
    loads = [0.0] * workers
    for target, weight in sorted(units, key=lambda u: -u[1]):
        lightest = min(range(workers), key=loads.__getitem__)
        chunks[lightest].append(target)
        loads[lightest] += weight
    return chunks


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
    # Oversubscribing hurts this suite: it is dominated by one long serial
    # test, and interference past roughly half the cores delays that test
    # more than the extra balance is worth. Measured on the 14-core dev
    # machine: 7-8 workers 8.0-8.3s vs 14 workers 8.5-8.6s. Smaller CI
    # runners are unaffected (min picks their core count).
    parser.add_argument(
        "--workers",
        type=int,
        default=min(os.cpu_count() or 4, MAX_WORKERS),
        help="worker processes; 1 reproduces a single-process run",
    )
    parser.add_argument(
        "--plan",
        action="store_true",
        help="print the packed chunks and exit without running anything",
    )
    args = parser.parse_args()
    units = build_units()
    workers = max(1, min(args.workers, len(units)))
    chunks = pack(units, workers)
    if args.plan:
        for chunk in chunks:
            print(" ".join(chunk))
        return 0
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
