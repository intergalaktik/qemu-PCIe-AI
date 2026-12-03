# Architecture

```
┌──────────── QEMU guest (Linux) ────────────┐
│ lspci · blink.py · button_event.py · driver │
└──────────────────────┬──────────────────────┘
                       │ PCIe config space, BAR0 MMIO, INTx / MSI
              QEMU  -device vfio-user-pci
                       │ vfio-user (unix socket card.sock)
┌──────────────────────┴──────────────────────┐
│ card_vfu (C, libvfio-user)                  │  config space from the profile,
│                                             │  BAR0 accesses -> CMP, IRQ frames -> vfu_irq_trigger
└──────────────────────┬──────────────────────┘
                       │ CMP, 24-byte frames (unix socket cmp.sock)
┌──────────────────────┴──────────────────────┐
│ card.py                                     │  Model (card_desc.py) from profile + register map,
│                                             │  JSONL log, HTTP + WebSocket server
└──────────────────────┬──────────────────────┘
                       │ WebSocket /ws (127.0.0.1:8765)
                    browser: gui/index.html, app.js
```

## Why vfio-user

QEMU 10.1 added a **vfio-user client** (`-device vfio-user-pci`): QEMU presents a PCI device to the guest and
forwards config-space and BAR accesses over a unix socket to an external process. The device model therefore
lives outside QEMU, needs no QEMU patches or rebuilds, and no root. libvfio-user (Nutanix) implements the
server side; `card_vfu` is a thin server that only:

- builds the config space from command-line arguments that `card.py` takes from the profile
  (IDs, class, revision, BAR0 size, INTx pin, PM + optional MSI + PCI Express v2 capabilities, link speed/width);
- forwards every BAR0 access to `card.py` as CMP frames and waits for read responses;
- turns IRQ frames from the model into `vfu_irq_trigger()` calls, implementing INTx as a level
  (`Status.IS`, `Command.INTX_DISABLE`, auto-mask after trigger, unmask on EOI) and MSI as one message per frame.

All the behaviour of the card is in Python (`card_desc.Model`), driven by JSON, so a new card needs no C.

## CMP — card/model protocol

Every frame is 24 bytes, little-endian: `type(1) bar(1) size(1) flags(1) seq(4) addr(8) data(8)`.

| type | direction | meaning |
|---|---|---|
| `0x30` HELLO | vfu → card → vfu | `addr` = protocol version (1), `data` = `vendor<<16 \| device`; the card closes the connection if the ID does not match its profile |
| `0x01` RD | vfu → card | read `size` bytes at `addr`; `seq` identifies the request |
| `0x81` RD_RESP | card → vfu | `data` = value, same `seq` |
| `0x02` WR | vfu → card | write `data` (`size` bytes) at `addr` |
| `0x11` IRQ_MODE | vfu → card | `data` = 0 none, 1 INTx, 2 MSI (what the guest enabled in config space) |
| `0x10` IRQ | card → vfu | `addr` = 0 MSI, 1 INTx assert, 2 INTx deassert |
| `0x20` RESET | vfu → card | device reset (FLR, lost connection, …) |

`cmproto.py` has the encoder/decoder and a synchronous client that behaves like `card_vfu`; the tests and
`--no-qemu` use it in place of QEMU.

## The model

`card_desc.load()` reads a profile, merges a variant, loads the register maps and validates everything
(IDs, BAR sizes, block bounds, overlapping registers and fields, groups vs pins, image size, levels).
`card_desc.Model` then executes the map:

- `read`/`write` with byte enables and 1/2/4/8-byte accesses; offsets outside any block are RAM or zero
  (`bar0_rest`); inactive registers of a level behave as RAM;
- `set_button` latches press/release events and counts presses;
- `refresh()` recomputes the LED vector (including the BLINK register, driven by a 31.25 MHz cycle clock)
  and the interrupt state, and reports changes through `on_event` — `card.py` turns them into GUI messages
  and CMP IRQ frames;
- levels (`target`, `led_only`, `led_blink`) reproduce how much of the map a given bitstream implements.

`docs/REGISTER_MAP.md` is generated from the same JSON (`make docs`) and a test checks that it is current.

## Profile switch

The PCI ID cannot change under a running guest, so switching the profile is a restart: `card.py` writes the
new profile to `profile.request` in the run directory and exits with code 3; `emu.sh` stops QEMU and starts
the card and QEMU again with the new profile. The browser reconnects automatically.

## The guest

`emu.sh` boots the Debian 13 generic cloud image with `snapshot=on` and configures it with cloud-init:
the NoCloud seed is a read-only FAT disk labelled `cidata` that QEMU's `vvfat` driver builds from a
directory in the private run directory (no ISO tools, no root, no network service). It sets the root
password and writes the examples from `guest/` to `/opt/emu`; nothing is installed (`pciutils` is part of the
image). The guest's NIC uses QEMU user networking with `restrict=on` (`EMU_NET`), so it cannot open
connections to the host or the internet.
