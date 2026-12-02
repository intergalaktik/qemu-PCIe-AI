#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Wait for a button click on the card (the emulator, or a real card with the card_io v1 block) and print it.
  sudo python3 button_event.py                  # INTx interrupt through uio_pci_generic
  sudo python3 button_event.py --mode poll      # no interrupt: poll the BTN_EVENT status register
  sudo python3 button_event.py --count 2 --timeout 60
Map: BAR0 0x10C BTN_EVENT (W1C: [2:0] press, [10:8] release), 0x110 IRQ_MASK, 0x13C IO_ID."""
import argparse, glob, os, select, struct, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bar import Bar, find_bdf  # noqa: E402

BTN_STATE, BTN_EVENT, IRQ_MASK, IO_ID = 0x108, 0x10C, 0x110, 0x13C
BLOCK_ID = 0x494F0001


def show(ev, state, how, t0):
    for i in range(3):
        if ev >> i & 1:
            print(f"EVENT BTN{i + 1} pressed   ({how}, t={time.time() - t0:.3f} s, BTN_STATE={state:#x})", flush=True)
        if ev >> (8 + i) & 1:
            print(f"EVENT BTN{i + 1} released  ({how}, t={time.time() - t0:.3f} s, BTN_STATE={state:#x})", flush=True)


def intx_enable(cfg):
    """Clear Command.INTX_DISABLE (bit 10). uio_pci_generic has no irqcontrol (writing to /dev/uioN gives
    ENOSYS): as the uio howto says, user space re-enables INTx through the config space itself.
    The write is 16-bit at 0x04 (like the kernel's pci_intx): libvfio-user rejects a byte write at 0x05 (EINVAL)."""
    cmd = struct.unpack("<H", os.pread(cfg, 2, 4))[0]
    if cmd & 0x400:
        os.pwrite(cfg, struct.pack("<H", cmd & ~0x400), 4)


def write_sysfs(path, text):
    with open(path, "w") as f:
        f.write(text)


def uio_for(bdf, dev):
    with open(dev + "/vendor") as f:
        vid = f.read().strip()
    with open(dev + "/device") as f:
        did = f.read().strip()
    subprocess.run(["modprobe", "uio_pci_generic"], check=True)
    if not glob.glob(dev + "/uio/uio*"):
        if os.path.exists(dev + "/driver"):
            write_sysfs(dev + "/driver/unbind", bdf)
        try:
            write_sysfs("/sys/bus/pci/drivers/uio_pci_generic/new_id", f"{vid[2:]} {did[2:]}")
        except FileExistsError:
            write_sysfs("/sys/bus/pci/drivers/uio_pci_generic/bind", bdf)
    for _ in range(50):
        u = glob.glob(dev + "/uio/uio*")
        if u:
            return "/dev/" + os.path.basename(u[0])
        time.sleep(0.1)
    sys.exit("uio_pci_generic did not take the card (it needs an INTx pin and INTx Disable in the Command register)")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--bdf")
    p.add_argument("--mode", choices=["irq", "poll"], default="irq")
    p.add_argument("--count", type=int, default=0, help="stop after this many events (0 = forever)")
    p.add_argument("--timeout", type=float, default=0, help="seconds; 0 = no limit")
    a = p.parse_args()
    bdf = a.bdf or find_bdf()
    dev = "/sys/bus/pci/devices/" + bdf
    uio = uio_for(bdf, dev) if a.mode == "irq" else None
    if a.mode == "poll" and not os.path.exists(dev + "/driver"):
        write_sysfs(dev + "/enable", "1")         # with a bound driver (e.g. uio) it is already enabled and the write gives EBUSY
    bar = Bar(bdf)
    if bar.rd(IO_ID) != BLOCK_ID:
        sys.exit(f"IO_ID={bar.rd(IO_ID):#x}: the card has no card_io v1 block (e.g. level led_only) — no buttons")
    bar.wr(BTN_EVENT, 0x707)                       # clear old events
    t0, n = time.time(), 0
    end = t0 + a.timeout if a.timeout else None
    print(f"card {bdf}: waiting for a button ({'INTx ' + uio if uio else 'poll BTN_EVENT'})", flush=True)
    try:
        if uio:
            u = os.open(uio, os.O_RDWR)
            cfg = os.open(dev + "/config", os.O_RDWR)
            bar.wr(IRQ_MASK, 0x707)                # interrupt on press and on release
            while not a.count or n < a.count:
                intx_enable(cfg)                   # uio_pci_generic disables INTx after every interrupt
                left = None if end is None else max(0, end - time.time())
                if not select.select([u], [], [], left)[0]:
                    sys.exit(f"END: timed out without an interrupt ({n} events)")
                cnt = struct.unpack("I", os.read(u, 4))[0]
                ev = bar.rd(BTN_EVENT)
                bar.wr(BTN_EVENT, ev)              # W1C -> INTx goes low
                show(ev, bar.rd(BTN_STATE), f"INTx #{cnt}", t0)
                n += bin(ev & 0x707).count("1")
            bar.wr(IRQ_MASK, 0)
        else:
            while not a.count or n < a.count:
                if end is not None and time.time() > end:
                    sys.exit(f"END: timed out ({n} events)")
                ev = bar.rd(BTN_EVENT)
                if ev:
                    bar.wr(BTN_EVENT, ev)
                    show(ev, bar.rd(BTN_STATE), "status register", t0)
                    n += bin(ev & 0x707).count("1")
                time.sleep(0.01)
    finally:
        bar.close()
    print(f"END: {n} events", flush=True)


if __name__ == "__main__":
    main()
