"""
CHRONOBREACH v1 server: time authority + breach coordinator (Phase 2).

Session states: REGISTERING -> WAIT_SYNC -> RUNNING -> DONE

Per command and per client:
  PENDING --EXEC_ACK--> ACKED --ACTION_CONFIRM--> CONFIRMED
     |                    `------DEADLINE_MISS--> MISSED
     |--DEADLINE_MISS---------------------------> MISSED
     `--no answer by target+grace+confirm_wait--> LOST (or UNCONFIRMED)
PENDING clients get EXECUTE_AT again every RTO until target + grace, so a
copy that only gets through after the deadline still produces an explicit
DEADLINE_MISS instead of silence.

Liveness: a client silent for --dead-after-s is marked DEAD and no longer
waited for; any packet from it revives it. INIT from a known name at a new
address re-binds that ClientID (client restart).

Complexity: each datagram O(1); a round O(N) time and space for N clients;
the retransmission scan is O(N) per loop tick; total O(R*N).
"""
import argparse
import csv
import json
import os
import socket
import sys
import time

from protocol import (FLAG_RETX, Action, ErrCode, MsgType, PacketLog,
                      ProtocolError, decode, encode, make, make_logger,
                      pack_execute, pack_init_ack, pack_probe_reply,
                      unpack_confirm, unpack_miss, unpack_sync_report)
from clock import Clock


class Peer:
    def __init__(self, cid, addr, name):
        self.cid, self.addr, self.name = cid, addr, name
        self.samples = 0
        self.offset_us = 0
        self.srtt_us = 0
        self.rtt_std_us = 0
        self.last_heard = time.monotonic()
        self.alive = True

    def rto_s(self, lo, hi):
        if not self.srtt_us:
            return 0.2
        return min(hi, max(lo, (self.srtt_us + 4 * self.rtt_std_us) / 1e6))


