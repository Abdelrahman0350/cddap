# CHRONOBREACH v1 — Mini-RFC, Phase 2 update

**Coordinated Deadline-Driven Action Protocol (CDDAP) · Computer Networks Major Task, Fall 2026 · Project 3**

This document adds sections 4–7 to the Phase 1 draft (sections 1–3). Section 3 is reissued as **3′** because Phase 2 fills the message types that v1 reserved (8–10) and defines every payload. The header layout and the version number do not change, so Phase 1 packets still decode.

---

## 3′. Message Formats (update)

### 3′.1 Header (unchanged, 18 bytes, `struct.pack('!BBHIBBQ', ...)`)

| Offset | Size (bits) | Field | Description |
| --- | --- | --- | --- |
| 0 | 4 | Version | `1` |
| 0 | 4 | MsgType | see 3′.2 |
| 1 | 8 | Flags | bit 0 = `RETX` (this datagram is a retransmission); bits 1–7 reserved, sent as 0 |
| 2 | 16 | ClientID | assigned by the server in `INIT_ACK`; 0 before registration |
| 4 | 32 | SeqNum | probe number (`DATA`/`ACK`) or command number (`EXECUTE_AT` family) |
| 8 | 8 | Action_Command | 0 = NONE, 1 = BREACH |
| 9 | 8 | Payload_Length | bytes after the header (0–238) |
| 10 | 64 | Timestamp | unsigned microseconds since the Unix epoch; its meaning depends on MsgType |

A datagram is at most 256 bytes. A receiver drops (and logs) a datagram that is shorter than 18 bytes, longer than 256 bytes, has Version ≠ 1, an unknown MsgType, or a Payload_Length that does not match the bytes received. The server answers such a datagram with `ERROR(BAD_PACKET)`.

### 3′.2 Message types and payloads

| Type | Name | Dir | Timestamp field | Payload (`struct` format) | Size |
| --- | --- | --- | --- | --- | --- |
| 0 | INIT | C→S | client local time | client name, UTF-8, ≤ 32 B | ≤ 50 B |
| 1 | INIT_ACK | S→C | server time | `!HHH` clients, lead_ms, min_samples | 24 B |
| 2 | DATA (sync probe) | C→S | **t1** | `!qIIH` offset_us, srtt_us, rtt_std_us, samples | 36 B |
| 3 | ACK (probe reply) | S→C | t3 | `!QQ` **t2**, **t3** | 34 B |
| 4 | ERROR | S→C | server time | `!B` code: 1 BAD_PACKET, 2 SESSION_FULL, 3 NOT_REGISTERED | 19 B |
| 5 | EXECUTE_AT | S→C | **target time (server clock)** | `!B` attempt number | 19 B |
| 6 | ACTION_CONFIRM | C→S | local execution time | `!qI` offset_used_us, conf_us | 30 B |
| 7 | FIN | S→C | server time | — | 18 B |
| 8 | EXEC_ACK *(new)* | C→S | local receive time | — | 18 B |
| 9 | DEADLINE_MISS *(new)* | C→S | local receive time | `!Q` lateness_us | 26 B |
| 10 | CONFIRM_ACK *(new)* | S→C | server time | — | 18 B |
| 11–15 | reserved | | | | |

Two of these fields are original to this design:

- **Piggybacked sync report (in `DATA`).** Every probe tells the server the client's current offset estimate, smoothed RTT, RTT jitter and sample count. The server uses it to gate the first command on every client being synchronised, to pick a per-client retransmission timeout without measuring RTT itself, and to log `calculated_clock_offset` for all clients in one place (`server_sync.csv`).
- **Confidence field (in `ACTION_CONFIRM`).** `conf_us` is ±2·SE of the offset estimate the client executed with (section 5.2), so every execution report carries its own error bar.

---

## 4. Communication Procedures

### 4.1 Session start (registration)

```
Client                                   Server
  | INIT(name)                    ------>  |  assigns ClientID (or re-binds a known name)
  |                   <------ INIT_ACK(id) |  carries clients, lead_ms, min_samples
```

