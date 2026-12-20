"""
User-space stand-in for `tc netem` on loopback, for machines where netem is
not available (Windows without WSL2, containers without the sch_netem module).
The official test runs use real netem; this proxy only reproduces the same
model so the code can be exercised anywhere.

Topology:  client <-> proxy:LISTEN <-> server:SERVER
Each client address gets its own upstream socket, so the server still sees
one distinct address per client.

Impairment model (same as netem with no distribution table):
  delay  : uniform in [delay - jitter, delay + jitter]; packets are released
           in time order, so jitter can reorder them (like netem's tfifo)
  loss   : netem's correlated generator
           u_n = (1 - rho) * U + rho * u_{n-1};  drop if u_n < p
One impairment state is shared by both directions, as with one qdisc on lo.
Seeded, so a run is reproducible (real netem is not).

Complexity: O(log Q) per packet for a heap of Q in-flight packets.
"""
import argparse
import heapq
import json
import random
import selectors
import signal
import socket
import time


class Impairment:
    def __init__(self, delay_ms, jitter_ms, loss_pct, corr_pct, seed):
        self.delay = delay_ms / 1000.0
        self.jitter = jitter_ms / 1000.0
        self.p = loss_pct / 100.0
        self.rho = corr_pct / 100.0
        self.rng = random.Random(seed)
        self.last_u = self.rng.random()
        self.stats = {"forwarded": 0, "dropped": 0}

    def drop(self):
        if self.p <= 0:
            return False
        u = self.rng.random()
        if self.rho:
            u = (1 - self.rho) * u + self.rho * self.last_u
        self.last_u = u
        return u < self.p

    def delay_s(self):
        if self.jitter:
            return max(0.0, self.delay + self.rng.uniform(-self.jitter,
                                                          self.jitter))
        return self.delay


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--listen-port", type=int, required=True)
    ap.add_argument("--server-port", type=int, required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--delay-ms", type=float, default=0)
    ap.add_argument("--jitter-ms", type=float, default=0)
    ap.add_argument("--loss-pct", type=float, default=0)
    ap.add_argument("--loss-corr-pct", type=float, default=0)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--stats", default="")
    a = ap.parse_args()

    imp = Impairment(a.delay_ms, a.jitter_ms, a.loss_pct, a.loss_corr_pct,
                     a.seed)
    server = (a.host, a.server_port)
    sel = selectors.DefaultSelector()
    front = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    front.bind((a.host, a.listen_port))
    front.setblocking(False)
    sel.register(front, selectors.EVENT_READ, None)
    upstream = {}                    # client addr -> socket towards server
    heap, order = [], 0
    running = [True]
    signal.signal(signal.SIGTERM, lambda *_: running.__setitem__(0, False))
    signal.signal(signal.SIGINT, lambda *_: running.__setitem__(0, False))

    while running[0]:
        timeout = 0.05
        if heap:
            timeout = max(0.0, min(timeout, heap[0][0] - time.monotonic()))
        for key, _ in sel.select(timeout):
            sock, client = key.fileobj, key.data
            try:
                data, src = sock.recvfrom(4096)
            except (BlockingIOError, ConnectionError):
                continue
            if client is None:                   # client -> server
                up = upstream.get(src)
                if up is None:
                    up = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    up.bind((a.host, 0))
                    up.setblocking(False)
                    sel.register(up, selectors.EVENT_READ, src)
                    upstream[src] = up
                out_sock, dst = up, server
            else:                                # server -> client
                out_sock, dst = front, client
            if imp.drop():
                imp.stats["dropped"] += 1
                continue
            order += 1
            heapq.heappush(heap, (time.monotonic() + imp.delay_s(), order,
                                  out_sock, dst, data))
        now = time.monotonic()
        while heap and heap[0][0] <= now:
            _, _, s, dst, data = heapq.heappop(heap)
            try:
                s.sendto(data, dst)
                imp.stats["forwarded"] += 1
            except OSError:
                pass
    if a.stats:
        with open(a.stats, "w") as f:
            json.dump({**imp.stats, **vars(a)}, f, indent=2)


if __name__ == "__main__":
    main()