class Server:
    def __init__(self, a):
        self.a = a
        os.makedirs(a.outdir, exist_ok=True)
        self.clock = Clock(0)
        self.log = make_logger("server", os.path.join(a.outdir, "server.log"),
                               console=not a.quiet)
        self.pktlog = PacketLog(os.path.join(a.outdir, "server_packets.csv"))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((a.host, a.port))
        self.sock.settimeout(0.005)
        self.by_addr = {}       # addr -> Peer
        self.by_cid = {}        # cid -> Peer
        self.state = "REGISTERING"
        self.started = time.monotonic()
        self.next_round_at = None
        self.rounds_done = 0
        self.active = None
        self.done = False
        self.exit_code = 1
        self.totals = {"executed": 0, "missed": 0, "lost": 0,
                       "unconfirmed": 0, "execute_at_tx": 0,
                       "execute_at_retx": 0, "dup_reports": 0,
                       "late_reports": 0, "malformed": 0, "deaths": 0,
                       "rejoins": 0}
        self.divergences = []

        def table(name, header):
            f = open(os.path.join(a.outdir, name), "w", newline="")
            w = csv.writer(f)
            w.writerow(header)
            return f, w
        self._exec_f, self._exec = table("server_exec.csv", [
            "round", "client_id", "target_server_us", "state", "tx_count",
            "ack_rtt_us", "exec_local_us", "offset_us", "bound_us",
            "exec_server_us", "reported_error_ms", "miss_lateness_us"])
        self._sum_f, self._sum = table("round_summary.csv", [
            "round", "target_server_us", "executed", "missed", "lost",
            "unconfirmed", "dead", "not_ready", "execute_at_retx",
            "reported_divergence_ms"])
        self._sync_f, self._sync = table("server_sync.csv", [
            "server_us", "client_id", "probe_seq", "offset_us", "srtt_us",
            "rtt_std_us", "samples"])
        self.log.info("listening on %s:%d, expecting %d clients, lead=%d ms, "
                      "rounds=%d, grace=%d ms", a.host, a.port, a.clients,
                      a.lead_ms, a.rounds, a.grace_ms)

    # ---- I/O ---------------------------------------------------------------
    def send(self, addr, pkt):
        data = encode(pkt)
        try:
            self.sock.sendto(data, addr)
        except OSError as e:
            self.log.warning("send to %s failed: %s", addr, e)
        self.pktlog.log("TX", addr, pkt, len(data), self.clock.now_us())

    def send_error(self, addr, code):
        self.send(addr, make(MsgType.ERROR, 0, 0, self.clock.now_us(),
                             payload=bytes([int(code)])))

    def live_peers(self):
        return [p for p in self.by_cid.values() if p.alive]

    # ---- message handlers -------------------------------------------------
    def handle(self, data, addr, t_recv):
        try:
            pkt = decode(data)
        except ProtocolError as e:
            self.pktlog.log("RX", addr, None, len(data), t_recv)
            self.log.warning("malformed packet from %s: %s", addr, e)
            self.totals["malformed"] += 1
            self.send_error(addr, ErrCode.BAD_PACKET)
            return
        self.pktlog.log("RX", addr, pkt, len(data), t_recv)
        if pkt.msg_type == MsgType.INIT:
            return self.on_init(pkt, addr)
        peer = self.by_addr.get(addr)
        if peer is None:
            self.send_error(addr, ErrCode.NOT_REGISTERED)
            return
        peer.last_heard = time.monotonic()
        if not peer.alive:
            peer.alive = True
            self.log.info("client %d is back", peer.cid)
        try:
            if pkt.msg_type == MsgType.DATA:
                self.on_data(pkt, peer, t_recv)
            elif pkt.msg_type == MsgType.EXEC_ACK:
                self.on_exec_ack(pkt, peer)
            elif pkt.msg_type in (MsgType.ACTION_CONFIRM,
                                  MsgType.DEADLINE_MISS):
                self.on_report(pkt, peer)
            else:
                self.log.warning("ignoring unexpected %s from client %d",
                                 pkt.msg_type.name, peer.cid)
        except ProtocolError as e:
            self.log.warning("bad %s payload from client %d: %s",
                             pkt.msg_type.name, peer.cid, e)
            self.totals["malformed"] += 1

    def on_init(self, pkt, addr):
        name = pkt.payload.decode("utf-8", "replace")
        peer = self.by_addr.get(addr)
        if peer is None:
            peer = next((p for p in self.by_cid.values() if p.name == name),
                        None)
            if peer is not None:                  # restarted client
                del self.by_addr[peer.addr]
                peer.addr = addr
                peer.samples = 0
                self.by_addr[addr] = peer
                self.totals["rejoins"] += 1
                self.log.info("client %d (%s) rejoined from %s", peer.cid,
                              name, addr)
            elif len(self.by_cid) >= self.a.clients:
                self.log.warning("rejecting INIT from %s: session full", addr)
                self.send_error(addr, ErrCode.SESSION_FULL)
                return
            else:
                cid = len(self.by_cid) + 1
                peer = Peer(cid, addr, name)
                self.by_addr[addr] = peer
                self.by_cid[cid] = peer
                self.log.info("registered client %d (%s) at %s", cid, name,
                              addr)
        peer.last_heard = time.monotonic()
        peer.alive = True
        self.send(addr, make(MsgType.INIT_ACK, peer.cid, pkt.seq,
                             self.clock.now_us(),
                             payload=pack_init_ack(self.a.clients,
                                                   self.a.lead_ms,
                                                   self.a.min_samples)))

    def on_data(self, pkt, peer, t2):
        t3 = self.clock.now_us()
        self.send(peer.addr, make(MsgType.ACK, peer.cid, pkt.seq, t3,
                                  payload=pack_probe_reply(t2, t3)))
        off, srtt, std, n = unpack_sync_report(pkt.payload)
        peer.offset_us, peer.srtt_us, peer.rtt_std_us, peer.samples = \
            off, srtt, std, n
        self._sync.writerow([t2, peer.cid, pkt.seq, off, srtt, std, n])

    def entry(self, pkt, peer):
        r = self.active
        if r is None or pkt.seq != r["seq"]:
            return None
        return r["clients"].get(peer.cid)

    def on_exec_ack(self, pkt, peer):
        e = self.entry(pkt, peer)
        if e is None or e["state"] != "PENDING":
            return
        e["state"] = "ACKED"
        if e["tx"] == 1:                          # Karn: only unambiguous RTTs
            e["ack_rtt"] = int((time.monotonic() - e["first_tx"]) * 1e6)

    def on_report(self, pkt, peer):
        ack = make(MsgType.CONFIRM_ACK, peer.cid, pkt.seq, self.clock.now_us(),
                   action=pkt.action)
        e = self.entry(pkt, peer)
        if e is None:
            # report for a closed round (our CONFIRM_ACK was lost): ack again
            self.totals["late_reports"] += 1
            self.send(peer.addr, ack)
            return
        if e["state"] in ("CONFIRMED", "MISSED"):
            self.totals["dup_reports"] += 1
        elif pkt.msg_type == MsgType.ACTION_CONFIRM:
            off, bound = unpack_confirm(pkt.payload)
            e.update(state="CONFIRMED", exec_local=pkt.ts_us, offset=off,
                     bound=bound)
        else:
            e.update(state="MISSED", lateness=unpack_miss(pkt.payload))
            self.log.info("round %d: client %d reports DEADLINE_MISS "
                          "(%.3f ms late)", pkt.seq, peer.cid,
                          e["lateness"] / 1000.0)
        self.send(peer.addr, ack)

    # ---- rounds -----------------------------------------------------------
    def send_execute(self, peer, e, seq, target):
        retx = e["tx"] > 0
        self.send(peer.addr, make(MsgType.EXECUTE_AT, peer.cid, seq, target,
                                  action=Action.BREACH,
                                  payload=pack_execute(e["tx"]),
                                  flags=FLAG_RETX if retx else 0))
        now = time.monotonic()
        if not retx:
            e["first_tx"] = now
        e["tx"] += 1
        e["next_tx"] = now + peer.rto_s(self.a.rto_min_ms / 1000.0,
                                        self.a.rto_max_ms / 1000.0) \
            * (2 ** min(e["tx"] - 1, 3))
        self.totals["execute_at_tx"] += 1
        self.totals["execute_at_retx"] += int(retx)

    def initial_state(self, p):
        if not p.alive:
            return "DEAD"
        if p.samples < self.a.min_samples:      # rejoined, not synced yet
            return "NOT_READY"
        return "PENDING"

    def start_round(self):
        seq = self.rounds_done + 1
        target = self.clock.now_us() + self.a.lead_ms * 1000
        now = time.monotonic()
        lead = self.a.lead_ms / 1000.0
        self.active = {
            "seq": seq, "target": target,
            "retx_until": now + lead + self.a.grace_ms / 1000.0,
            "close_at": now + lead + (self.a.grace_ms
                                      + self.a.confirm_wait_ms) / 1000.0,
            "clients": {p.cid: {"state": self.initial_state(p),
                                "tx": 0, "next_tx": 0.0, "first_tx": 0.0,
                                "ack_rtt": ""}
                        for p in self.by_cid.values()}}
        for cid, e in self.active["clients"].items():
            if e["state"] == "PENDING":
                self.send_execute(self.by_cid[cid], e, seq, target)
        self.log.info("round %d: EXECUTE_AT target=%d (+%d ms)", seq, target,
                      self.a.lead_ms)

    def retransmit(self):
        r = self.active
        now = time.monotonic()
        if now > r["retx_until"]:
            return
        for cid, e in r["clients"].items():
            if e["state"] == "PENDING" and now >= e["next_tx"] \
                    and self.by_cid[cid].alive:
                self.send_execute(self.by_cid[cid], e, r["seq"], r["target"])

    def round_complete(self):
        r = self.active
        if time.monotonic() >= r["close_at"]:
            return True
        return all(e["state"] in ("CONFIRMED", "MISSED", "DEAD", "NOT_READY")
                   or not self.by_cid[cid].alive
                   for cid, e in r["clients"].items())

    def close_round(self):
        r = self.active
        counts = dict.fromkeys(("CONFIRMED", "MISSED", "LOST", "UNCONFIRMED",
                                "DEAD", "NOT_READY"), 0)
        corrected = []
        for cid in sorted(r["clients"]):
            e = r["clients"][cid]
            st = e["state"]
            if st == "PENDING":
                st = "LOST" if self.by_cid[cid].alive else "DEAD"
            elif st == "ACKED":
                st = "UNCONFIRMED"
            counts[st] += 1
            row = [r["seq"], cid, r["target"], st, e["tx"], e["ack_rtt"]]
            if st == "CONFIRMED":
                exec_server = e["exec_local"] + e["offset"]   # local->server
                corrected.append(exec_server)
                row += [e["exec_local"], e["offset"], e["bound"], exec_server,
                        "%.3f" % ((exec_server - r["target"]) / 1000.0), ""]
            elif st == "MISSED":
                row += ["", "", "", "", "", e["lateness"]]
            else:
                row += ["", "", "", "", "", ""]
            self._exec.writerow(row)
        div = None
        if len(corrected) >= 2:
            div = (max(corrected) - min(corrected)) / 1000.0
            self.divergences.append(div)
        retx = sum(max(0, e["tx"] - 1) for e in r["clients"].values())
        self._sum.writerow([r["seq"], r["target"], counts["CONFIRMED"],
                            counts["MISSED"], counts["LOST"],
                            counts["UNCONFIRMED"], counts["DEAD"],
                            counts["NOT_READY"], retx,
                            "" if div is None else "%.3f" % div])
        self.totals["executed"] += counts["CONFIRMED"]
        self.totals["missed"] += counts["MISSED"]
        self.totals["lost"] += counts["LOST"]
        self.totals["unconfirmed"] += counts["UNCONFIRMED"]
        self.log.info("round %d: executed=%d missed=%d lost=%d dead=%d "
                      "retx=%d reported_divergence=%s ms", r["seq"],
                      counts["CONFIRMED"], counts["MISSED"], counts["LOST"],
                      counts["DEAD"], retx,
                      "n/a" if div is None else "%.3f" % div)
        self.rounds_done += 1
        self.active = None
        self.next_round_at = time.monotonic() + self.a.gap_ms / 1000.0
        for f in (self._exec_f, self._sum_f, self._sync_f):
            f.flush()
        self.pktlog.flush()

    def check_liveness(self):
        now = time.monotonic()
        for p in self.by_cid.values():
            if p.alive and now - p.last_heard > self.a.dead_after_s:
                p.alive = False
                self.totals["deaths"] += 1
                self.log.warning("client %d silent for %.1f s: marked DEAD",
                                 p.cid, now - p.last_heard)

    def finish(self):
        for _ in range(3):                      # FIN is idempotent; UDP may drop
            for p in self.by_cid.values():
                self.send(p.addr, make(MsgType.FIN, p.cid, 0,
                                       self.clock.now_us()))
            time.sleep(0.03)
        d = sorted(self.divergences)
        self.log.info("SUMMARY rounds=%d %s reported_divergence_ms "
                      "min/median/max = %s", self.rounds_done,
                      " ".join("%s=%d" % kv for kv in self.totals.items()),
                      "%.3f/%.3f/%.3f" % (d[0], d[len(d) // 2], d[-1])
                      if d else "n/a")
        with open(os.path.join(self.a.outdir, "server_summary.json"),
                  "w") as f:
            json.dump({"rounds": self.rounds_done, **self.totals,
                       "args": vars(self.a)}, f, indent=2)
        self.exit_code = 0 if self.rounds_done == self.a.rounds else 1
        self.done = True

    def tick(self):
        now = time.monotonic()
        self.check_liveness()
        if self.state == "REGISTERING":
            if len(self.by_cid) == self.a.clients:
                self.state = "WAIT_SYNC"
                self.log.info("all %d clients registered, waiting for sync",
                              self.a.clients)
            elif now - self.started > self.a.wait_timeout:
                self.log.error("timeout waiting for clients (%d/%d)",
                               len(self.by_cid), self.a.clients)
                self.finish()
                self.exit_code = 1
        elif self.state == "WAIT_SYNC":
            ready = [p for p in self.by_cid.values()
                     if p.samples >= self.a.min_samples]
            if len(ready) == self.a.clients:
                self.state = "RUNNING"
                self.next_round_at = now + self.a.settle_s
                self.log.info("all clients synchronised (offsets ms: %s), "
                              "starting rounds", ", ".join(
                                  "%d:%.3f" % (p.cid, p.offset_us / 1000.0)
                                  for p in self.by_cid.values()))
            elif now - self.started > self.a.wait_timeout:
                self.log.error("timeout waiting for sync (%d/%d ready)",
                               len(ready), self.a.clients)
                self.finish()
                self.exit_code = 1
        elif self.state == "RUNNING":
            if self.active is None:
                if self.rounds_done >= self.a.rounds:
                    self.finish()
                elif now >= self.next_round_at:
                    self.start_round()
            else:
                self.retransmit()
                if self.round_complete():
                    self.close_round()

    def run(self):
        while not self.done:
            self.tick()
            try:
                data, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except ConnectionError:              # Windows: ICMP unreachable
                continue
            self.handle(data, addr, self.clock.now_us())
        self.pktlog.close()
        for f in (self._exec_f, self._sum_f, self._sync_f):
            f.close()
        return self.exit_code


def main():
    ap = argparse.ArgumentParser(description="CHRONOBREACH v1 server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9999)
    ap.add_argument("--clients", type=int, default=4)
    ap.add_argument("--rounds", type=int, default=50)
    ap.add_argument("--lead-ms", type=int, default=500,
                    help="command lead time, allowed 300..1000")
    ap.add_argument("--grace-ms", type=int, default=300,
                    help="keep retransmitting EXECUTE_AT this long after "
                         "the deadline so late copies are reported")
    ap.add_argument("--confirm-wait-ms", type=int, default=1000)
    ap.add_argument("--gap-ms", type=int, default=200,
                    help="pause between rounds")
    ap.add_argument("--min-samples", type=int, default=8)
    ap.add_argument("--settle-s", type=float, default=3.0,
                    help="pause after all clients are synced, so the first "
                         "command does not land during process start-up")
    ap.add_argument("--rto-min-ms", type=int, default=50)
    ap.add_argument("--rto-max-ms", type=int, default=400)
    ap.add_argument("--dead-after-s", type=float, default=3.0)
    ap.add_argument("--wait-timeout", type=float, default=40.0)
    ap.add_argument("--outdir", default="results/server")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    if not 300 <= a.lead_ms <= 1000:
        ap.error("--lead-ms must be within 300..1000 (project constraint)")
    sys.exit(Server(a).run())


if __name__ == "__main__":
    main()
