"""
Offline comparison of the four offset estimators (Mini-RFC section 5.2).
Uses the same OffsetEstimator code the clients run, fed with synthetic
one-way delays, and prints the 95th percentile of |estimate - true offset|.

  python3 scripts/estimator_sim.py [--trials 3000] [--window 32] [--seed 1]

Complexity: O(T * W^2 log W) for T trials of window W (each add re-ranks).
"""
import argparse
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "src"))
from clock import OffsetEstimator, percentile  # noqa: E402

MODELS = {
    "uniform 40 +/- 20 ms (netem jitter)":
        lambda r: r.uniform(20, 60),
    "40 ms + exponential queueing (mean 8 ms)":
        lambda r: 40 + r.expovariate(1 / 8),
    "40 ms + 20% spikes (mean 30 ms)":
        lambda r: 40 + (r.expovariate(1 / 30) if r.random() < 0.2
                        else r.uniform(0, 1)),
}
ESTIMATORS = ["latest", "mean", "minrtt", "adaptive"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=3000)
    ap.add_argument("--window", type=int, default=32)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    print("p95 |offset error| in ms, window %d, %d trials" % (a.window,
                                                              a.trials))
    print("%-42s" % "delay model (per direction)" +
          "".join("%10s" % e for e in ESTIMATORS))
    for name, delay in MODELS.items():
        rng = random.Random(a.seed)
        errs = {e: [] for e in ESTIMATORS}
        for _ in range(a.trials):
            est = OffsetEstimator(window=a.window, max_age_s=1e9)
            for _ in range(a.window):
                up, down = delay(rng), delay(rng)
                rtt_us = int((up + down) * 1000)
                err_us = int((up - down) * 500)     # (d_up - d_down) / 2
                est.add(rtt_us, err_us)             # true offset = 0
            for e in ESTIMATORS:
                errs[e].append(abs(est.estimate(e)) / 1000.0)
        print("%-42s" % name + "".join(
            "%10.2f" % percentile(errs[e], 95) for e in ESTIMATORS))


if __name__ == "__main__":
    main()
