"""
Prints CHRONOBREACH packets from a pcap, decoded field by field.
Standard library only (no scapy / tshark needed).

  python3 scripts/pcap_decode.py capture.pcap                 # everything
  python3 scripts/pcap_decode.py capture.pcap --retx          # RETX + context
  python3 scripts/pcap_decode.py capture.pcap --seq 7 --types EXECUTE_AT,EXEC_ACK
  python3 scripts/pcap_decode.py capture.pcap --port 9999     # one leg only

Handles classic pcap with Ethernet, Linux cooked (SLL/SLL2) or BSD loopback
link types, which covers tcpdump on lo for Linux, WSL2 and macOS.
Complexity: O(P) time for P packets, O(1) memory (streaming).
"""
import argparse
import os
import signal
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "src"))
from protocol import (FLAG_RETX, MsgType, ProtocolError, decode,  # noqa: E402
                      unpack_confirm, unpack_execute, unpack_init_ack,
                      unpack_miss, unpack_probe_reply, unpack_sync_report)


def packets(path):
    with open(path, "rb") as f:
        gh = f.read(24)
        magic = gh[:4]
        if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
            e = "<"
        elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
            e = ">"
        else:
            sys.exit("not a classic pcap file (pcapng? convert with: "
                     "editcap -F pcap in.pcapng out.pcap)")
        nano = magic in (b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d")
        linktype = struct.unpack(e + "I", gh[20:24])[0]
        while True:
            h = f.read(16)
            if len(h) < 16:
                return
            sec, frac, incl, _ = struct.unpack(e + "IIII", h)
            data = f.read(incl)
            ts = sec + frac / (1e9 if nano else 1e6)
            ip = strip_link(data, linktype)
            if ip is not None:
                yield ts, ip


def strip_link(d, lt):
    if lt == 1:                                   # Ethernet
        return d[14:] if d[12:14] == b"\x08\x00" else None
    if lt == 113:                                 # Linux SLL
        return d[16:] if d[14:16] == b"\x08\x00" else None
    if lt == 276:                                 # Linux SLL2
        return d[20:] if d[0:2] == b"\x08\x00" else None
    if lt in (0, 108):                            # BSD loopback / null
        return d[4:]
    if lt == 101:                                 # raw IP
        return d
    return None


def udp(ip):
    if len(ip) < 20 or ip[0] >> 4 != 4 or ip[9] != 17:
        return None
    ihl = (ip[0] & 0x0F) * 4
    src = ".".join(map(str, ip[12:16]))
    dst = ".".join(map(str, ip[16:20]))
    sp, dp, ln = struct.unpack("!HHH", ip[ihl:ihl + 6])
    return src, sp, dst, dp, ip[ihl + 8:ihl + ln]


def describe(p):
    t = p.msg_type
    try:
        if t == MsgType.INIT:
            return "name=%s" % p.payload.decode("utf-8", "replace")
        if t == MsgType.INIT_ACK:
            n, lead, mins = unpack_init_ack(p.payload)
            return "clients=%d lead=%dms min_samples=%d" % (n, lead, mins)
        if t == MsgType.DATA:
            off, srtt, std, n = unpack_sync_report(p.payload)
            return "t1=%d | report: offset=%.3fms srtt=%.3fms rtt_std=%.3fms " \
                   "samples=%d" % (p.ts_us, off / 1e3, srtt / 1e3, std / 1e3, n)
        if t == MsgType.ACK:
            t2, t3 = unpack_probe_reply(p.payload)
            return "t2=%d t3=%d (hold %dus)" % (t2, t3, t3 - t2)
        if t == MsgType.EXECUTE_AT:
            return "target=%d attempt=%d" % (p.ts_us, unpack_execute(p.payload))
        if t == MsgType.ACTION_CONFIRM:
            off, conf = unpack_confirm(p.payload)
            return "exec_local=%d offset=%.3fms conf=+/-%.3fms" % (
                p.ts_us, off / 1e3, conf / 1e3)
        if t == MsgType.DEADLINE_MISS:
            return "late by %.3fms" % (unpack_miss(p.payload) / 1e3)
        if t == MsgType.ERROR:
            return "code=%d" % p.payload[0] if p.payload else "code=?"
    except (ProtocolError, IndexError):
        return "bad payload"
    return "ts=%d" % p.ts_us


def main():
    if hasattr(signal, "SIGPIPE"):               # quiet exit when piped to head
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    ap = argparse.ArgumentParser()
    ap.add_argument("pcap")
    ap.add_argument("--port", type=int, default=0,
                    help="only packets to/from this UDP port")
    ap.add_argument("--types", default="",
                    help="comma list of message types to show")
    ap.add_argument("--seq", type=int, default=None)
    ap.add_argument("--client", type=int, default=None)
    ap.add_argument("--retx", action="store_true",
                    help="only commands that needed a retransmission")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    want = {MsgType[x.strip()] for x in a.types.split(",") if x.strip()}

    rows, t0 = [], None
    for ts, ip in packets(a.pcap):
        u = udp(ip)
        if u is None:
            continue
        src, sp, dst, dp, payload = u
        if a.port and a.port not in (sp, dp):
            continue
        try:
            p = decode(payload)
        except ProtocolError as e:
            p = None
            info = "MALFORMED (%s)" % e
        if t0 is None:
            t0 = ts
        if p is not None:
            info = describe(p)
        rows.append((ts - t0, "%s:%d > %s:%d" % (src, sp, dst, dp), p, info,
                     len(payload)))

    keep_seqs = None
    if a.retx:
        keep_seqs = {(r[2].client_id, r[2].seq) for r in rows
                     if r[2] is not None and r[2].flags & FLAG_RETX}
    shown = 0
    print("%10s  %-33s %-15s %4s %3s %5s %4s  %s" % (
        "t(ms)", "src > dst", "type", "flag", "cid", "seq", "len", "fields"))
    for t, flow, p, info, ln in rows:
        if p is None:
            if want or keep_seqs is not None or a.seq is not None:
                continue
            print("%10.3f  %-33s %-15s %4s %3s %5s %4d  %s" % (
                t * 1e3, flow, "?", "", "", "", ln, info))
            continue
        if want and p.msg_type not in want:
            continue
        if a.seq is not None and p.seq != a.seq:
            continue
        if a.client is not None and p.client_id != a.client:
            continue
        if keep_seqs is not None and (p.client_id, p.seq) not in keep_seqs:
            continue
        if keep_seqs is not None and p.msg_type in (MsgType.DATA, MsgType.ACK):
            continue
        print("%10.3f  %-33s %-15s %4s %3d %5d %4d  %s" % (
            t * 1e3, flow, p.msg_type.name,
            "RETX" if p.flags & FLAG_RETX else "", p.client_id, p.seq, ln,
            info))
        shown += 1
        if a.limit and shown >= a.limit:
            break


if __name__ == "__main__":
    main()
