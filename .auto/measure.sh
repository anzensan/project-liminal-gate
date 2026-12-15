#!/bin/bash
# Wall time of one full suite run through tests/run_suite.py; median of two.
# Bytecode is deliberately NOT suppressed: warm pyc is the honest steady
# state of a development loop, and __pycache__ is gitignored.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python

# Fast pre-check: a syntax error should cost milliseconds, not a full run.
"$PY" -m py_compile tests/run_suite.py

now() { "$PY" -c 'import time; print(f"{time.time():.6f}")'; }

measure_once() {
  local t0 t1 out rc
  t0=$(now)
  set +e
  out=$("$PY" tests/run_suite.py 2>&1)
  rc=$?
  set -e
  if [ "$rc" -ne 0 ]; then
    printf '%s\n' "$out" | tail -40
    echo "suite run failed (rc=$rc)" >&2
    exit 1
  fi
  t1=$(now)
  WALL=$("$PY" -c "print(f'{$t1 - $t0:.3f}')")
  COUNT=$(printf '%s\n' "$out" | sed -nE 's/^Ran ([0-9]+) tests.*/\1/p' | tail -1)
  if [ -z "$COUNT" ]; then
    echo "runner printed no 'Ran N tests' line" >&2
    exit 1
  fi
}

measure_once; w1=$WALL; c1=$COUNT
measure_once; w2=$WALL; c2=$COUNT

if [ "$c1" != "$c2" ]; then
  echo "test count unstable across runs: $c1 vs $c2" >&2
  exit 1
fi

MEDIAN=$("$PY" -c "print(f'{($w1 + $w2) / 2:.3f}')")
echo "METRIC suite_seconds=$MEDIAN"
echo "METRIC tests_run=$c1"
echo "METRIC run1_seconds=$w1"
echo "METRIC run2_seconds=$w2"
