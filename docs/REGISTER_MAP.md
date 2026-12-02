# PCIe card emulator — register map

> GENERATED from `maps/*.json` and `profiles/*/profile.json` by `python3 card_desc.py map profiles/*/profile.json > docs/REGISTER_MAP.md`. Do not edit by hand.

## Profiles

| profile | name | VID:DID | rev | class | subsys | BAR0 | INTx | MSI | image | variants |
|---|---|---|---|---|---|---|---|---|---|---|
| `pcie` | ulx5-PCIe-1x | `CC00:CC00` | 00 | `FF0000` | `0000:CABA` | 4 KiB mem32 | A | 1 | `board.png` 1800×773 | — |
| `m2` | ULX5M-M2 v002 | `CC00:CC00` | 00 | `FF0000` | `0000:CABA` | 4 KiB mem32 | A | 1 | `board.png` 1400×582 | eerie |

## Block `card_io` v1 — BAR0 `0x100`..`0x13f`

User block with 8 LEDs, 3 buttons, an interrupt and counters at BAR0 0x100..0x13F. Shared by ulx5-PCIe-1x and ULX5M-M2 v002 (same pins: LED0..7 = IO_EB_A7,B6,A6,B5,A5,B4,A4,B3; BTN1..3 = IO_EB_B7,B8,A8). Compatible with guest/blink.py: writing 1/0 to 0x100 turns LED0 on/off; level led_blink: 0x104 = (31250000/hz & ~0xFF) | 1.

| group | direction | count | description |
|---|---|---|---|
| `led` | out | 8 | LED[i] = bit i, 1 = lit (active high, D9..D16 through a resistor to GND) |
| `btn` | in | 3 | BTN1..3, 1 = pressed (after debouncing in RTL) |

| BAR0 | name | access | reset | bits | field | description | led_only | led_blink | target |
|---|---|---|---|---|---|---|---|---|---|
| `0x100` | **LED** | RW | `0x0` | 7:0 | `led` | bit i -> LED i | bit 0 only (LED1) | bit 0 only (LED1) | yes |
|  |  |  |  | 31:8 | `rsvd` | reserved, reads as 0 |  |  |  |
| `0x104` | **BLINK** | RW | `0x0` | 7:0 | `mask` | 1 = LED i ignores the LED register: lit with period 0, blinking otherwise | no (RAM) | bit 0 only | yes |
|  |  |  |  | 31:8 | `period` | period in units of 256 cycles of 31.25 MHz, i.e. period_cycles = BLINK & 0xFFFFFF00 (up to 137 s); 0 = no blinking; 1 Hz: (31250000 & ~0xFF) \| mask |  |  |  |
| `0x108` | **BTN_STATE** | RO | `0x0` | 2:0 | `btn` | current state of BTN1..3, 1 = pressed | no (RAM) | no (RAM) | yes |
| `0x10c` | **BTN_EVENT** | W1C | `0x0` | 2:0 | `press` | latched press of BTN1..3; write 1 to clear | no (RAM) | no (RAM) | yes |
|  |  |  |  | 10:8 | `release` | latched release of BTN1..3; write 1 to clear |  |  |  |
| `0x110` | **IRQ_MASK** | RW | `0x0` | 2:0 | `press` | 1 = a press raises an interrupt | no (RAM) | no (RAM) | yes |
|  |  |  |  | 10:8 | `release` | 1 = a release raises an interrupt |  |  |  |
| `0x114` | **IRQ_STATUS** | RO | `0x0` | 10:0 | `pending` | BTN_EVENT & IRQ_MASK; INTx level = (IRQ_STATUS != 0); one MSI per newly set bit | no (the core has no INTx/MSI) | no | yes (needs CFGINTERRUPT* + MSI capability in the core) |
| `0x118` | **CNT_WRITE** | RO | `0x0` | 31:0 | `n` | number of MWr into the block (wraps) | no | no | yes |
| `0x11c` | **CNT_READ** | RO | `0x0` | 31:0 | `n` | number of MRd from the block before this read | no | no | yes |
| `0x120` | **CNT_IRQ** | RO | `0x0` | 31:0 | `n` | number of MSI messages + INTx Assert messages sent | no | no | yes |
| `0x124` | **CNT_PRESS** | RO | `0x0` | 31:0 | `n` | total number of presses of all buttons | no | no | yes |
| `0x128` | **CLOCK** | RO | `0x0` | 31:0 | `n` | free-running 31.25 MHz cycle counter | no | no | yes |
| `0x12c` | **CNT_CLEAR** | WO | `0x0` | 0 | `clear` | writing 1 clears CNT_WRITE, CNT_READ, CNT_IRQ, CNT_PRESS; reads as 0 | no | no | yes |
| `0x130` | **SCRATCH** | RW | `0x0` | 31:0 | `data` | free register for write/read tests | yes (RAM) | yes (RAM) | yes |
| `0x13c` | **IO_ID** | RO | `0x494f0001` | 31:16 | `tag` | 0x494F = 'IO' | no (RAM, reads 0) | no | yes |
|  |  |  |  | 15:0 | `version` | 0x0001 = card_io v1 |  |  |  |

Levels (behaviour of the real RTL that the emulator reproduces with `--level`):

- **led_only** — openCologne-PCIE 3b57e37 with the LED patch, level A: firmware PIO RAM; only bit 0 of 0x100 has an effect (physical LED1/fw_pass, LED0 = link_up), everything else is plain RAM
- **led_blink** — level A plus an RTL blink counter at 0x104
- **target** — target RTL block card_io v1 (not yet implemented in any bitstream; generated from this file)

## Pins and GUI geometry

### `pcie` — ulx5-PCIe-1x

| group | i | label | FPGA | x,y on image |
|---|---|---|---|---|
| led | 0 | D0 | `IO_EB_A7` | 1144,521 |
| led | 1 | D1 | `IO_EB_B6` | 1127,521 |
| led | 2 | D2 | `IO_EB_A6` | 1111,521 |
| led | 3 | D3 | `IO_EB_B5` | 1095,521 |
| led | 4 | D4 | `IO_EB_A5` | 1078,521 |
| led | 5 | D5 | `IO_EB_B4` | 1062,521 |
| led | 6 | D6 | `IO_EB_A4` | 1045,521 |
| led | 7 | D7 | `IO_EB_B3` | 1029,521 |
| btn | 0 | BTN1 | `IO_EB_B7` | 1144,364 |
| btn | 1 | BTN2 | `IO_EB_B8` | 1144,403 |
| btn | 2 | BTN3 | `IO_EB_A8` | 1144,443 |

### `m2` — ULX5M-M2 v002

| group | i | label | FPGA | x,y on image |
|---|---|---|---|---|
| led | 0 | D0 | `IO_EB_A7` | 1017,426 |
| led | 1 | D1 | `IO_EB_B6` | 983,426 |
| led | 2 | D2 | `IO_EB_A6` | 949,426 |
| led | 3 | D3 | `IO_EB_B5` | 914,426 |
| led | 4 | D4 | `IO_EB_A5` | 880,426 |
| led | 5 | D5 | `IO_EB_B4` | 845,426 |
| led | 6 | D6 | `IO_EB_A4` | 811,426 |
| led | 7 | D7 | `IO_EB_B3` | 776,426 |
| btn | 0 | BTN1 | `IO_EB_B7` | 1090,82 |
| btn | 1 | BTN2 | `IO_EB_B8` | 1090,165 |
| btn | 2 | BTN3 | `IO_EB_A8` | 1090,248 |

