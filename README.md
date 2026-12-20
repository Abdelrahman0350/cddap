# CHRONOBREACH v1 — Coordinated Deadline-Driven Action Protocol (CDDAP)

**Computer Networks Major Task, Fall 2026 · Project 3 · Phase 2: Feature Completion & Tests**

| Team member | ID |
| --- | --- |
| `Abdelrahman Amro Hussein` | `24P0350` |
| `Omar Ramy Salama` | `24P0252` |
| `Aly Ahmed Eltallawy` | `24P0279` |
| `Ahmed Baher Amir` | `24P0274` |
| `Ali Hassan Ali Koura` | `23P0126` |

---

## 1. What this is

A UDP protocol in which one **server** (the time authority) commands four **clients** to execute an action at the same instant.

1. Each client keeps measuring its clock offset to the server with four-timestamp probes, for the whole session.
2. The server sends `EXECUTE_AT` with an absolute target time in server time.
3. Each client executes when its offset-corrected clock reaches the target, then reports `ACTION_CONFIRM`.
4. A command that arrives after its deadline is dropped and reported as `DEADLINE_MISS`.

### New in Phase 2

| Area | Phase 1 | Phase 2 |
| --- | --- | --- |
| Clock sync | 8 probes once at start, min-RTT sample | continuous, asynchronous probing; **adaptive-subset rolling average** over 32 samples; **adaptive probe rate** |
| Clock model | constant skew | skew **+ drift** (±50 ppm), so periodic resync is required |
| `EXECUTE_AT` | sent once | acknowledged (`EXEC_ACK`); **deadline-aware retransmission** until target + 300 ms |
| Late packets | dropped locally | dropped, logged **and reported reliably** (`DEADLINE_MISS`) |
| `ACTION_CONFIRM` | fire-and-forget | retransmitted until `CONFIRM_ACK` |
| Start of rounds | fixed settle delay | server waits until every client reports ≥ 8 samples (piggybacked sync report) |
| Errors | malformed packets | + client crash detection, rejoin by name, re-registration after server restart |
| Measurement | divergence from reported offsets (hides offset errors) | **ground-truth** divergence from the shared host clock, plus the reported view |
| Tests | baseline only | 4 required netem scenarios + 2 extra, 5 reps, pcaps, CSVs, analysis, plots |

The full specification of these changes is in [`docs/MINI_RFC_PHASE2.md`](docs/MINI_RFC_PHASE2.md) (sections 3′ and 4–7).

## 2. Requirements

- Python **3.10+** (tested with 3.13). On Windows use **3.13+**, which has a microsecond-resolution `time.time()`.
- Standard library only for the protocol and the test runner.
- Linux or WSL2 with `iproute2` (`tc`) and `tcpdump` for the official netem runs (root needed).
- Optional: `pip install matplotlib` for the plots.

## 3. Folder layout

```
cddap/
├── src/
│   ├── protocol.py          # header, message types, payload codecs, packet log
│   ├── clock.py             # skew+drift clock, offset math, adaptive estimator, precise wait
│   ├── server.py            # time authority and breach coordinator
│   └── client.py            # clock-synchronised executor
├── scripts/
│   ├── run_experiments.py   # all scenarios: netem/emulator, pcap, 5 reps, verdicts
│   ├── run_experiments.sh   # same, forced to real netem (asks for sudo)
│   ├── analyze.py           # metrics, min/median/max, acceptance, plots
│   ├── pcap_decode.py       # prints CHRONOBREACH packets from a pcap
│   ├── chronobreach.lua     # Wireshark dissector (display filter prefix: cbr.)
│   ├── impair_proxy.py      # user-space netem stand-in (only when netem is missing)
│   ├── estimator_sim.py     # offline comparison of the offset estimators (RFC 5.2)
│   └── run_baseline.py      # baseline scenario only (Phase 1 entry point)
├── docs/
│   └── MINI_RFC_PHASE2.md   # Mini-RFC sections 3′ and 4–7
├── results/                 # one folder per experiment batch
└── README.md
```

## 4. Running the Phase 2 tests

From the project root, on Linux / WSL2:

```bash
sudo python3 scripts/run_experiments.py          # everything (~20 min)
# or
./scripts/run_experiments.sh                     # same, refuses to run without netem
```

Useful options:

| Option | Meaning | Default |
| --- | --- | --- |
| `--scenarios` | comma list, `required`, or `all` | `all` |
| `--reps N` | repetitions per required scenario | 5 |
| `--extra-reps N` | repetitions for `late_stress` and `churn` | 2 |
| `--rounds N` | coordinated commands per run | 50 |
| `--seed S` | base seed; repetition *k* uses S + *k* | 100 |
| `--pcap-runs N` | capture the first N reps of each scenario | 2 |
| `--impair` | `auto`, `netem` or `emu` | `auto` |
| `--estimator` | `adaptive`, `minrtt`, `mean` or `latest` (for comparisons) | `adaptive` |

Without root or netem (Windows, containers) the same command falls back to the user-space emulator: `python3 scripts/run_experiments.py --impair emu`. **Submit results produced with netem.**

The script prints one PASS/FAIL line per run and exits 0 only if every run passed.

### Scenarios

