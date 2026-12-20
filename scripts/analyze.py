"""
Turns raw run folders into metrics, acceptance verdicts and plots.

  python3 scripts/analyze.py results/phase2_<stamp>

Writes into that folder:
  runs.csv       one row per run (every metric + PASS/FAIL)
  commands.csv   one row per command per run (true + reported divergence)
  summary.csv    per scenario: min / median / max of each metric over reps
  summary.md     the same, readable
  plots/*.png    only if matplotlib is installed

Ground truth: all processes share one host clock, so each client's
exec_wall_us is directly comparable with the server's target. The
"reported" numbers are what the protocol itself can see (client clock +
its own offset estimate), which cannot reveal offset errors.

Complexity: O(P + E) time for P logged probes and E execution rows;
O(E) memory for one run at a time.
"""
import csv
import glob
import json
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))
from clock import percentile  # noqa: E402

KEY_METRICS = [
    "true_div_median_ms", "true_div_max_ms", "max_abs_true_error_ms",
    "reported_div_median_ms", "deadline_miss_count", "lost_count",
    "false_exec_count", "offset_err_p95_adaptive_ms",
    "offset_err_p95_minrtt_ms", "offset_err_p95_mean_ms",
    "offset_err_p95_latest_ms",
    "rtt_mean_ms", "rtt_std_ms", "rtt_variance_ms2", "execute_at_retx",
    "report_retx", "sync_overhead_pct"]


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def fnum(x):
    return float(x) if x not in ("", None) else None


