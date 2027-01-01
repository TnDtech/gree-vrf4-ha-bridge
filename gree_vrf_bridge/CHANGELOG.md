# Changelog

## 1.5.3

- Fixed: "Defrost" and "defrosting" could appear several minutes too early, because the outdoor
  unit's expansion valve can also open wide in normal heating. They may now start about 20 seconds
  late instead.
- The default of `watts_per_output` is now 37 instead of 45, measured with a power meter in heat.
  If your configuration still shows 45, change it by hand.
- The third compressor is confirmed; the app already counted it. No change in behaviour.

## 1.5.2

- Estimated high and low pressure of the outdoor unit, in bar as a gauge would show it. They are
  calculated from the condensing and evaporating temperatures for R410A, not measured.

## 1.5.1

- "Compressors running" can now show 3. Whether the outdoor unit has a third compressor is not
  known; the app assumes that it would add as much output as the second.

## 1.5.0

- New device "Gree Outdoor Unit", read-only: compressors running, speed and output, fan,
  expansion valve, condensing, evaporating and outdoor temperature, DC voltage, defrost.
  The meanings were worked out from logs, not taken from Gree documentation.
- Estimated power of the outdoor unit: a rough guess, not a measurement. Calibrate it with the
  new setting `watts_per_output`.

## 1.4.0

- Shows "defrosting" for units in heat while the outdoor unit defrosts ("MELT" on the wall
  controllers). Before, they were shown as heating or idle. Based on two recorded defrosts, so the
  start and end may differ a little from the wall controller. Nothing is written.

## 1.3.1

- Tries a write up to 16 times instead of 8, so that far fewer commands are dropped.

## 1.3.0

- New setting `season` (heating or cooling) replaces `cooling_modes`. It decides which modes
  are offered. Cool and dry are confirmed now; auto is no longer offered.
- Turning on a unit that is stored in a mode of the other season also corrects its mode.
- New "Mode conflict" sensor for each unit.
- When a unit stops with E7 in a mode of the other season, the app sets the season's mode
  and leaves the unit off, once per E7.
- New "Error code" sensor for each unit. Only E7 is recognised so far.
- Shows cooling, drying and idle in cool and dry.
- Needs two equal readings before it writes, because another Modbus client on the converter
  can cause misplaced replies.

## 1.2.0

- Optional MQTT username and password, for brokers that refuse the automatic login.

## 1.1.0

- Shows what each unit is doing: heating, idle, fan or off. Not shown yet in cool, dry and auto.

## 1.0.1

- Packaged as a Home Assistant app repository. The converter address has no default now.

## 1.0.0

- First version.
