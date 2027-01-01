"""Bridge between a Gree ME30-00/E2 (Modbus TCP converter) and Home Assistant MQTT.

Holding registers for indoor unit n = 1..16
  1 + 5(n-1)   setpoint, degrees C x 10
  2 + 5(n-1)   bit 3 = on, bits 0-2 = mode
  3 + 5(n-1)   fan speed
  4, 5         kept as read
  81 + 2(n-1)  room temperature, degrees C x 10
  119 + 6(n-1) probably valve opening, 40 = closed or minimum (read only)
  462..492     outdoor unit, see outdoor_state(); meanings worked out from logs
Coils, read only: 40 for each unit from 150 + 40(n-1); offset 9 = E7 mode conflict

The module loses many requests and accepts only writes of all five registers, so every
read is retried, and every write starts from fresh values and is read back.
"""
import json
import logging
import math
import os
import signal
import socket
import struct
import threading
import time
import urllib.request

import paho.mqtt.client as mqtt

log = logging.getLogger("gree")

UNITS = range(1, 17)
BASE = "gree_vrf"
STATUS = f"{BASE}/status"
ON = 0x08
MODE_BITS = 0x07
MODES = {"cool": 1, "dry": 2, "fan_only": 3, "heat": 4}
MODE_NAMES = {value: name for name, value in MODES.items()}
# The first mode of a season is used when a unit is turned on in a mode of the other one.
SEASONS = {"heating": ("heat", "fan_only"), "cooling": ("cool", "dry", "fan_only")}
ACTIONS = {"heat": "heating", "cool": "cooling", "dry": "drying"}
FANS = {"low": 1, "medium": 2, "high": 3}
FAN_NAMES = {value: name for name, value in FANS.items()}
VALVE_CLOSED = 40
# Seen in two defrosts, see docs/protocol.md. Normal heating: 484 up to 250, 492 above 0.
DEFROST_484, DEFROST_VALVE = 300, 150
OUTDOOR_START, OUTDOOR_COUNT = 462, 31
# Register 462 is 1.775 x 483 with the inverter compressor alone, and about 112 more with a
# second, fixed-speed one. A third has not been seen; it is assumed to add another 112.
OUTPUT_PER_HZ, FIXED_COMPRESSOR = 1.775, 112
WATTS_PER_OUTPUT = 45  # a rough guess, to be calibrated with a power meter
# key: (name, unit, device class, diagnostic)
OUTDOOR_SENSORS = {
    "power": ("Estimated power", "W", "power", False),
    "compressors": ("Compressors running", None, None, True),
    "speed": ("Inverter compressor speed", "Hz", "frequency", True),
    "output": ("Compressor output", None, None, True),
    "fan": ("Fan speed", None, None, True),
    "valve": ("Expansion valve", None, None, True),
    "condensing": ("Condensing temperature", "°C", "temperature", True),
    "evaporating": ("Evaporating temperature", "°C", "temperature", True),
    "high_pressure": ("Estimated high pressure", "bar", "pressure", True),
    "low_pressure": ("Estimated low pressure", "bar", "pressure", True),
    "outside": ("Outdoor temperature", "°C", "temperature", True),
    "dc_voltage": ("Inverter DC voltage", "V", "voltage", True),
}
COILS = 40
# Coil offset within a unit's 40 -> code on the wall controller. Add only codes seen on a
# real unit: other coils are on in normal operation too.
ERRORS = {9: "E7"}
OFFLINE_AFTER = 300
READ_TRIES = 9
WRITE_TRIES = 16  # about 37% of writes get through


class LinkError(Exception):
    pass


def r410a_pressure(temperature):
    """Gauge pressure in bar at which R410A boils or condenses at this temperature in C.

    Fitted to CoolProp's saturated liquid values, within 0.7% from -40 to 65 C.
    """
    if not -40 <= temperature <= 65:
        return None
    return round(math.exp(10.567 - 2249.5 / (temperature + 265)) - 1.013, 1)


