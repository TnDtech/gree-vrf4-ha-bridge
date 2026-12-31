#!/usr/bin/env python3
"""
Read-only Modbus explorer for a Gree ME30-00/E2 behind a Waveshare RS485-to-Ethernet
converter. Python 3.8+, no extra packages. It never sends a write command.

  1. find      which slave address / framing answers
  1b. probe    show exactly how the device answers each read function
  2. snapshot  read an address range several times and save it
  3. diff      show what changed between two snapshots
  4. watch     print changes live while you press buttons on the wired remote

--framing rtu : converter in transparent mode (protocol "None"), RTU frames in TCP
--framing tcp : converter set to "Modbus TCP <--> RTU" (usually port 502)

Examples
  python gree_modbus_explorer.py find     --host 192.168.1.200 --port 502 --framing tcp
  python gree_modbus_explorer.py snapshot --host 192.168.1.200 --port 502 --framing tcp \
         --slave 1 --range 0-2000 --out off.json
  python gree_modbus_explorer.py diff off.json on.json
  python gree_modbus_explorer.py watch    --host 192.168.1.200 --port 502 --framing tcp \
         --slave 1 --fc 3 --range 0-300
"""
import argparse
import json
import socket
import struct
import sys
import time

FC_NAMES = {1: "coil", 2: "discrete", 3: "holding", 4: "input"}


class NoReply(Exception):
    """Nothing usable came back."""


class ConnectError(Exception):
    """The converter cannot be reached."""


class ModbusError(Exception):
    """The device answered with a Modbus exception, so it is alive."""

    def __init__(self, code):
        super().__init__(f"Modbus exception {code}")
        self.code = code


