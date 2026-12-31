# Gree VRF Bridge

Home Assistant app that shows the indoor units behind a Gree **ME30-00/E2** communication
module as MQTT thermostats: setpoint, room temperature, off / heat / fan only, fan speed.

It connects through an RS485-to-Ethernet converter in "Modbus TCP to RTU" mode.
Developed against one GMV4 system with 16 indoor units. Not affiliated with Gree.

## Install

1. In Home Assistant open **Settings > Apps > Install app**.
2. Top-right menu > **Repositories**, and add the URL of this repository.
3. Install **Gree VRF Bridge**, enter the converter's address, and start it.

See [DOCS.md](gree_vrf_bridge/DOCS.md) for settings and [docs/protocol.md](docs/protocol.md)
for the register map.

## Tools

`tools/` holds the command-line scripts used to work out the registers.

    python tools/gree_vrf_control.py status --host <converter address>

`tools/gree_change_log.py` records every change to a CSV file, read-only, to help find out
what rare events such as defrost look like.

## Tests

    pip install -r requirements-dev.txt
    python -m pytest

## Licence

[MIT](LICENSE)
