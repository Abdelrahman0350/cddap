"""
CHRONOBREACH v1 client: clock-synchronised executor.

Flow: INIT -> INIT_ACK  |  N x (DATA -> ACK) probes -> pick min-RTT offset
      |  wait for EXECUTE_AT -> execute at offset-adjusted time -> ACTION_CONFIRM
      |  FIN.

--skew-ms makes this process's clock deliberately wrong, so a single machine
can prove that the offset correction works.

Complexity: probing is O(P) for P probes; each EXECUTE_AT is O(1) plus one
short-lived thread; memory O(P + C) for P samples and C commands seen.
"""
import argparse
import csv
import os
import socket
import sys
import threading
import time

from protocol import (Action, MsgType, PacketLog, ProtocolError, decode,
                      encode, make, make_logger, pack_confirm,
                      unpack_init_ack, unpack_probe_reply)
from clock import Clock, best_sample, sample_from_timestamps, wait_until


class Client:
    def __init__(self, a):
        self.a = a
        os.makedirs(a.outdir, exist_ok=True)
        self.clock = Clock(a.skew_ms * 1000)
        self.log = make_logger(a.name, os.path.join(a.outdir, "client.log"))
        self.pktlog = PacketLog(os.path.join(a.outdir, "client_packets.csv"))
        self.server = (a.server, a.port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.client_id = 0
        self.offset_us = 0
        self.finished = False
        self.misses = 0
        self.seen = set()
        self.threads = []
        self.lock = threading.Lock()
        self._exec_f = open(os.path.join(a.outdir, "client_exec.csv"), "w",
                            newline="")
        self._exec = csv.writer(self._exec_f)
        self._exec.writerow(["seq", "target_server_us", "local_target_us",
                             "recv_local_us", "exec_local_us", "lateness_us",
                             "status"])

    # ---- I/O ---------------------------------------------------------------
    def send(self, pkt):
        data = encode(pkt)
        self.sock.sendto(data, self.server)
        self.pktlog.log("TX", self.server, pkt, len(data), self.clock.now_us())

    def recv(self, timeout):
        """Returns (packet, t_recv_us) or None. t_recv is stamped immediately
        after the socket returns so t4 carries minimal processing error."""
        self.sock.settimeout(max(timeout, 0.001))
        try:
            data, addr = self.sock.recvfrom(2048)
        except socket.timeout:
            return None
        except ConnectionError:                 # server down / Windows ICMP
            time.sleep(0.05)
            return None
        t = self.clock.now_us()
        try:
            pkt = decode(data)
        except ProtocolError as e:
            self.pktlog.log("RX", addr, None, len(data), t)
            self.log.warning("malformed packet: %s", e)
            return None
        self.pktlog.log("RX", addr, pkt, len(data), t)
        return pkt, t

    def wait_for(self, predicate, timeout):
        """Wait for a packet matching predicate; EXECUTE_AT / FIN that show up
        meanwhile are still processed, never lost."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            r = self.recv(end - time.monotonic())
            if r is None:
                continue
            pkt, t = r
            if predicate(pkt):
                return pkt, t
            self.dispatch(pkt, t)
        return None

    # ---- protocol steps ----------------------------------------------------
    def register(self):
        for attempt in range(10):
            self.send(make(MsgType.INIT, 0, attempt, self.clock.now_us(),
                           payload=self.a.name.encode()[:32]))
            r = self.wait_for(lambda p: p.msg_type in
                              (MsgType.INIT_ACK, MsgType.ERROR), 0.5)
            if r is None:
                self.log.info("INIT attempt %d: no reply, retrying", attempt)
                continue
            pkt = r[0]
            if pkt.msg_type == MsgType.ERROR:
                self.log.error("server refused registration (code %s)",
                               pkt.payload[:1].hex())
                sys.exit(2)
            n, lead = unpack_init_ack(pkt.payload)
            self.client_id = pkt.client_id
            self.log.info("registered as client %d (session: %d clients, "
                          "lead %d ms)", self.client_id, n, lead)
            return
        self.log.error("server unreachable after 10 INIT attempts")
        sys.exit(2)

    def probe(self):
        rows, samples = [], []
        for i in range(self.a.probes):
            t1 = self.clock.now_us()
            self.send(make(MsgType.DATA, self.client_id, i, t1))
            r = self.wait_for(lambda p, i=i: p.msg_type == MsgType.ACK
                              and p.seq == i, 0.5)
            if r is None:
                self.log.warning("probe %d lost", i)
            else:
                pkt, t4 = r
                t2, t3 = unpack_probe_reply(pkt.payload)
                rtt, off = sample_from_timestamps(t1, t2, t3, t4)
                samples.append((rtt, off))
                rows.append([i, t1, t2, t3, t4, rtt, off])
            time.sleep(self.a.probe_interval_ms / 1000.0)
        if not samples:
            self.log.error("no successful probe; cannot synchronise")
            sys.exit(3)
        rtt, off = best_sample(samples)
        self.offset_us = off
        with open(os.path.join(self.a.outdir, "client_sync.csv"), "w",
                  newline="") as f:
            w = csv.writer(f)
            w.writerow(["probe", "t1", "t2", "t3", "t4", "rtt_us",
                        "offset_us"])
            w.writerows(rows)
        self.log.info("clock sync: %d/%d probes ok, chosen rtt=%d us "
                      "offset=%d us (skew applied: %d ms)", len(samples),
                      self.a.probes, rtt, off, self.a.skew_ms)

    def dispatch(self, pkt, t_recv):
        if pkt.msg_type == MsgType.EXECUTE_AT:
            self.on_execute(pkt, t_recv)
        elif pkt.msg_type == MsgType.FIN:
            self.finished = True

    def on_execute(self, pkt, t_recv):
        if pkt.seq in self.seen:                # duplicate EXECUTE_AT
            return
        self.seen.add(pkt.seq)
        local_target = pkt.ts_us - self.offset_us   # server time -> local time
        if t_recv >= local_target:                  # deadline already passed
            self.misses += 1
            late = t_recv - local_target
            self.log.warning("DEADLINE MISS seq=%d: arrived %d us after "
                             "target; dropped", pkt.seq, late)
            with self.lock:
                self._exec.writerow([pkt.seq, pkt.ts_us, local_target, t_recv,
                                     "", late, "DEADLINE_MISS"])
                self._exec_f.flush()
            return
        t = threading.Thread(target=self._execute,
                             args=(pkt, local_target, t_recv))
        t.start()
        self.threads.append(t)

    def _execute(self, pkt, local_target, t_recv):
        wait_until(self.clock, local_target)
        exec_local = self.clock.now_us()
        self.log.info("EXECUTE seq=%d action=%s lateness=%d us", pkt.seq,
                      Action(pkt.action).name, exec_local - local_target)
        with self.lock:
            self._exec.writerow([pkt.seq, pkt.ts_us, local_target, t_recv,
                                 exec_local, exec_local - local_target,
                                 "EXECUTED"])
            self._exec_f.flush()
        self.send(make(MsgType.ACTION_CONFIRM, self.client_id, pkt.seq,
                       exec_local, action=pkt.action,
                       payload=pack_confirm(self.offset_us)))

    def run(self):
        self.register()
        self.probe()
        idle_end = time.monotonic() + self.a.idle_timeout
        while not self.finished and time.monotonic() < idle_end:
            r = self.recv(0.2)
            if r is not None:
                self.dispatch(*r)
                idle_end = time.monotonic() + self.a.idle_timeout
        for t in self.threads:
            t.join(2)
        self.log.info("done: executed=%d deadline_misses=%d",
                      len(self.seen) - self.misses, self.misses)
        self.pktlog.close()
        self._exec_f.close()


def main():
    ap = argparse.ArgumentParser(description="CHRONOBREACH v1 client")
    ap.add_argument("--server", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9999)
    ap.add_argument("--name", default="client")
    ap.add_argument("--skew-ms", type=int, default=0,
                    help="artificial local clock error (for testing)")
    ap.add_argument("--probes", type=int, default=8)
    ap.add_argument("--probe-interval-ms", type=int, default=50)
    ap.add_argument("--idle-timeout", type=float, default=15.0)
    ap.add_argument("--outdir", default="results/client")
    Client(ap.parse_args()).run()


if __name__ == "__main__":
    main()