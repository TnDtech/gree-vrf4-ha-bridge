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
        self.regs = [0] * 301
        for n in range(16):
            self.regs[1 + 5 * n:6 + 5 * n] = [230, 12, 2, 260, 200]
            self.regs[81 + 2 * n] = 235
            self.regs[119 + 6 * n] = 40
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
            elif pdu[0] == 16 and count == 5 and start % 5 == 1:
                # Half of the lost writes still take effect; only the reply is missing.
                if lost and srv.random.random() < 0.5:
                    continue
                srv.regs[start:start + 5] = struct.unpack(">5H", pdu[6:])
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
                "poll_interval": 10, "cooling_modes": False, **options}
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
    server.regs[2 + 5 * 4] = 9                  # unit 5 cool, not confirmed
    server.regs[209] = 41                       # unit 16 heating
    bridge.poll()
    actions = [json.loads(sent[f"gree_vrf/unit_{unit:02}/state"])["action"]
               for unit in (1, 2, 3, 4, 5, 16)]
    assert actions == ["heating", "idle", "off", "fan", "None", "heating"]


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


def test_config_matches_the_options_the_bridge_reads():
    config = yaml.safe_load((ROOT / "gree_vrf_bridge/config.yaml").read_text())
    assert set(config["schema"]) == {"host", "port", "slave", "poll_interval",
                                     "cooling_modes", "mqtt_username", "mqtt_password"}
    assert "mqtt:need" in config["services"]
