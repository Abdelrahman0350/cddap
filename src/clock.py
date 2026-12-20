"""
Clock model and the offset math used by CHRONOBREACH.

Four timestamps per probe:
  t1 = client send time    (client clock)
  t2 = server receive time (server clock)
  t3 = server send time    (server clock)
  t4 = client receive time (client clock)

Assume one-way delays d_up and d_down, and server_clock = client_clock + theta.
  t2 = t1 + theta + d_up     ->  t2 - t1 = theta + d_up
  t4 = t3 - theta + d_down   ->  t3 - t4 = theta - d_down
  Add the two lines:  (t2 - t1) + (t3 - t4) = 2*theta + (d_up - d_down)
  =>  theta_hat = ((t2 - t1) + (t3 - t4)) / 2,  error = (d_up - d_down) / 2
  RTT = (t4 - t1) - (t3 - t2) = d_up + d_down
Because |d_up - d_down| <= d_up + d_down, one sample's error is at most RTT/2.
That bound is why low-RTT samples are trusted more.

Complexity: sample_from_timestamps O(1); OffsetEstimator.add O(W log W) for
window W (W = 32, so effectively O(1)); memory O(W).
"""
import math
import os
import platform
import statistics
import sys
import time
from collections import deque


def _epoch_anchor_us():
    env = os.environ.get("CDDAP_EPOCH_ANCHOR_US")
    if env:
        return int(env)
    return time.time_ns() // 1000 - time.perf_counter_ns() // 1000


# The host timebase is the system-wide monotonic counter, shifted once onto
# the Unix epoch. The system realtime clock can be stepped mid-run (WSL2
# re-syncs with Windows this way, so can NTP); the monotonic counter never
# jumps, so deadlines and ground truth survive such steps. The test runner
# passes one anchor to every process so they all share the same timebase.
EPOCH_ANCHOR_US = _epoch_anchor_us()


def wall_us():
    """Host timebase in us since the epoch (step-free). Every emulated clock
    is built on it, and the testbed uses it as ground truth."""
    return EPOCH_ANCHOR_US + time.perf_counter_ns() // 1000


class Clock:
    """Local clock = host clock + constant skew + linear drift. Lets one
    machine emulate clients whose clocks are wrong and keep drifting."""

    def __init__(self, skew_us=0, drift_ppm=0.0):
        self.skew_us = int(skew_us)
        self.drift_ppm = float(drift_ppm)
        self.t0 = wall_us()

    def error_at(self, w):
        return self.skew_us + self.drift_ppm * (w - self.t0) / 1e6

    def now_us(self):
        w = wall_us()
        return int(w + self.error_at(w))

    def true_offset_us(self):
        """server - client right now. The server clock is the host clock,
        so this is just minus our error. Testbed instrumentation only."""
        return -int(self.error_at(wall_us()))


def sample_from_timestamps(t1, t2, t3, t4):
    rtt = (t4 - t1) - (t3 - t2)
    offset = ((t2 - t1) + (t3 - t4)) // 2
    return rtt, offset


class OffsetEstimator:
    """Rolling window of recent probe samples (at most W, none older than
    max_age_s), with four offset estimates kept side by side:

      latest   - newest sample only (no filtering)
      mean     - plain rolling mean of the window
      minrtt   - rolling mean of the 4 lowest-RTT samples
      adaptive - default, what clients execute with (see below)

    Adaptive subset selection: sort the window by RTT and consider the
    lowest-k subsets for k in {32, 16, 8, 4} (k <= n). Start from the whole
    window (plain rolling mean). Move to a smaller, lower-RTT subset only if
    its standard error  SE_k = stdev(offsets_k) / sqrt(k)  is below c * SE of
    the subset currently chosen (c = 0.5). Symmetric jitter keeps the full
    mean (more samples win); queueing spikes shrink it to the clean low-RTT
    core. The reported confidence is 2 * SE of the chosen subset.

    RTT statistics: Jacobson EWMAs (srtt gain 1/8, rttvar gain 1/4) and the
    window standard deviation, which is the reported rtt jitter.
    Complexity: add / estimate O(W log W) with W = 32 -> O(1).
    """

    SUBSETS = (32, 16, 8, 4)

    def __init__(self, window=32, max_age_s=6.0, c=0.5, k=4):
        self.window = window
        self.max_age_s = max_age_s
        self.c = c
        self.k = k
        self.samples = deque(maxlen=window)   # (rtt_us, offset_us, mono_s)
        self.count = 0
        self.srtt = None
        self.rttvar = None
        self.chosen_k = 0
        self.se_us = 0.0

    def add(self, rtt_us, offset_us):
        if rtt_us < 0:
            return False                      # impossible sample, drop it
        now = time.monotonic()
        self.samples.append((rtt_us, offset_us, now))
        while len(self.samples) > self.k and \
                now - self.samples[0][2] > self.max_age_s:
            self.samples.popleft()
        self.count += 1
        if self.srtt is None:
            self.srtt = float(rtt_us)
            self.rttvar = rtt_us / 2.0
        else:
            self.rttvar = 0.75 * self.rttvar + 0.25 * abs(self.srtt - rtt_us)
            self.srtt = 0.875 * self.srtt + 0.125 * rtt_us
        self._select()
        return True

    def ready(self, min_samples):
        return self.count >= min_samples

    @staticmethod
    def _se(offs):
        if len(offs) < 2:
            return float("inf")
        return statistics.pstdev(offs) / math.sqrt(len(offs))

    def _select(self):
        ranked = [o for _, o, _ in sorted(self.samples)]
        n = len(ranked)
        best_k, best_se = n, self._se(ranked)
        for k in self.SUBSETS:
            if k >= n:
                continue
            se = self._se(ranked[:k])
            if se < self.c * best_se:
                best_k, best_se = k, se
        self.chosen_k = best_k
        self.se_us = best_se if math.isfinite(best_se) else 0.0
        self._adaptive = int(sum(ranked[:best_k]) / best_k)

    def latest(self):
        return self.samples[-1][1]

    def mean(self):
        return int(sum(o for _, o, _ in self.samples) / len(self.samples))

    def minrtt(self):
        best = sorted(self.samples)[:self.k]
        return int(sum(o for _, o, _ in best) / len(best))

    def adaptive(self):
        return self._adaptive

    def bound_us(self):
        """~95% confidence half-width of the adaptive estimate."""
        return int(2 * self.se_us)

    def estimate(self, method="adaptive"):
        return getattr(self, method)()

    def rtt_std(self):
        if len(self.samples) < 2:
            return 0.0
        return statistics.pstdev(r for r, _, _ in self.samples)

    def rto_us(self, lo=50_000, hi=1_000_000):
        if self.srtt is None:
            return 200_000
        return int(min(hi, max(lo, self.srtt + 4 * self.rttvar)))


