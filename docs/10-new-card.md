# 10. Adding a new card

A new card is a new **profile** plus, if needed, a new **register map** — no code changes.

```
profiles/<board>/profile.json     IDs, BAR, interrupts, image, pins, variants
profiles/<board>/board.png        top view of the board
profiles/<board>/overlay/*.png    LED on/off and button pressed/released sprites
maps/<block>.json                 register map(s) the profile refers to
```

## 1. The profile

Start from `profiles/ulx5-pcie-1x/profile.json`. The important fields:

| Field | Meaning |
|---|---|
| `id`, `name` | short id (used in log file names and the GUI) and display name |
| `pcie.vendor_id`, `device_id`, `revision`, `class_code`, `subsys_*` | config space IDs the guest sees |
| `pcie.link` | `speed_gts` (2.5 or 5) and `width` reported in the PCI Express capability |
| `pcie.bar[]` | BAR0 `size` (power of two) and `type` |
| `pcie.interrupts` | `intx` (`"A"`…`"D"` or `false`) and `msi_vectors` |
| `maps[]` | register map files, relative to the profile |
| `default_level` | level used without `--level` |
| `image` | `file`, `width`, `height` of the board image |
| `pins.led[]`, `pins.btn[]` | per LED/button: index `i`, `label`, FPGA pin, centre `x,y` on the image, `sprite` (top-left corner, size and the on/off or pressed/released images) |
| `variants` | named overrides merged over the profile (`--variant`) |

## 2. The board image and the pin positions

**From KiCad** (recommended): render an orthographic top view of the board (for example with
[pcb2blender](https://github.com/30350n/pcb2blender) and Blender) and let `tools/board_from_kicad.py` compute
every LED and button position from the footprints, through the same camera — nothing is measured by hand:

```sh
python3 tools/board_from_kicad.py --pcb myboard.kicad_pcb --render top.png --log top.render.log \
    --pcb3d myboard.pcb3d --profile profiles/myboard/profile.json --width 1800 \
    --led D9,D10,D11,D12,D13,D14,D15,D16 --btn BTN1,BTN2,BTN3
```

It writes `board.png`, the sprites in `overlay/`, two `preview_*.png` check images and the `image`/`pins`
fields of the profile. `tools/board_preview.html` shows any LED/button state without running the emulator:

```sh
python3 -m http.server 8766 --bind 127.0.0.1        # in the repository root
# http://localhost:8766/tools/board_preview.html?profile=m2&led=a5&btn=1
```

**By hand:** put any top-view image in the profile directory, write `x,y` of each LED and button, and make
the sprites (any PNG with alpha, drawn over the board at `sprite.x, sprite.y`).

## 3. The register map

Use `maps/card_io_v1.json` or write a new map. Each register has an `offset`, `access` (`RO`, `RW`, `W1C`,
`WO`), a `reset` value, `fields` and a `behavior`:

| `behavior.kind` | Meaning |
|---|---|
| `output` | drives the LED group |
| `blink` | blink mask and period for the LED group |
| `input` | current button state |
| `event` | latched press/release bits (`press_bit`, `release_bit`) |
| `mask` | interrupt mask for an `event` register |
| `irq` | `event & mask`; drives INTx/MSI |
| `counter` | counts `write`, `read`, `irq` or `press` |
| `clock` | free-running cycle counter (`clock_hz`) |
| `clear_counters`, `ram`, `const` | as named |

`levels` describe how far a real bitstream implements the map (`active` registers, fixed LEDs, interrupts).

## 4. Check it and run it

```sh
python3 card_desc.py check profiles/myboard/profile.json
python3 card.py --profile-file profiles/myboard/profile.json --no-vfu      # GUI only
make docs                                                                  # regenerate docs/REGISTER_MAP.md
```

To get the board into the GUI's profile switch and `emu.sh --profile`, add it to `PROFILES` in `card.py`.

Next: [tests](11-testing.md).
