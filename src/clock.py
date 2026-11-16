"""
Clock abstraction and the NTP-style offset math used by CHRONOBREACH.

Four timestamps per probe:
  t1 = client send time   (client clock)
  t2 = server receive time (server clock)
  t3 = server send time    (server clock)
  t4 = client receive time (client clock)

Assume equal one-way delay d each way, and server_clock = client_clock + theta.
  t2 = t1 + theta + d      ->  t2 - t1 = theta + d
  t4 = t3 - theta + d      ->  t3 - t4 = theta - d
  Add the two lines:  (t2 - t1) + (t3 - t4) = 2*theta
  =>  theta = ((t2 - t1) + (t3 - t4)) / 2
  RTT = (t4 - t1) - (t3 - t2) = 2*d   (total time minus server hold time)

Complexity: sample_from_timestamps O(1) time/space; best_sample O(n) time,
O(1) extra space for n samples.
"""
import time


class Clock:
    """Wall clock in microseconds, with an optional artificial skew so a single
    machine can emulate clients whose clocks are wrong."""

    def __init__(self, skew_us=0):
        self.skew_us = int(skew_us)

    def now_us(self):
        return time.time_ns() // 1000 + self.skew_us


def sample_from_timestamps(t1, t2, t3, t4):
    rtt = (t4 - t1) - (t3 - t2)
    offset = ((t2 - t1) + (t3 - t4)) // 2
    return rtt, offset


def best_sample(samples):
    """samples: list of (rtt_us, offset_us). The minimum-RTT sample is the one
    least polluted by queueing delay, so its offset is the most trustworthy."""
    return min(samples, key=lambda s: s[0])


def wait_until(clock, target_us, spin_margin_us=20000):
    """Sleep coarsely, then spin for the last 20 ms. 20 ms covers the ~15.6 ms
    timer granularity of Windows, so the same code works on Linux and Windows.
    Time O(1) calls; CPU spin bounded by spin_margin_us."""
    while True:
        remaining = target_us - clock.now_us()
        if remaining <= 0:
            return
        if remaining > spin_margin_us:
            time.sleep((remaining - spin_margin_us) / 1e6)