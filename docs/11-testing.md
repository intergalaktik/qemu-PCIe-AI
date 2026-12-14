# 11. Tests

## `make test` — fast, no QEMU, suitable for CI

```sh
make test
```

runs

- `make check`: every profile and map validates, `docs/REGISTER_MAP.md` is up to date, shell scripts parse;
- the unit tests in `tests/` (Python standard library only):
  - `test_card_desc.py` — profile validation, the reference register model (LEDs, blink, buttons, W1C,
    INTx/MSI, counters, levels);
  - `test_card.py` — the real `card.py` process with a test CMP client in place of `card_vfu`: CMP, HTTP API,
    WebSocket GUI channel, log, profile switch, and the security checks (Origin/Host, path traversal,
    input validation, body limit, socket permissions, security headers);
  - `test_e2e_verdict.py` — the verdict of `e2e_qemu.sh` without QEMU (`E2E_EMU` points it at a stub that replays
    recorded serial consoles). It checks that long consoles still pass and that echoed or incomplete markers,
    missing results, emulator failures and stale or mismatched logs cause exit 1.
  - `test_blink.py` — `guest/blink.py` with a fake BAR and a fake clock (exact write sequence, spacing, count,
    limits, invalid arguments, Ctrl+C leaves the LED off, read-back), then the same function against the
    register model on every profile/level and against the running `card.py` — see
    [How to unit-test a blinker](how-to-unit-test-a-blinker.md);
  - `test_guest_bar.py` — `guest/bar.py` reads/writes exactly one 32-bit word, and no guest script touches
    BAR0 except through it (the arm64 KVM `SIGBUS` rule);
  - `test_deb_deps.py` — `deps.sh` resolves the libraries QEMU needs that the system lacks (e.g. `libslirp0`
    on a minimal arm64 Debian);
  - `test_board_from_kicad.py` — KiCad → image mapping and the shipped sprites (needs Pillow, skipped without);
  - `test_gui_browser.py` — the GUI in headless Chromium: LED images follow the register, a mouse click on
    the board becomes `BTN_EVENT`, the profile switch, the live log, no console errors under the CSP
    (needs Playwright, skipped without).

`make test` also runs `tools/mutate_blink.py`: 14 deliberately broken copies of `blink.py` (wrong order,
half period, count, no final off, …) — each one must make `test_blink.py` fail.

![make test](images/term_host_make_test.png)

To run the browser test:

```sh
python3 -m pip install pillow playwright
python3 -m playwright install chromium        # add --with-deps on a fresh machine
make test
```

[GitHub Actions](../.github/workflows/test.yml) runs `make test` and two independent Blink jobs
on pull requests, pushes to `main` and manual runs. Both QEMU jobs run the bundled script using TCG.
A failure on one profile leaves the other running so both results remain available.

### Blink in QEMU

On a [Linux host](01-install-linux.md) with the build tools installed, prepare the dependencies once
and choose a profile. Each invocation boots a fresh Debian guest with no network interface.

```sh
make deps
make blink PROFILE=pcie
make blink PROFILE=m2    # also the default for make blink
```

| Profile | Board | Model level | Expected LED vector for five cycles | Final vector |
|---|---|---|---|---|
| `pcie` | ulx5-PCIe-1x | `target` | `0x01 → 0x00` (LED0) | `0x00` |
| `m2` | ULX5M-M2 v002 | `led_only` | `0x03 → 0x01` (LED1, LED0 shows link) | `0x01` |

Both cases use the Python model. The M.2 Blink test explicitly selects `led_only`. An interactive
`./emu.sh --profile m2` defaults to `target`. See [the register map](REGISTER_MAP.md) for the differences.

To check a Blink script from another checkout, pass its path on the make command line:

```sh
make blink PROFILE=pcie SCRIPT="/absolute/path/to/blink.py"
make blink PROFILE=m2 SCRIPT="/absolute/path/to/blink.py"
```

Relative paths are resolved in the simulator root. Without `SCRIPT=`, the input is
[guest/blink.py](../guest/blink.py). An explicitly empty, missing or unreadable input fails the check.
The runner copies only the selected script into a private directory. The guest runs it as
`/opt/emu/blink.py --hz 5 --count 5 --verify` with Python 3 and the simulator's
[bar.py](../guest/bar.py). No other files from the external directory are installed.
The guest reports both SHA-256 digests before execution. The host compares them with the selected
files, checks for a single success marker and requires a clean emulator exit. This detects accidental
file substitution. It is not a security guarantee against hostile guest code.

The card trace must show the expected profile, level and exactly eleven 32-bit write/read pairs
at BAR0 + `0x100`. Each read samples the resolved LED vector. The last write repeats OFF.
The first and last writes must be 0.9–3.0 seconds apart on the host. The unit tests check each
deadline with a fake clock. Hardware timing needs a pin measurement.