def crc16(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return struct.pack("<H", crc)


class Client:
    def __init__(self, host, port, framing, timeout, gap):
        self.host, self.port, self.framing = host, port, framing
        self.timeout, self.gap = timeout, gap
        self.sock, self.tid = None, 0
        self.split_timeouts = False
        self.buf, self.silent = b"", 0

    def close(self):
        if self.sock:
            self.sock.close()
            self.sock = None
        self.buf = b""

    def _connect(self):
        if self.sock is None:
            for attempt in range(6):
                try:
                    self.sock = socket.create_connection((self.host, self.port), 5)
                    return
                except OSError as exc:
                    error = exc
                    time.sleep(3)
            raise ConnectError(f"Cannot connect to {self.host}:{self.port}: {error}")

    def _recv(self, count, deadline):
        # Unfinished frames stay in self.buf, so a timeout never loses sync.
        while len(self.buf) < count:
            left = deadline - time.monotonic()
            if left <= 0:
                raise NoReply("timeout")
            self.sock.settimeout(left)
            try:
                part = self.sock.recv(1024)
            except socket.timeout:
                raise NoReply("timeout")
            if not part:
                raise ConnectionResetError("connection closed")
            self.buf += part
        return self.buf[:count]

    def read(self, slave, fc, address, count):
        """Return a list of register values or bits."""
        if fc not in FC_NAMES:
            raise ValueError("only read functions 1-4 are allowed")
        self._connect()
        time.sleep(self.gap)
        pdu = struct.pack(">BHH", fc, address, count)
        try:
            if self.framing == "tcp":
                body = self._exchange_tcp(slave, pdu)
            else:
                body = self._exchange_rtu(slave, pdu)
        except OSError as exc:
            self.close()
            raise NoReply(str(exc))
        except NoReply:
            # Modbus TCP numbers its replies, so late ones can be skipped later and
            # the connection stays open. RTU frames carry no number: start afresh.
            self.silent += 1
            if self.framing == "rtu" or self.silent % 5 == 0:
                self.close()
            time.sleep(min(1.0, self.timeout))
            raise
        self.silent = 0
        if body[0] == fc | 0x80:
            raise ModbusError(body[1])
        size = count * 2 if fc in (3, 4) else (count + 7) // 8
        if body[0] != fc or body[1] != size or len(body) != size + 2:
            self.close()
            raise NoReply("unexpected reply " + body.hex(" "))
        data = body[2:]
        if fc in (3, 4):
            return list(struct.unpack(f">{count}H", data))
        return [data[i // 8] >> (i % 8) & 1 for i in range(count)]

    def _exchange_tcp(self, slave, pdu):
        self.tid = self.tid % 0xFFFF + 1
        self.sock.sendall(struct.pack(">HHHB", self.tid, 0, len(pdu) + 1, slave) + pdu)
        deadline = time.monotonic() + self.timeout
        while True:
            tid, proto, length, unit = struct.unpack(">HHHB", self._recv(7, deadline))
            if proto != 0 or not 3 <= length <= 260:
                self.close()
                raise NoReply("reply is not Modbus TCP; try --framing rtu")
            body = self._recv(6 + length, deadline)[7:]
            self.buf = self.buf[6 + length:]
            if tid == self.tid and unit == slave:
                return body

    def _exchange_rtu(self, slave, pdu):
        frame = bytes([slave]) + pdu
        self.sock.sendall(frame + crc16(frame))
        deadline = time.monotonic() + self.timeout
        head = self._recv(3, deadline)
        rest = 2 if head[1] & 0x80 else head[2] + 2
        raw = self._recv(3 + rest, deadline)
        self.buf = self.buf[3 + rest:]
        if crc16(raw[:-2]) != raw[-2:]:
            raise NoReply("bad CRC: " + raw.hex(" "))
        if head[0] != slave:
            raise NoReply("reply from another slave")
        return raw[1:-2]


def read_block(client, slave, fc, start, count, smallest, out):
    """Read a block. If the device rejects it, split it down to `smallest`."""
    for attempt in range(3):
        try:
            for i, value in enumerate(client.read(slave, fc, start, count)):
                out[start + i] = value
            return
        except NoReply:
            if attempt == 2:
                if client.split_timeouts:
                    break
                return
        except ModbusError:
            break
    if count <= smallest:
        return
    half = count // 2
    read_block(client, slave, fc, start, half, smallest, out)
    read_block(client, slave, fc, start + half, count - half, smallest, out)


def read_range(client, slave, fc, first, last, block, smallest, progress=False):
    out = {}
    for start in range(first, last + 1, block):
        read_block(client, slave, fc, start, min(block, last + 1 - start), smallest, out)
        if progress:
            print(f"\r  {FC_NAMES[fc]:8} up to {start:5}: {len(out)} readable ",
                  end="", file=sys.stderr, flush=True)
    if progress:
        print(file=sys.stderr)
    return out


def describe(value):
    signed = value - 65536 if value > 32767 else value
    text = f"{value} (0x{value:04X}"
    if -400 <= signed <= 1500 and value not in (0, 1):
        text += f", {signed / 10:.1f} if x10"
    return text + ")"


def parse_range(text):
    first, _, last = text.partition("-")
    first, last = int(first), int(last or first)
    if not 0 <= first <= last <= 65535:
        raise argparse.ArgumentTypeError("use FIRST-LAST within 0-65535")
    return first, last


def cmd_find(args, client):
    found = False
    first, last = args.slaves
    for slave in range(max(1, first), min(255, last) + 1):
        print(f"\rslave {slave} ", end="", file=sys.stderr, flush=True)
        for fc, address in ((3, 0), (3, 102), (1, 0)):
            try:
                values = client.read(slave, fc, address, 1)
                print(f"\rslave {slave}: {FC_NAMES[fc]} {address} = {values[0]}")
            except ModbusError as exc:
                print(f"\rslave {slave}: alive, {FC_NAMES[fc]} {address} gives {exc}")
            except NoReply:
                continue
            found = True
            break
    if not found:
        print("\nNothing answered. Check framing, port, serial settings, DIP1 and A/B.")


def cmd_probe(args, client):
    def attempt(fc, address, count):
        for _ in range(2):
            try:
                return client.read(args.slave, fc, address, count), None
            except ModbusError as exc:
                return None, f"exception {exc.code}"
            except NoReply as exc:
                reason = str(exc)
        return None, reason

    for fc in (1, 2, 3, 4):
        print(f"--- function {fc} ({FC_NAMES[fc]}) ---")
        good = None
        for address in args.addresses:
            values, error = attempt(fc, address, 1)
            if values:
                good = address if good is None else good
            print(f"  {address:5}: {values[0] if values else error}", flush=True)
        if good is not None:
            for count in (10, 50, 100):
                values, error = attempt(fc, good, count)
                print(f"  {count} from {good}: {'ok' if values else error}", flush=True)


def cmd_snapshot(args, client):
    first, last = args.range
    result = {}
    for fc in args.fc:
        seen = {}
        for _ in range(args.passes):
            values = read_range(client, args.slave, fc, first, last,
                                args.block, args.smallest, True)
            for address, value in values.items():
                bucket = seen.setdefault(address, [])
                if value not in bucket:
                    bucket.append(value)
        result[str(fc)] = {str(a): seen[a] for a in sorted(seen)}
    with open(args.out, "w") as handle:
        json.dump({"slave": args.slave, "note": args.note, "data": result}, handle)
    print(f"Saved {sum(map(len, result.values()))} addresses to {args.out}")
    if args.show:
        for fc, values in result.items():
            print(f"--- {FC_NAMES[int(fc)]}, values other than 0 ---")
            for address, seen in values.items():
                if seen != [0]:
                    print(f"  {address:>5}: {' / '.join(map(describe, seen))}")
            missing = [a for a in range(first, last + 1) if str(a) not in values]
            print(f"  no answer for {len(missing)} address(es)"
                  + (f": {ranges(missing)}" if missing else ""))


def ranges(numbers):
    groups = []
    for n in numbers:
        if groups and n == groups[-1][1] + 1:
            groups[-1][1] = n
        else:
            groups.append([n, n])
    return ", ".join(f"{a}-{b}" if a != b else str(a) for a, b in groups)


def cmd_diff(args, _client):
    with open(args.before) as handle:
        before = json.load(handle)
    with open(args.after) as handle:
        after = json.load(handle)
    if before["slave"] != after["slave"]:
        print("Warning: the snapshots come from different slave addresses.")
    count = 0
    for fc, old in before["data"].items():
        new = after["data"].get(fc, {})
        for address in sorted(old.keys() & new.keys(), key=int):
            # Values that also moved within one snapshot are noise, not your change.
            if set(old[address]) & set(new[address]):
                continue
            count += 1
            print(f"{FC_NAMES[int(fc)]:8} {address:>5}: "
                  f"{' / '.join(map(describe, old[address]))}  ->  "
                  f"{' / '.join(map(describe, new[address]))}")
    print(f"{count} address(es) changed.")


def cmd_watch(args, client):
    first, last = args.range
    previous = {}
    print("Watching, stop with Ctrl+C")
    while True:
        for fc in args.fc:
            values = read_range(client, args.slave, fc, first, last,
                                args.block, args.smallest)
            for address, value in values.items():
                old = previous.get((fc, address))
                if old is not None and old != value:
                    print(f"{time.strftime('%H:%M:%S')} {FC_NAMES[fc]:8} {address:5}: "
                          f"{describe(old)} -> {describe(value)}", flush=True)
                previous[fc, address] = value
        time.sleep(1)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    net = argparse.ArgumentParser(add_help=False)
    net.add_argument("--host", required=True)
    net.add_argument("--port", type=int, default=502)
    net.add_argument("--framing", choices=("rtu", "tcp"), required=True)
    net.add_argument("--timeout", type=float, default=2.0)
    net.add_argument("--gap", type=float, default=0.2, help="pause between requests, s")

    scan = argparse.ArgumentParser(add_help=False)
    scan.add_argument("--slave", type=int, required=True)
    scan.add_argument("--range", type=parse_range, default=(0, 2000))
    scan.add_argument("--fc", type=int, nargs="+", choices=(1, 2, 3, 4), default=[3])
    scan.add_argument("--block", type=int, choices=range(1, 126), default=20,
                      metavar="1-125")
    scan.add_argument("--split-timeouts", action="store_true",
                      help="also split blocks that get no answer at all (slow)")
    scan.add_argument("--smallest", type=int, default=6,
                      help="smallest piece a rejected block is split into; 1 = thorough")

    find = sub.add_parser("find", parents=[net])
    find.add_argument("--slaves", type=parse_range, default=(1, 255))
    find.set_defaults(run=cmd_find)

    probe = sub.add_parser("probe", parents=[net])
    probe.add_argument("--slave", type=int, required=True)
    probe.add_argument("--addresses", type=int, nargs="+", default=[
        0, 1, 2, 10, 20, 50, 88, 100, 102, 104, 116, 120, 127, 200, 300, 500, 1000])
    probe.set_defaults(run=cmd_probe)

    snap = sub.add_parser("snapshot", parents=[net, scan])
    snap.add_argument("--passes", type=int, default=3)
    snap.add_argument("--show", action="store_true", help="also print the values")
    snap.add_argument("--note", default="")
    snap.add_argument("--out", required=True)
    snap.set_defaults(run=cmd_snapshot)

    diff = sub.add_parser("diff")
    diff.add_argument("before")
    diff.add_argument("after")
    diff.set_defaults(run=cmd_diff)

    watch = sub.add_parser("watch", parents=[net, scan])
    watch.set_defaults(run=cmd_watch)

    args = parser.parse_args()
    client = None
    if hasattr(args, "host"):
        client = Client(args.host, args.port, args.framing, args.timeout, args.gap)
        client.split_timeouts = getattr(args, "split_timeouts", False)
    try:
        args.run(args, client)
    except ConnectError as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        print()
    finally:
        if client:
            client.close()


if __name__ == "__main__":
    main()
