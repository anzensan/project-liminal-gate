#!/bin/bash
# The canonical gate: the suite exactly as the repo defines it, sequential.
# Guards the runner against masking or dropping failures; ~31s per run.
set -euo pipefail
cd "$(dirname "$0")/.."
out=$(.venv/bin/python -m unittest discover -s tests 2>&1) || {
  printf '%s\n' "$out" | tail -60
  exit 1
}
printf '%s\n' "$out" | tail -3
