"""
CHRONOBREACH v1 (CDDAP) - wire format shared by server.py and client.py.

Header (18 bytes, network byte order, struct format "!BBHIBBQ"):

  offset size field
  ------ ---- ---------------------------------------------------------
   0      1   Ver(4 bits, high) | MsgType(4 bits, low)
   1      1   Flags (bit 0 = RETX, bits 1..7 reserved, sent as 0)
   2      2   ClientID (0 = not yet assigned)
   4      4   SeqNum  (probe number, or command number for EXECUTE_AT family)
   8      1   Action_Command (0 = none, 1 = BREACH)
   9      1   Payload_Length (bytes after the header)
  10      8   Timestamp, unsigned 64-bit microseconds since Unix epoch

The whole datagram (header + payload) is capped at 256 bytes.
Phase 2 fills message types 8..10, which v1 reserved, so the header layout
and version number are unchanged.

Complexity: encode/decode are O(L) time and space for payload length
L <= 238, a bounded constant, so O(1) per packet.
"""
import csv
import logging
import struct
import threading
from collections import namedtuple
from enum import IntEnum

PROTO_NAME = "CHRONOBREACH"
PROTO_VERSION = 1
HEADER_FMT = "!BBHIBBQ"
HEADER_LEN = struct.calcsize(HEADER_FMT)  # 18
MAX_DATAGRAM = 256
MAX_PAYLOAD = MAX_DATAGRAM - HEADER_LEN  # 238

FLAG_RETX = 0x01


class MsgType(IntEnum):
    INIT = 0            # C->S register (payload: name)
    INIT_ACK = 1        # S->C ClientID + session params
    DATA = 2            # C->S sync probe, ts=t1, payload: sync report
    ACK = 3             # S->C probe reply, payload: t2, t3
    ERROR = 4           # S->C error code
    EXECUTE_AT = 5      # S->C ts = absolute deadline in server time
    ACTION_CONFIRM = 6  # C->S ts = local exec time, payload: offset, bound
    FIN = 7             # S->C session finished
    EXEC_ACK = 8        # C->S command buffered, stop retransmitting
    DEADLINE_MISS = 9   # C->S command arrived late and was dropped
    CONFIRM_ACK = 10    # S->C confirm/miss report received
    # 11..15 reserved


class Action(IntEnum):
    NONE = 0
    BREACH = 1


class ErrCode(IntEnum):
    BAD_PACKET = 1
    SESSION_FULL = 2
    NOT_REGISTERED = 3


class ProtocolError(Exception):
    pass


Packet = namedtuple(
    "Packet", "msg_type flags client_id seq action ts_us payload")


def make(msg_type, client_id, seq, ts_us, action=0, payload=b"", flags=0):
    return Packet(MsgType(msg_type), flags, client_id, seq & 0xFFFFFFFF,
                  int(action), ts_us, payload)


def encode(p):
    if len(p.payload) > MAX_PAYLOAD:
        raise ValueError("payload too large: %d > %d" %
                         (len(p.payload), MAX_PAYLOAD))
    ver_type = (PROTO_VERSION << 4) | (int(p.msg_type) & 0x0F)
    head = struct.pack(HEADER_FMT, ver_type, p.flags, p.client_id, p.seq,
                       p.action, len(p.payload), p.ts_us)
    return head + p.payload


def decode(data):
    if len(data) < HEADER_LEN:
        raise ProtocolError("short datagram (%d bytes)" % len(data))
    if len(data) > MAX_DATAGRAM:
        raise ProtocolError("datagram too large (%d bytes)" % len(data))
    ver_type, flags, cid, seq, action, plen, ts = struct.unpack(
        HEADER_FMT, data[:HEADER_LEN])
    if (ver_type >> 4) != PROTO_VERSION:
        raise ProtocolError("bad version %d" % (ver_type >> 4))
    try:
        mtype = MsgType(ver_type & 0x0F)
    except ValueError:
        raise ProtocolError("unknown message type %d" % (ver_type & 0x0F))
    if plen != len(data) - HEADER_LEN:
        raise ProtocolError("length mismatch: header says %d, got %d" %
                            (plen, len(data) - HEADER_LEN))
    return Packet(mtype, flags, cid, seq, action, ts, data[HEADER_LEN:])


# ---- payload codecs -------------------------------------------------------
def _unpack(fmt, payload):
    try:
        return struct.unpack(fmt, payload)
    except struct.error as e:
        raise ProtocolError("bad payload: %s" % e)


def pack_probe_reply(t2, t3):                 # ACK: server rx / tx times
    return struct.pack("!QQ", t2, t3)


def unpack_probe_reply(payload):
    return _unpack("!QQ", payload)


def pack_init_ack(n_clients, lead_ms, min_samples):
    return struct.pack("!HHH", n_clients, lead_ms, min_samples)


def unpack_init_ack(payload):
    return _unpack("!HHH", payload)


# DATA carries the client's current sync state, so the server knows who is
# ready and can log every client's offset centrally.
SYNC_REPORT_FMT = "!qIIH"


def pack_sync_report(offset_us, srtt_us, rtt_std_us, n_samples):
    return struct.pack(SYNC_REPORT_FMT, int(offset_us),
                       min(int(srtt_us), 0xFFFFFFFF),
                       min(int(rtt_std_us), 0xFFFFFFFF),
                       min(int(n_samples), 0xFFFF))


def unpack_sync_report(payload):
    return _unpack(SYNC_REPORT_FMT, payload)


def pack_execute(attempt):                    # EXECUTE_AT: attempt number
    return struct.pack("!B", min(attempt, 255))


def unpack_execute(payload):
    return _unpack("!B", payload)[0] if payload else 0


def pack_confirm(offset_us, bound_us):       # offset used + error bound
    return struct.pack("!qI", int(offset_us), min(int(bound_us), 0xFFFFFFFF))


def unpack_confirm(payload):
    return _unpack("!qI", payload)


def pack_miss(lateness_us):
    return struct.pack("!Q", max(0, int(lateness_us)))


def unpack_miss(payload):
    return _unpack("!Q", payload)[0]


# ---- logging helpers ------------------------------------------------------
def make_logger(name, path, console=True):
    log = logging.getLogger(name)
    log.setLevel(logging.INFO)
    log.handlers = []
    fmt = logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)s "
                            "%(name)s: %(message)s", "%H:%M:%S")
    handlers = [logging.FileHandler(path, mode="w")]
    if console:
        handlers.append(logging.StreamHandler())
    for h in handlers:
        h.setFormatter(fmt)
        log.addHandler(h)
    return log


class PacketLog:
    """Thread-safe CSV log of every sent/received packet."""
    COLUMNS = ["wall_us", "dir", "peer", "msg_type", "flags", "client_id",
               "seq", "action", "ts_us", "bytes"]

    def __init__(self, path):
        self._f = open(path, "w", newline="")
        self._w = csv.writer(self._f)
        self._w.writerow(self.COLUMNS)
        self._lock = threading.Lock()

    def log(self, direction, peer, pkt, nbytes, t_us):
        peer = "%s:%s" % (peer[0], peer[1])
        if pkt is None:
            row = [t_us, direction, peer, "MALFORMED", "", "", "", "", "",
                   nbytes]
        else:
            row = [t_us, direction, peer, pkt.msg_type.name, pkt.flags,
                   pkt.client_id, pkt.seq, pkt.action, pkt.ts_us, nbytes]
        with self._lock:
            self._w.writerow(row)

    def flush(self):
        with self._lock:
            self._f.flush()

    def close(self):
        with self._lock:
            self._f.close()
