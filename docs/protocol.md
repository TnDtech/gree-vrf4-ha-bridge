# ME30-00/E2 register map

Worked out by comparing register dumps with the wall controllers of one 16-unit GMV4
system (December 2026). It is not Gree documentation. The published GMV5/GMV6 lists do
not apply to this module.

Serial side: 9600 8N1. On DIP1, a switch set to ON counts as 0.

## Holding registers (function 3), unit n = 1..16

| Register | Meaning | Confidence |
|---|---|---|
| `0` | 0x6006, unknown | |
| `1 + 5(n-1)` | Setpoint, C x 10 | Confirmed, read and write |
| `2 + 5(n-1)` | Bit 3 = on, bits 0-2 = mode | On/off confirmed, read and write |
| `3 + 5(n-1)` | Fan: 1 low, 2 medium, 3 high | Confirmed, read and write |
| `4 + 5(n-1)` | 260 or 0, maybe cooling energy-saving limit | Guess |
| `5 + 5(n-1)` | 200 or 0, maybe heating energy-saving limit | Guess |
| `81 + 2(n-1)` | Room temperature, C x 10 | Matched the building |
| `82 + 2(n-1)` | Always 0 so far, maybe an error code | Guess |
| `113` | 90 or 100, system-wide | Unknown |
| `114 + 6(n-1)` | 0, 3 or 5 | Unknown |
| `115..117 + 6(n-1)` | Coil or pipe temperatures, C x 10 | Likely |
| `118 + 6(n-1)` | 0 to 3, actual fan speed | Confirmed: unit 16 in heat, unit 8 in fan only |
| `119 + 6(n-1)` | 40 to 211 seen, 40 most often, maybe valve opening | Likely, followed a test on unit 16 |

### Snapshot of 118 and 119, 2026-12-31

Read-only, 13 passes in about a minute. All 16 units were on in heat; fan setting 2,
except unit 16 with 3.

| `118` | Units | `119` |
|---|---|---|
| 2 | 3, 4, 6, 8, 11, 13 | 120 to 211 |
| 2 | 10 | 40 |
| 1 | 1, 12 | 40 |
| 0 | 2, 5, 7, 9, 14, 15, 16 | 40 |

This fits 118 = actual fan speed and 119 = valve opening (40 = closed or minimum). Unit 10 shows that 118 above 0
does not always go with 119 above 40, so the two may not give the same `hvac_action`.

Test on unit 16 the same day, in heat, room 23 C, changed through Modbus:

| Change | `119` | `118` |
|---|---|---|
| Start: setpoint 21, fan 2 | 40 | 0 |
| Setpoint 25 | 142 | 2, a few seconds after `119` |
| Fan 3 | 138, then 135 | 3 |
| Setpoint 21 | 40 after about 25 s | 1, about 8 s after `119` |

So the fan seems to run on at low speed after heating stops, and 118 above 0 alone does
not mean heating. Someone at the unit confirmed the wall controller's medium and high, and
heard the fan start, get louder and slow down. The bridge derives `hvac_action` in heat
from `119` above 40.

Unit 16 in cool and dry, 2026-12-31, set on its wall controller, all other units off:

| State | `119` | `118` |
|---|---|---|
| Cool, setpoint 24 then 28, room 26 falling to 23.5, still cooling | 350 down to 249 | 3 |
| Cool, setpoint 28, room 23, about 7 minutes after raising the setpoint | 5 | 3 |
| Dry, setpoint 24, room 23 to 23.5 | 5 | 1 |
| Dry, setpoint 20, room 23.5 | 300 after 12 s | 1 |

In cool the fan keeps running when cooling stops, so only `119` shows it. The switch to dry
also changed the setpoint from 28 to 24 and the fan setting from 3 to 1. Units that were off
read 0 in `119`. A mode written over Modbus keeps the setpoint and
fan setting that are sent with it. 12 units that were off still held
mode 4 (heat) while unit 16 cooled, so a stored mode does not seem to block other units.

210-399 read 0. 800-803 are unknown.

## Outdoor unit

Worked out from the two logs of 2027-01-01 (heat, 9 to 12 C outside). Read only. None of it
was compared with the outdoor unit's own display.

