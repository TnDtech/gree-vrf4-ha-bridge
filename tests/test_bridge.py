"""Runs the bridge against a simulated ME30-00/E2 that loses requests."""
import csv
import io
import json
import pathlib
import random
import socketserver
import struct
import sys
import threading
import types

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "gree_vrf_bridge"))
sys.path.insert(0, str(ROOT / "tools"))
import bridge as module  # noqa: E402
import gree_change_log as change_log  # noqa: E402


class FakeModule(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, loss):
        self.regs, self.coils = [0] * 1000, [0] * 1000
        for n in range(16):
            self.regs[1 + 5 * n:6 + 5 * n] = [230, 12, 2, 260, 200]
            self.regs[81 + 2 * n] = 235
            self.regs[119 + 6 * n] = 40
        self.regs[484], self.regs[492] = 127, 60
        self.loss, self.random, self.writes = loss, random.Random(1), 0
        super().__init__(("127.0.0.1", 0), Handler)


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        srv = self.server
        while data := self.request.recv(300):
            pdu, lost = data[7:], srv.random.random() < srv.loss
            start, count = struct.unpack(">HH", pdu[1:5])
            if pdu[0] == 3:
                reply = bytes([3, 2 * count]) + struct.pack(
                    f">{count}H", *srv.regs[start:start + count])
            elif pdu[0] == 1:
                bits = srv.coils[start:start + count]
                data_bytes = bytes(sum(b << i for i, b in enumerate(bits[j:j + 8]))
                                   for j in range(0, count, 8))
                reply = bytes([1, len(data_bytes)]) + data_bytes
            elif pdu[0] == 16 and count == 5 and start % 5 == 1:
                # Half of the lost writes still take effect; only the reply is missing.
                if lost and srv.random.random() < 0.5:
                    continue
                values = list(struct.unpack(">5H", pdu[6:]))
                if not values[1] & 8:  # like the real module: no new mode while off
                    values[1] = srv.regs[start + 1] & 7
                srv.regs[start:start + 5] = values
                srv.writes += 1
                reply = pdu[:5]
            else:
                continue  # the real module ignores everything else
            if not lost:
                self.request.sendall(
                    data[:4] + struct.pack(">HB", len(reply) + 1, data[6]) + reply)


@pytest.fixture
def setup(monkeypatch):
    servers = []

    def make(loss=0.4, **options):
        server = FakeModule(loss)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        opts = {"host": "127.0.0.1", "port": server.server_address[1], "slave": 18,
                "poll_interval": 10, "season": "heating", **options}
        bridge = module.Bridge(opts, {"host": "unused", "port": 1883})
        sent = {}
        monkeypatch.setattr(bridge.mqtt, "publish",
                            lambda topic, payload, *_: sent.__setitem__(topic, payload))
        return server, bridge, sent

    yield make
    for server in servers:
        server.shutdown()
        server.server_close()


def command(bridge, topic, payload, retain=False):
    bridge.on_message(None, None, types.SimpleNamespace(
        topic=f"gree_vrf/{topic}", payload=payload.encode(), retain=retain))


def test_poll_publishes_all_units(setup):
    _, bridge, sent = setup()
    bridge.poll()
    assert sent["gree_vrf/status"] == "online"
    for unit in range(1, 17):
        state = json.loads(sent[f"gree_vrf/unit_{unit:02}/state"])
        assert (state["mode"], state["fan"]) == ("heat", "medium")
        assert (state["setpoint"], state["room"]) == (23.0, 23.5)


def test_action_follows_mode_and_valve(setup):
    server, bridge, sent = setup()
    server.regs[119] = 142                      # unit 1 heating
    server.regs[118 + 6] = 1                    # unit 2: only the fan runs on
    server.regs[2 + 5 * 2] = 4                  # unit 3 off
    server.regs[2 + 5 * 3] = 11                 # unit 4 fan only
    server.regs[2 + 5 * 4] = 9                  # unit 5 cool, valve closed
    server.regs[209] = 41                       # unit 16 heating
    bridge.poll()
    actions = [json.loads(sent[f"gree_vrf/unit_{unit:02}/state"])["action"]
               for unit in (1, 2, 3, 4, 5, 16)]
    assert actions == ["heating", "idle", "off", "fan", "idle", "heating"]


@pytest.mark.parametrize("r484,r492,valve,expected", [
    (480, 9, 40, "defrosting"),      # start: the valves have just closed
    (396, 60, 150, "heating"),       # seen in normal heating
    (480, 0, 150, "defrosting"),
    (0, 0, 150, "defrosting"),       # compressor stopped
    (250, 11, 150, "heating"),       # recovery
    (127, 60, 150, "heating"),       # a normal opening that happens to be 150
    (127, 0, 40, "idle"),            # nothing calls for heat
])
def test_defrost(setup, r484, r492, valve, expected):
    server, bridge, sent = setup()
    server.regs[484], server.regs[492] = r484, r492
    for n in range(16):
        server.regs[119 + 6 * n] = valve
    server.regs[2], server.regs[119] = 4, 0      # unit 1 off
    server.regs[7] = 11                          # unit 2 fan only
    bridge.poll()
    actions = [json.loads(sent[f"gree_vrf/unit_{unit:02}/state"])["action"]
               for unit in range(1, 17)]
    assert actions == ["off", "fan"] + [expected] * 14
    assert server.writes == 0


