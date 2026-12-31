#!/usr/bin/env python3
"""
Read-only logger for rare events such as defrost ("MELT" on a wall controller).
Keep this file in the same folder as gree_modbus_explorer.py. Python 3.8+.

  python gree_change_log.py --host <converter address>

Stop the Home Assistant app first: two Modbus clients can get each other's replies.

Reads all known registers and coils about every 30 s and writes each change to a CSV
file. When you see MELT, type a note such as "melt unit 5" and press Enter; do the same
when it ends. Stop with Ctrl+C. It never sends a write command.
"""
import argparse
import csv
import os
import sys
import threading
import time

from gree_modbus_explorer import Client, ConnectError, ModbusError, NoReply

HOLDING, COIL = 3, 1
BLOCKS = [(HOLDING, 0, 41), (HOLDING, 41, 40), (HOLDING, 81, 32), (HOLDING, 113, 49),
          (HOLDING, 162, 48), (HOLDING, 210, 91),
          (HOLDING, 400, 60), (HOLDING, 460, 54), (HOLDING, 800, 4), (COIL, 0, 150),
          *((COIL, 150 + 160 * i, 160) for i in range(4)), (COIL, 790, 30)]
BLOCK_NAMES = ["setpoint", "state", "fan setting", "word 4", "word 5"]
EXTRA_NAMES = ["word 114", "temperature 115", "temperature 116", "temperature 117",
               "actual fan 118", "valve 119"]


def name(fc, address):
    """Say which unit and value an address belongs to, as far as known."""
    if fc == COIL:
        # Same numbering as `signals` in the app; 9 is E7.
        return (f"unit {(address - 150) // 40 + 1} signal {(address - 150) % 40}"
                if 150 <= address <= 789 else "")
    if 1 <= address <= 80:
        return f"unit {(address - 1) // 5 + 1} {BLOCK_NAMES[(address - 1) % 5]}"
    if 81 <= address <= 112:
        return f"unit {(address - 81) // 2 + 1} " + ("word 82" if address % 2 == 0
                                                     else "room")
    if 114 <= address <= 209:
        return f"unit {(address - 114) // 6 + 1} {EXTRA_NAMES[(address - 114) % 6]}"
    return ""


class Log:
    """CSV file, flushed after every row so that nothing is lost."""

    def __init__(self, handle):
        self.handle, self.lock = handle, threading.Lock()
        self.writer = csv.writer(handle)
        self.add("kind", "address", "old", "new", "meaning", stamp="time")

    def add(self, *row, stamp=None):
        with self.lock:
            self.writer.writerow([stamp or time.strftime("%Y-%m-%d %H:%M:%S"), *row])
            self.handle.flush()


def read_retry(client, slave, fc, start, count, tries=9):
    """Return the values, or None if every try was lost."""
    for _ in range(tries):
        try:
            return client.read(slave, fc, start, count)
        except (NoReply, ModbusError):
            continue
    return None


def one_pass(client, slave, known, log, blocks=BLOCKS):
    """Read every block once and log what differs. Return (changes, lost blocks)."""
    changes = lost = 0
    for fc, start, count in blocks:
        kind = "coil" if fc == COIL else "register"
        values = read_retry(client, slave, fc, start, count)
        if values is None:
            lost += 1
            log.add("lost", f"{kind} {start}-{start + count - 1}", "", "", "")
            continue
        for address, value in enumerate(values, start):
            old = known.get((fc, address))
            if old != value:
                known[fc, address] = value
                changes += old is not None
                log.add(kind if old is not None else f"first {kind}", address,
                        "" if old is None else old, value, name(fc, address))
    return changes, lost


def take_notes(log):
    for line in sys.stdin:
        if line.strip():
            log.add("note", "", "", "", line.strip())
            print("  noted", flush=True)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=os.environ.get("GREE_HOST"),
                        help="converter address; or set GREE_HOST")
    parser.add_argument("--port", type=int, default=4196)
    parser.add_argument("--slave", type=int, default=18)
    parser.add_argument("--interval", type=float, default=30, help="seconds between passes")
    parser.add_argument("--hours", type=float, help="stop after this time")
    parser.add_argument("--out", default=time.strftime("gree-log-%Y%m%d-%H%M%S.csv"))
    args = parser.parse_args()
    if not args.host:
        parser.error("give --host or set GREE_HOST")
    client = Client(args.host, args.port, "tcp", 0.4, 0.05)
    end = time.monotonic() + args.hours * 3600 if args.hours else float("inf")
    known = {}
    with open(args.out, "x", newline="", encoding="utf-8") as handle:
        log = Log(handle)
        print(f"Logging to {args.out}. Type a note and press Enter; Ctrl+C stops.")
        threading.Thread(target=take_notes, args=(log,), daemon=True).start()
        try:
            while time.monotonic() < end:
                begin = time.monotonic()
                try:
                    changes, lost = one_pass(client, args.slave, known, log)
                    print(f"{time.strftime('%H:%M:%S')}  {changes} change(s)"
                          + (f", {lost} block(s) lost" if lost else ""), flush=True)
                except ConnectError as exc:  # keep going: this may run overnight
                    log.add("lost", "", "", "", str(exc))
                    print(exc, flush=True)
                wait = args.interval - (time.monotonic() - begin)
                time.sleep(max(0, min(wait, end - time.monotonic())))
        except KeyboardInterrupt:
            print(f"\nStopped. The log is in {args.out}")
        finally:
            client.close()


if __name__ == "__main__":
    main()
