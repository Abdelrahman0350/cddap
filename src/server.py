"""
CHRONOBREACH v1 server: time authority + breach coordinator.

Phase 1 scope (happy path):
  1. Accept INIT from N clients, answer INIT_ACK (idempotent for retransmits).
  2. Answer DATA probes with ACK carrying t2/t3 (clock sync).
  3. After all N are registered and a settle delay, run R rounds:
       broadcast EXECUTE_AT (target = now + lead), collect ACTION_CONFIRM,
       compute execution divergence, write CSV.
  4. Send FIN, print summary, exit 0 if every round is within tolerance.

Complexity: each datagram is handled in O(1); a round costs O(N) time and
O(N) space for N clients; total O(R*N) time, O(R*N) rows written.
"""
import argparse
import csv
import os
import socket
import sys
import time

from protocol import (Action, ErrCode, MsgType, PacketLog, ProtocolError,
                      decode, encode, make, make_logger, pack_init_ack,
                      pack_probe_reply, unpack_confirm)
from clock import Clock


class Server:
    def __init__(self, a):
        self.a = a
        os.makedirs(a.outdir, exist_ok=True)
        self.clock = Clock(0)
        self.log = make_logger("server", os.path.join(a.outdir, "server.log"))
        self.pktlog = PacketLog(os.path.join(a.outdir, "server_packets.csv"))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((a.host, a.port))
        self.sock.settimeout(0.02)
        self.clients = {}       # addr -> client_id
        self.addr_of = {}       # client_id -> addr
        self.state = "REGISTERING"
        self.ready_at = None
        self.started = time.monotonic()
        self.next_round_at = None
        self.rounds_done = 0
        self.active = None
        self.bad_rounds = 0
        self.divergences = []
        self.exit_code = 1
        self.done = False
        self._exec_f = open(os.path.join(a.outdir, "server_exec.csv"), "w",
                            newline="")
        self._exec = csv.writer(self._exec_f)
        self._exec.writerow(["round", "client_id", "target_server_us",
                             "exec_local_us", "offset_us", "exec_server_us",
                             "error_ms", "status"])
        self._sum_f = open(os.path.join(a.outdir, "round_summary.csv"), "w",
                           newline="")
        self._sum = csv.writer(self._sum_f)
        self._sum.writerow(["round", "confirmed", "divergence_ms",
                            "within_tolerance"])
        self.log.info("listening on %s:%d, expecting %d clients, lead=%d ms, "
                      "rounds=%d", a.host, a.port, a.clients, a.lead_ms,
                      a.rounds)

    # ---- I/O helpers ------------------------------------------------------
    def send(self, addr, pkt):
        data = encode(pkt)
        self.sock.sendto(data, addr)
        self.pktlog.log("TX", addr, pkt, len(data), self.clock.now_us())

    def send_error(self, addr, code):
        self.send(addr, make(MsgType.ERROR, 0, 0, self.clock.now_us(),
                             payload=bytes([int(code)])))

    # ---- message handlers -------------------------------------------------
    def handle(self, data, addr, t_recv):
        try:
            pkt = decode(data)
        except ProtocolError as e:
            self.pktlog.log("RX", addr, None, len(data), t_recv)
            self.log.warning("malformed packet from %s: %s", addr, e)
            self.send_error(addr, ErrCode.BAD_PACKET)
            return
        self.pktlog.log("RX", addr, pkt, len(data), t_recv)
        if pkt.msg_type == MsgType.INIT:
            self.on_init(pkt, addr)
        elif pkt.msg_type == MsgType.DATA:
            self.on_data(pkt, addr, t_recv)
        elif pkt.msg_type == MsgType.ACTION_CONFIRM:
            self.on_confirm(pkt, addr)
        else:
            self.log.warning("ignoring unexpected %s from %s",
                             pkt.msg_type.name, addr)

    def on_init(self, pkt, addr):
        if addr in self.clients:               # retransmitted INIT
            cid = self.clients[addr]
        elif self.state != "REGISTERING" or len(self.clients) >= self.a.clients:
            self.log.warning("rejecting INIT from %s (session full/started)",
                             addr)
            self.send_error(addr, ErrCode.SESSION_FULL)
            return
        else:
            cid = len(self.clients) + 1
            self.clients[addr] = cid
            self.addr_of[cid] = addr
            name = pkt.payload.decode("utf-8", "replace")
            self.log.info("registered client %d (%s) at %s", cid, name, addr)
            if len(self.clients) == self.a.clients:
                self.ready_at = time.monotonic() + self.a.settle_s
        self.send(addr, make(MsgType.INIT_ACK, cid, pkt.seq,
                             self.clock.now_us(),
                             payload=pack_init_ack(self.a.clients,
                                                   self.a.lead_ms)))

    def on_data(self, pkt, addr, t2):
        cid = self.clients.get(addr)
        if cid is None:
            self.send_error(addr, ErrCode.NOT_REGISTERED)
            return
        t3 = self.clock.now_us()
        self.send(addr, make(MsgType.ACK, cid, pkt.seq, t3,
                             payload=pack_probe_reply(t2, t3)))

    def on_confirm(self, pkt, addr):
        cid = self.clients.get(addr)
        if cid is None or self.active is None or pkt.seq != self.active["seq"]:
            return                              # stale or unknown: ignore
        if cid in self.active["confirms"]:
            return                              # duplicate
        self.active["confirms"][cid] = (pkt.ts_us, unpack_confirm(pkt.payload))

    # ---- round scheduling -------------------------------------------------
    def start_round(self):
        seq = self.rounds_done + 1
        target = self.clock.now_us() + self.a.lead_ms * 1000
        for cid, addr in self.addr_of.items():
            self.send(addr, make(MsgType.EXECUTE_AT, cid, seq,
                                 target, action=Action.BREACH))
        self.active = {"seq": seq, "target": target, "confirms": {},
                       "deadline": time.monotonic()
                       + self.a.lead_ms / 1000.0 + 0.5}
        self.log.info("round %d: EXECUTE_AT target=%d (+%d ms)", seq, target,
                      self.a.lead_ms)

    def close_round(self):
        r = self.active
        corrected = {}
        for cid in sorted(self.addr_of):
            c = r["confirms"].get(cid)
            if c is None:
                self._exec.writerow([r["seq"], cid, r["target"], "", "", "",
                                     "", "MISSING"])
                continue
            exec_local, off = c
            exec_server = exec_local + off          # local -> server time
            corrected[cid] = exec_server
            self._exec.writerow([r["seq"], cid, r["target"], exec_local, off,
                                 exec_server,
                                 "%.3f" % ((exec_server - r["target"]) / 1000.0),
                                 "OK"])
        div = None
        if len(corrected) >= 2:
            div = (max(corrected.values()) - min(corrected.values())) / 1000.0
            self.divergences.append(div)
        ok = (len(corrected) == self.a.clients and div is not None
              and div <= self.a.tolerance_ms)
        if not ok:
            self.bad_rounds += 1
        self._sum.writerow([r["seq"], len(corrected),
                            "" if div is None else "%.3f" % div, int(ok)])
        self._exec_f.flush()
        self._sum_f.flush()
        self.log.info("round %d: confirmed=%d/%d divergence=%s ms -> %s",
                      r["seq"], len(corrected), self.a.clients,
                      "n/a" if div is None else "%.3f" % div,
                      "OK" if ok else "FAIL")
        self.rounds_done += 1
        self.active = None
        self.next_round_at = time.monotonic() + 0.2

    def finish(self):
        for _ in range(3):                      # FIN sent 3x: UDP may drop it
            for cid, addr in self.addr_of.items():
                self.send(addr, make(MsgType.FIN, cid, 0, self.clock.now_us()))
            time.sleep(0.02)
        d = self.divergences
        self.log.info("SUMMARY rounds=%d bad_rounds=%d divergence_ms "
                      "min/median/max = %s", self.rounds_done, self.bad_rounds,
                      "%.3f/%.3f/%.3f" % (min(d), sorted(d)[len(d) // 2],
                                          max(d)) if d else "n/a")
        verdict = "PASS" if self.bad_rounds == 0 else "FAIL"
        self.log.info("RESULT %s (tolerance %.1f ms)", verdict,
                      self.a.tolerance_ms)
        self.exit_code = 0 if self.bad_rounds == 0 else 1
        self.done = True

    def tick(self):
        now = time.monotonic()
        if self.state == "REGISTERING":
            if self.ready_at is not None and now >= self.ready_at:
                self.state = "RUNNING"
                self.next_round_at = now
                self.log.info("all %d clients registered, starting rounds",
                              self.a.clients)
            elif now - self.started > self.a.wait_timeout:
                self.log.error("timeout waiting for clients (%d/%d)",
                               len(self.clients), self.a.clients)
                self.done = True
        elif self.state == "RUNNING":
            if self.active is None:
                if self.rounds_done >= self.a.rounds:
                    self.finish()
                elif now >= self.next_round_at:
                    self.start_round()
            elif (len(self.active["confirms"]) == self.a.clients
                  or now >= self.active["deadline"]):
                self.close_round()

    def run(self):
        while not self.done:
            self.tick()
            try:
                data, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except ConnectionError:             # Windows: ICMP port unreachable
                continue
            self.handle(data, addr, self.clock.now_us())
        self.pktlog.close()
        self._exec_f.close()
        self._sum_f.close()
        return self.exit_code


def main():
    ap = argparse.ArgumentParser(description="CHRONOBREACH v1 server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9999)
    ap.add_argument("--clients", type=int, default=4)
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--lead-ms", type=int, default=500,
                    help="command lead time, allowed 300..1000")
    ap.add_argument("--settle-s", type=float, default=1.5,
                    help="wait after last INIT so clients finish clock sync")
    ap.add_argument("--tolerance-ms", type=float, default=5.0)
    ap.add_argument("--wait-timeout", type=float, default=30.0)
    ap.add_argument("--outdir", default="results/server")
    a = ap.parse_args()
    if not 300 <= a.lead_ms <= 1000:
        ap.error("--lead-ms must be within 300..1000 (project constraint)")
    sys.exit(Server(a).run())


if __name__ == "__main__":
    main()