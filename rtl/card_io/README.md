# RTL backend, step 1 — `card_io.sv` under Verilator

ADR: [`docs/ADR-EMU-0002-rtl-backend.md`](../../docs/ADR-EMU-0002-rtl-backend.md) §3, §4.1.

The emulator can answer the guest from the card's **own RTL** instead of the Python model:

```
QEMU guest ── vfio-user ──► card_vfu ── CMP ──► card.py (GUI, JSONL log) ── CMP ──► rtl_sim (Verilator)
                                                   --backend rtl                       card_bar0.sv
                                                                                         ├─ card_io.sv (generated)
                                                                                         └─ rest of BAR0 = RAM
```

| file | what |
|---|---|
| `card_io.sv` | **generated** by `tools/gen_card_io.py` from `maps/card_io_v1.json`; do not edit. The file that goes into the bitstream (BAR0 application at 0x100). Parameters: `LEVEL` (0 target, 1 led_only, 2 led_blink), `DEBOUNCE` (cycles), `BTN_ACTIVE_LOW` |
| `card_bar0.sv` | simulation top: `card_io` + BAR0 RAM (the profile's `bar0_rest = ram`), registered read data |
| `rtl_sim.cpp` | Verilator wrapper: CMP server on a unix socket, bus cycles, interrupt pulses → IRQ frames, witness log |
| `Makefile` | `make` (one binary per level: `obj_<level>/rtl_sim`), `make lint` (`verilator -Wall`, 0 warnings), `make synth` (`yosys synth_gatemate`) |

## Use

```sh
make rtl                                         # generate card_io.sv + build + lint (top-level Makefile)
./emu.sh --profile pcie --backend rtl
./e2e_qemu.sh out/e2e-rtl --profile pcie --backend rtl
python3 tools/run_session.py --backend rtl --level target --out out/s-rtl     # scripted session, no QEMU
python3 tests/log_diff.py out/s-model/card.jsonl out/s-rtl/card.jsonl         # EQUAL / DIFFERENT
python3 tests/log_diff.py --collapse-poll out/e2e-model/log/card-*.jsonl out/e2e-rtl/log/card-*.jsonl
                                                 # e2e logs: a run of the same poll read counts once
python3 tools/mutate_card_io.py                  # 4 mutants of card_io.sv must each change the log
```

Verilator is taken from `PATH`, or from an oss-cad-suite with `make OSS=<its bin directory>` (`make VERILATOR=...` overrides).
`card.py --backend rtl` builds the binaries on first use when they are missing.

## Time

- `--rtl-time real` (default for `emu.sh`): the clock also runs between requests, never ahead of wall time.
  Measured 2026-12-06 on node-A (x86, one core): **~5 MHz** simulated instead of 31.25 MHz, so BLINK blinks
  about 6× slower in the GUI and the CLOCK register advances ~6× slower than on the board. MMIO read round
  trip ~0.2 ms (step mode: ~28 µs from Python, without QEMU).
- `--rtl-time step` (tests, `tools/run_session.py`): the clock runs only while a request is handled plus 16 idle
  cycles; the same request sequence gives the same RTL behaviour every run.

## What "equal to the model" means

`tests/log_diff.py`: ops `rd wr btn msi intx reset`, fields `op bar off size i v`; the value of CLOCK reads
(0x128) is not compared (wall time vs cycles), LED events are not in the log. With `--collapse-poll` a run of the
same read (same register and value) counts once: in e2e the guest polls the status register while it waits for a
click, a timing-dependent number of times. `tests/test_rtl_backend.py` runs
`tests/sessions/s1.jsonl` (239 operations: every register, sub-word writes, RAM, W1C, buttons in MSI/INTx/none,
mode switches with pending events, counters, function reset) on both backends for every level and the `m2`
profile, and also checks the IRQ frames card_vfu would receive and the RTL's own witness log (`rtl-*.jsonl`).

## Differences from the model that are by design

- Buttons pass a 2-FF synchroniser and a debouncer (`DEBOUNCE` = 4 cycles in the simulation build; set it to
  ~65536 = 2 ms for the board). The sim settles them before it answers, so the log does not see them.
- A function reset (CMP RESET) does not reset the button synchroniser: a held button stays held, no new event
  (as in the model).
- The blink phase counts from the last BLINK write, the model's from the start of the process.
