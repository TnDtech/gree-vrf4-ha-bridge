#!/usr/bin/env python3
"""
Status and control for indoor units behind a Gree ME30-00/E2 (Modbus TCP converter).
Keep this file in the same folder as gree_modbus_explorer.py. Python 3.8+.

  python gree_vrf_control.py status
  python gree_vrf_control.py set --unit 16 --temp 21
  python gree_vrf_control.py set --unit 16 --fan low
  python gree_vrf_control.py set --unit 16 --mode fan
  python gree_vrf_control.py set --unit 16 --power off
  python gree_vrf_control.py linktest        (reads only: how many requests get lost)
  python gree_vrf_control.py retrytest       (reads only: do quick retries fix it)

`set` changes one thing on one unit and asks before writing. It sends the unit's five
registers together and reads them back. If the link lost the write, it repeats the same
values, but only while the unit still holds exactly what it held when you said yes.

Registers for unit n = 1..16
  1 + 5(n-1)   setpoint, degrees C x 10
  2 + 5(n-1)   bit 3 = on, bits 0-2 = mode (3 fan only, 4 heat)
  3 + 5(n-1)   fan speed (1 low, 2 medium, 3 high)
  81 + 2(n-1)  room temperature, degrees C x 10
"""
import argparse
import os
import struct
import sys
import time

from gree_modbus_explorer import (Client, ConnectError, ModbusError, NoReply,
                                  read_range)

# Seen on the real unit: 3 and 4. The others come from newer Gree lists: display only.
MODE_NAMES = {1: "cool?", 2: "dry?", 3: "fan", 4: "heat", 5: "auto?"}
MODES = {"fan": 3, "heat": 4}
FANS = {"low": 1, "medium": 2, "high": 3}
FAN_NAMES = {1: "low", 2: "medium", 3: "high"}
POWER_BIT = 0x08
MODE_BITS = 0x07


def setpoint_reg(unit):
    return 1 + 5 * (unit - 1)


def state_reg(unit):
    return 2 + 5 * (unit - 1)


def fan_reg(unit):
    return 3 + 5 * (unit - 1)


def room_reg(unit):
    return 81 + 2 * (unit - 1)


def read_one(client, slave, address):
    return read_regs(client, slave, address, 1)[0]


def read_regs(client, slave, start, count=5, tries=4):
    """Read registers, trying repeatedly because the link can lose requests."""
    for _ in range(tries):
        values = read_range(client, slave, 3, start, start + count - 1, count, count)
        if len(values) == count:
            return [values[a] for a in range(start, start + count)]
        time.sleep(1)
    sys.exit(f"Register {start} did not answer after many tries. Check the unit's state.")


def write(client, slave, address, values, function):
    """Send one write, once. Return None if acknowledged, else the reason."""
    count = len(values)
    if function == 16:
        pdu = struct.pack(f">BHHB{count}H", 16, address, count, 2 * count, *values)
        expected = struct.pack(">BHH", 16, address, count)
    else:
        pdu = expected = struct.pack(">BHH", 6, address, values[0])
    client._connect()
    time.sleep(client.gap)
    try:
        body = client._exchange_tcp(slave, pdu)
    except (NoReply, OSError) as exc:
        client.close()
        return f"no acknowledgement ({exc})"
    if body[0] & 0x80:
        return f"rejected with {ModbusError(body[1])}"
    return None if body == expected else "unexpected reply " + body.hex(" ")


def cmd_status(args, client):
    regs = {}
    for start, count in [(1 + 20 * i, 20) for i in range(4)] + [(81, 16), (97, 16)]:
        values = read_regs(client, args.slave, start, count)
        regs.update(zip(range(start, start + count), values))
    print("unit  power  mode    set    room   fan")
    for unit in range(1, 17):
        setpoint, state, fan, room = (regs.get(f(unit)) for f in
                                      (setpoint_reg, state_reg, fan_reg, room_reg))
        if None in (setpoint, state, fan, room):
            print(f"{unit:4}  no answer")
            continue
        power = "on" if state & POWER_BIT else "off"
        mode = MODE_NAMES.get(state & MODE_BITS, str(state & MODE_BITS))
        print(f"{unit:4}  {power:5}  {mode:6} {setpoint / 10:5.1f}  {room / 10:5.1f}   "
              f"{FAN_NAMES.get(fan, fan)}")


