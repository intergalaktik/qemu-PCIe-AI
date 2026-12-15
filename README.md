# qemu-PCIe-AI — PCIe card emulator

Emulates a GateMate FPGA PCIe card — the **ulx5-PCIe-1x** card or the **ULX5M-M2** M.2 module — as a
real PCIe device inside a QEMU Linux guest. Software in the guest (`lspci`, a sysfs `mmap` script, your own
driver) talks to the emulated card exactly as it would to the hardware. A browser shows the board: the 8
LEDs follow the LED register, and clicking a board button raises an event in the guest (INTx interrupt
or status register).

![GUI with the PCIe card: LEDs set to 0xA5 by the guest](docs/images/gui_pcie_led_a5.png)

```
QEMU guest ──vfio-user──► card_vfu (C, libvfio-user) ──CMP──► card.py (model, log, GUI) ──WebSocket──► browser
```

- **No root** on the host: `deps.sh` unpacks QEMU from Debian packages and builds libvfio-user locally.
- **Two boards:** PCIe x1 card and M.2 module, switchable from the GUI.
- **Same register map as the target RTL** (`maps/card_io_v1.json`, [docs/REGISTER_MAP.md](docs/REGISTER_MAP.md)).
- **Everything is logged** as JSON lines: every register access, click and interrupt.
- **Safe by default:** the GUI listens on `127.0.0.1` only, and the guest cannot reach your machine or the
  internet (no network needed: the guest image already has `lspci`) — see [SECURITY.md](SECURITY.md).

## Quick start (Debian 13 / Ubuntu, x86_64 or arm64)

```sh
sudo apt install git curl gpgv xz-utils python3 python3-venv build-essential pkg-config debian-archive-keyring
git clone https://github.com/intergalaktik/qemu-PCIe-AI.git && cd qemu-PCIe-AI
./deps.sh                 # QEMU 11 (trixie-backports), libvfio-user, card_vfu, Debian 13 guest image -> .deps/
./emu.sh --profile pcie   # or: --profile m2
```

Open **http://127.0.0.1:8765/** in a browser. Log in on the guest console in the terminal as `root`
with the password `emu.sh` printed at start, then:

```sh
lspci -nn -d cc00:                       # 01:00.0 Unassigned class [ff00]: Device [cc00:cc00]
cd /opt/emu
python3 blink.py --hz 2 --count 10       # LED0 blinks in the GUI
python3 led_chaser.py                    # pattern over all 8 LEDs
python3 button_event.py                  # click BTN1..3 in the GUI -> INTx interrupt in the guest
python3 button_event.py --mode poll      # the same through the status register
```

`Ctrl-a x` quits QEMU. `./emu.sh --demo` runs all of that by itself.

## Documentation

| Step | Page |
|---|---|
| Install on Linux (x86_64) | [docs/01-install-linux.md](docs/01-install-linux.md) |
| Install on Raspberry Pi 5 / CM5 (arm64) | [docs/02-install-raspberry-pi.md](docs/02-install-raspberry-pi.md) |
| Install on Windows 11 (WSL2) | [docs/03-install-windows-wsl2.md](docs/03-install-windows-wsl2.md) |
| Install on macOS (Lima) | [docs/04-install-macos-lima.md](docs/04-install-macos-lima.md) |
| Start the emulator and log in to the guest | [docs/05-running.md](docs/05-running.md) |
| The GUI: PCIe card and M.2 module | [docs/06-gui.md](docs/06-gui.md) |
| LEDs from the guest | [docs/07-leds.md](docs/07-leds.md) |
| Button click → event in the guest | [docs/08-buttons.md](docs/08-buttons.md) |
| The log | [docs/09-log.md](docs/09-log.md) |
| Adding a new card | [docs/10-new-card.md](docs/10-new-card.md) |
| Tests (`make test`, `make blink` for PCIe and M.2 in QEMU, full end-to-end demo) | [docs/11-testing.md](docs/11-testing.md) |
| How to unit-test a blinker (test pyramid, fake BAR, mutation check) | [docs/how-to-unit-test-a-blinker.md](docs/how-to-unit-test-a-blinker.md) |
| Architecture and the CMP protocol | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Register map (generated) | [docs/REGISTER_MAP.md](docs/REGISTER_MAP.md) |
| Phase 2 plan: the card's own RTL (Verilator) behind the emulator | [docs/ADR-EMU-0002-rtl-backend.md](docs/ADR-EMU-0002-rtl-backend.md) |
| Phase 2 step 2: the openCologne-PCIE core itself as the card (`--backend chili`: DMA, MSI) | [rtl/chili/README.md](rtl/chili/README.md) |
| The pci_eerie W8 core (ULX5M-M2 bitstream) as the card (`--backend eerie`), and what its simulation finds | [rtl/eerie/README.md](rtl/eerie/README.md) |
| Choosing a backend and comparing them (`--backend model\|card_io\|chili\|eerie`, `tools/compare_backends.py`) | [docs/12-backends.md](docs/12-backends.md) |