1. The client sends `INIT` and retransmits it with exponential backoff (0.3 s, 0.6 s, 1.2 s, …, capped at 3 s; at most 12 tries).
2. The server is idempotent. A repeated `INIT` from a known address gets the same `INIT_ACK` again. An `INIT` from a **known name at a new address** re-binds that ClientID (the client restarted). When all ClientIDs are taken, an unknown name gets `ERROR(SESSION_FULL)`.
3. Server state: `REGISTERING → WAIT_SYNC` once N clients are registered.

### 4.2 Clock synchronisation (continuous for the whole session)

```
Client                                         Server
  | DATA(seq=k, ts=t1, report)       ------>    |  t2 = receive time
  |                                             |  t3 = send time
  |                  <------  ACK(seq=k, t2,t3) |
  t4 = receive time
  RTT = (t4 − t1) − (t3 − t2)       θ = ((t2 − t1) + (t3 − t4)) / 2
```

- A client sends one probe every *I* ms for the whole session. The first 8 go out at 50 ms intervals (fast start), then *I* adapts to the path (section 5.3).
- Probes are asynchronous: the client never blocks on a reply. Replies are matched to the stored t1 by SeqNum, so a reply that arrives out of order or after the next probe is still used. A probe with no reply after 3 s is counted as lost.
- A client is **ready** after 8 good samples. The server leaves `WAIT_SYNC` only when every client's piggybacked report shows ≥ 8 samples, then waits 3 s more and enters `RUNNING`. The 3 s are measured, not arbitrary: on WSL2, with a 1 s settle, every execution that missed by more than 5 ms in 8,000 was command 1 or 2, sent while freshly started processes were still settling.

### 4.3 Coordinated execution (one command)

```
Client                                           Server (RUNNING)
  |        <------ EXECUTE_AT(seq=n, ts=T, attempt=0) |  T = now + lead (500 ms)
  | local deadline L = T − θ̂                          |
  | if receive time ≥ L: drop, go to 4.4              |
  | EXEC_ACK(seq=n)                     ------>       |  stop retransmitting to this client
  | ... sleep until L ...                             |
  | ** execute **                                     |
  | ACTION_CONFIRM(seq=n, ts=exec_local, θ̂, conf) --> |  exec in server time = exec_local + θ̂
  |        <------ CONFIRM_ACK(seq=n)                 |
```

1. The server picks `T = now_server + lead` (lead ∈ [300, 1000] ms, default 500) and sends `EXECUTE_AT` to every live, synchronised client.
2. The client converts T to its own clock with the current estimate θ̂: `L = T − θ̂`. If the receive time is already ≥ L, the deadline has passed (4.4). Otherwise it buffers the command, answers `EXEC_ACK`, and starts a timer thread.
3. The timer sleeps until (spin window + 20 ms) before L, **re-reads θ̂** (it may have improved during the lead time), recomputes L, sleeps until the spin window starts, then yield-spins to L. The spin window is self-calibrated (section 5.4).
4. After executing, the client sends `ACTION_CONFIRM` and retransmits it until `CONFIRM_ACK` arrives (5.1).
5. The round closes when every client has a final state, or at `T + grace + confirm_wait` (300 + 1000 ms). The next round starts 200 ms later. A test run is 50 rounds.

Per-command, per-client state at the server:

```
PENDING --EXEC_ACK--> ACKED --ACTION_CONFIRM--> CONFIRMED
   |                    `--------DEADLINE_MISS--> MISSED
   |---DEADLINE_MISS----------------------------> MISSED
   |---no answer by close time------------------> LOST        (ACKED → UNCONFIRMED)
   (client dead or not yet re-synchronised at round start → DEAD / NOT_READY, not sent)
