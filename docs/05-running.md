# 5. Start the emulator and log in to the guest

```sh
./emu.sh --profile pcie          # the ulx5-PCIe-1x card
./emu.sh --profile m2            # the ULX5M-M2 module
```

![emu.sh start](images/term_host_emu_start.png)

`emu.sh` starts three things:

1. **`card.py`** — the model of the card, the GUI server and the log;
2. **`card_vfu`** — the vfio-user server, started by `card.py`, which QEMU connects to;
3. **QEMU** with the Debian 13 guest. The serial console of the guest is your terminal.

The first lines show the GUI address, the log file and the **guest root password** (random for every run;
set your own with `EMU_GUEST_PASSWORD=...`).

On the first boot cloud-init inside the guest copies the examples from `guest/` to `/opt/emu`; it prints
`EMU: READY` on the console when it is done. Nothing is downloaded: `lspci`, `python3` and `curl` are
already in the Debian image, so the guest needs no network (by default it cannot reach your machine or the
internet — see `EMU_NET` below). Then log in as `root`:

![lspci in the guest](images/term_pcie_lspci.png)

`lspci` shows the emulated card as a real PCIe endpoint behind a PCIe root port: vendor/device ID, class,
BAR0 (4 KiB), the INTx pin and the PM, MSI and PCI Express capabilities, all taken from the board profile.
With `--profile m2` the guest sees the M.2 module the same way:

![lspci in the guest, M.2 module](images/term_m2_lspci.png)

## Options

| Option | Meaning |
|---|---|
| `--profile pcie\|m2` | which board (can also be switched in the GUI) |
| `--variant eerie` | M.2 module with the IDs of the pci_eerie core (`1397:4D32`) |
| `--backend model\|card_io\|chili\|eerie` | `model` (default) = the Python model; `card_io` (alias `rtl`) = the generated `rtl/card_io/card_io.sv` under Verilator answers the guest ([rtl/card_io/README.md](../rtl/card_io/README.md)), with `--rtl-time real\|step`; `chili` = the openCologne-PCIE core's RTL ([rtl/chili/README.md](../rtl/chili/README.md)); `eerie` = the pci_eerie W8 core of the ULX5M-M2 bitstream ([rtl/eerie/README.md](../rtl/eerie/README.md)). Any other name stops with an error. Comparing them: [12-backends.md](12-backends.md) |
| `--level target\|led_only\|led_blink` | `target` (default) = the full `card_io` block; `led_only` / `led_blink` = only what an older bitstream does (LED1 = bit 0, LED0 = link, no buttons, no interrupt) |
| `--gui HOST:PORT` | GUI address, default `127.0.0.1:8765` (see [SECURITY.md](../SECURITY.md) before using `0.0.0.0`) |
| `--gui-host NAME` | name or address you open in the browser when the GUI listens on `0.0.0.0` (required there; repeatable) |
| `--image FILE.qcow2` | another guest image |
| `--demo` | the guest runs `guest_demo.sh` by itself and powers off |
| `--blink-only` | run five cycles at 5 Hz in the guest and power off. Use [`make blink`](11-testing.md#blink-in-qemu) for the automated verdict |
| `--no-qemu` | only the model and the GUI (for GUI work; a test client can play the guest) |

| Environment | Meaning |
|---|---|
| `EMU_ACCEL=kvm\|tcg` | force KVM or TCG |
| `EMU_MEM`, `EMU_SMP` | guest memory (default `1G`) and CPUs (default `4`) |
| `EMU_DEPS` | where `deps.sh` put QEMU and the image (default `.deps`) |
| `EMU_RUN`, `EMU_LOG` | socket directory (default: a new private one) and log directory (default `logs/`) |
| `EMU_GUEST_PASSWORD` | guest root password (default: random; only `A-Z a-z 0-9 . _ -`) |
| `EMU_NET=restrict\|none\|user` | guest network. `restrict` (default): a NIC that reaches neither your machine nor the internet; `none`: no NIC; `user`: internet **and every service on your machine's `127.0.0.1`** (as `10.0.2.2`) — prints a warning, see [SECURITY.md](../SECURITY.md) |
| `QEMU`, `QEMU_L`, `EMU_EFI` | your own QEMU binary, firmware directory, arm64 UEFI file |

## Stopping

`Ctrl-a x` quits QEMU; `emu.sh` then stops `card.py` and `card_vfu`. `Ctrl-C` or `kill` on `emu.sh` stops
everything as well. The guest disk is used with `snapshot=on`: nothing the guest writes is kept, every start
is a fresh guest.

## Without QEMU

```sh
./emu.sh --no-qemu
python3 -c 'import cmproto; c = cmproto.Client("RUN/cmp.sock", 0xCC00CC00); c.write(0x100, 0xA5)'
python3 gui_click.py --port 8765 --btn 2
```

`RUN` is the socket directory printed by `card.py` (`CMP …/cmp.sock`). The client speaks the same
protocol as `card_vfu` ([ARCHITECTURE.md](ARCHITECTURE.md)).

Next: [the GUI](06-gui.md).