class Modbus:
    """Minimal Modbus TCP client that ignores late replies."""

    def __init__(self, host, port, slave):
        self.address, self.slave = (host, port), slave
        self.sock, self.buf, self.tid, self.silent = None, b"", 0, 0

    def close(self):
        if self.sock:
            self.sock.close()
        self.sock, self.buf = None, b""

    def _request(self, pdu, timeout):
        try:
            if self.sock is None:
                self.sock = socket.create_connection(self.address, 5)
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.tid = self.tid % 0xFFFF + 1
            self.sock.sendall(
                struct.pack(">HHHB", self.tid, 0, len(pdu) + 1, self.slave) + pdu)
            deadline = time.monotonic() + timeout
            while True:
                tid, proto, length, unit = struct.unpack(">HHHB", self._take(7, deadline))
                if proto != 0 or not 3 <= length <= 260:
                    raise OSError("reply is not Modbus TCP")
                body = self._take(6 + length, deadline)[7:]
                self.buf = self.buf[6 + length:]
                if tid == self.tid and unit == self.slave:
                    self.silent = 0
                    break
        except TimeoutError:
            self.silent += 1
            if self.sock is None or self.silent % 20 == 0:
                self.close()
            raise LinkError("no answer")
        except OSError as exc:
            self.close()
            raise LinkError(str(exc))
        if body[0] & 0x80:
            raise LinkError(f"Modbus exception {body[1]}")
        return body

    def _take(self, count, deadline):
        while len(self.buf) < count:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            self.sock.settimeout(left)
            part = self.sock.recv(1024)
            if not part:
                raise ConnectionResetError("connection closed")
            self.buf += part
        return self.buf[:count]

    def read(self, start, count):
        return list(struct.unpack(f">{count}H", self._read(3, start, count, 2 * count)))

    def read_coils(self, start, count):
        data = self._read(1, start, count, (count + 7) // 8)
        return [data[i // 8] >> i % 8 & 1 for i in range(count)]

    def _read(self, function, start, count, size):
        for number in range(READ_TRIES):
            try:
                body = self._request(struct.pack(">BHH", function, start, count), 0.4)
                if body[0] == function and len(body) == 2 + size:
                    return body[2:]
                error = LinkError("unexpected reply")
            except LinkError as exc:
                error = exc
            time.sleep(0.1 if number < 4 else 0.5)
        raise LinkError(f"{'coils' if function == 1 else 'registers'} {start}-{start + count - 1}: {error}")

    def write_block(self, start, values):
        """One write attempt. The result is judged by reading back."""
        pdu = struct.pack(f">BHHB{len(values)}H", 16, start, len(values),
                          2 * len(values), *values)
        try:
            self._request(pdu, 0.6)
        except LinkError as exc:
            log.debug("write: %s", exc)


def block_start(unit):
    return 1 + 5 * (unit - 1)


def valid_block(block):
    return 160 <= block[0] <= 300 and not block[1] & ~(ON | MODE_BITS) and block[2] <= 15


class Bridge:
    def __init__(self, options, broker):
        self.options, self.broker = options, broker
        self.modes = {name: MODES[name] for name in SEASONS[options["season"]]}
        self.modbus = Modbus(options["host"], options["port"], options["slave"])
        self.blocks, self.rooms, self.published = {}, {}, {}
        self.valves, self.signals = {}, {}
        self.outdoor, self.defrost = None, False  # outdoor: {register: value}
        self.e7_seen, self.e7_handled = {}, set()
        self.pending, self.lock = {}, threading.Lock()
        self.wake, self.stop = threading.Event(), threading.Event()
        self.last_ok, self.online = 0.0, False

        self.mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=BASE)
        if broker.get("username"):
            self.mqtt.username_pw_set(broker["username"], broker.get("password"))
        if broker.get("ssl"):
            self.mqtt.tls_set()
        self.mqtt.will_set(STATUS, "offline", 1, True)
        self.mqtt.on_connect = self.on_connect
        self.mqtt.on_message = self.on_message

    # --- MQTT side (runs in the MQTT thread) ---

    def on_connect(self, client, _userdata, _flags, reason, _properties):
        if reason.is_failure:
            log.error("MQTT broker refused the connection: %s", reason)
            return
        log.info("Connected to the MQTT broker")
        client.subscribe([(f"{BASE}/+/set/+", 1), ("homeassistant/status", 0)])
        self.announce()

    def announce(self):
        for unit in UNITS:
            uid, topic = f"gree_vrf_unit_{unit:02}", f"{BASE}/unit_{unit:02}"
            config = {
                "name": None,
                "unique_id": uid,
                "default_entity_id": f"climate.gree_unit_{unit:02}",
                "device": {"identifiers": [uid], "name": f"Gree Unit {unit}",
                           "manufacturer": "Gree", "model": "GMV indoor unit"},
                "availability_topic": STATUS,
                "modes": ["off", *self.modes],
                "mode_state_topic": f"{topic}/state",
                "mode_state_template": "{{ value_json.mode }}",
                "action_topic": f"{topic}/state",
                "action_template": "{{ value_json.action }}",
                "mode_command_topic": f"{topic}/set/mode",
                "power_command_topic": f"{topic}/set/power",
                "payload_on": "ON",
                "payload_off": "OFF",
                "fan_modes": list(FANS),
                "fan_mode_state_topic": f"{topic}/state",
                "fan_mode_state_template": "{{ value_json.fan }}",
                "fan_mode_command_topic": f"{topic}/set/fan",
                "temperature_state_topic": f"{topic}/state",
                "temperature_state_template": "{{ value_json.setpoint }}",
                "temperature_command_topic": f"{topic}/set/temperature",
                "current_temperature_topic": f"{topic}/state",
                "current_temperature_template": "{{ value_json.room }}",
                "temperature_unit": "C",
                "min_temp": 16, "max_temp": 30, "temp_step": 1, "precision": 0.1,
            }
            self.mqtt.publish(f"homeassistant/climate/{BASE}/unit_{unit:02}/config",
                              json.dumps(config), 1, True)
            conflict = {
                "name": "Mode conflict",
                "unique_id": f"{uid}_mode_conflict",
                "device": config["device"],
                "device_class": "problem",
                "entity_category": "diagnostic",
                "availability_topic": STATUS,
                "state_topic": f"{topic}/state",
                "value_template": "{{ value_json.conflict }}",
            }
            self.mqtt.publish(
                f"homeassistant/binary_sensor/{BASE}/unit_{unit:02}_conflict/config",
                json.dumps(conflict), 1, True)
            error = {
                "name": "Error code",
                "unique_id": f"{uid}_error",
                "device": config["device"],
                "icon": "mdi:alert-circle-outline",
                "entity_category": "diagnostic",
                "availability_topic": STATUS,
                "state_topic": f"{topic}/state",
                "value_template": "{{ value_json.error }}",
                "json_attributes_topic": f"{topic}/state",
                "json_attributes_template":
                    "{{ {'signals': value_json.signals} | tojson }}",
            }
            self.mqtt.publish(f"homeassistant/sensor/{BASE}/unit_{unit:02}_error/config",
                              json.dumps(error), 1, True)
        self.announce_outdoor()
        self.mqtt.publish(STATUS, "online" if self.online else "offline", 1, True)

    def announce_outdoor(self):
        common = {
            "device": {"identifiers": ["gree_vrf_outdoor"], "name": "Gree Outdoor Unit",
                       "manufacturer": "Gree", "model": "GMV outdoor unit"},
            "availability_topic": STATUS,
            "state_topic": f"{BASE}/outdoor/state",
        }
        for key, (name, unit, device_class, diagnostic) in OUTDOOR_SENSORS.items():
            config = {**common, "name": name, "unique_id": f"gree_vrf_outdoor_{key}",
                      "state_class": "measurement",
                      "value_template": f"{{{{ value_json.{key} }}}}"}
            if unit:
                config["unit_of_measurement"] = unit
            if device_class:
                config["device_class"] = device_class
            if diagnostic:
                config["entity_category"] = "diagnostic"
            self.mqtt.publish(f"homeassistant/sensor/{BASE}/outdoor_{key}/config",
                              json.dumps(config), 1, True)
        config = {**common, "name": "Defrost", "unique_id": "gree_vrf_outdoor_defrost",
                  "device_class": "running", "entity_category": "diagnostic",
                  "value_template": "{{ value_json.defrost }}"}
        self.mqtt.publish(f"homeassistant/binary_sensor/{BASE}/outdoor_defrost/config",
                          json.dumps(config), 1, True)

    def on_message(self, _client, _userdata, message):
        text = message.payload.decode("utf-8", "replace").strip()
        if message.topic == "homeassistant/status":
            if text == "online":
                self.announce()
            return
        if message.retain:
            return  # never replay an old command
        try:
            _, name, _, field = message.topic.split("/")
            unit = int(name.removeprefix("unit_"))
            if unit not in UNITS:
                raise ValueError("no such unit")
            change = self.parse(field, text)
        except (ValueError, KeyError) as exc:
            log.warning("Ignored command %s = %r (%s)", message.topic, text, exc)
            return
        with self.lock:
            waiting = self.pending.setdefault(unit, {})
            if change.get("on") is False:
                waiting.pop("mode", None)
            waiting.update(change)
        self.wake.set()

    def parse(self, field, text):
        if field == "temperature":
            value = float(text)
            if not 16 <= value <= 30:
                raise ValueError("outside 16-30")
            return {"setpoint": round(value) * 10}
        if field == "fan":
            return {"fan": FANS[text]}
        if field == "power":
            return {"on": {"ON": True, "OFF": False}[text]}
        if field == "mode":
            return {"on": False} if text == "off" else {"on": True,
                                                        "mode": self.modes[text]}
        raise ValueError("unknown command")

    # --- Modbus side (runs in the main thread only) ---

    def read(self, start, count):
        values = self.modbus.read(start, count)
        self.last_ok = time.monotonic()
        self.set_online(True)
        return values

    def set_online(self, online):
        if online != self.online:
            self.online = online
            log.info("Gree link is %s", "up" if online else "down")
            self.mqtt.publish(STATUS, "online" if online else "offline", 1, True)

    def is_defrosting(self):
        """True if the system seems to defrost. Only meaningful for units in heat."""
        if self.outdoor is None:
            return False
        valve, fan = self.outdoor[484], self.outdoor[492]
        heating = [self.valves[unit] for unit, block in self.blocks.items()
                   if block[1] & (ON | MODE_BITS) == ON | MODES["heat"]
                   and unit in self.valves]
        return bool(heating) and (valve >= DEFROST_484 or fan == 0 and
                                  all(v == DEFROST_VALVE for v in heating))

    def outdoor_state(self):
        regs = self.outdoor
        signed = {n: value - 0x10000 if value & 0x8000 else value
                  for n, value in regs.items()}
        running = regs[468] > 0
        fixed = round((regs[462] - OUTPUT_PER_HZ * regs[483]) / FIXED_COMPRESSOR)
        fixed = min(max(fixed, 0), 2)
        condensing, evaporating = signed[464] / 10, signed[465] / 10
        # 462 and 483 already show the next target shortly before the compressor starts.
        output = regs[462] if running else 0
        watts = self.options.get("watts_per_output") or WATTS_PER_OUTPUT
        return {"power": round(output * watts, -1),
                "compressors": 1 + fixed if running else 0,
                "speed": regs[468], "output": output,
                "fan": regs[492], "valve": regs[484],
                "condensing": condensing, "evaporating": evaporating,
                "high_pressure": r410a_pressure(condensing),
                "low_pressure": r410a_pressure(evaporating),
                "outside": signed[463] / 10, "dc_voltage": regs[470] / 10,
                "defrost": "ON" if self.defrost else "OFF"}

    def publish_outdoor(self):
        if self.outdoor is None:
            return
        state = json.dumps(self.outdoor_state())
        if self.published.get("outdoor") != state:
            self.published["outdoor"] = state
            self.mqtt.publish(f"{BASE}/outdoor/state", state, 1, True)

    @staticmethod
    def action(block, valve, defrost=False):
        """What the unit is doing, or None where that has not been observed yet."""
        if not block[1] & ON:
            return "off"
        mode = MODE_NAMES.get(block[1] & MODE_BITS)
        if mode == "fan_only":
            return "fan"
        if mode == "heat" and defrost:
            return "defrosting"
        if mode in ACTIONS and valve is not None:
            # Not the fan speed: the fan runs on after heating or cooling stops.
            return ACTIONS[mode] if valve > VALVE_CLOSED else "idle"
        return None

    def conflict(self, block):
        """True if the unit runs in a mode of the other season."""
        mode = MODE_NAMES.get(block[1] & MODE_BITS)
        return bool(block[1] & ON) and mode is not None and mode not in self.modes

    def publish(self, unit):
        block, room = self.blocks.get(unit), self.rooms.get(unit)
        if block is None or room is None:
            return
        mode = MODE_NAMES.get(block[1] & MODE_BITS) if block[1] & ON else "off"
        conflict = self.conflict(block)
        signals = self.signals.get(unit)
        errors = [ERRORS[s] for s in signals or [] if s in ERRORS]
        error = "None" if signals is None else ", ".join(errors) or "OK"
        # Home Assistant accepts only the modes it was offered.
        shown = mode if mode and not conflict else "None"
        fan = FAN_NAMES.get(block[2])
        state = json.dumps({"mode": shown, "fan": fan or "None",
                            "setpoint": block[0] / 10, "room": room / 10,
                            "action": self.action(block, self.valves.get(unit),
                                                  self.defrost) or "None",
                            "conflict": "ON" if conflict or "E7" in errors else "OFF",
                            "error": error, "signals": signals,
                            "raw": block})
        if self.published.get(unit) != state:
            if mode is None or fan is None:
                log.warning("Unit %d has a mode or fan value I don't know: %s",
                            unit, block)
            self.published[unit] = state
            self.mqtt.publish(f"{BASE}/unit_{unit:02}/state", state, 1, True)

    def apply(self, block, change):
        new = list(block)
        if "setpoint" in change:
            new[0] = change["setpoint"]
        if "mode" in change:
            new[1] = new[1] & ~MODE_BITS | change["mode"]
        elif change.get("on") and new[1] & MODE_BITS not in self.modes.values():
            new[1] = new[1] & ~MODE_BITS | next(iter(self.modes.values()))
        if "on" in change:
            new[1] = new[1] | ON if change["on"] else new[1] & ~ON
        if "fan" in change:
            new[2] = change["fan"]
        return new

    def run_commands(self):
        self.wake.clear()
        while not self.stop.is_set():
            with self.lock:
                if not self.pending:
                    return
                unit = next(iter(self.pending))
                change = self.pending.pop(unit)
            try:
                self.execute(unit, change)
            except LinkError as exc:
                log.error("Unit %d: command %s dropped, %s", unit, change, exc)
            self.publish(unit)

    def read_block(self, unit):
        """Read until two readings agree: with a second Modbus client on the converter, a
        reply can hold the registers of another request."""
        last = None
        for _ in range(5):
            block = self.read(block_start(unit), 5)
            if block == last:
                return block
            last = block
        raise LinkError("the readings keep changing")

    def execute(self, unit, change):
        start = block_start(unit)
        for number in range(WRITE_TRIES):
            block = self.read_block(unit)
            if not valid_block(block):
                raise LinkError(f"implausible registers {block}")
            self.blocks[unit] = block
            # Built from fresh values each time, so a change made on the wall
            # controller in the meantime is kept.
            wanted = self.apply(block, change)
            if wanted == block:
                log.info("Unit %d: %s done, registers %s, %d write(s)",
                         unit, change, block, number)
                return
            self.modbus.write_block(start, wanted)
            time.sleep(1.0)
        block = self.blocks[unit] = self.read_block(unit)
        if self.apply(block, change) != block:
            raise LinkError("the module did not take the value")
        log.info("Unit %d: %s done, registers %s", unit, change, block)

    def read_signals(self):
        for first in (1, 5, 9, 13):
            self.run_commands()
            if self.stop.is_set():
                return
            try:
                values = self.modbus.read_coils(150 + COILS * (first - 1), 4 * COILS)
            except LinkError as exc:
                log.debug("poll: %s", exc)
                for unit in range(first, first + 4):
                    self.signals.pop(unit, None)
                continue
            for i in range(4):
                unit = first + i
                part = values[COILS * i:COILS * (i + 1)]
                self.signals[unit] = [n for n, value in enumerate(part) if value]
                if any(ERRORS.get(n) == "E7" for n in self.signals[unit]):
                    self.e7_seen[unit] = self.e7_seen.get(unit, 0) + 1
                else:
                    self.e7_seen.pop(unit, None)
                    self.e7_handled.discard(unit)

    def correct_conflicts(self):
        """The only write without a command: a unit stopped by E7 in a mode of the other
        season gets the season's mode and stays off. Once per E7, never repeated."""
        for unit, count in list(self.e7_seen.items()):
            if count < 2 or unit in self.e7_handled or self.stop.is_set():
                continue
            try:
                if not self.conflict(self.read_block(unit)):
                    continue
                self.e7_handled.add(unit)
                log.warning("Unit %d: E7 mode conflict, setting the season's mode and off",
                            unit)
            except LinkError as exc:
                log.error("Unit %d: E7 not corrected yet, %s", unit, exc)
                continue
            # Two steps: the module ignores a new mode for a unit that is off or that the
            # same write turns off. Turn it off even if the mode was not taken.
            for change in ({"mode": next(iter(self.modes.values()))}, {"on": False}):
                try:
                    self.execute(unit, change)
                except LinkError as exc:
                    log.error("Unit %d: E7 correction %s failed, %s", unit, change, exc)

    def poll(self):
        for first in (1, 5, 9, 13):
            self.run_commands()
            if self.stop.is_set():
                return
            try:
                values = self.read(block_start(first), 20)
                for i in range(4):
                    block = values[5 * i:5 * i + 5]
                    if valid_block(block):
                        self.blocks[first + i] = block
                    else:
                        log.warning("Unit %d: implausible registers %s", first + i, block)
            except LinkError as exc:
                log.debug("poll: %s", exc)
        for first in (1, 9):
            self.run_commands()
            try:
                values = self.read(81 + 2 * (first - 1), 16)
                for i in range(8):
                    self.rooms[first + i] = values[2 * i]
            except LinkError as exc:
                log.debug("poll: %s", exc)
        for first in (1, 9):
            self.run_commands()
            try:
                values = self.read(114 + 6 * (first - 1), 48)
                for i in range(8):
                    self.valves[first + i] = values[6 * i + 5]
            except LinkError as exc:
                log.debug("poll: %s", exc)
                for i in range(8):
                    self.valves.pop(first + i, None)  # unknown beats outdated
        self.run_commands()
        try:
            values = self.read(OUTDOOR_START, OUTDOOR_COUNT)
            self.outdoor = dict(enumerate(values, OUTDOOR_START))
        except LinkError as exc:
            log.debug("poll: %s", exc)
            self.outdoor = None
        defrost = self.is_defrosting()
        if defrost != self.defrost:
            self.defrost = defrost
            log.info("Defrost %s", "started" if defrost else "ended")
        self.publish_outdoor()
        self.read_signals()
        self.correct_conflicts()
        for unit in UNITS:
            self.publish(unit)
        if time.monotonic() - self.last_ok > OFFLINE_AFTER:
            self.set_online(False)

    def run(self):
        self.last_ok = time.monotonic()
        self.mqtt.connect_async(self.broker["host"], int(self.broker["port"]), 60)
        self.mqtt.loop_start()
        while not self.stop.is_set():
            self.poll()
            until = time.monotonic() + self.options["poll_interval"]
            while not self.stop.is_set() and (left := until - time.monotonic()) > 0:
                if self.wake.wait(min(left, 1.0)):
                    self.run_commands()
        self.mqtt.publish(STATUS, "offline", 1, True).wait_for_publish(3)
        self.mqtt.disconnect()
        self.mqtt.loop_stop()
        self.modbus.close()


def mqtt_service():
    """Ask the Supervisor for the broker's address and login."""
    request = urllib.request.Request(
        "http://supervisor/services/mqtt",
        headers={"Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"]})
    while True:
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return json.load(reply)["data"]
        except (OSError, KeyError, ValueError) as exc:
            log.warning("Waiting for the MQTT service: %s", exc)
            time.sleep(10)


def with_login(broker, options):
    """Use the login from the app's settings, if there is one, over the Supervisor's."""
    if not options.get("mqtt_username"):
        return broker
    return {**broker, "username": options["mqtt_username"],
            "password": options.get("mqtt_password")}


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with open("/data/options.json") as handle:
        options = json.load(handle)
    bridge = Bridge(options, with_login(mqtt_service(), options))
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: bridge.stop.set())
    bridge.run()


if __name__ == "__main__":
    main()