```

### 4.4 Late packets (deadline miss)

If `EXECUTE_AT` arrives when the client's offset-corrected clock is already at or past the target (`t_recv ≥ T − θ̂`), the client:

1. does **not** execute it and does not send `EXEC_ACK`;
2. logs `DEADLINE_MISS` with the lateness in `client_exec.csv` and `client.log`;
3. reports `DEADLINE_MISS(seq, lateness)` to the server reliably (same retransmission as `ACTION_CONFIRM`).

Any later copy of the same SeqNum is recognised as a duplicate and ignored. The server records the client as `MISSED`, so a late command is never confused with an unreachable client.

### 4.5 Error handling

| Situation | Detection | Reaction |
| --- | --- | --- |
| Malformed datagram | length, version, type and length-field checks (3′.1) | dropped, logged as `MALFORMED`; server replies `ERROR(BAD_PACKET)` |
| Packet from unregistered address | address not in the client table | `ERROR(NOT_REGISTERED)`; the client re-registers (covers a server restart) |
| Client crash | no packet for 3 s (≥ 6 missed probes) | marked `DEAD`; rounds continue without it, nobody waits for it |
| Client restart | `INIT` with a known name from a new address | same ClientID re-bound; marked `NOT_READY` until it reports ≥ 8 samples again |
| Server gone | no packet for 15 s | client exits with code 3 |
| Duplicate `EXECUTE_AT` | SeqNum already seen | not re-executed; `EXEC_ACK` repeated so the server stops |
| Duplicate / stale report | SeqNum already final, or round closed | ignored, `CONFIRM_ACK` repeated so the client stops |
| `EXECUTE_AT` before any clock sample | empty sample window | ignored; the server times it out as `LOST` |

### 4.6 Shutdown

After the last round, the server sends `FIN` three times, 30 ms apart (FIN is idempotent, and three copies make total loss unlikely at 5 % loss). On `FIN` the client finishes any pending execution and report retransmissions (at most 3 s), writes `client_summary.json`, and exits with code 0.

---

## 5. Reliability & Performance Features

### 5.1 Retransmission and timers

| Message | Retransmitted by | Until | Timeout |
| --- | --- | --- | --- |
| `INIT` | client | `INIT_ACK` | 0.3 s × 2ⁿ, cap 3 s, 12 tries |
| `EXECUTE_AT` | server, to each `PENDING` client | `EXEC_ACK` or `DEADLINE_MISS`, but never after T + grace | RTO_c × 2ⁿ (n ≤ 3) |
| `ACTION_CONFIRM`, `DEADLINE_MISS` | client | `CONFIRM_ACK` | RTO × 2ⁿ (n ≤ 4), 8 tries |
| `DATA` probes | not retransmitted (the next probe replaces a lost one) | — | expire after 3 s |
| `FIN` | sent 3× | — | 30 ms apart |

**Server RTO per client** comes from that client's piggybacked report (section 3′.2), so the server needs no RTT measurement of its own:

  RTO_c = clamp(srtt + 4·σ_rtt, 50 ms, 400 ms)

**Client RTO** uses Jacobson's estimator over its probe RTTs:

  srtt ← 7/8·srtt + 1/8·RTT,  rttvar ← 3/4·rttvar + 1/4·|srtt − RTT|,  RTO = clamp(srtt + 4·rttvar, 50 ms, 1 s)

Retransmitted datagrams carry the `RETX` flag, and `EXECUTE_AT` also carries its attempt number. Both make retransmissions visible in pcaps. The server only measures EXEC_ACK round trips from first transmissions (Karn's rule).

**Deadline-aware retransmission (original mechanism).** `EXECUTE_AT` is useless after its deadline, yet the server keeps retransmitting until **T + grace** (300 ms), not just until T. The purpose is closure: if burst loss ate every copy before T, a copy that arrives after T makes the client report `DEADLINE_MISS`. The server then knows the client was reachable but late (`MISSED`) rather than unreachable (`LOST`). After T + grace, retransmission stops, so no stale command lingers in the network.

### 5.2 Clock offset estimation: adaptive-subset rolling average (original mechanism)

One probe gives θ with error (d_up − d_down)/2, which is bounded by ±RTT/2. Each client keeps a rolling window of the last W = 32 samples, dropping samples older than 6 s so clock drift cannot bias the window.

- *Plain rolling mean* averages away symmetric jitter but is dragged by queueing spikes.
- *Min-RTT filter* (NTP-style: trust the lowest-RTT samples) rejects spikes but throws away samples. Under the uniform jitter that netem generates it is *worse* than the mean (it averages only 4 samples).

CHRONOBREACH chooses between them per sample, by standard error:

1. Sort the window by RTT. Candidate subsets are the lowest-k samples for k ∈ {32, 16, 8, 4} (k < n).
2. For each subset compute SE_k = stdev(θ in subset) / √k.
3. Start from the whole window (plain rolling mean). Switch to a smaller subset only if SE_k < c · SE_current, with c = 0.5. Requiring a 2× improvement avoids switching on noise.
4. θ̂ = mean of the chosen subset; confidence = ±2·SE of that subset (≈ 95 %).

The client logs all four estimates (latest, mean, 4-lowest-RTT, adaptive) against the true offset for every probe, so the choice can be checked from the data. An offline simulation runs the same estimator code on 3,000 synthetic windows per delay model (`python3 scripts/estimator_sim.py`). Values are the 95th-percentile |error| for W = 32:

| Delay model (per direction) | latest | rolling mean | 4 lowest-RTT | adaptive |
| --- | --- | --- | --- | --- |
| uniform 40 ± 20 ms (netem jitter) | 15.62 ms | **2.82 ms** | 4.41 ms | 2.95 ms |
| 40 ms + exponential queueing (mean 8 ms) | 12.26 ms | 1.91 ms | **1.01 ms** | 1.40 ms |
| 40 ms + 20 % spikes (mean 30 ms) | 29.88 ms | 4.33 ms | 0.14 ms | **0.11 ms** |

The adaptive estimator is never far from the best estimator for each model, while each fixed estimator fails badly under at least one. The netem runs agree. Under `delay 40ms 20ms` (official batch, median over 5 repetitions), the p95 offset error was 2.86 ms for the mean, 2.93 ms for the adaptive estimator, 4.66 ms for the 4 lowest-RTT samples and 15.51 ms for the latest sample.

### 5.3 Adaptive probe rate (original mechanism)

After the 8 fast-start probes, the probe interval follows the RTT jitter σ (window standard deviation):

  I = clamp( 500 ms / (1 + σ / 1 ms), 100 ms, 500 ms )

On a quiet LAN (σ ≈ 0.1 ms), I ≈ 450 ms, so sync overhead stays low. Under 40 ± 20 ms jitter (σ ≈ 16 ms), I = 100 ms, which fills the 32-sample window five times faster exactly when more samples are needed.

### 5.4 Precise execution (self-calibrating wake-up, original mechanism)

An OS sleep can wake up late. On bare Linux the overshoot is ≈ 50–100 µs. Inside a VM whose idle timers ride the host's 15.6 ms tick (WSL2 on Windows), we measured wake-ups 6–28 ms late. A fixed spin margin is either wasteful on Linux or useless on WSL2, so each client measures its own overshoot:

1. Every sleep is measured: 10 test sleeps of 30 ms at start-up, every wait before a deadline, and the sync thread's idle waits between probes (last 32 kept). The idle waits matter most, because a VM wakes late from long idle sleeps rather than short busy ones; dozens of them happen before the first command.
2. Until 3 long (≥ 100 ms) idle sleeps have been measured, the window is the 80 ms cap: short busy sleeps do not reveal VM timer lag, and on WSL2 the first command otherwise ran 10–24 ms late. After that, spin window = clamp(1.5 · worst overshoot + 0.3 ms, floor, 80 ms). If any single sleep ever overshoots by more than 2 ms, the platform is marked *laggy* and the window stays at 80 ms for the rest of the session. VM timer lag is heavy-tailed: on WSL2 most overshoots were 3–5 ms with occasional 45 ms ones, so a short history cannot bound it, while bare Linux never exceeds ≈ 0.5 ms. The floor is 0.3 ms on Linux, 1 ms on macOS, 2 ms on Windows with Python ≥ 3.11, and 16 ms on older Windows builds.
3. The client sleeps until the window starts, then yield-spins (`sleep(0)`) to the deadline, so the last stretch never depends on the OS timer.

On bare Linux the window settles near 0.45 ms; on WSL2 it grows to cover the host tick. The window used for each command is logged (`spin_margin_us` in `client_exec.csv`).

**Step-free timebase.** Every clock is built on the system-wide monotonic counter, shifted once onto the Unix epoch, and never on the realtime clock (`time.time()`). An operating system may step the realtime clock at any moment: WSL2 does it when it re-syncs with Windows, and so does an NTP daemon. During testing, a +4.2 s step followed by a −4.2 s step made the server close a round 4 s before the clients' deadline. The monotonic counter never jumps, so such steps cannot move a deadline. Timestamps on the wire are still microseconds since the epoch.

### 5.5 Clock model used for testing

Every client clock is `host_clock + skew + drift·(t − t0)`, with skew drawn from ±500 ms and drift from ±50 ppm. Both come from the run seed (client 1 has zero skew). Drift is why synchronisation must be **periodic**: 50 ppm adds 3 ms of error per minute without resync.

---

## 6. Experimental Evaluation Plan

### 6.1 Testbed

One Linux host (or WSL2). The server and 4 clients run as separate processes on the loopback interface. Impairment is applied with `tc netem` on `lo`, which delays or drops every datagram once in each direction. Everything is driven by one script:

```bash
sudo python3 scripts/run_experiments.py              # all scenarios, 5 reps each
sudo python3 scripts/run_experiments.py --scenarios jitter --reps 5
python3 scripts/analyze.py results/phase2_<stamp>    # re-analyse an existing run
```

Each repetition *k* uses seed 100 + *k*, which fixes all client skews and drifts. The first 2 repetitions of every scenario are captured with `tcpdump -i lo`. Repetitions per required scenario: 5. Each repetition runs 50 coordinated commands.

### 6.2 Scenarios and netem commands

Before each run the script removes any root qdisc on `lo`, applies the scenario, prints `tc qdisc show dev lo` into `netem_commands.txt`, and removes it afterwards (also on error).

| Scenario | netem command | Acceptance criterion (judged on ground truth, 6.3) |
| --- | --- | --- |
| Baseline | *(none)* | every command: all 4 executed, max − min ≤ 5 ms |
| Symmetric delay | `sudo tc qdisc add dev lo root netem delay 50ms` | every execution within ±15 ms of T |
| High jitter | `sudo tc qdisc add dev lo root netem delay 40ms 20ms` | adaptive rolling offset in use; every execution within ±25 ms of T |
| Bursty loss | `sudo tc qdisc add dev lo root netem loss 5% 10%` | no command that arrived after its deadline is executed; every late arrival is logged and reported (client misses = server MISSED); executed ones within ±15 ms |
| *Late stress (extra)* | `sudo tc qdisc add dev lo root netem delay 350ms` with lead = 300 ms | all 4 × 50 commands are identified as late, dropped, and reported |
| *Churn (extra)* | *(none)*; client 4 killed at 14 s, restarted 5 s later; 5 malformed datagrams injected | death detected, client re-binds and re-syncs, all clients execute again in the last quarter, 5 malformed packets logged |
| Remove | `sudo tc qdisc del dev lo root` | |

The project text writes the loss profile as "loss 5% burst 10%". netem expresses this as `loss 5% 10%` (5 % loss with 10 % correlation to the previous decision). `loss gemodel` is the alternative for true Gilbert–Elliott bursts.

**Other OSes.** Windows: Clumsy (lag / drop) for development only. Machines without netem (some containers, WSL1): `--impair emu` runs `scripts/impair_proxy.py`, a seeded user-space proxy that implements the same model (uniform jitter with reordering, and netem's correlated-loss generator). Official results use netem.

### 6.3 Measurement method

All processes share the host clock, so the testbed has **ground truth**: each client logs the host time of every execution (`exec_wall_us`) next to its own clock. The protocol never reads it.

| Metric (project name) | How it is computed | Source |
| --- | --- | --- |
| `execution_divergence_ms` | per command: max − min of host execution times across clients (**true**); also the protocol's own view from reported offsets (**reported**) | `client*/client_exec.csv`, `server/round_summary.csv` |
| `calculated_clock_offset` | θ̂ after every probe, plus its error against the true offset, for all four estimators | `client*/client_sync.csv`, `server/server_sync.csv` |
| `deadline_miss_count` | commands dropped as late, per client and in total; cross-checked against the server's `MISSED` count | `client_exec.csv`, `server_exec.csv` |
| `rtt_variance` | variance (ms²) and standard deviation (ms) of probe RTTs per client; the max over clients is reported | `client_sync.csv` |
| extra | max \|exec − T\|, retransmissions, duplicates, lost/unconfirmed, sync overhead (% of bytes) | all of the above |

The **reported** divergence can only show scheduling lateness: a client that executes at `T − θ̂` and reports `exec + θ̂` always appears to hit T. Offset errors are visible only in the true divergence, which is why acceptance uses it.

### 6.4 Statistics and outputs

For every metric the analysis reports **min / median / max over the 5 repetitions** (`summary.csv`, `summary.md`), plus one row per run (`runs.csv`) and one row per command (`commands.csv`). Plots: divergence per scenario (box plot), offset-error CDF per estimator, and offset error over time. Variance between repetitions comes mainly from the seed-dependent skews and drifts, from which probes the jitter hits, and from CPU scheduling on the test host. The report discusses these per scenario.

---

## 7. Example Use Case Walkthrough

All values below are real. They come from one logged session of the official batch, `results/phase2_20261220T165748Z_netem4/bursty_loss/rep2_seed102` (netem `loss 5% 10%` on `lo`, seed 102). Timestamps are microseconds since the epoch, offsets are server − client, and pcap times are milliseconds since the first captured packet. tcpdump on `lo` records a packet when netem releases it, so a packet that netem drops never appears in the pcap; the sender's own packet log still shows it.

### 7.1 Registration and first probe

```
   t(ms)  dir    type      cid seq  fields
   0.000  C→S    INIT        0   0  name=c2
   0.234  S→C    INIT_ACK    1   0  clients=4 lead=500ms min_samples=8
   0.591  C→S    DATA        1   0  t1=…5968530  report: offset=0.000ms samples=0
   0.662  S→C    ACK         1   0  t2=…6317616 t3=…6317630 (hold 14 µs)
   1.425  C→S    INIT        0   0  name=c1
   1.529  S→C    INIT_ACK    2   0
   ...    (all 4 clients registered within 3 ms; the server enters WAIT_SYNC)
