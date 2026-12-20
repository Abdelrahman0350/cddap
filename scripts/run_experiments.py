"""
Phase 2 experiment runner for CHRONOBREACH v1.

For every scenario and repetition: apply the impairment, start 1 server and
4 clients on loopback, run 50 coordinated commands, remove the impairment,
then judge the run against the acceptance criteria (scripts/analyze.py).

  sudo python3 scripts/run_experiments.py                   # everything
  sudo python3 scripts/run_experiments.py --scenarios jitter --reps 5
  python3 scripts/run_experiments.py --impair emu           # no root / no netem

Impairment modes
  netem : real `tc qdisc ... netem` on lo (Linux, root). Used for grading.
  emu   : scripts/impair_proxy.py, same model in user space.
  auto  : netem if it can be applied, otherwise emu (default).

Output: results/phase2_<UTC stamp>/<scenario>/rep<k>_seed<s>/ plus
netem_commands.txt, runs.csv, summary.csv/.md and plots/ at the top level.
Seeds: repetition k uses seed (base_seed + k); the seed fixes every client's
clock skew and drift, and the emulator's random stream.

Complexity: O(S * R) runs; each run O(C * N) packets for C commands and
N clients.
"""
import argparse
import datetime
import json
import os
import platform
import random
import shutil
import signal
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "src")
sys.path.insert(0, HERE)
import analyze  # noqa: E402

# netem argument string, emulator equivalent, acceptance check
SCENARIOS = {
    "baseline": {"netem": "", "emu": {},
                 "check": "divergence", "tol_ms": 5.0,
                 "desc": "no impairment; all clients within +/-5 ms"},
    "delay50": {"netem": "delay 50ms", "emu": {"delay_ms": 50},
                "check": "error", "tol_ms": 15.0,
                "desc": "symmetric 50 ms; execution within +/-15 ms"},
    "jitter": {"netem": "delay 40ms 20ms",
               "emu": {"delay_ms": 40, "jitter_ms": 20},
               "check": "error", "tol_ms": 25.0,
               "desc": "40 ms +/- 20 ms; rolling offset, within +/-25 ms"},
    "bursty_loss": {"netem": "loss 5% 10%",
                    "emu": {"loss_pct": 5, "loss_corr_pct": 10},
                    "check": "loss", "tol_ms": 15.0,
                    "desc": "5% loss, 10% correlation; late packets dropped"},
    # extra scenarios (error handling evidence)
    "late_stress": {"netem": "delay 350ms", "emu": {"delay_ms": 350},
                    "lead_ms": 300, "check": "late", "extra": True,
                    "desc": "one-way delay 350 ms > lead 300 ms; every "
                            "EXECUTE_AT is late and must be dropped"},
    "churn": {"netem": "", "emu": {}, "check": "churn", "extra": True,
              "desc": "client 4 killed mid-run and restarted; 5 malformed "
                      "datagrams injected"},
}
REQUIRED = ["baseline", "delay50", "jitter", "bursty_loss"]


