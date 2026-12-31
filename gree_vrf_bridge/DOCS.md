# Gree VRF Bridge

Needs an MQTT broker, such as the Mosquitto app. The login is picked up automatically,
unless you enter one below.

## Settings

| Setting | Meaning |
|---|---|
| `host` | Address of the RS485-to-Ethernet converter |
| `port` | Its Modbus TCP port |
| `slave` | Modbus address set on the ME30's DIP1 switch |
| `poll_interval` | Seconds between readings |
| `cooling_modes` | Adds cool, dry and auto. Their values are **not confirmed** yet |
| `mqtt_username` | Optional. Used instead of the automatic login |
| `mqtt_password` | Optional. Used only together with `mqtt_username` |

The units appear under **Settings > Devices & services > MQTT**, named by unit number.
Assign each one to an area there to match it to a room.

## Good to know

- Changes take a few seconds and show up once the module confirms them.
- Commands are dropped, not queued, while the link is down.
- Units become unavailable after 5 minutes without any reply.
- Fan speed Auto can only be set on the wall controller, and shows as low here. Changing
  anything on such a unit from Home Assistant, even the temperature, cancels Auto.
- Run only one copy of this app at a time.