```

In the first probe, t1 and t2 differ by 349 ms: client `c2` was started with its clock 349 ms behind. The server sends command 1 only after every client's `DATA` report shows ≥ 8 samples, plus the 3 s settle time.

### 7.2 Offset computation: probe 33 of ClientID 4 (clock set 130 ms fast, drifting −31.75 ppm)

| | value (µs) |
| --- | --- |
| t1 (client send, client clock) | 1797786549 246859 |
| t2 (server receive, server clock) | 1797786549 117354 |
| t3 (server send, server clock) | 1797786549 117382 |
| t4 (client receive, client clock) | 1797786549 247053 |

Step by step:

- t2 − t1 = 117354 − 246859 = −129 505 µs (contains θ + d_up)
- t3 − t4 = 117382 − 247053 = −129 671 µs (contains θ − d_down)
- θ_sample = (−129 505 + −129 671) / 2 = −259 176 / 2 = **−129 588 µs**
- RTT = (t4 − t1) − (t3 − t2) = 194 − 28 = **166 µs**

The window held 12 samples (6 s age limit) with RTT jitter σ = 24 µs. No lower-RTT subset halved the standard error, so the adaptive estimator kept all 12 (a plain rolling mean, as expected on a quiet path): **θ̂ = −129 675 µs, confidence ±35 µs**. The testbed's true offset was −129 593 µs, so the estimate was 82 µs off. With σ this small, the next probe was scheduled 485 ms later (section 5.3).

### 7.3 Command 14: a lost EXEC_ACK

Server side (`capture.pcap`, `--client 2 --seq 14`):

```
    t(ms)  src > dst      type            flag  seq  fields