| Register | Meaning | Confidence |
|---|---|---|
| `441`, `463`, `113` | Outdoor temperature, C x 10 | Likely: 9 to 10 C matched the weather |
| `462` | Target compressor output, 0 to 331, no known unit | Likely: follows a power meter |
| `464` | Condensing temperature, C x 10, signed | Likely |
| `465` | Evaporating temperature, C x 10, signed | Likely |
| `468` | Inverter compressor speed, 0 to 88, probably Hz; follows `483` | Likely |
| `469` | 0 to 100, 0 when stopped, hardly changes with speed; maybe current x 10 | Guess |
| `470` | Inverter DC voltage x 10, drops under load | Likely |
| `483` | Target inverter speed | Likely |
| `484` | Expansion valve, 0 to 480 | Likely |
| `492`, `510` | Outdoor fan, 0 to 60 | Likely |

Running normally, `462` was either 1.775 x `483` or that plus 112, within 1 or 2. This
looks like a second, fixed-speed compressor. At 30 Hz the sums differ by up to 8.
A third compressor adds another 112: on 2027-01-01, 11:33:42 to 11:35:22, `462` was 331 at
60 Hz (the formula gives 330.5) and a power meter rose by about 3.9 kW, evenly on three
phases. It was seen again from 16:27:34 to 16:29:11, both times in a long defrost (see below),
never in normal heating.

No pressure register was identified. The app calculates both pressures from `464` and `465`
with the saturation curve of R410A, the refrigerant on the outdoor unit's nameplate. They
have not been compared with a gauge.

No register for electric power was found. The app's estimate is `462` x 37 W while `468` is
above 0. The 37 comes from a three-phase meter on the whole office, 3.5 hours in heat on
2027-01-01: energy over the period gave 35 to 38, depending on what the rest of the office
used (1.7 to 2.1 kW assumed). The second compressor alone gave about 33 (3.7 kW), defrosts 25
to 30. Expect about 10% error on average and more at single moments. Cooling was not measured.

## Defrost ("MELT")

Two defrosts were logged with `tools/gree_change_log.py` on 2027-01-01, all 16 units on in
heat. No coil or register was found that means "MELT" by itself, but both defrosts showed
the same sequence. Times are when the logger saw a change, one pass about every 15 s:

| Step | First | Second |
|---|---|---|
| `484` jumps to 300-480; all `119` at 40, heating units' fans stop | 08:42:53 | before 09:30:19 |
| `492` and `510` reach 0 | 08:43:26 | 09:30:43 |
| `119` = 150 on all 16 units | 08:43:40 | 09:31:09 |
| `462` = 0, coil `797` = 0 | 08:44:10 | 09:31:39 |
| Coil `797` back to 1 | 08:44:51 | 09:32:15 |
| `119` back to 40 on units not calling for heat | 08:45:37 | 09:32:50 |
| MELT noted as gone | 08:48:10, noted late | 09:33:11, unit 16 |

Candidate rule, heat only: defrost = `484` at 300 or more, **or** `119` = 150 on all units.
It was true without a gap from 08:42:53 to 08:45:37 and from 09:30:20 to 09:32:50, and never
in the other 80 minutes or so, when `484` stayed at 156 or less outside the recovery (250 or
less during it). In these logs nobody noted when MELT appeared, and the sign was already on
when the second log began.

- **The limit of 300 was wrong.** On 2027-01-01 `484` climbed from 300 to 396 in normal heating
  (11:38:47 to 11:44:45, outdoor fan at 28 to 60, power rising). The real defrost began at about
  11:45:15. In all four defrosts of the Home Assistant history, 10:30 to 14:10, and in both logs
  it reached exactly 480. With 480 as the limit both logs still show each defrost without a gap,
  starting 19 to 23 s later. It is not known whether normal heating can reach 480 too.
- The limit of 480 held on the live system (1.5.3, 2027-01-01): `484` rose to 390 in normal
  heating from 16:29 to 16:39 without a false defrost, and both later ones were shown, at
  16:24:48 and 16:39:28, about 10 s after the power began to fall.
