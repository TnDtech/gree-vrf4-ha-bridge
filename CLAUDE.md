# Gree VRF Bridge

Home Assistant app (formerly "add-on") that exposes 16 Gree GMV4 indoor units as MQTT
climate entities. Home Assistant -> MQTT -> `gree_vrf_bridge/bridge.py` -> Modbus TCP ->
Waveshare RS485 TO POE ETH (B) -> Gree ME30-00/E2 -> outdoor unit.

Read `docs/protocol.md` before touching anything Modbus. It separates confirmed facts
from guesses; keep it that way and update it when something gets confirmed.

## Rules that came from real tests

- Write only with function 16 and all five registers of a unit. Single writes are ignored.
- Build every write from a fresh read, so wall-controller changes are not overwritten.
- About 40% of requests are lost. Retry quickly, and never treat one timeout as an error.
- Write only when the user changes something. Never write on a timer, never replay retained
  or old commands: whether the module wears out its memory is unknown.
- Never write to registers whose meaning is unknown. This is a live heating system.
- One Modbus connection, used only from the main thread. MQTT callbacks only queue changes.

## Commands

- Tests: `python -m pytest` (uses a simulated module, no hardware)
- Real system, read-only: `python tools/gree_vrf_control.py status` (needs GREE_HOST)
- `set` in that tool writes to the real units. Ask the user first.

## Releasing

Raise `version` in `gree_vrf_bridge/config.yaml` and add a CHANGELOG entry, otherwise Home
Assistant offers no update. There is no `image:` key, so each device builds the app itself.

## Open points

- [ ] App start on Home Assistant OS: result not reported yet
- [ ] Fan auto reads as low (1). Test whether changing the setpoint over Modbus cancels it
- [ ] Confirm cool, dry and auto with a wall controller plus `status`
      (cool only while no other unit is heating)
- [ ] `hvac_action` for cool, dry and auto (heat uses register 119 + 6(n-1), since 1.1.0)
- [ ] Defrost: wall controllers show "MELT"; no register found yet
- [ ] Room names (the user renames devices in Home Assistant)
- [ ] Optional: prebuilt images on GHCR, icon, licence