def evaluate_run(run_dir):
    meta = json.load(open(os.path.join(run_dir, "run_meta.json")))
    sc = meta["scenario_cfg"]
    srv = json.load(open(os.path.join(run_dir, "server", "server_summary.json")))
    rounds = read_csv(os.path.join(run_dir, "server", "round_summary.csv"))
    n_rounds = len(rounds)
    clients = sorted(glob.glob(os.path.join(run_dir, "client[0-9]*")))
    clients = [c for c in clients if os.path.isdir(c)]

    per_seq = {}                         # seq -> list of exec_wall - target
    exec_rows, miss_rows, false_exec, false_miss = [], [], 0, 0
    err_by_est = {"adaptive": [], "minrtt": [], "mean": [], "latest": []}
    rtts_ms, rtt_var_ms2, rtt_std_ms = [], [], []
    report_retx, dup_exec, client_misses = 0, 0, 0
    offsets = {}
    for cdir in clients:
        name = os.path.basename(cdir)
        for r in read_csv(os.path.join(cdir, "client_exec.csv")):
            target = int(r["target_server_us"])
            recv_true_late = int(r["recv_wall_us"]) - target
            if r["status"] == "EXECUTED":
                err = int(r["true_error_us"]) / 1000.0
                exec_rows.append(err)
                per_seq.setdefault(int(r["seq"]), []).append(err)
                if recv_true_late > 0:
                    false_exec += 1      # arrived late but was executed
            else:
                miss_rows.append(recv_true_late / 1000.0)
                client_misses += 1
                if recv_true_late < -int(r["bound_us"] or 0):
                    false_miss += 1      # was surely in time but dropped
        sync = read_csv(os.path.join(cdir, "client_sync.csv"))
        if sync:
            rt = [int(s["rtt_us"]) / 1000.0 for s in sync]
            rtts_ms += rt
            if len(rt) > 1:
                rtt_var_ms2.append(statistics.pvariance(rt))
                rtt_std_ms.append(statistics.pstdev(rt))
            steady = sync[8:] or sync
            for est in err_by_est:
                err_by_est[est] += [abs(int(s["err_%s_us" % est])) / 1000.0
                                    for s in steady]
            offsets[name] = {
                "final_offset_ms": int(sync[-1]["est_adaptive_us"]) / 1000.0,
                "final_true_offset_ms": int(sync[-1]["true_offset_us"]) / 1000.0,
                "final_offset_err_ms": int(sync[-1]["err_adaptive_us"]) / 1000.0}
        cs = os.path.join(cdir, "client_summary.json")
        if os.path.exists(cs):
            s = json.load(open(cs))
            report_retx += s.get("report_retx", 0)
            dup_exec += s.get("dup_execute_at", 0)

    true_divs = {seq: max(v) - min(v) for seq, v in per_seq.items()
                 if len(v) >= 2}
    rep_divs = {int(r["round"]): fnum(r["reported_divergence_ms"])
                for r in rounds}
    commands = []
    for r in rounds:
        seq = int(r["round"])
        commands.append({"round": seq, "executed": int(r["executed"]),
                         "missed": int(r["missed"]), "lost": int(r["lost"]),
                         "dead": int(r["dead"]),
                         "true_divergence_ms": true_divs.get(seq),
                         "reported_divergence_ms": rep_divs.get(seq)})

    pk = read_csv(os.path.join(run_dir, "server", "server_packets.csv"))
    sync_b = sum(int(p["bytes"]) for p in pk
                 if p["msg_type"] in ("DATA", "ACK"))
    all_b = sum(int(p["bytes"]) for p in pk) or 1

    td = sorted(v for v in true_divs.values() if v is not None)
    rd = sorted(v for v in rep_divs.values() if v is not None)
    n_clients = meta["args"]["clients"]
    m = {
        "scenario": meta["scenario"], "rep": meta["rep"],
        "seed": meta["seed"], "mode": meta["impair_mode"],
        "rounds": n_rounds,
        "executed": len(exec_rows),
        "full_rounds": sum(1 for c in commands
                           if c["executed"] == n_clients),
        "true_div_median_ms": statistics.median(td) if td else None,
        "true_div_p95_ms": percentile(td, 95) if td else None,
        "true_div_max_ms": td[-1] if td else None,
        "max_abs_true_error_ms": max((abs(e) for e in exec_rows),
                                     default=None),
        "reported_div_median_ms": statistics.median(rd) if rd else None,
        "reported_div_max_ms": rd[-1] if rd else None,
        "deadline_miss_count": client_misses,
        "server_missed": srv["missed"],
        "lost_count": srv["lost"],
        "unconfirmed": srv["unconfirmed"],
        "false_exec_count": false_exec,
        "false_miss_count": false_miss,
        "offset_err_p95_adaptive_ms": percentile(err_by_est["adaptive"], 95),
        "offset_err_p95_minrtt_ms": percentile(err_by_est["minrtt"], 95),
        "offset_err_p95_mean_ms": percentile(err_by_est["mean"], 95),
        "offset_err_p95_latest_ms": percentile(err_by_est["latest"], 95),
        "rtt_mean_ms": statistics.mean(rtts_ms) if rtts_ms else None,
        "rtt_std_ms": max(rtt_std_ms) if rtt_std_ms else None,
        "rtt_variance_ms2": max(rtt_var_ms2) if rtt_var_ms2 else None,
        "execute_at_retx": srv["execute_at_retx"],
        "report_retx": report_retx,
        "dup_execute_at": dup_exec,
        "deaths": srv["deaths"], "rejoins": srv["rejoins"],
        "malformed": srv["malformed"],
        "sync_overhead_pct": 100.0 * sync_b / all_b,
    }
    m["verdict"], m["why"] = verdict(sc, m, commands, n_clients, meta)
    return m, commands, offsets


