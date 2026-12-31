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
| `3 + 5(n-1)` | Fan: 1 low, 3 high | Confirmed, read and write |
| `4 + 5(n-1)` | 260 or 0, maybe cooling energy-saving limit | Guess |
| `5 + 5(n-1)` | 200 or 0, maybe heating energy-saving limit | Guess |
| `81 + 2(n-1)` | Room temperature, C x 10 | Matched the building |
| `82 + 2(n-1)` | Always 0 so far, maybe an error code | Guess |
| `113` | 90 or 100, system-wide | Unknown |
| `114 + 6(n-1)` | 0, 3 or 5 | Unknown |
| `115..117 + 6(n-1)` | Coil or pipe temperatures, C x 10 | Likely |
| `118 + 6(n-1)` | 0, 1 or 2, maybe actual fan speed | Guess |
| `119 + 6(n-1)` | 40, 120 or 184, maybe valve opening | Guess |

210-300 read 0. Function 1 (coils) answers, but no useful coil was found.
Functions 2 and 4 get no answer.

Modes: 3 fan only and 4 heat were seen on the unit. 1 cool, 2 dry and 5 auto come from
newer Gree lists and are **not confirmed**. Fan 2 is probably medium: 15 units read 2, but
it has not been compared with a wall controller.

After a change between fan only and heat, the setpoint register also changed (24 and
20 C), so the unit may keep one setpoint per mode.

## Writing

- Function 16 with **all five registers** of one unit, from `1 + 5(n-1)`.
- Single-register writes (function 6, or 16 with one register) are silently ignored:
  6 tries each, all failed.
- Read the block just before writing, change only what is needed, read back afterwards.

## Lost requests

About 40% of requests get no answer at all; the others are answered in about 0.04 s.
Pauses, a second client and the converter's timing settings made no clear difference.
The cable is only 10 cm long. The cause is unknown; the module may not listen while it
talks to the outdoor unit. With a 0.3 s timeout and up to 9 tries, 299 of 300 reads
succeeded.
