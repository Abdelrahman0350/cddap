"""
CHRONOBREACH v1 client: clock-synchronised executor (Phase 2).

States: REGISTERING -> SYNCING -> READY -> FINISHED

Threads
  main   : receive loop + retransmission timers (INIT, CONFIRM, MISS)
  sync   : sends a DATA probe every interval (adaptive) for the whole session
  exec-N : one per buffered command; sleeps until the local deadline

--skew-ms / --drift-ppm make this process's clock wrong on purpose, so one
machine can show that offset correction works. The host clock is logged next
to every execution as ground truth (exec_wall_us); the protocol never uses it.

Complexity: each packet O(1) (window W=16 is a constant); memory O(C) for C
commands seen plus O(W) sync samples.
"""
import argparse
import csv
import json
import os
import socket
import sys
import threading
import time

from protocol import (FLAG_RETX, Action, ErrCode, MsgType, PacketLog,
                      ProtocolError, decode, encode, make, make_logger,
                      pack_confirm, pack_miss, pack_sync_report,
                      unpack_execute, unpack_init_ack, unpack_probe_reply)
from clock import (Clock, OffsetEstimator, Waker, adaptive_interval_ms,
                   sample_from_timestamps, wall_us)


class Client:
    def __init__(self, a):
        self.a = a
        os.makedirs(a.outdir, exist_ok=True)
        self.clock = Clock(a.skew_ms * 1000, a.drift_ppm)
        self.waker = Waker()
        self.log = make_logger(a.name, os.path.join(a.outdir, "client.log"),
                               console=not a.quiet)
        self.pktlog = PacketLog(os.path.join(a.outdir, "client_packets.csv"))
        self.server = (a.server, a.port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", 0))
        self.sock.settimeout(0.01)

        self.state = "REGISTERING"
        self.client_id = 0
        self.min_samples = a.min_samples
        self.est = OffsetEstimator(a.window, a.max_age_s, a.subset_c)
        self.est_lock = threading.Lock()
        self.pending_probes = {}          # probe seq -> t1
        self.probe_seq = 0
        self.interval_ms = a.warmup_interval_ms

        self.commands = {}                # seq -> "WAITING"/"EXECUTED"/"MISSED"
        self.reports = {}                 # seq -> [packet, next_send, tries]
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.finished_at = None
        self.last_rx = time.monotonic()
        self.stats = {"executed": 0, "deadline_miss": 0, "dup_execute_at": 0,
                      "report_retx": 0, "probes_sent": 0, "probes_ok": 0,
                      "probes_lost": 0, "init_tries": 0}

        self._sync_f = open(os.path.join(a.outdir, "client_sync.csv"), "w",
                            newline="")
        self._sync = csv.writer(self._sync_f)
        self._sync.writerow([
            "probe", "wall_us", "t1", "t2", "t3", "t4", "rtt_us",
            "sample_offset_us", "est_latest_us", "est_mean_us",
            "est_minrtt_us", "est_adaptive_us", "chosen_k", "conf_us",
            "true_offset_us", "err_latest_us", "err_mean_us",
            "err_minrtt_us", "err_adaptive_us", "rtt_std_us",
            "interval_ms"])
        self._exec_f = open(os.path.join(a.outdir, "client_exec.csv"), "w",
                            newline="")
        self._exec_w = csv.writer(self._exec_f)
        self.io_lock = threading.Lock()
        self.exec_row([
            "seq", "attempt", "target_server_us", "local_target_us",
            "recv_local_us", "recv_wall_us", "exec_local_us", "exec_wall_us",
            "offset_used_us", "bound_us", "lateness_us", "true_error_us",
            "status", "spin_margin_us"])

    # ---- I/O ---------------------------------------------------------------
    def exec_row(self, row):
        with self.io_lock:
            self._exec_w.writerow(row)
            self._exec_f.flush()

    def send(self, pkt):
        data = encode(pkt)
        try:
            self.sock.sendto(data, self.server)
        except OSError as e:
            self.log.warning("send failed: %s", e)
        self.pktlog.log("TX", self.server, pkt, len(data), self.clock.now_us())

    def offset(self):
        with self.est_lock:
            return self.est.estimate(self.a.estimator), self.est.bound_us()

    # ---- registration ------------------------------------------------------
    def register_loop(self):
        backoff, next_try = 0.3, 0.0
        while self.state == "REGISTERING" and not self.stop.is_set():
            now = time.monotonic()
            if now >= next_try:
                if self.stats["init_tries"] >= self.a.max_init_tries:
                    self.log.error("server unreachable after %d INIT tries",
                                   self.stats["init_tries"])
                    return False
                self.send(make(MsgType.INIT, 0, self.stats["init_tries"],
                               self.clock.now_us(),
                               payload=self.a.name.encode()[:32]))
                self.stats["init_tries"] += 1
                next_try = now + backoff
                backoff = min(backoff * 2, 3.0)
            self.poll()
        return self.state != "REGISTERING"

    # ---- clock sync --------------------------------------------------------
    def sync_loop(self):
        while not self.stop.is_set():
            with self.est_lock:
                n = self.est.count
                report = (pack_sync_report(
                    self.est.estimate(self.a.estimator), self.est.srtt,
                    self.est.rtt_std(), n) if n else
                    pack_sync_report(0, 0, 0, 0))
            seq = self.probe_seq
            self.probe_seq += 1
            t1 = self.clock.now_us()
            with self.lock:
                self.pending_probes[seq] = (t1, time.monotonic())
                for s in [s for s, (_, m) in self.pending_probes.items()
                          if time.monotonic() - m > self.a.probe_expiry_s]:
                    del self.pending_probes[s]
                    self.stats["probes_lost"] += 1
            self.send(make(MsgType.DATA, self.client_id, seq, t1,
                           payload=report))
            self.stats["probes_sent"] += 1
            if n < self.a.warmup_probes:
                self.interval_ms = self.a.warmup_interval_ms
            elif self.a.fixed_interval_ms:
                self.interval_ms = self.a.fixed_interval_ms
            else:
                with self.est_lock:
                    self.interval_ms = adaptive_interval_ms(self.est.rtt_std())
            t0 = time.perf_counter_ns()
            if self.stop.wait(self.interval_ms / 1000.0):
                break
            self.waker.record(int(self.interval_ms * 1000),
                              (time.perf_counter_ns() - t0) // 1000)

    def on_ack(self, pkt, t4):
        with self.lock:
            entry = self.pending_probes.pop(pkt.seq, None)
        if entry is None:
            return                              # expired or duplicate reply
        t1 = entry[0]
        t2, t3 = unpack_probe_reply(pkt.payload)
        rtt, off = sample_from_timestamps(t1, t2, t3, t4)
        with self.est_lock:
            if not self.est.add(rtt, off):
                return
            ests = [self.est.latest(), self.est.mean(), self.est.minrtt(),
                    self.est.adaptive()]
            k, conf = self.est.chosen_k, self.est.bound_us()
            std = self.est.rtt_std()
            ready = self.est.ready(self.min_samples)
        self.stats["probes_ok"] += 1
        true = self.clock.true_offset_us()
        used = self.est.estimate(self.a.estimator)
        self._sync.writerow([pkt.seq, wall_us(), t1, t2, t3, t4, rtt, off]
                            + ests + [k, conf, true]
                            + [e - true for e in ests]
                            + [int(std), round(self.interval_ms, 1)])
        if self.state == "SYNCING" and ready:
            self.state = "READY"
            self.log.info("synchronised: %d samples, offset=%d us "
                          "(true %d us, error %d us), srtt=%.1f ms",
                          self.est.count, used, true, used - true,
                          self.est.srtt / 1000.0)

    # ---- commands ----------------------------------------------------------
    def on_execute(self, pkt, t_recv, w_recv):
        seq = pkt.seq
        with self.lock:
            known = self.commands.get(seq)
        if known is not None:
            self.stats["dup_execute_at"] += 1
            if known != "MISSED":               # our EXEC_ACK was lost
                self.send(make(MsgType.EXEC_ACK, self.client_id, seq,
                               t_recv, action=pkt.action))
            return
        attempt = unpack_execute(pkt.payload)
        with self.est_lock:
            have_samples = self.est.count > 0
        if not have_samples:
            self.log.warning("EXECUTE_AT seq=%d before any clock sample; "
                             "ignored (server will see no EXEC_ACK)", seq)
            return
        if self.state != "READY":
            self.log.warning("EXECUTE_AT seq=%d before sync complete; "
                             "using current estimate", seq)
        off, bound = self.offset()
        local_target = pkt.ts_us - off            # server time -> local time
        if t_recv >= local_target:                # deadline already passed
            late = t_recv - local_target
            with self.lock:
                self.commands[seq] = "MISSED"
            self.stats["deadline_miss"] += 1
            self.log.warning("DEADLINE MISS seq=%d: arrived %.3f ms after "
                             "target; dropped", seq, late / 1000.0)
            self.exec_row([seq, attempt, pkt.ts_us, local_target,
                                 t_recv, w_recv, "", "", off, bound, late,
                                 "", "DEADLINE_MISS"])
            self.queue_report(make(MsgType.DEADLINE_MISS, self.client_id, seq,
                                   t_recv, action=pkt.action,
                                   payload=pack_miss(late)))
            return
        with self.lock:
            self.commands[seq] = "WAITING"
        self.send(make(MsgType.EXEC_ACK, self.client_id, seq, t_recv,
                       action=pkt.action))
        threading.Thread(target=self._execute, daemon=True,
                         args=(pkt, attempt, t_recv, w_recv)).start()

    def _execute(self, pkt, attempt, t_recv, w_recv):
        off, _ = self.offset()
        margin = self.waker.margin_us()
        self.waker.wait_until(self.clock, pkt.ts_us - off - margin - 20_000)
        off, bound = self.offset()                # refresh before the spin
        local_target = pkt.ts_us - off
        self.waker.wait_until(self.clock, local_target)
        exec_local = self.clock.now_us()
        exec_wall = wall_us()
        with self.lock:
            self.commands[pkt.seq] = "EXECUTED"
        self.stats["executed"] += 1
        late = exec_local - local_target
        true_err = exec_wall - pkt.ts_us          # server clock == host clock
        self.log.info("EXECUTE seq=%d action=%s lateness=%d us true_error=%d "
                      "us", pkt.seq, Action(pkt.action).name, late, true_err)
        self.exec_row([pkt.seq, attempt, pkt.ts_us, local_target,
                             t_recv, w_recv, exec_local, exec_wall, off, bound,
                             late, true_err, "EXECUTED", margin])
        self.queue_report(make(MsgType.ACTION_CONFIRM, self.client_id,
                               pkt.seq, exec_local, action=pkt.action,
                               payload=pack_confirm(off, bound)))

    def _calibrate(self):
        self.waker.calibrate()
        while not self.stop.is_set() and \
                self.waker.long_seen < self.waker.TRUST_AFTER:
            time.sleep(0.05)
        self.log.info("wake-up calibration: worst overshoot %.3f ms, spin "
                      "window %.3f ms%s", max(self.waker.overshoots) / 1000.0,
                      self.waker.margin_us() / 1000.0,
                      " (laggy timers: window fixed at cap)"
                      if self.waker.laggy else "")

    def queue_report(self, pkt):
        """CONFIRM and DEADLINE_MISS are retransmitted until CONFIRM_ACK.
        Registered before sending: on a fast path the ACK can come back
        before send() returns."""
        with self.est_lock:
            rto = self.est.rto_us() / 1e6
        with self.lock:
            self.reports[pkt.seq] = [pkt, time.monotonic() + rto, 1]
        self.send(pkt)

    def retransmit_reports(self):
        now = time.monotonic()
        with self.est_lock:
            rto = self.est.rto_us() / 1e6
        with self.lock:
            due = [(s, r) for s, r in self.reports.items() if now >= r[1]]
        for seq, r in due:
            if r[2] >= self.a.max_report_tries:
                self.log.warning("giving up on report seq=%d after %d tries",
                                 seq, r[2])
                with self.lock:
                    self.reports.pop(seq, None)
                continue
            self.send(r[0]._replace(flags=r[0].flags | FLAG_RETX))
            self.stats["report_retx"] += 1
            with self.lock:
                r[1] = now + rto * (2 ** min(r[2], 4))
                r[2] += 1

    # ---- receive / dispatch ------------------------------------------------
    def poll(self):
        try:
            data, addr = self.sock.recvfrom(2048)
        except socket.timeout:
            return
        except ConnectionError:                  # server down / Windows ICMP
            time.sleep(0.05)
            return
        t = self.clock.now_us()
        w = wall_us()
        self.last_rx = time.monotonic()
        try:
            pkt = decode(data)
        except ProtocolError as e:
            self.pktlog.log("RX", addr, None, len(data), t)
            self.log.warning("malformed packet: %s", e)
            return
        self.pktlog.log("RX", addr, pkt, len(data), t)
        self.dispatch(pkt, t, w)

    def dispatch(self, pkt, t, w):
        mt = pkt.msg_type
        if mt == MsgType.INIT_ACK:
            if self.state == "REGISTERING":
                n, lead, self.min_samples = unpack_init_ack(pkt.payload)
                self.client_id = pkt.client_id
                self.state = "SYNCING"
                self.log.info("registered as client %d (session: %d clients, "
                              "lead %d ms)", self.client_id, n, lead)
        elif mt == MsgType.ACK:
            self.on_ack(pkt, t)
        elif mt == MsgType.EXECUTE_AT:
            self.on_execute(pkt, t, w)
        elif mt == MsgType.CONFIRM_ACK:
            with self.lock:
                self.reports.pop(pkt.seq, None)
        elif mt == MsgType.FIN:
            if self.finished_at is None:
                self.log.info("FIN received")
                self.finished_at = time.monotonic()
        elif mt == MsgType.ERROR:
            code = pkt.payload[:1]
            if code == bytes([ErrCode.NOT_REGISTERED]) and \
                    self.state != "REGISTERING":
                self.log.warning("server forgot us; registering again")
                self.state = "REGISTERING"
            elif code == bytes([ErrCode.SESSION_FULL]):
                self.log.error("server refused registration (session full)")
                self.stop.set()

    def run(self):
        if not self.register_loop():
            return self.close(2)
        threading.Thread(target=self.sync_loop, daemon=True).start()
        threading.Thread(target=self._calibrate, daemon=True).start()
        while not self.stop.is_set():
            if self.state == "REGISTERING":
                if not self.register_loop():
                    return self.close(2)
            self.poll()
            self.retransmit_reports()
            if self.finished_at is not None:
                with self.lock:
                    busy = self.reports or any(
                        v == "WAITING" for v in self.commands.values())
                if not busy or time.monotonic() - self.finished_at > 3.0:
                    break
            if time.monotonic() - self.last_rx > self.a.idle_timeout:
                self.log.error("no packet from server for %.0f s, giving up",
                               self.a.idle_timeout)
                return self.close(3)
        return self.close(0)

    def close(self, code):
        self.stop.set()
        time.sleep(0.05)
        self.log.info("done: executed=%d deadline_misses=%d dup_execute_at=%d "
                      "probes ok/sent=%d/%d report_retx=%d",
                      self.stats["executed"], self.stats["deadline_miss"],
                      self.stats["dup_execute_at"], self.stats["probes_ok"],
                      self.stats["probes_sent"], self.stats["report_retx"])
        with self.est_lock:
            final = {"client_id": self.client_id, "name": self.a.name,
                     "skew_ms": self.a.skew_ms, "drift_ppm": self.a.drift_ppm,
                     "estimator": self.a.estimator, "exit_code": code,
                     "srtt_us": self.est.srtt, "rtt_std_us": self.est.rtt_std(),
                     **self.stats}
        with open(os.path.join(self.a.outdir, "client_summary.json"), "w") as f:
            json.dump(final, f, indent=2)
        self.pktlog.close()
        self._sync_f.close()
        self._exec_f.close()
        return code


def main():
    ap = argparse.ArgumentParser(description="CHRONOBREACH v1 client")
    ap.add_argument("--server", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9999)
    ap.add_argument("--name", default="client")
    ap.add_argument("--skew-ms", type=int, default=0,
                    help="artificial constant clock error (testing)")
    ap.add_argument("--drift-ppm", type=float, default=0.0,
                    help="artificial clock drift in ppm (testing)")
    ap.add_argument("--estimator", default="adaptive",
                    choices=["adaptive", "minrtt", "mean", "latest"])
    ap.add_argument("--window", type=int, default=32)
    ap.add_argument("--max-age-s", type=float, default=6.0)
    ap.add_argument("--subset-c", type=float, default=0.5,
                    help="switch to a lower-RTT subset if SE < c * SE")
    ap.add_argument("--min-samples", type=int, default=8)
    ap.add_argument("--warmup-probes", type=int, default=8)
    ap.add_argument("--warmup-interval-ms", type=float, default=50)
    ap.add_argument("--fixed-interval-ms", type=float, default=0,
                    help="disable adaptive probing (0 = adaptive)")
    ap.add_argument("--probe-expiry-s", type=float, default=3.0)
    ap.add_argument("--max-init-tries", type=int, default=12)
    ap.add_argument("--max-report-tries", type=int, default=8)
    ap.add_argument("--idle-timeout", type=float, default=15.0)
    ap.add_argument("--outdir", default="results/client")
    ap.add_argument("--quiet", action="store_true",
                    help="log to file only")
    sys.exit(Client(ap.parse_args()).run())


if __name__ == "__main__":
    main()
