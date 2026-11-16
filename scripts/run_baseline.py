"""
Baseline (local, no impairment) scenario for CHRONOBREACH v1.

Starts 1 server + 4 clients on localhost, each client with a different
artificial clock skew (derived from --seed, so runs are reproducible), waits
for the run to finish, then prints the divergence table and checks the
acceptance criterion (all clients execute within +/- tolerance of each other).

Usage:   python run_baseline.py [--rounds 10] [--seed 1] [--pcap]
Output:  results/baseline_<UTC timestamp>_seed<seed>/
Exit code 0 = PASS, 1 = FAIL.

Complexity: O(R*N) time to launch/collect; O(R*N) rows read.
"""
import argparse
import csv
import datetime
import json
import os
import platform
import random
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "src")


def start_pcap(path, port):
    exe = shutil.which("tcpdump")
    if not exe:
        print("[warn] tcpdump not found; skipping pcap (use Wireshark on "
              "Windows, loopback adapter)")
        return None
    p = subprocess.Popen([exe, "-i", "lo", "-w", path, "udp", "port",
                          str(port)], stderr=subprocess.DEVNULL)
    time.sleep(0.7)
    if p.poll() is not None:
        print("[warn] tcpdump exited (needs root?); skipping pcap")
        return None
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--clients", type=int, default=4)
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--lead-ms", type=int, default=500)
    ap.add_argument("--port", type=int, default=9999)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--tolerance-ms", type=float, default=5.0)
    ap.add_argument("--max-skew-ms", type=int, default=500)
    ap.add_argument("--pcap", action="store_true")
    ap.add_argument("--outroot", default=os.path.join(ROOT, "results"))
    a = ap.parse_args()

    rng = random.Random(a.seed)
    skews = [0] + [rng.randint(-a.max_skew_ms, a.max_skew_ms)
                   for _ in range(a.clients - 1)]
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = os.path.join(a.outroot, "baseline_%s_seed%d" % (stamp, a.seed))
    os.makedirs(out)
    with open(os.path.join(out, "run_meta.json"), "w") as f:
        json.dump({"python": sys.version, "platform": platform.platform(),
                   "args": vars(a), "client_skews_ms": skews}, f, indent=2)
    print("run dir:", out)
    print("client clock skews (ms):", skews)

    pcap = start_pcap(os.path.join(out, "baseline.pcap"), a.port) \
        if a.pcap else None
    py = [sys.executable, "-u"]
    srv_log = open(os.path.join(out, "server.stdout"), "w")
    server = subprocess.Popen(
        py + [os.path.join(SRC, "server.py"), "--port", str(a.port),
              "--clients", str(a.clients), "--rounds", str(a.rounds),
              "--lead-ms", str(a.lead_ms), "--tolerance-ms",
              str(a.tolerance_ms), "--outdir", os.path.join(out, "server")],
        stdout=srv_log, stderr=subprocess.STDOUT, cwd=SRC)
    time.sleep(0.5)
    procs = []
    for i, sk in enumerate(skews, start=1):
        log = open(os.path.join(out, "client%d.stdout" % i), "w")
        procs.append(subprocess.Popen(
            py + [os.path.join(SRC, "client.py"), "--port", str(a.port),
                  "--name", "c%d" % i, "--skew-ms", str(sk),
                  "--outdir", os.path.join(out, "client%d" % i)],
            stdout=log, stderr=subprocess.STDOUT, cwd=SRC))

    budget = 10 + a.rounds * (a.lead_ms / 1000.0 + 1.0)
    try:
        server.wait(timeout=budget)
    except subprocess.TimeoutExpired:
        print("[error] server did not finish within %.0f s" % budget)
        server.kill()
    for p in procs:
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
    if pcap:
        pcap.terminate()

    rows = list(csv.DictReader(
        open(os.path.join(out, "server", "round_summary.csv"))))
    print("\nround  confirmed  divergence_ms  ok")
    for r in rows:
        print("%5s  %9s  %13s  %2s" % (r["round"], r["confirmed"],
                                       r["divergence_ms"], r["within_tolerance"]))
    divs = sorted(float(r["divergence_ms"]) for r in rows
                  if r["divergence_ms"])
    passed = (server.returncode == 0 and len(rows) == a.rounds
              and all(r["within_tolerance"] == "1" for r in rows))
    if divs:
        print("\ndivergence_ms min/median/max = %.3f / %.3f / %.3f"
              % (divs[0], divs[len(divs) // 2], divs[-1]))
    print("BASELINE %s (tolerance +/- %.1f ms)" %
          ("PASS" if passed else "FAIL", a.tolerance_ms))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()