Every screenshot in `docs/images/` was taken from the running emulator by
[`tools/capture_docs.py`](tools/capture_docs.py) (`make screenshots`).

## Repository layout

| Path | Role |
|---|---|
| `emu.sh` | starts card + QEMU (cloud-init from a read-only seed disk, no root, isolated guest network); `--demo`, `--blink-only`, `--no-qemu` |
| `card.py` | the card process: model + CMP server + HTTP/WebSocket GUI + JSONL log |
| `card_desc.py` | profile/map loader and validator, reference register model, register map generator |
| `cmproto.py` | CMP frames (card ↔ model protocol) and a synchronous test client |
| `vfu/card_vfu.c`, `vfu/build.sh` | vfio-user server (libvfio-user): config space from the profile, BAR0 → CMP, INTx/MSI; `--cmp-v2`: IDs/BARs from the RTL, BAR2, the card's DMA into guest RAM |
| `rtl/card_io/` | step 1: the generated `card_io.sv` under Verilator (`--backend card_io`, alias `rtl`) |
| `rtl/chili/` | step 2 (GPL-3.0+): the openCologne-PCIE core under Verilator behind the BFM's RC (`--backend chili`) |
| `rtl/eerie/` | (GPL-3.0+) the pci_eerie W8 core under Verilator behind the same RC and RC program (`--backend eerie`) |
| `tools/run_backend.py`, `tools/compare_backends.py` | an RTL backend's tests in simulated time without QEMU; one table backend × test |
| `gui/` | browser GUI (plain HTML/JS/CSS, no build step) |
| `guest/` | examples copied into the guest (`/opt/emu`) |
| `profiles/<board>/` | board profile (IDs, BAR, interrupts, pins), board image and LED/button sprites |
| `maps/` | register maps |
| `gui_click.py` | click a button / print the state without a browser |
| `deps.sh`, `tools/deb_deps.py` | dependencies without root |
| `e2e_qemu.sh`, `tests/` | tests (unit, browser, full QEMU chain) |
| `tools/board_from_kicad.py` | board image and LED/button coordinates from KiCad |
| `tools/capture_docs.py` | regenerates the documentation screenshots |

## Limitations

- **MSI** is offered (capability, 1 vector) and raised by the model, but the model's guest examples use INTx
  (`uio_pci_generic`). With `--backend chili` the core's own MSI reaches the guest kernel (LitePCIe's `litepcie.ko`).
- **DMA / bus mastering**: only with `--backend chili` (the core's LitePCIe DMA reads and writes guest RAM); the
  Python model, `--backend card_io` and `--backend eerie` (the `gatemate-w8` core has none) do no DMA.
- **eerie**: as on the board, no MSI and no INTx (`MSI_CAP_ON("FALSE")`); `EMU_EERIE_MSI=1` is a simulation-only
  build with the MSI capability on (rtl/eerie/README.md).
- The vfio-user client in QEMU exists only on **Linux hosts** (QEMU ≥ 10.1.1). Windows and macOS run the
  emulator inside a Linux VM (WSL2, Lima); the browser can be on the host.

## License

BSD 3-Clause, see [LICENSE](LICENSE), except `rtl/chili/Makefile` and `rtl/chili/a7rc_emu/VUserMain2.cpp`
(GPL-3.0-or-later, [rtl/chili/COPYING](rtl/chili/COPYING): they link the GPL-3.0+ pcieVHost RC model). The BSD
license covers everything else in this repository: the code, the
documentation, and the board artwork (`profiles/*/` images rendered from the KiCad designs of the
ulx5-PCIe-1x card and the ULX5M-M2 module) together with the screenshots in `docs/images/`.
Third-party components (downloaded by `deps.sh` or built from the user's checkout, not included): [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
