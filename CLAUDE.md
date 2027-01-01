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
- Write only when the user changes something. One exception, chosen by the user: E7 is
  corrected once per event (season's mode, unit off). Never write on a timer, never replay retained
  or old commands: whether the module wears out its memory is unknown.
- Fan auto reads as low (1), and any write cancels it. It cannot be detected or restored.
- Never write to registers whose meaning is unknown. This is a live heating system.
- Stop the app before running a tool: two clients can get each other's replies.
- One Modbus connection, used only from the main thread. MQTT callbacks only queue changes.

## Commands

- Tests: `python -m pytest` (uses a simulated module, no hardware)
- Real system, read-only: `python tools/gree_vrf_control.py status` (needs GREE_HOST)
- `set` in that tool writes to the real units. Ask the user first.

## Releasing

Raise `version` in `gree_vrf_bridge/config.yaml` and add a CHANGELOG entry, otherwise Home
Assistant offers no update. There is no `image:` key, so each device builds the app itself.

## Open points

- [ ] Other error codes: only E7's coil is known. Note the `signals` of a unit that shows one
- [ ] Defrost ("MELT"): in the app since 1.4.0 from two logs, see `docs/protocol.md`. Still to do:
      compare its start and end with a wall controller, and try it with some units off
- [ ] Outdoor unit: calibrate `watts_per_output` with the office power meter; 45 is a guess
- [ ] Optional: prebuilt images on GHCR, icon