def verdict(sc, m, commands, n, meta):
    kind, tol = sc["check"], sc.get("tol_ms")
    every = m["rounds"] == meta["args"]["rounds"]
    full = m["full_rounds"] == m["rounds"]
    if not every:
        return "FAIL", "only %d of %d rounds ran" % (m["rounds"],
                                                    meta["args"]["rounds"])
    if kind == "divergence":
        ok = full and m["true_div_max_ms"] <= tol
        return ("PASS" if ok else "FAIL",
                "max true divergence %.3f ms (limit %.1f), %d/%d full rounds"
                % (m["true_div_max_ms"], tol, m["full_rounds"], m["rounds"]))
    if kind == "error":
        ok = full and m["max_abs_true_error_ms"] <= tol
        return ("PASS" if ok else "FAIL",
                "max |exec - target| %.3f ms (limit +/-%.1f), %d/%d full rounds"
                % (m["max_abs_true_error_ms"], tol, m["full_rounds"],
                   m["rounds"]))
    if kind == "loss":
        accounted = m["executed"] + m["deadline_miss_count"] + m["lost_count"] \
            + m["unconfirmed"] >= m["rounds"] * n
        ok = (m["false_exec_count"] == 0 and accounted
              and m["server_missed"] == m["deadline_miss_count"]
              and (m["max_abs_true_error_ms"] or 0) <= tol)
        return ("PASS" if ok else "FAIL",
                "late executed=%d, misses client/server=%d/%d, lost=%d, "
                "max |err| %.3f ms" % (m["false_exec_count"],
                                       m["deadline_miss_count"],
                                       m["server_missed"], m["lost_count"],
                                       m["max_abs_true_error_ms"] or 0))
    if kind == "late":
        ok = (m["executed"] == 0 and m["deadline_miss_count"] == m["rounds"] * n
              and m["server_missed"] == m["rounds"] * n)
        return ("PASS" if ok else "FAIL",
                "executed=%d, misses client/server=%d/%d of %d"
                % (m["executed"], m["deadline_miss_count"], m["server_missed"],
                   m["rounds"] * n))
    if kind == "churn":
        after = [c for c in commands if c["round"] > m["rounds"] * 0.75]
        recovered = all(c["executed"] == n for c in after)
        ok = (m["deaths"] >= 1 and m["rejoins"] >= 1 and recovered
              and m["malformed"] == meta.get("injected_malformed", 0)
              and all(c["executed"] >= n - 1 for c in commands))
        return ("PASS" if ok else "FAIL",
                "deaths=%d rejoins=%d malformed=%d recovered=%s"
                % (m["deaths"], m["rejoins"], m["malformed"], recovered))
    return "?", "unknown check"


