"""
Baseline (LAN) scenario only, kept from Phase 1 for convenience.
Same as: run_experiments.py --scenarios baseline --reps 1

  python3 scripts/run_baseline.py --rounds 50 --seed 1 [--pcap]

Exit code 0 = PASS, 1 = FAIL.
"""
import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

ap = argparse.ArgumentParser()
ap.add_argument("--rounds", type=int, default=50)
ap.add_argument("--seed", type=int, default=1)
ap.add_argument("--lead-ms", type=int, default=500)
ap.add_argument("--port", type=int, default=9999)
ap.add_argument("--pcap", action="store_true")
a = ap.parse_args()
sys.exit(subprocess.call([
    sys.executable, os.path.join(HERE, "run_experiments.py"),
    "--scenarios", "baseline", "--reps", "1", "--impair", "emu",
    "--rounds", str(a.rounds), "--seed", str(a.seed - 1),
    "--lead-ms", str(a.lead_ms), "--port", str(a.port),
    "--pcap-runs", "1" if a.pcap else "0", "--tag", "baseline"]))