def cmd_set(args, client):
    unit = args.unit
    if args.temp is not None:
        address = setpoint_reg(unit)
        old = read_one(client, args.slave, address)
        if not 160 <= old <= 300:
            sys.exit(f"Register {address} holds {old}, not a setpoint. Stopping.")
        new = args.temp * 10
        what = f"setpoint {old / 10:.1f} -> {new / 10:.1f} C"
    elif args.fan is not None:
        address = fan_reg(unit)
        old = read_one(client, args.slave, address)
        new = FANS[args.fan]
        what = f"fan {FAN_NAMES.get(old, old)} -> {args.fan}"
    else:
        address = state_reg(unit)
        old = read_one(client, args.slave, address)
        if old & ~(POWER_BIT | MODE_BITS):
            sys.exit(f"Register {address} holds {old}, with unknown bits. Stopping.")
        if args.power is not None:
            new = old | POWER_BIT if args.power == "on" else old & ~POWER_BIT
            what = f"power -> {args.power}"
        else:
            new = (old & ~MODE_BITS) | MODES[args.mode]
            what = f"mode -> {args.mode}"
    if new == old:
        print(f"Unit {unit} already has this value ({old}). Nothing written.")
        return
    if args.single:
        start, before, values = address, [old], [new]
    else:
        start = setpoint_reg(unit)
        before = read_regs(client, args.slave, start)
        if before[address - start] != old:
            sys.exit("The unit changed while it was being read. Please try again.")
        values = list(before)
        values[address - start] = new
    print(f"Unit {unit}: {what}   [register {address}: {old} -> {new}]")
    print(f"Function {args.function}, registers {start}-{start + len(values) - 1}: "
          f"{before} -> {values}")
    if input("Write this? Type yes: ").strip().lower() != "yes":
        print("Nothing written.")
        return
    for number in range(1, args.tries + 1):
        problem = write(client, args.slave, start, values, args.function)
        print(f"  try {number}: {problem or 'acknowledged'}")
        for _ in range(3):
            time.sleep(args.wait)
            now = read_regs(client, args.slave, start, len(values))
            if now != before:
                break
        print(f"          now reads {now}")
        if now == values:
            print("Done. Check that the remote and the unit followed.")
            return
        if now != before:
            print("Something else changed too, so I stopped. Run status and check.")
            return
        if problem and problem.startswith("rejected"):
            break
    print("The new value was not taken.")


def cmd_linktest(args, client):
    print(f"Reading registers 1-5, {args.count} times per pause, no writes")
    client.timeout = max(args.timeout, 4.0)
    print("Pattern: . answered in time, x lost")
    for gap in args.pauses:
        client.gap = gap
        times, reasons = [], {}
        print(f"pause {gap:.1f} s: ", end="", flush=True)
        for _ in range(args.count):
            begin = time.monotonic()
            try:
                client.read(args.slave, 3, 1, 5)
                times.append(time.monotonic() - begin - gap)
                print(".", end="", flush=True)
            except (NoReply, ModbusError) as exc:
                reasons[str(exc)] = reasons.get(str(exc), 0) + 1
                print("x", end="", flush=True)
        line = f"\n  {len(times)} of {args.count} answered"
        if times:
            times.sort()
            line += f", typical {times[len(times) // 2]:.2f} s, slowest {times[-1]:.2f} s"
        print(line + (f", failures {reasons}" if reasons else ""), flush=True)


def cmd_retrytest(args, client):
    print(f"{args.count} reads, up to {args.max_tries} quick tries each, no writes")
    print("Each digit is the number of tries one read needed, X = gave up")
    client.timeout, client.gap = 0.3, 0.05
    needed, slowest = [], 0.0
    for _ in range(args.count):
        begin, result = time.monotonic(), None
        for number in range(1, args.max_tries + 1):
            try:
                client.read(args.slave, 3, 1, 5)
                result = number
                break
            except (NoReply, ModbusError):
                continue
        needed.append(result)
        slowest = max(slowest, time.monotonic() - begin)
        print(result or "X", end="", flush=True)
        time.sleep(0.5)
    good = [n for n in needed if n]
    print(f"\n{len(good)} of {args.count} reads succeeded, "
          f"{needed.count(1)} at the first try, slowest {slowest:.1f} s")


def temperature(text):
    value = int(text)
    if not 16 <= value <= 30:
        raise argparse.ArgumentTypeError("use a whole number from 16 to 30")
    return value


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    net = argparse.ArgumentParser(add_help=False)
    net.add_argument("--host", default=os.environ.get("GREE_HOST"),
                     help="converter address; or set GREE_HOST")
    net.add_argument("--port", type=int, default=4196)
    net.add_argument("--slave", type=int, default=18)
    net.add_argument("--timeout", type=float, default=0.5)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", parents=[net]).set_defaults(run=cmd_status)

    link = sub.add_parser("linktest", parents=[net])
    link.add_argument("--count", type=int, default=60)
    link.add_argument("--pauses", type=float, nargs="+", default=[0.5])
    link.set_defaults(run=cmd_linktest)

    retry = sub.add_parser("retrytest", parents=[net])
    retry.add_argument("--count", type=int, default=100)
    retry.add_argument("--max-tries", type=int, choices=range(1, 10), default=9,
                       metavar="1-9")
    retry.set_defaults(run=cmd_retrytest)

    change = sub.add_parser("set", parents=[net])
    change.add_argument("--unit", type=int, choices=range(1, 17), required=True,
                        metavar="1-16")
    one = change.add_mutually_exclusive_group(required=True)
    one.add_argument("--temp", type=temperature)
    one.add_argument("--fan", choices=sorted(FANS))
    one.add_argument("--mode", choices=sorted(MODES))
    one.add_argument("--power", choices=("on", "off"))
    change.add_argument("--function", type=int, choices=(16, 6), default=16)
    change.add_argument("--block", action="store_true",
                        help="now the default; accepted for older commands")
    change.add_argument("--single", action="store_true",
                        help="send only the one register")
    change.add_argument("--tries", type=int, choices=range(1, 11), default=6,
                        metavar="1-10")
    change.add_argument("--wait", type=float, default=1.5)
    change.set_defaults(run=cmd_set)

    args = parser.parse_args()
    if getattr(args, "function", 16) == 6 and not args.single:
        parser.error("--function 6 needs --single")
    if not args.host:
        parser.error("give --host or set GREE_HOST")
    client = Client(args.host, args.port, "tcp", args.timeout, 0.2)
    try:
        args.run(args, client)
    except ConnectError as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        print()
    finally:
        client.close()


if __name__ == "__main__":
    main()