11242.304  9999 > 52116   EXECUTE_AT              14  target=1797786549564105 attempt=0
                          (client's EXEC_ACK dropped by netem: not in the pcap)
11295.574  9999 > 52116   EXECUTE_AT      RETX    14  attempt=1   (53.3 ms later: RTO floor 50 ms)
11295.715  52116 > 9999   EXEC_ACK                14  server: PENDING → ACKED, stops retransmitting
11742.352  52116 > 9999   ACTION_CONFIRM          14  exec_local=1797786549563953 offset=0.153ms conf=±0.013ms
11742.585  9999 > 52116   CONFIRM_ACK             14
```

Client side (ClientID 2, `client1/client_packets.csv`, client clock):

```
…549064130  RX EXECUTE_AT  seq=14 attempt=0   L = T − θ̂ = 564105 − 153 = …549563952; 500 ms remain → buffer
…549064194  TX EXEC_ACK    seq=14             ← this one was lost
…549117403  RX EXECUTE_AT  seq=14 RETX        duplicate: no second timer, just a new EXEC_ACK
…549117497  TX EXEC_ACK    seq=14
…549563953  executed (lateness 1 µs)
…549564095  TX ACTION_CONFIRM  →  …549564366 RX CONFIRM_ACK
```

`client_summary.json` counts the duplicate (`dup_execute_at = 1`), and the server logs `round 14: executed=4 missed=0 lost=0 dead=0 retx=1`. Ground truth: the four clients executed at +36, −20, −42 and +97 µs from the target, so the **true divergence of command 14 was 0.139 ms**. The protocol's own view (exec + reported offset) was 0.001 ms; section 6.3 explains why that view cannot see offset errors.

### 7.4 Command 20: a lost ACTION_CONFIRM

Same client, six commands later. `EXECUTE_AT` and `EXEC_ACK` got through, the client executed on time (lateness 1 µs, true error +41 µs), and its `ACTION_CONFIRM` was dropped:

```
client clock      dir  type             flag  seq
…553785017        TX   ACTION_CONFIRM         20   ← lost
…553835709        TX   ACTION_CONFIRM   RETX  20   50.7 ms later (client RTO floor 50 ms)
…553835832        RX   CONFIRM_ACK            20
```

The server had already stopped retransmitting `EXECUTE_AT` (it had the `EXEC_ACK`) and simply waited for the report. The round closed as `executed=4` with true divergence 0.154 ms.

### 7.5 A late command (scenario *late stress*: netem `delay 350ms`, lead 300 ms)

From `late_stress/rep1_seed101`, ClientID 2, command 7. The pcap times below are netem release times; the server sent the first copy 350 ms before the first line:

```
   t(ms)  src > dst      type            flag  seq  fields
9599.863  9999 > 47206   EXECUTE_AT              7  target=1797786707525366 attempt=0   (reaches client 50 ms after T)
9955.116  47206 > 9999   DEADLINE_MISS           7  late by 50.145ms
10005.240 9999 > 47206   EXECUTE_AT      RETX    7  attempt=1   (RTO 400 ms, still < T + grace; ignored as duplicate)
10307.301 9999 > 47206   CONFIRM_ACK             7
```

All four clients logged `DEADLINE MISS seq=7: arrived 50.1–50.3 ms after target; dropped`. The server logged four reports and closed the round as `executed=0 missed=4 lost=0`. Across both repetitions, all 400 commands were dropped and reported this way, with none executed.

### 7.6 The whole batch at a glance

Min / median / max over 5 repetitions × 50 commands × 4 clients (`summary.md`):

| Scenario | true divergence, median per run (ms) | max \|exec − T\| (ms) | adaptive offset error, p95 (ms) | RTT mean / σ (ms) | result |
| --- | --- | --- | --- | --- | --- |
| Baseline | 0.151 / 0.212 / 0.274 | 0.116 / 0.199 / 0.253 | 0.088 / 0.130 / 0.141 | 0.17 / 0.05 | 5/5 PASS |
| Delay 50 ms | 0.150 / 0.228 / 0.273 | 0.231 / 0.296 / 14.017 | 0.114 / 0.156 / 0.189 | 101.5 / 1.8 | 5/5 PASS |
| Jitter 40 ± 20 ms | 2.453 / 3.125 / 3.515 | 4.167 / 5.000 / 5.685 | 2.342 / 2.934 / 3.505 | 80.9 / 16.9 | 5/5 PASS |
| Bursty loss | 0.161 / 0.217 / 0.276 | 0.211 / 0.231 / 0.270 | 0.110 / 0.141 / 0.152 | 0.20 / 0.11 | 5/5 PASS |
| Late stress | — (0 executed) | — | 0.156 / 0.175 / 0.194 | 701.9 / 2.3 | 2/2 PASS (200/200 dropped) |
| Churn | 0.147 / 0.216 / 0.286 | 0.193 / 0.230 / 0.267 | 0.091 / 0.119 / 0.147 | 0.20 / 0.13 | 2/2 PASS |

The 14.0 ms maximum in delay50 is a single execution: one client resumed late after a WSL2 host pause (section 5.4). It is within the ±15 ms criterion and is reported as measured.

---

## Appendix A. Known limitations (input for section 8, Phase 3)

- **Single host.** All processes share one kernel clock, which gives ground truth but no real oscillator noise. Skew and drift are emulated (constant + linear). Real clocks also wander with temperature.
- **Clock steps.** A node's clock is fixed to the monotonic counter when the process starts. If an operator corrects the realtime clock later, CHRONOBREACH ignores the correction. That is intentional, since the protocol measures and corrects offsets itself.
- **Symmetric-delay assumption.** Like NTP, θ̂ is wrong by (d_up − d_down)/2 on a path with a constant asymmetry. No round-trip method can detect that error. netem on `lo` is symmetric, so the tests do not exercise it.
- **No frequency correction.** Drift is handled only by the 6 s age limit on samples. In quiet networks the window lag costs ≈ 0.1 ms at 50 ppm: in the baseline runs the adaptive estimate's p95 error was 0.13 ms, while the latest sample alone was 0.03 ms. Estimating the drift rate (as NTP's frequency discipline does) would remove the lag.
- **Spurious retransmissions when RTO ≈ RTT.** Under `delay 50ms` the RTO (srtt + 4σ ≈ 105 ms) is barely above the 100 ms RTT, so a median of 5 `EXECUTE_AT` per run were retransmitted although nothing was lost. Duplicates are suppressed, so execution is unaffected; a larger multiplier on σ would trade this against slower loss recovery.
- **Host pauses in a VM.** On WSL2, Windows occasionally pauses a virtual CPU for 70–220 ms. If that hits a client during its final spin, that one client executes late, about once per 3,000 executions in our runs. Closing other applications and using the *Best performance* power mode reduced it; native Linux avoids it.
- **Python scheduling.** With four clients and tcpdump on two CPU cores, occasional executions are 2–4 ms late even though the median lateness is ≈ 0.1 ms. The cause is the OS scheduler, not the protocol. Inside VMs, the self-calibrating spin window (5.4) trades a few tens of ms of busy CPU per command for accuracy.
- **No authentication.** Any host can send `EXECUTE_AT` or fake `ACK` timestamps. A keyed MAC over header + payload would fix this at ≥ 16 bytes per packet.
- **Sync overhead.** Probes are 59–86 % of all bytes because commands are rare and tiny. The absolute rate is small: ≤ 10 probe pairs/s per client, ≈ 700 B/s, and only under heavy jitter.