### Backend selection and the comparison table (`tests/test_backends.py`)

`--backend` accepts `model`, `card_io` (alias `rtl`), `chili` and `eerie` in `emu.sh` and `e2e_qemu.sh`; anything
else exits with code 2 before a guest starts. The test also runs `tools/compare_backends.py` on recorded result
directories and checks the table (PASS / FAIL / N/A per cell) and that it is the same on a second run.

### The eerie RTL backend (`tests/test_eerie_rtl.py`)

With `rtl/eerie/run/Vtb` built, the pci_eerie W8 core runs behind the BFM's RC over CMP v2 (about 2 s): IDs and
BAR from the RTL, the BAR0 application's registers and mirrors, and the two protocol findings of its simulation
(no Completion for a 2-DW read; the PCI Express capability missing from the capability list), with the checker's
rule names. Skipped when the binary is not built.

### RTL backend (`tests/test_rtl_backend.py`, `tools/mutate_card_io.py`)

With Verilator installed, `make test` also runs the scripted session `tests/sessions/s1.jsonl` through `card.py`
on the Python model and on the generated `card_io.sv` under Verilator, for every level, and requires
`tests/log_diff.py` to find no difference; `tools/mutate_card_io.py` then builds 4 broken copies of `card_io.sv`
(W1C as RW, MSI for every bit, a counter that skips writes, byte enables ignored) and requires each to change the
log. An absent Verilator skips these tests. A build failure with Verilator present fails the run. `make check` fails if `card_io.sv` is not what the map generates.

## `make e2e` — the whole chain with a QEMU guest

```sh
./deps.sh
make e2e                                     # or: ./e2e_qemu.sh OUT --profile m2 [--variant eerie]
```

`e2e_qemu.sh` starts `emu.sh --demo`; the guest runs `guest_demo.sh` on the serial console, the script clicks
the buttons through the GUI's WebSocket and checks the console and the JSONL log: `lspci` shows the card,
`curl` from the guest to the host GUI at `10.0.2.2` fails (the guest network is isolated; with `EMU_NET=user`
the same request must succeed instead, which proves the probe works), `blink.py --verify` and the LED chaser write the LED register (the log must hold blink.py's exact `1,0 ×5, 0`
sequence spanning 0.9–3.0 s), BTN2 arrives in the guest as INTx and BTN3 through the
status register. For each button the guest must signal readiness, the GUI client must send the click
successfully and the guest must report the event. The demo takes 3–10 minutes under TCG.

All backends must report `cfg`, `pio`, `burst`, `rdlat` and `rd64`, emit `EMU: BT_OK` and `EMU: DEMO_END`,
and exit cleanly. An explicit `BT_FAIL` or any failed check fails the run. Only `model` and `card_io` can
report `rd64` as `N/A`. The PCI ID reported by `cfg` and the one shown by `lspci` must both match the
selected device.

Use a separate output directory for each concurrent run. Reusing an output directory moves the previous
`log/` to `previous.XXXXXXXX/log/` with a unique suffix. The runner must be able to create a fresh
`e2e_result.txt` and write the `backend` label before launch. A report read or write error fails the run.

- For `model` and `card_io`, the card's single start record must identify `model` and `rtl`, respectively,
  with the requested board profile and level. The selected variant determines the PCI ID.
- For `chili` and `eerie`, the RTL trace must begin with the device ID requested by `emu.sh`
  (`1397:cc00` and `1397:4d32`, respectively) and end with zero errors. The simulator log must contain
  exactly one result for the selected core, with the complete status `PASS, 0 errors`. A failed
  checker rule fails the run even when the summary reports zero violations.
- The full `chili` demo requires the same nonzero BAR2 size in the RTL start record and the guest
  configuration, plus a passing burst check. The guest must report exactly one `rc=0` result for each
  of `ep-link-test -c` (`EPLT_C`) and `litepcie_util info` (`LP_INFO`). Both `CHILI_PIO_OK`
  and `CHILI_MSI_OK` must appear without a failure marker. The DMA command must exit with status zero,
  check data after warm-up, report zero errors and deliver interrupts. The RTL trace must show
  a DMA write and at least one successful DMA read. A rejected read (`ur=1`) does not count.
- Each ep-link-test command, LitePCIe command and named Chili `TEST` runs once. Repeated results
  fail the run. RTL command results must end with the complete status. A `TEST` line can append details after
  a space following `PASS`. A partial status such as `PASS_INVALID` fails the check.

![e2e_qemu.sh result](images/term_host_e2e.png)

## Documentation screenshots

```sh
python3 -m pip install playwright pyte && python3 -m playwright install chromium
make screenshots
```

`tools/capture_docs.py` starts the emulator, logs in to the guest, types the commands from these pages, holds
the board buttons with the mouse in Chromium and saves the images in `docs/images/`.