@pytest.mark.parametrize("r462,r483,r468,compressors,output", [
    (141, 79, 79, 1, 141), (156, 88, 88, 1, 156), (45, 30, 30, 1, 45),
    (182, 40, 40, 2, 182), (157, 30, 30, 2, 157), (0, 0, 0, 0, 0),
    (380, 88, 88, 3, 380), (277, 30, 30, 3, 277),  # third compressor
    (331, 60, 60, 3, 331),                       # seen during a defrost
    (492, 88, 88, 3, 492), (20, 88, 88, 1, 20),  # never above 3 or below 1 while running
    (45, 30, 0, 0, 0),                           # about to start
])
def test_outdoor_unit(setup, r462, r483, r468, compressors, output):
    server, bridge, sent = setup(watts_per_output=50)
    for register, value in {462: r462, 463: 90, 464: 440, 465: 65416, 468: r468,
                            470: 5480, 483: r483}.items():
        server.regs[register] = value
    bridge.announce()
    bridge.poll()
    assert json.loads(sent["gree_vrf/outdoor/state"]) == {
        "power": output * 50, "compressors": compressors, "speed": r468, "output": output,
        "fan": 60, "valve": 127, "condensing": 44.0, "evaporating": -12.0, "outside": 9.0,
        "high_pressure": 25.8, "low_pressure": 4.3,
        "dc_voltage": 548.0, "defrost": "OFF"}
    config = json.loads(sent["homeassistant/sensor/gree_vrf/outdoor_power/config"])
    assert config["value_template"] == "{{ value_json.power }}"
    assert server.writes == 0


@pytest.mark.parametrize("temperature,pressure", [
    (-40, 0.7), (-15, 3.8), (28, 16.9), (48, 28.3), (-41, None), (66, None)])
def test_r410a_pressure(temperature, pressure):       # expected values from CoolProp
    result = module.r410a_pressure(temperature)
    assert result == (pressure and pytest.approx(pressure, abs=0.11))


def test_no_defrost_in_cool(setup):
    server, bridge, sent = setup(season="cooling")
    server.regs[484] = 480
    for n in range(16):
        server.regs[2 + 5 * n], server.regs[119 + 6 * n] = 9, 150
    bridge.poll()
    assert json.loads(sent["gree_vrf/unit_01/state"])["action"] == "cooling"


def test_cooling_season(setup):
    server, bridge, sent = setup(season="cooling")
    server.regs[2], server.regs[119] = 9, 350             # unit 1 cool
    server.regs[7], server.regs[125] = 10, 300            # unit 2 dry
    server.regs[12], server.regs[131] = 9, 5              # unit 3 cool, idle
    bridge.announce()
    bridge.poll()
    states = [json.loads(sent[f"gree_vrf/unit_{unit:02}/state"]) for unit in (1, 2, 3, 4)]
    assert [(s["mode"], s["action"], s["conflict"]) for s in states] == [
        ("cool", "cooling", "OFF"), ("dry", "drying", "OFF"), ("cool", "idle", "OFF"),
        ("None", "idle", "ON")]                           # unit 4 still runs in heat
    config = json.loads(sent["homeassistant/climate/gree_vrf/unit_01/config"])
    assert config["modes"] == ["off", "cool", "dry", "fan_only"]


@pytest.mark.parametrize("season,stored,expected", [
    ("cooling", 4, 9), ("cooling", 2, 10), ("cooling", 3, 11), ("heating", 1, 12)])
def test_power_on_uses_a_mode_of_the_season(setup, season, stored, expected):
    server, bridge, _ = setup(season=season)
    server.regs[2] = stored
    command(bridge, "unit_01/set/power", "ON")
    bridge.run_commands()
    assert server.regs[1:6] == [230, expected, 2, 260, 200]


def test_e7_is_shown_and_corrected_once(setup):
    server, bridge, sent = setup(season="cooling")
    for n in range(16):
        server.regs[2 + 5 * n] = 1
    server.regs[37], server.coils[439], server.coils[154] = 12, 1, 1
    bridge.poll()
    state = json.loads(sent["gree_vrf/unit_08/state"])
    assert (state["error"], state["conflict"]) == ("E7", "ON")
    assert json.loads(sent["gree_vrf/unit_01/state"])["error"] == "OK"
    assert server.writes == 0                             # one sighting is not enough
    bridge.poll()
    assert server.regs[36:41] == [230, 1, 2, 260, 200]    # cool, off, the rest untouched
    server.regs[37], writes = 12, server.writes           # E7 stays on: no second try
    bridge.poll()
    assert server.writes == writes
    server.coils[439] = 0
    bridge.poll()
    server.coils[439] = 1
    bridge.poll()
    bridge.poll()
    assert server.regs[37] == 1                           # a new E7 is corrected again