def sh(cmd, log):
    log.write("$ %s\n" % " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        log.write(r.stderr)
    return r.returncode == 0


def netem_usable():
    if platform.system() != "Linux" or not shutil.which("tc"):
        return False
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        return False
    ok = subprocess.run(["tc", "qdisc", "add", "dev", "lo", "root", "netem",
                         "delay", "0ms"], capture_output=True).returncode == 0
    subprocess.run(["tc", "qdisc", "del", "dev", "lo", "root"],
                   capture_output=True)
    return ok


class Impair:
    def __init__(self, mode, sc, a, seed, run_dir, cmdlog):
        self.mode, self.sc, self.a, self.cmdlog = mode, sc, a, cmdlog
        self.proxy = None
        self.seed, self.run_dir = seed, run_dir
        self.client_port = a.port

    def __enter__(self):
        if self.mode == "netem":
            sh(["tc", "qdisc", "del", "dev", "lo", "root"], open(os.devnull,
                                                                  "w"))
            if self.sc["netem"]:
                cmd = ["tc", "qdisc", "add", "dev", "lo", "root",
                       "netem"] + self.sc["netem"].split()
                if not sh(cmd, self.cmdlog):
                    raise RuntimeError("could not apply netem")
                sh(["tc", "qdisc", "show", "dev", "lo"], self.cmdlog)
        elif self.mode == "emu" and self.sc["emu"]:
            self.client_port = self.a.port + 1
            e = self.sc["emu"]
            cmd = [sys.executable, os.path.join(HERE, "impair_proxy.py"),
                   "--listen-port", str(self.client_port),
                   "--server-port", str(self.a.port),
                   "--delay-ms", str(e.get("delay_ms", 0)),
                   "--jitter-ms", str(e.get("jitter_ms", 0)),
                   "--loss-pct", str(e.get("loss_pct", 0)),
                   "--loss-corr-pct", str(e.get("loss_corr_pct", 0)),
                   "--seed", str(self.seed),
                   "--stats", os.path.relpath(os.path.join(
                       self.run_dir, "impair_stats.json"), ROOT)]
            self.cmdlog.write("$ python3 %s\n" % " ".join(
                os.path.relpath(c, ROOT) if os.path.isabs(c) else c
                for c in cmd[1:]))
            self.proxy = subprocess.Popen(cmd, cwd=ROOT)
            time.sleep(0.3)
        return self

    def __exit__(self, *exc):
        if self.proxy:
            self.proxy.send_signal(signal.SIGTERM)
            try:
                self.proxy.wait(5)
            except subprocess.TimeoutExpired:
                self.proxy.kill()
        if self.mode == "netem" and self.sc["netem"]:
            sh(["tc", "qdisc", "del", "dev", "lo", "root"], self.cmdlog)
        return False


def start_pcap(path, ports):
    exe = shutil.which("tcpdump")
    if not exe:
        print("  [warn] tcpdump not found; no pcap for this run")
        return None
    filt = " or ".join("udp port %d" % p for p in sorted(set(ports)))
    p = subprocess.Popen([exe, "-i", "lo", "-U", "-w", path, filt],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.8)
    if p.poll() is not None:
        print("  [warn] tcpdump could not start (needs root); no pcap")
        return None
    return p


def inject_malformed(port, n=5):
    """Garbage datagrams for the error-handling check: too short, wrong
    version, wrong length field, unknown type, oversize."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    bad = [b"\x10\x00", bytes([0x20]) + b"\x00" * 17,
           bytes([0x16, 0, 0, 1, 0, 0, 0, 1, 0, 9]) + b"\x00" * 8,
           bytes([0x1F]) + b"\x00" * 17, b"\x12" + b"\x00" * 300]
    for b in bad[:n]:
        s.sendto(b, ("127.0.0.1", port))
    s.close()
    return min(n, len(bad))


def run_one(name, sc, rep, seed, a, mode, out_root, cmdlog):
    run_dir = os.path.join(out_root, name, "rep%d_seed%d" % (rep, seed))
    os.makedirs(run_dir)
    rng = random.Random(seed)
    skews = [0] + [rng.randint(-a.max_skew_ms, a.max_skew_ms)
                   for _ in range(a.clients - 1)]
    drifts = [round(rng.uniform(-a.max_drift_ppm, a.max_drift_ppm), 2)
              for _ in range(a.clients)]
    lead = sc.get("lead_ms", a.lead_ms)
    meta = {"scenario": name, "scenario_cfg": sc, "rep": rep, "seed": seed,
            "impair_mode": mode, "python": sys.version,
            "platform": platform.platform(),
            "args": {**vars(a), "lead_ms": lead,
                     "outroot": os.path.relpath(a.outroot, ROOT)},
            "client_skews_ms": skews, "client_drifts_ppm": drifts,
            "epoch_anchor_us": int(os.environ["CDDAP_EPOCH_ANCHOR_US"]),
            "netem": sc["netem"] if mode == "netem" else None,
            "emu": sc["emu"] if mode == "emu" else None,
            "started_utc": datetime.datetime.now(
                datetime.timezone.utc).isoformat()}
    cmdlog.write("\n# %s rep %d seed %d (%s)\n" % (name, rep, seed, mode))
    py = [sys.executable, "-u"]
    with Impair(mode, sc, a, seed, run_dir, cmdlog) as imp:
        pcap = None
        if rep <= a.pcap_runs:
            pcap = start_pcap(os.path.join(run_dir, "capture.pcap"),
                              [a.port, imp.client_port])
        server = subprocess.Popen(
            py + [os.path.join(SRC, "server.py"), "--port", str(a.port),
                  "--clients", str(a.clients), "--rounds", str(a.rounds),
                  "--lead-ms", str(lead), "--quiet",
                  "--outdir", os.path.relpath(os.path.join(run_dir, "server"),
                                              SRC)],
            stdout=open(os.path.join(run_dir, "server.stdout"), "w"),
            stderr=subprocess.STDOUT, cwd=SRC)
        time.sleep(0.4)

        def client(i, tag=""):
            return subprocess.Popen(
                py + [os.path.join(SRC, "client.py"), "--port",
                      str(imp.client_port), "--name", "c%d" % i,
                      "--skew-ms", str(skews[i - 1]),
                      "--drift-ppm", str(drifts[i - 1]),
                      "--estimator", a.estimator, "--quiet",
                      "--outdir", os.path.relpath(os.path.join(
                          run_dir, "client%d%s" % (i, tag)), SRC)],
                stdout=open(os.path.join(run_dir, "client%d%s.stdout"
                                         % (i, tag)), "w"),
                stderr=subprocess.STDOUT, cwd=SRC)
        procs = [client(i) for i in range(1, a.clients + 1)]

        if sc["check"] == "churn":
            time.sleep(a.churn_kill_s)
            meta["injected_malformed"] = inject_malformed(a.port)
            procs[-1].kill()
            procs[-1].wait()
            meta["killed_client"] = a.clients
            time.sleep(a.churn_down_s)
            procs.append(client(a.clients, "_restart"))

        budget = 30 + a.rounds * (lead / 1000.0 + 2.5)
        try:
            server.wait(timeout=budget)
        except subprocess.TimeoutExpired:
            print("  [error] server did not finish within %.0f s" % budget)
            server.kill()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        if pcap:
            time.sleep(0.2)
            pcap.terminate()
            pcap.wait()
    with open(os.path.join(run_dir, "run_meta.json"), "w") as f:
        json.dump(meta, f, indent=2)
    try:
        m, _, _ = analyze.evaluate_run(run_dir)
        print("  %-12s rep%d seed%-4d %s  %s" % (name, rep, seed, m["verdict"],
                                                 m["why"]))
    except Exception as e:                       # keep the batch going
        print("  %-12s rep%d seed%-4d ERROR evaluating: %s" % (name, rep,
                                                               seed, e))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--scenarios", default="all",
                    help="comma list, 'all' or 'required' (default all)")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--extra-reps", type=int, default=2,
                    help="repetitions for late_stress / churn")
    ap.add_argument("--rounds", type=int, default=50)
    ap.add_argument("--clients", type=int, default=4)
    ap.add_argument("--lead-ms", type=int, default=500)
    ap.add_argument("--port", type=int, default=9999)
    ap.add_argument("--seed", type=int, default=100,
                    help="base seed; repetition k uses seed + k")
    ap.add_argument("--max-skew-ms", type=int, default=500)
    ap.add_argument("--max-drift-ppm", type=float, default=50.0)
    ap.add_argument("--estimator", default="adaptive",
                    choices=["adaptive", "minrtt", "mean", "latest"])
    ap.add_argument("--pcap-runs", type=int, default=2,
                    help="capture pcap for the first N reps of each scenario")
    ap.add_argument("--impair", choices=["auto", "netem", "emu"],
                    default="auto")
    ap.add_argument("--churn-kill-s", type=float, default=14.0)
    ap.add_argument("--churn-down-s", type=float, default=5.0)
    ap.add_argument("--outroot", default=os.path.join(ROOT, "results"))
    ap.add_argument("--tag", default="")
    a = ap.parse_args()

    if a.scenarios == "all":
        names = list(SCENARIOS)
    elif a.scenarios == "required":
        names = REQUIRED
    else:
        names = [s.strip() for s in a.scenarios.split(",")]
        bad = [n for n in names if n not in SCENARIOS]
        if bad:
            ap.error("unknown scenario(s): %s" % ", ".join(bad))

    mode = a.impair
    if mode in ("auto", "netem"):
        usable = netem_usable()
        if mode == "netem" and not usable:
            sys.exit("netem not usable here (needs Linux, root and the "
                     "sch_netem module); try --impair emu")
        mode = "netem" if usable else "emu"
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y%m%dT%H%M%SZ")
    out_root = os.path.join(a.outroot, "phase2_%s%s" % (
        stamp, "_" + a.tag if a.tag else ""))
    os.makedirs(out_root)
    # one step-free timebase for every process of the batch (see clock.py)
    os.environ["CDDAP_EPOCH_ANCHOR_US"] = str(
        time.time_ns() // 1000 - time.perf_counter_ns() // 1000)
    print("impairment mode:", mode)
    print("output:", out_root)
    cmdlog = open(os.path.join(out_root, "netem_commands.txt"), "w")
    cmdlog.write("# Impairment commands actually executed (mode: %s)\n" % mode)
    if mode == "emu":
        cmdlog.write("# netem was not available; impair_proxy.py reproduced "
                     "the netem model. Equivalent netem commands:\n")
        for n in names:
            if SCENARIOS[n]["netem"]:
                cmdlog.write("#   %-12s sudo tc qdisc add dev lo root netem "
                             "%s\n" % (n, SCENARIOS[n]["netem"]))
    try:
        for n in names:
            sc = SCENARIOS[n]
            reps = a.extra_reps if sc.get("extra") else a.reps
            print("\n== %s: %s (%d reps)" % (n, sc["desc"], reps))
            for k in range(1, reps + 1):
                run_one(n, sc, k, a.seed + k, a, mode, out_root, cmdlog)
                cmdlog.flush()
                time.sleep(0.5)
    finally:
        if mode == "netem":
            subprocess.run(["tc", "qdisc", "del", "dev", "lo", "root"],
                           capture_output=True)
        cmdlog.close()
    print("\n== summary")
    runs = analyze.summarize(out_root)
    fails = [r for r in runs if r["verdict"] != "PASS"]
    print("%d/%d runs PASS. Details: %s" % (len(runs) - len(fails), len(runs),
                                           os.path.join(out_root,
                                                        "summary.md")))
    if os.environ.get("SUDO_UID") and hasattr(os, "chown"):
        uid, gid = int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"])
        for d, _, files in os.walk(out_root):
            os.chown(d, uid, gid)
            for f in files:
                os.chown(os.path.join(d, f), uid, gid)
    sys.exit(0 if not fails else 1)


if __name__ == "__main__":
    main()
