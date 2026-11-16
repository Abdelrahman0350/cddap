CHRONOBREACH v1 - Coordinated Deadline-Driven Action Protocol (CDDAP)
Computer Networks Major Task, Fall 2026 - Project 3 - Phase 1 Prototype
=========================================================================

DEMO VIDEO (Phase 1, 5 minutes):
    <PASTE VIDEO LINK HERE - set to "Anyone with the link can view">

Team:
    <Abdelrahman Amro Hussein> - <24P0350>
    <Omar Ramy Salama> - <24P0252>
    <Aly Ahmed Eltallawy> - <24P0279>
    <Ahmed Baher Amir> - <24P0274>
    <Ali Hassan Ali Koura> - <23P0126>


1. WHAT THIS IS
---------------
A UDP protocol in which one server (the time authority) commands four
clients to execute an action at the same instant. Each client measures its
clock offset to the server using four-timestamp probes, then executes each
EXECUTE_AT command when its offset-corrected clock reaches the target time,
and reports back with ACTION_CONFIRM. The server converts every report to
server time and measures the execution divergence between clients.

Phase 1 demonstrates: registration (INIT / INIT_ACK), clock-sync data
exchange (DATA / ACK), coordinated execution (EXECUTE_AT / ACTION_CONFIRM),
session end (FIN), and per-packet logging.


2. REQUIREMENTS
---------------
- Python 3.10 or newer (tested with Python 3.13 and 3.14).
- Standard library only. No pip packages are needed to run the protocol.
- Linux, WSL2 (Ubuntu) or Windows.
- Optional: tcpdump (Linux/WSL) for pcap capture, or Wireshark.


3. FOLDER LAYOUT
----------------
src/protocol.py        Header format, message types, encode/decode, CSV packet log
src/clock.py           Clock with artificial skew, offset/RTT math, precise wait
src/server.py          Time authority and breach coordinator
src/client.py          Clock-synchronised executor
scripts/run_baseline.py  Automated Baseline (LAN) scenario: 1 server + 4 clients
results/               Created automatically; one folder per run
docs/                  Proposal and Mini-RFC (PDF)


4. QUICK START - BASELINE SCENARIO (one command)
------------------------------------------------
From the project root:

    python3 scripts/run_baseline.py --rounds 10 --seed 1

(On Windows use "python" instead of "python3".)

This starts 1 server and 4 clients on 127.0.0.1, port 9999. Client 1 has no
clock error; clients 2-4 get a deliberate clock skew drawn from the seed
(seed 1 gives 0, -363, +82, +367 ms). It runs 10 coordinated rounds, prints
the divergence of every round and ends with:

    BASELINE PASS (tolerance +/- 5.0 ms)

Exit code: 0 = PASS, 1 = FAIL. Check it with:   echo $?

Options:
    --rounds N         number of EXECUTE_AT commands (default 10)
    --seed S           seed for the client clock skews (default 1)
    --clients N        number of clients (default 4)
    --lead-ms MS       command lead time, 300..1000 (default 500)
    --tolerance-ms T   pass threshold (default 5.0)
    --max-skew-ms M    largest artificial skew (default 500)
    --port P           UDP port (default 9999)
    --pcap             also capture a pcap with tcpdump (Linux, needs sudo)

With packet capture (Linux / WSL):

    sudo python3 scripts/run_baseline.py --rounds 10 --seed 1 --pcap
    sudo chown -R $USER:$USER results


5. RUNNING THE PROCESSES BY HAND
--------------------------------
Open five terminals in the src/ folder. Start the server first:

    python3 server.py --clients 4 --rounds 10 --outdir ../results/manual/server

Then one client per terminal, each with a different skew and its own
output folder (otherwise the clients overwrite each other's logs):

    python3 client.py --name c1 --skew-ms 0    --outdir ../results/manual/client1
    python3 client.py --name c2 --skew-ms -363 --outdir ../results/manual/client2
    python3 client.py --name c3 --skew-ms 82   --outdir ../results/manual/client3
    python3 client.py --name c4 --skew-ms 367  --outdir ../results/manual/client4

The server waits up to 30 s for all four clients, so start them promptly.

Useful options: server.py --lead-ms, --tolerance-ms, --settle-s, --outdir
                client.py --server, --port, --probes, --probe-interval-ms,
                          --outdir
Run any file with --help for the full list.


6. OUTPUT FILES
---------------
Each baseline run creates  results/baseline_<UTC time>_seed<S>/  containing:

run_meta.json             Python version, OS, arguments, client skews
server.stdout, clientN.stdout   console output of each process
server/round_summary.csv  round, confirmed, divergence_ms, within_tolerance
server/server_exec.csv    per client per round: target, exec time, offset,
                          exec time in server clock, error_ms, status
server/server_packets.csv every packet sent/received (wall_us, dir, peer,
                          msg_type, client_id, seq, action, ts_us, bytes)
server/server.log         human-readable log with SUMMARY and RESULT lines
clientN/client_sync.csv   each probe: t1, t2, t3, t4, rtt_us, offset_us
clientN/client_exec.csv   each command: targets, receive/exec time,
                          lateness, EXECUTED or DEADLINE_MISS
clientN/client_packets.csv every packet sent/received by that client
clientN/client.log        human-readable client log
baseline.pcap             only with --pcap


7. NETWORK IMPAIRMENT (used from Phase 2)
-----------------------------------------
Linux / WSL2, loopback interface:

    sudo tc qdisc add dev lo root netem delay 50ms             # symmetric delay
    sudo tc qdisc change dev lo root netem delay 40ms 20ms     # jitter
    sudo tc qdisc change dev lo root netem loss 5% 10%         # bursty loss
    sudo tc qdisc show dev lo                                  # check
    sudo tc qdisc del dev lo root                              # remove

Windows alternative for development only: Clumsy (https://jagt.github.io/clumsy/).


8. TROUBLESHOOTING
------------------
"Address already in use"   An old server is still running:  pkill -f server.py
"can't open file ..."      Run the baseline command from the project root
                           (the folder that contains src/ and scripts/).
Windows firewall prompt    Allow Python on private networks (first run only).
Results owned by root      After a sudo run:  sudo chown -R $USER:$USER results