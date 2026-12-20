-- Wireshark dissector for CHRONOBREACH v1 (CDDAP).
-- Install: copy into the Wireshark personal plugins folder
--   (Help > About Wireshark > Folders > Personal Lua Plugins), restart,
-- or run once:  wireshark -X lua_script:scripts/chronobreach.lua capture.pcap
-- Decodes UDP port 9999 (server) and 10000 (emulator front port).
-- Display filter examples: cbr.type == 5   cbr.retx == 1   cbr.seq == 14

local p = Proto("cbr", "CHRONOBREACH v1 (CDDAP)")

local types = {
  [0] = "INIT", [1] = "INIT_ACK", [2] = "DATA", [3] = "ACK", [4] = "ERROR",
  [5] = "EXECUTE_AT", [6] = "ACTION_CONFIRM", [7] = "FIN", [8] = "EXEC_ACK",
  [9] = "DEADLINE_MISS", [10] = "CONFIRM_ACK",
}
local actions = { [0] = "NONE", [1] = "BREACH" }
local errors = { [1] = "BAD_PACKET", [2] = "SESSION_FULL", [3] = "NOT_REGISTERED" }

local f = p.fields
f.version = ProtoField.uint8("cbr.version", "Version", base.DEC, nil, 0xF0)
f.type = ProtoField.uint8("cbr.type", "MsgType", base.DEC, types, 0x0F)
f.flags = ProtoField.uint8("cbr.flags", "Flags", base.HEX)
f.retx = ProtoField.uint8("cbr.retx", "RETX", base.DEC, nil, 0x01)
f.cid = ProtoField.uint16("cbr.client_id", "ClientID")
f.seq = ProtoField.uint32("cbr.seq", "SeqNum")
f.action = ProtoField.uint8("cbr.action", "Action_Command", base.DEC, actions)
f.plen = ProtoField.uint8("cbr.payload_len", "Payload_Length")
f.ts = ProtoField.uint64("cbr.ts_us", "Timestamp (us)")
f.name = ProtoField.string("cbr.name", "Client name")
f.t2 = ProtoField.uint64("cbr.t2", "t2 server receive (us)")
f.t3 = ProtoField.uint64("cbr.t3", "t3 server send (us)")
f.n = ProtoField.uint16("cbr.clients", "Clients")
f.lead = ProtoField.uint16("cbr.lead_ms", "Lead time (ms)")
f.mins = ProtoField.uint16("cbr.min_samples", "Min samples")
f.off = ProtoField.int64("cbr.offset_us", "Offset estimate (us)")
f.srtt = ProtoField.uint32("cbr.srtt_us", "Smoothed RTT (us)")
f.std = ProtoField.uint32("cbr.rtt_std_us", "RTT std dev (us)")
f.samples = ProtoField.uint16("cbr.samples", "Samples")
f.attempt = ProtoField.uint8("cbr.attempt", "Attempt")
f.conf = ProtoField.uint32("cbr.conf_us", "Confidence +/- (us)")
f.late = ProtoField.uint64("cbr.lateness_us", "Lateness (us)")
f.err = ProtoField.uint8("cbr.error", "Error code", base.DEC, errors)

function p.dissector(buf, pinfo, tree)
  if buf:len() < 18 or bit.rshift(buf(0, 1):uint(), 4) ~= 1 then return 0 end
  local mt = bit.band(buf(0, 1):uint(), 0x0F)
  local retx = bit.band(buf(1, 1):uint(), 0x01) == 1
  pinfo.cols.protocol = "CHRONOBREACH"
  pinfo.cols.info = string.format("%s%s cid=%d seq=%d", types[mt] or "?",
    retx and " [RETX]" or "", buf(2, 2):uint(), buf(4, 4):uint())
  local t = tree:add(p, buf(), "CHRONOBREACH v1")
  local h = t:add(buf(0, 18), "Header (18 bytes)")
  h:add(f.version, buf(0, 1)); h:add(f.type, buf(0, 1))
  local fl = h:add(f.flags, buf(1, 1)); fl:add(f.retx, buf(1, 1))
  h:add(f.cid, buf(2, 2)); h:add(f.seq, buf(4, 4)); h:add(f.action, buf(8, 1))
  h:add(f.plen, buf(9, 1)); h:add(f.ts, buf(10, 8))
  local pl = buf:len() - 18
  if pl <= 0 then return buf:len() end
  local b = buf(18, pl)
  local s = t:add(b, "Payload")
  if mt == 0 then s:add(f.name, b)
  elseif mt == 1 and pl >= 6 then
    s:add(f.n, b(0, 2)); s:add(f.lead, b(2, 2)); s:add(f.mins, b(4, 2))
  elseif mt == 2 and pl >= 18 then
    s:add(f.off, b(0, 8)); s:add(f.srtt, b(8, 4)); s:add(f.std, b(12, 4))
    s:add(f.samples, b(16, 2))
  elseif mt == 3 and pl >= 16 then s:add(f.t2, b(0, 8)); s:add(f.t3, b(8, 8))
  elseif mt == 4 then s:add(f.err, b(0, 1))
  elseif mt == 5 then s:add(f.attempt, b(0, 1))
  elseif mt == 6 and pl >= 12 then s:add(f.off, b(0, 8)); s:add(f.conf, b(8, 4))
  elseif mt == 9 and pl >= 8 then s:add(f.late, b(0, 8))
  end
  return buf:len()
end

local udp = DissectorTable.get("udp.port")
udp:add(9999, p)
udp:add(10000, p)