- Two kinds of event reach 480. The short one (10:37, 11:45, 12:42, 16:39) lasts 74 to 97 s and
  `465` was at -9 to -10 C just before it. The long one (11:30, 16:24) lasts 263 to 278 s, and
  `465` was only -2 to -4 C before it. In it the outdoor fan runs, `462` goes 254, 182, 331 (three
  compressors), `463` rises by 4 to 6 C, and a short one follows 10 to 15 min later.
  Guess: the long one is a timed cycle, maybe oil return, and not caused by frost. The two
  were 4 h 54 min apart. The app shows both as a defrost.
- The outdoor fan alone does not show a defrost: it ran at 10 to 35 during the one at 11:30.
- The app uses a variant that should also work with units off: `484` at 480 (since 1.5.3), **or**
  `492` = 0 with `119` = 150 on every unit that is on in heat. Only those units show it.
  **Confirmed in heat** by the user on the live system (1.5.2, 2027-01-01): it matched what the
  indoor units showed and did, apart from the early start above. Exact times were not noted.
- Not tested in cool, where `484` may be high normally, or with some units off (their `119`
  may not go to 150).
- Units that call for heat keep `119` at 150 for a while after the rule ends, so `119` above
  40 would show them as heating during a defrost.
- Guess: coil `797` compressor running. For the registers see "Outdoor unit" above.

## Coils (function 1)

Each unit has 40 coils from `150 + 40(n-1)`; where the block really begins is a guess.

| Offset | Coil | Meaning | Confidence |
|---|---|---|---|
| 9 | `159 + 40(n-1)` | E7, mode conflict | Confirmed on units 16 and 8, 2026-12-31 |
| 3, 4, 8, 18, 27, 29, 36, 38 | | On at times without a known fault | Unknown |

E7 appeared after a unit was set to Heat while another cooled. The unit then still reads on
and Heat, but `118` and `119` go to 0. Turning it off cleared the coil.
Setting the mode of the running unit first (it is accepted while E7 shows) and then turning
the unit off also worked, and kept the new mode. Other error codes have not been seen.

Functions 2 and 4 get no answer.

Modes: 3 fan only and 4 heat were seen on the unit. 1 cool was read from unit 16 with its
wall controller on Cool; it was cooling, with `119` at 350 and all other units off
(2026-12-31). 2 dry was read the same way, after a switch from Cool to Dry. Writing 1 and 2
also worked, checked on the wall controller. 5 auto comes from newer Gree lists and is **not confirmed**. Fan 2 is medium: confirmed
with unit 16 and its wall controller on 2026-12-31.

Fan auto cannot be told from low: unit 16 read 1 with its wall controller on Auto and on
Low. Registers 0-209 and coils 0-399 showed no other difference (2026-12-31, unit in heat
but not heating). A five-register write cancels auto, even when only the setpoint changes:
confirmed on unit 16 from Home Assistant, 2026-12-31. No value for setting auto is known.

After a change between fan only and heat, the setpoint register also changed (24 and
20 C), so the unit may keep one setpoint per mode.

## Writing

- Function 16 with **all five registers** of one unit, from `1 + 5(n-1)`.
- Single-register writes (function 6, or 16 with one register) are silently ignored:
  6 tries each, all failed.
- Confirmed on units 16 and 8 (unit 8: fan 2 to 3, wall controller followed, 2026-12-31).
- A new mode is ignored if the unit is off or the same write turns it off: unit 8 took "off"
  but stayed on mode 4 through 8 writes of mode 1 (2026-12-31, E7 showing at first). Turning
  a unit on and changing its mode in one write works: unit 8, off in heat to on in cool.
- Read the block just before writing, change only what is needed, read back afterwards.

## Lost writes

In the app's log of 2026-12-31, 44 changes needed 110 writes and one was dropped after 8:
about 37% of writes take effect. With 8 tries about 1 change in 40 fails, with 16 about 1
in 1600, if losses are independent.

## Misplaced replies

With two Modbus clients on the converter, a reply can carry another request's registers,
sometimes even with the right length. Seen several times on 2026-12-31 while a tool and the
app were both reading. Use one client at a time, and never write from a single reading.

## Lost requests

About 40% of requests get no answer at all; the others are answered in about 0.04 s.
Pauses, a second client and the converter's timing settings made no clear difference.
The cable is only 10 cm long. The cause is unknown; the module may not listen while it
talks to the outdoor unit. With a 0.3 s timeout and up to 9 tries, 299 of 300 reads
succeeded.