def test_e7_in_the_right_mode_is_left_alone(setup):
    server, bridge, _ = setup(season="heating")
    server.coils[439] = 1
    bridge.poll()
    bridge.poll()
    assert server.writes == 0


def test_a_single_misplaced_reading_is_not_used(setup, monkeypatch):
    server, bridge, _ = setup(loss=0)
    real, calls = bridge.modbus.read, []

    def read(start, count):
        calls.append(start)
        return [300, 9, 1, 0, 0] if len(calls) == 1 else real(start, count)
    monkeypatch.setattr(bridge.modbus, "read", read)
    command(bridge, "unit_01/set/temperature", "20")
    bridge.run_commands()
    assert server.regs[1:6] == [200, 12, 2, 260, 200]


def test_commands_change_only_what_was_asked(setup):
    server, bridge, _ = setup()
    command(bridge, "unit_16/set/temperature", "21.0")
    command(bridge, "unit_16/set/fan", "high")
    command(bridge, "unit_01/set/mode", "off")
    bridge.run_commands()
    assert server.regs[76:81] == [210, 12, 3, 260, 200]
    assert server.regs[1:6] == [230, 4, 2, 260, 200]
    assert server.regs[6:76] == [230, 12, 2, 260, 200] * 14


def test_power_on_keeps_the_mode(setup):
    server, bridge, _ = setup()
    server.regs[2] = 3
    command(bridge, "unit_01/set/power", "ON")
    bridge.run_commands()
    assert server.regs[2] == 11


def test_wall_controller_change_is_kept(setup):
    server, bridge, _ = setup(loss=0)
    bridge.poll()
    server.regs[3] = 1
    command(bridge, "unit_01/set/temperature", "20")
    bridge.run_commands()
    assert server.regs[1:4] == [200, 12, 1]


def test_no_write_when_nothing_changes(setup):
    server, bridge, _ = setup()
    command(bridge, "unit_01/set/temperature", "23")
    bridge.run_commands()
    assert server.writes == 0


@pytest.mark.parametrize("topic,payload,retain", [
    ("unit_01/set/power", "OFF", True),
    ("unit_01/set/mode", "cool", False),
    ("unit_01/set/temperature", "35", False),
    ("unit_01/set/temperature", "nan", False),
    ("unit_17/set/power", "OFF", False),
])
def test_bad_or_old_commands_are_ignored(setup, topic, payload, retain):
    _, bridge, _ = setup()
    command(bridge, topic, payload, retain)
    assert not bridge.pending


def test_login_from_the_settings_wins():
    service = {"host": "core-mosquitto", "port": 1883, "username": "a", "password": "b"}
    assert module.with_login(service, {}) == service
    assert module.with_login(service, {"mqtt_username": ""}) == service
    own = module.with_login(service, {"mqtt_username": "me", "mqtt_password": "pw"})
    assert own == {**service, "username": "me", "password": "pw"}


def test_change_log_records_changes_and_never_writes(setup):
    server, bridge, _ = setup()
    out, known = io.StringIO(), {}
    log = change_log.Log(out)
    client = change_log.Client(*bridge.modbus.address, "tcp", 0.2, 0)
    blocks = [(3, 1, 40), (3, 162, 48)]
    assert change_log.one_pass(client, 18, known, log, blocks) == (0, 0)
    server.regs[23], server.regs[209] = 3, 142
    assert change_log.one_pass(client, 18, known, log, blocks) == (2, 0)
    client.close()
    rows = [row[1:] for row in csv.reader(io.StringIO(out.getvalue()))]
    assert rows[-2:] == [["register", "23", "2", "3", "unit 5 fan setting"],
                         ["register", "209", "40", "142", "unit 16 valve 119"]]
    assert server.writes == 0


def test_change_log_covers_the_signals_of_every_unit(setup):
    server, bridge, _ = setup(loss=0)
    out, known = io.StringIO(), {}
    log = change_log.Log(out)
    client = change_log.Client(*bridge.modbus.address, "tcp", 0.4, 0)
    assert change_log.one_pass(client, 18, known, log) == (0, 0)
    server.coils[159] = server.coils[759] = server.regs[513] = 1
    assert change_log.one_pass(client, 18, known, log) == (3, 0)
    client.close()
    assert "unit 1 signal 9" in out.getvalue() and "unit 16 signal 9" in out.getvalue()
    assert server.writes == 0


def test_config_matches_the_options_the_bridge_reads():
    config = yaml.safe_load((ROOT / "gree_vrf_bridge/config.yaml").read_text())
    assert set(config["schema"]) == {"host", "port", "slave", "poll_interval",
                                     "season", "watts_per_output",
                                     "mqtt_username", "mqtt_password"}
    assert "mqtt:need" in config["services"]