def fmt(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return "%.3f" % v
    return str(v)


def summarize(root):
    runs, cmds = [], []
    for meta_path in sorted(glob.glob(os.path.join(root, "*", "rep*",
                                                   "run_meta.json"))):
        d = os.path.dirname(meta_path)
        try:
            m, c, _ = evaluate_run(d)
        except (OSError, KeyError, ValueError) as e:
            print("[warn] cannot evaluate %s: %s" % (d, e))
            continue
        runs.append(m)
        cmds += [{"scenario": m["scenario"], "rep": m["rep"], **x} for x in c]
    if not runs:
        print("no runs found under", root)
        return []
    cols = list(runs[0].keys())
    with open(os.path.join(root, "runs.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, cols)
        w.writeheader()
        w.writerows({k: fmt(v) for k, v in r.items()} for r in runs)
    with open(os.path.join(root, "commands.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, list(cmds[0].keys()))
        w.writeheader()
        w.writerows({k: fmt(v) for k, v in r.items()} for r in cmds)

    pref = ["baseline", "delay50", "jitter", "bursty_loss", "late_stress",
            "churn"]
    order = sorted({r["scenario"] for r in runs},
                   key=lambda s: (pref.index(s) if s in pref else 99, s))
    rows, md = [], ["# Phase 2 results: %s\n" % os.path.basename(root.rstrip("/")),
                    "Each cell is **min / median / max** over repetitions.\n"]
    for sc in order:
        rs = [r for r in runs if r["scenario"] == sc]
        passed = sum(r["verdict"] == "PASS" for r in rs)
        md.append("## %s  (%d/%d runs PASS, mode: %s)\n"
                  % (sc, passed, len(rs), rs[0]["mode"]))
        md.append("| metric | min | median | max |")
        md.append("| --- | --- | --- | --- |")
        for k in KEY_METRICS:
            vals = sorted(r[k] for r in rs if r[k] is not None)
            if not vals:
                continue
            trio = (vals[0], statistics.median(vals), vals[-1])
            rows.append({"scenario": sc, "metric": k,
                         "min": fmt(float(trio[0])),
                         "median": fmt(float(trio[1])),
                         "max": fmt(float(trio[2])), "runs": len(vals),
                         "pass": "%d/%d" % (passed, len(rs))})
            md.append("| %s | %s | %s | %s |" % ((k,) + tuple(
                fmt(float(x)) for x in trio)))
        md.append("")
        for r in rs:
            md.append("- rep %s (seed %s): **%s**: %s"
                      % (r["rep"], r["seed"], r["verdict"], r["why"]))
        md.append("")
    with open(os.path.join(root, "summary.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, ["scenario", "metric", "min", "median", "max",
                               "runs", "pass"])
        w.writeheader()
        w.writerows(rows)
    with open(os.path.join(root, "summary.md"), "w") as f:
        f.write("\n".join(md))
    plot(root, runs, cmds, order)
    return runs


def plot(root, runs, cmds, order):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("[info] matplotlib not installed; skipping plots")
        return
    out = os.path.join(root, "plots")
    os.makedirs(out, exist_ok=True)
    plt.rcParams.update({"figure.dpi": 130, "axes.grid": True,
                         "grid.alpha": 0.3, "axes.spines.top": False,
                         "axes.spines.right": False})

    scs = [s for s in order if any(c["scenario"] == s and
                                   c["true_divergence_ms"] is not None
                                   for c in cmds)]
    if scs:
        fig, ax = plt.subplots(figsize=(7, 3.6))
        data = [[c["true_divergence_ms"] for c in cmds if c["scenario"] == s
                 and c["true_divergence_ms"] is not None] for s in scs]
        ax.boxplot(data, showfliers=True)
        ax.set_xticks(range(1, len(scs) + 1), scs)
        ax.set_ylabel("true execution divergence (ms)")
        ax.set_title("Execution divergence per command, all repetitions")
        fig.tight_layout()
        fig.savefig(os.path.join(out, "divergence_by_scenario.png"))
        plt.close(fig)

    for sc in [s for s in ("jitter", "delay50", "baseline") if s in order]:
        runs_dir = sorted(glob.glob(os.path.join(root, sc, "rep*")))
        if not runs_dir:
            continue
        errs = {"latest": [], "mean": [], "minrtt": [], "adaptive": []}
        for d in runs_dir:
            for cdir in glob.glob(os.path.join(d, "client[0-9]*")):
                for s in read_csv(os.path.join(cdir, "client_sync.csv"))[8:]:
                    for k in errs:
                        errs[k].append(abs(int(s["err_%s_us" % k])) / 1000.0)
        fig, ax = plt.subplots(figsize=(6, 3.6))
        for k, lab in (("latest", "latest sample"), ("mean", "rolling mean"),
                       ("minrtt", "4 lowest-RTT mean"),
                       ("adaptive", "adaptive subset (used)")):
            v = sorted(errs[k])
            if v:
                ax.plot(v, [(i + 1) / len(v) for i in range(len(v))],
                        label=lab)
        ax.set_xlabel("|offset estimate - true offset| (ms)")
        ax.set_ylabel("CDF")
        ax.set_title("Clock offset error by estimator (%s)" % sc)
        ax.legend()
        fig.tight_layout()
        fig.savefig(os.path.join(out, "offset_error_cdf_%s.png" % sc))
        plt.close(fig)

        first = runs_dir[0]
        fig, ax = plt.subplots(figsize=(7, 3.6))
        for cdir in sorted(glob.glob(os.path.join(first, "client[0-9]*"))):
            s = read_csv(os.path.join(cdir, "client_sync.csv"))
            if not s:
                continue
            t0 = int(s[0]["wall_us"])
            t = [(int(r["wall_us"]) - t0) / 1e6 for r in s]
            ax.plot(t, [int(r["err_adaptive_us"]) / 1000.0 for r in s],
                    label=os.path.basename(cdir))
        ax.set_xlabel("time since first probe (s)")
        ax.set_ylabel("offset error (ms)")
        ax.set_title("calculated_clock_offset minus true offset (%s, %s)"
                     % (sc, os.path.basename(first)))
        ax.legend(ncol=4, fontsize=8)
        fig.tight_layout()
        fig.savefig(os.path.join(out, "offset_error_timeline_%s.png" % sc))
        plt.close(fig)
    print("plots written to", out)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: analyze.py <results/phase2_...>")
    for r in summarize(sys.argv[1]):
        print("%-12s rep%s %s  %s" % (r["scenario"], r["rep"], r["verdict"],
                                     r["why"]))
