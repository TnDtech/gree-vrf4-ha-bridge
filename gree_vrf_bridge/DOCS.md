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
| `season` | `heating` offers heat and fan only; `cooling` offers cool, dry and fan only |
| `watts_per_output` | For the estimated power of the outdoor unit, see below |
| `mqtt_username` | Optional. Used instead of the automatic login |
| `mqtt_password` | Optional. Used only together with `mqtt_username` |

The units appear under **Settings > Devices & services > MQTT**, named by unit number.
Assign each one to an area there to match it to a room.

## Estimated power

The module reports no power value. The app multiplies "Compressor output" by
`watts_per_output`. The default of 37 comes from a power meter on one system in heat, where the
average was right within about 10%. Single moments can be further off, and cooling was not
measured. Other systems may need another value.

To calibrate it with a power meter, compare two moments a few minutes apart when the output
changed a lot and nothing else in the building did. `watts_per_output` is the change in
metered watts divided by the change in "Compressor output". Average several such pairs.

## Estimated pressures

"Estimated high pressure" and "Estimated low pressure" are calculated from the condensing and
evaporating temperatures, in bar as a gauge would show them. They are only valid for R410A,
so check the nameplate of the outdoor unit. Do not use them for service work.

## Good to know

- Changing `season` switches no unit. Turn the units off first, then change it and restart
  the app. A unit turned on from Home Assistant then gets a mode of the new season.
- "Mode conflict" is on while a unit runs in a mode of the other season or shows E7.
- If a unit shows E7 because someone chose a mode of the other season on its wall
  controller, the app sets it to heat or cool, to match `season`, and leaves it off. It does
  this once for each E7. Nothing else is written without a command.
- "Error code" shows E7 or OK. OK does not rule out other errors: the module's signals for
  them are not known yet. The attribute `signals` lists what the module reports.
- Changes take a few seconds and show up once the module confirms them.
- Commands are dropped, not queued, while the link is down.
- Units become unavailable after 5 minutes without any reply.
- Fan speed Auto can only be set on the wall controller, and shows as low here. Changing
  anything on such a unit from Home Assistant, even the temperature, cancels Auto.
- Run only one copy of this app at a time.
