# Autoresearch: parallel test suite (wall time)

## Objective
The gate every change must pass — the full unittest suite (112 modules,
1755 tests) — takes ~31s sequentially on the dev machine and is paid again
per Python version on every CI push. This session makes the same gate run as
fast as possible without changing what it verifies: every test still runs,
with the same pass/fail meaning. The deliverable is `tests/run_suite.py`, a
sharded runner that local checks and CI adopt; the sequential path
(`python -m unittest discover -s tests`) remains the source of truth.

## Metrics
- **Primary**: suite_seconds (seconds, lower is better) — wall time of one
  full `tests/run_suite.py` run, median of two, per `.auto/measure.sh`.
- **Secondary**: tests_run (must stay at the baseline count — 1755 observed
  2026-12-15; any change means the runner dropped or double-counted tests,
  so treat it as a broken run, never as an improvement), run1_seconds /
  run2_seconds (the session noise floor).

## How to Run
`./.auto/measure.sh` — emits METRIC lines. `./.auto/checks.sh` runs the
canonical sequential suite after every passing benchmark; a kept result
requires it green.

## Files in Scope
- `tests/run_suite.py` — the runner; every experiment edits this file.
- `.auto/*` — session files.
- `.github/workflows/ci.yml` — only in the wrap-up step (see Wrap-up).

## Off Limits
- `tests/test_*.py` and everything else under `tests/` except
  `run_suite.py`: tests are this repo's spec language; their content is not
  an optimization target. A slow test that caps the critical path goes into
  `.auto/ideas.md` for the owner, never into an edit.
- `liminal_gate/`, `profiles/`, `protocol/`, `android-host/`, `docs/`,
  `tools/`: production behavior is out of scope for this session — the two
  deployments' feature-parity rule makes production edits a separate,
  reviewed change.
- The measurement environment: no TMPDIR/RAM-disk swaps, no
  `PYTHONDONTWRITEBYTECODE=1` in `measure.sh` (cold pyc every run would
  inflate the metric), no excluding or skipping slow tests. Same machine,
  same venv, same suite, every iteration.

## Constraints
- Python 3.11 compatibility floor (CI matrix runs 3.11 and 3.13; the dev
  venv is 3.14). After any syntax-affecting edit:
  `python3.11 -m compileall -q tests/run_suite.py`.
- Stdlib only; no new dependencies.
- Workers are subprocesses of `sys.executable -m unittest` with the repo
  root as cwd and the environment inherited untouched — CI sets
  `PYTHONWARNINGS=error::ResourceWarning` and it must propagate.
- Output contract (`measure.sh` parses it): final lines
  `Ran <N> tests in <T>s`, then `OK` or `FAILED (<reason>)`; exit code 0
  only when every worker exited 0.
- Repo conventions: no TODO/FIXME markers; prose comments explain
  rationale (house style: `tests/support.py`).

## What's Been Tried
- Seeded baseline (2026-12-15): naive round-robin sharding, workers =
  os.cpu_count(), one chunk per worker, one subprocess per chunk. Observed
  on this machine (14 cores, Python 3.14.7): sequential 30.7s -> 9.2s wall,
  1755/1755 tests pass. The 3.3x is banked before the loop starts; the
  session's job is everything below it.
- Session summary (2026-12-15, wrapped): sequential 29.9s -> 8.2-8.6s wall
  (~3.7x), 1755/1755 tests throughout, adopted in CI. Three kept states:
  the seed (run 1, 8.601s), then LPT packing on a measured per-module
  timing table + class-granularity splitting of modules >=1.5s + default
  workers capped at 8 (run 2, 8.245s under load-31 conditions; the
  controlled sweep measured 7-8 workers at 8.0-8.3s vs 14 at 8.5-8.6s).
- The hard floor: `test_every_core_story_stage_starts_clears_and_advances`
  alone is 7.18s solo — one CPU-bound method replaying 384 story stages
  in-process. It is unsplittable at unittest-target granularity and test
  content is off limits, so no sharding can take wall below ~7.4s. Owner
  option recorded in `.auto/ideas.md`: split that test and the floor drops
  toward 2-3s.
- Directions tried and closed:
  - Class-granularity splitting: implemented for modules >=1.5s with
    file-granularity fallback (<2 classes). Moved wall <0.1s — balance was
    never the binding term; kept because it is strictly-better packing and
    prerequisites for the worker cap.
  - LPT bin-packing on measured times: implemented (MEASURED_SECONDS
    table in the runner; file size is a poor proxy — the heaviest module
    is 300 lines). Same verdict as above.
  - Fork-sharing workers: dead on measurement — `tests.support` imports in
    0.05s on warm bytecode. Do not revisit.
  - Worker-pool reuse: not applicable (chunks ~= workers).
  - macOS QoS/E-core staging: rejected without trying (4 E-cores would
    stack ~5.6s of light-worker work under the floor; unportable to CI).
    In `.auto/ideas.md` if the profile changes.
- Coordinator gotcha fixed en route: `python tests/run_suite.py` puts
  `tests/` (not the repo root) on `sys.path`, so class enumeration failed
  and every split silently degraded to file granularity — the runner now
  inserts the repo root itself. If splits ever stop working, check this
  first.
- Environment notes: `__pycache__/` is gitignored, so keep pyc warm between
  runs (measure.sh deliberately does not suppress bytecode). Preflight/audit
  always FAIL on this machine for untracked `user-data/` and `local-input/`
  tester artifacts — pre-existing, unrelated to this session (6,094 FAIL
  entries at wrap-up, all user-data-category). Machine load from other
  users reached 31 mid-session; post-load numbers are noisier than the
  controlled sweep.

## Wrap-up (when to stop)
Stop after `maxIterations` (30, per `.auto/config.json`), when the user
interrupts, or when the backlog above is exhausted. Then, once, in order:
1. `.auto/checks.sh` green (canonical sequential suite).
2. Adopt in CI — `.github/workflows/ci.yml`, step "Test without resource
   leaks": change `run: python -m unittest discover -s tests -v` to
   `run: python tests/run_suite.py`. Env block and step name unchanged;
   `-v` dropped (aggregated output replaces per-test verbosity). Compile and
   release-check steps untouched.
3. `python3.11 -m compileall -q tests/run_suite.py` and
   `python3.13 -m compileall -q tests/run_suite.py`.
4. `python3 -m liminal_gate.release_preflight` and
   `python3 -m liminal_gate.release_audit`: the preflight FAIL set must
   contain only paths under `user-data/` and `local-input/` (this machine's
   pre-existing artifact failures); no entries for `tests/run_suite.py` or
   `.auto/`. The audit must PASS as it does today.
5. Final pass: update "What's Been Tried" in this file with the session
   summary, prune `.auto/ideas.md` to genuine leftovers, and report `git
   log --oneline` on the session branch.