def adaptive_interval_ms(rtt_std_us, i_min=100, i_max=500, j_ref_us=1000):
    """Probe faster when the path is jittery (more chances to catch a
    low-RTT sample), slower when it is quiet (less overhead).
    interval = clamp(i_max / (1 + sigma / j_ref), i_min, i_max)."""
    return max(i_min, min(i_max, i_max / (1.0 + rtt_std_us / j_ref_us)))


def _spin_margin_us():
    # Floor for the spin window. Linux nanosleep overshoots by ~50-100 us;
    # Windows with Python >= 3.11 has ~1 ms timers, older builds 15.6 ms.
    if platform.system() == "Windows":
        return 2_000 if sys.version_info >= (3, 11) else 16_000
    if platform.system() == "Darwin":
        return 1_000
    return 300


SPIN_MARGIN_US = _spin_margin_us()


class Waker:
    """Precise waits with a self-calibrating spin window.

    Every sleep records how late the OS woke us up: our own waits, the
    start-up test and the sync thread's long idle waits between probes,
    which are the ones a VM wakes late from. The spin window is
    1.5 x the worst overshoot of the last 32 sleeps + 0.3 ms, between the
    platform floor and 80 ms. On bare Linux it stays near 0.3 ms; inside a
    VM whose idle timers ride the host's 15.6 ms tick (WSL2), it grows until
    the final approach is spun instead of slept. Until 3 long (>= 100 ms)
    sleeps have been measured, the window stays at the cap: short busy
    sleeps do not show VM timer lag, so the first command must not trust
    them. Any single overshoot above 2 ms marks the platform as laggy for
    the rest of the session: VM lag is heavy-tailed (we saw 3-5 ms most of
    the time and 45 ms now and then), so a short history cannot bound it.
    Time: O(1) per sleep; memory O(32).
    """

    LONG_US = 100_000       # idle sleeps this long reveal VM timer lag
    TRUST_AFTER = 3         # long sleeps needed before the cap is relaxed
    LAGGY_US = 2_000        # any overshoot above this: timer lag is real

    def __init__(self, floor_us=SPIN_MARGIN_US, cap_us=80_000):
        self.floor_us = floor_us
        self.cap_us = cap_us
        self.overshoots = deque(maxlen=32)
        self.long_seen = 0
        self.laggy = False

    def margin_us(self):
        if self.laggy or self.long_seen < self.TRUST_AFTER:
            return self.cap_us              # laggy or unproven: assume worst
        worst = max(self.overshoots, default=0)
        return int(min(self.cap_us, max(self.floor_us, 1.5 * worst + 300)))

    def record(self, intended_us, actual_us):
        late = max(0, actual_us - intended_us)
        self.overshoots.append(late)
        if late > self.LAGGY_US:
            self.laggy = True               # sticky: VM lag is heavy-tailed
        if intended_us >= self.LONG_US:
            self.long_seen += 1

    def sleep_us(self, us):
        t0 = time.perf_counter_ns()
        time.sleep(us / 1e6)
        self.record(us, (time.perf_counter_ns() - t0) // 1000)

    def calibrate(self, n=10, step_us=30_000):
        for _ in range(n):
            self.sleep_us(step_us)
        return self.margin_us()

    def wait_until(self, clock, target_us):
        while True:
            remaining = target_us - clock.now_us()
            if remaining <= 0:
                return
            m = self.margin_us()
            if remaining > m:
                self.sleep_us(remaining - m)
            else:
                time.sleep(0)


def percentile(values, q):
    """Nearest-rank percentile, q in [0, 100]."""
    v = sorted(values)
    if not v:
        return math.nan
    i = min(len(v) - 1, max(0, int(math.ceil(q / 100.0 * len(v))) - 1))
    return v[i]
