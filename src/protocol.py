"""
CHRONOBREACH v1 (CDDAP) - wire format shared by server.py and client.py.

Header (18 bytes, network byte order, struct format "!BBHIBBQ"):

  offset size field
  ------ ---- ---------------------------------------------------------
   0      1   Ver(4 bits, high) | MsgType(4 bits, low)
   1      1   Flags (reserved, 0 in v1)
   2      2   ClientID (0 = not yet assigned)
   4      4   SeqNum  (per-sender counter)
   8      1   Action_Command (0 = none, 1 = BREACH)
   9      1   Payload_Length (bytes after the header)
  10      8   Timestamp, unsigned 64-bit microseconds since Unix epoch

The whole datagram (header + payload) is capped at 256 bytes.

Complexity: encode/decode are O(L) time and O(L) space where L <= 238 is the
payload length (a bounded constant), i.e. O(1) per packet in practice.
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


class MsgType(IntEnum):
    INIT = 0            # client -> server : register
    INIT_ACK = 1        # server -> client : assigned ClientID + session params
    DATA = 2            # client -> server : timing probe (carries t1)
    ACK = 3             # server -> client : probe reply (carries t2, t3)
    ERROR = 4           # server -> client : error code
    EXECUTE_AT = 5      # server -> client : absolute deadline (server time)
    ACTION_CONFIRM = 6  # client -> server : local execution timestamp
    FIN = 7             # server -> client : session finished
    # 8..15 reserved (Phase 2: SYNC_REQ / SYNC_RESP, EXEC_NACK, ...)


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


def pack_probe_reply(t2, t3):          # ACK payload: server rx / tx times
    return struct.pack("!QQ", t2, t3)


def unpack_probe_reply(payload):
    return _unpack("!QQ", payload)


def pack_init_ack(n_clients, lead_ms):  # INIT_ACK payload: session params
    return struct.pack("!HH", n_clients, lead_ms)


def unpack_init_ack(payload):
    return _unpack("!HH", payload)


def pack_confirm(offset_us):            # ACTION_CONFIRM payload: signed offset
    return struct.pack("!q", offset_us)


def unpack_confirm(payload):
    return _unpack("!q", payload)[0]


# ---- logging helpers ------------------------------------------------------
def make_logger(name, path):
    log = logging.getLogger(name)
    log.setLevel(logging.INFO)
    log.handlers = []
    fmt = logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)s "
                            "%(name)s: %(message)s", "%H:%M:%S")
    for h in (logging.FileHandler(path, mode="w"), logging.StreamHandler()):
        h.setFormatter(fmt)
        log.addHandler(h)
    return log


class PacketLog:
    """Thread-safe CSV log of every sent/received packet (requirement 4)."""
    COLUMNS = ["wall_us", "dir", "peer", "msg_type", "client_id", "seq",
               "action", "ts_us", "bytes"]

    def __init__(self, path):
        self._f = open(path, "w", newline="")
        self._w = csv.writer(self._f)
        self._w.writerow(self.COLUMNS)
        self._lock = threading.Lock()

    def log(self, direction, peer, pkt, nbytes, t_us):
        peer = "%s:%s" % (peer[0], peer[1])
        if pkt is None:
            row = [t_us, direction, peer, "MALFORMED", "", "", "", "", nbytes]
        else:
            row = [t_us, direction, peer, pkt.msg_type.name, pkt.client_id,
                   pkt.seq, pkt.action, pkt.ts_us, nbytes]
        with self._lock:
            self._w.writerow(row)
            self._f.flush()

    def close(self):
        self._f.close()