| Scenario | netem on `lo` | Passes when |
| --- | --- | --- |
| `baseline` | none | every command: all 4 execute within 5 ms of each other |
| `delay50` | `delay 50ms` | every execution within ±15 ms of the target |
| `jitter` | `delay 40ms 20ms` | every execution within ±25 ms (rolling offset estimate) |
| `bursty_loss` | `loss 5% 10%` | no late command executed; every late arrival logged and reported |
| `late_stress` (extra) | `delay 350ms`, lead 300 ms | all 200 commands dropped as late and reported |
| `churn` (extra) | none; client 4 killed and restarted, 5 malformed packets | death detected, rejoin, recovery |

Applying netem by hand:

```bash
sudo tc qdisc add dev lo root netem delay 50ms          # symmetric delay
sudo tc qdisc change dev lo root netem delay 40ms 20ms  # jitter
sudo tc qdisc change dev lo root netem loss 5% 10%      # bursty (correlated) loss
sudo tc qdisc show dev lo
sudo tc qdisc del dev lo root                           # remove
```

## 5. Output

**Official Phase 2 results:** `results/phase2_20261220T165748Z_netem4/`, produced with real `tc netem` on WSL2 Ubuntu 22.04 (kernel 6.18 WSL2, Python 3.10.12, 24 vCPUs). 24/24 runs pass; see `summary.md` there.


Each batch creates `results/phase2_<UTC time>[_tag]/`:

| File | Contents |
| --- | --- |
| `summary.md`, `summary.csv` | per scenario: min / median / max of every metric over the reps, PASS count |
| `runs.csv` | one row per run with all metrics and the verdict |
| `commands.csv` | one row per command: true and reported divergence, executed/missed/lost |
| `netem_commands.txt` | every `tc` command executed, with `tc qdisc show` output |
| `plots/` | divergence box plot, offset-error CDF per estimator, offset error over time |
| `<scenario>/rep<k>_seed<s>/` | one run: |
| ├ `run_meta.json` | Python, OS, arguments, client skews and drifts, impairment |
| ├ `capture.pcap` | first 2 reps only |
| ├ `server/round_summary.csv` | per command: executed / missed / lost / dead, retransmissions, reported divergence |
| ├ `server/server_exec.csv` | per command per client: final state, transmissions, offset, confidence, lateness |
| ├ `server/server_sync.csv` | every client's piggybacked offset / srtt / jitter over time |
| ├ `server/server_packets.csv` | every packet sent or received |
| ├ `clientN/client_sync.csv` | every probe: t1–t4, RTT, all four offset estimates, true offset and errors |
| ├ `clientN/client_exec.csv` | every command: local target, receive/exec times, **host-clock exec time**, true error, status |
| ├ `clientN/client_packets.csv` | every packet sent or received |
| └ `*.log`, `*.stdout`, `*_summary.json` | readable logs and counters |

Re-analyse a batch: `python3 scripts/analyze.py results/phase2_<stamp>`

## 6. Reading the pcaps

**Wireshark:** load the dissector once with `wireshark -X lua_script:scripts/chronobreach.lua capture.pcap`, or copy it into the personal Lua plugins folder (Help → About Wireshark → Folders). Packets on UDP 9999 then show as CHRONOBREACH with every field decoded. Useful filters: `cbr.retx == 1`, `cbr.type == 5` (EXECUTE_AT), `cbr.type == 9` (DEADLINE_MISS), `cbr.seq == 15 && cbr.client_id == 4`. Wireshark does not run Lua plugins as root, so open the pcap as your normal user.

**Command line** (no Wireshark needed):

```bash
python3 scripts/pcap_decode.py results/.../capture.pcap --limit 40                      # first packets
python3 scripts/pcap_decode.py results/.../capture.pcap --retx                          # commands that needed retransmission
python3 scripts/pcap_decode.py results/.../capture.pcap --seq 7 --types EXECUTE_AT,EXEC_ACK,ACTION_CONFIRM,CONFIRM_ACK
```

## 7. Running the processes by hand

Five terminals in `src/`. Start the server first:

```bash
python3 server.py --clients 4 --rounds 50 --outdir ../results/manual/server
python3 client.py --name c1 --skew-ms 0    --drift-ppm 20  --outdir ../results/manual/client1
python3 client.py --name c2 --skew-ms -363 --drift-ppm -35 --outdir ../results/manual/client2
python3 client.py --name c3 --skew-ms 82   --drift-ppm 5   --outdir ../results/manual/client3
python3 client.py --name c4 --skew-ms 367  --drift-ppm -12 --outdir ../results/manual/client4
```

The server waits up to 40 s for all clients to register and synchronise. Run any file with `--help` for every option.

## 8. Troubleshooting

| Problem | Fix |
| --- | --- |
| `Address already in use` | an old run is still alive: `pkill -f server.py; pkill -f impair_proxy.py` |
| netem left on after a crash | `sudo tc qdisc del dev lo root` |
| `netem not usable here` | load the module (`sudo modprobe sch_netem`) or use `--impair emu` |
| Results owned by root | the runner hands them back to the sudo user; otherwise `sudo chown -R $USER results` |
| Baseline divergence of a few ms | other CPU-heavy programs are running; four clients wake at the same instant |
| Rounds marked UNCONFIRMED, or every client late by the same amount (WSL2) | the system clock was stepped; the code uses a monotonic timebase, so rerun with the current `src/clock.py` |
| Windows firewall prompt | allow Python on private networks (first run only) |
