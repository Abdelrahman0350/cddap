#!/usr/bin/env bash
# Runs every Phase 2 scenario with real netem on lo (needs root).
# Extra arguments go straight to run_experiments.py, e.g.
#   ./scripts/run_experiments.sh --scenarios jitter --reps 5
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $EUID -ne 0 ]]; then
  exec sudo -E "$0" "$@"
fi
trap 'tc qdisc del dev lo root 2>/dev/null || true' EXIT
python3 scripts/run_experiments.py --impair netem "$@"
