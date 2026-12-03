#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Blink LED0 of the card by writing to BAR0 over PCIe (works on the real card and in the emulator).
Run as root:  sudo python3 blink.py --hz 2 --count 20 [--verify]

blink() only sees an object with read32/write32 plus injected clock() and sleep(), so tests drive it with a
fake BAR and a fake clock (tests/test_blink.py, docs/how-to-unit-test-a-blinker.md); main() connects it to
the real BAR0 through bar.Bar. Edges are scheduled on a fixed grid (t0 + k * half period), so slow MMIO
writes do not stretch the period, and the LED is always written off last (Ctrl+C, a failing write)."""
import argparse, math, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bar import Bar, find_bdf  # noqa: E402

LED_REG = 0x100                                   # BAR0 offset the firmware watches (bit 0 = LED)
LED_ON, LED_OFF = 1, 0
MIN_HZ, MAX_HZ = 0.001, 1000.0                    # 1000 s period .. 0.5 ms half period


class ReadBackError(RuntimeError):
    pass


def check_args(hz, count):
    """ValueError unless MIN_HZ <= hz <= MAX_HZ (a real number) and count is an int >= 0 (0 = forever)."""
    if isinstance(hz, bool) or not isinstance(hz, (int, float)) or not (MIN_HZ <= hz <= MAX_HZ):
        raise ValueError(f"hz must be a number from {MIN_HZ:g} to {MAX_HZ:g}, not {hz!r}")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError(f"count must be an integer >= 0 (0 = forever), not {count!r}")


def _put(bar, v, verify):
    bar.write32(LED_REG, v)
    if verify:
        got = bar.read32(LED_REG)
        if got & 1 != v:
            raise ReadBackError(f"LED register {LED_REG:#x}: wrote {v}, read back {got:#x}")


def blink(bar, hz=1.0, count=0, clock=time.monotonic, sleep=time.sleep, verify=False):
    """Write LED_ON, wait half a period, LED_OFF, wait half a period — `count` times (0 = until interrupted),
    then LED_OFF once more. verify: read the register back after every write (bit 0 must match).
    Returns the number of full periods. LED_OFF is the last write whatever ends the loop."""
    check_args(hz, count)
    half = 0.5 / hz
    t0, edge, n = clock(), 0, 0
    try:
        while count == 0 or n < count:
            for v in (LED_ON, LED_OFF):
                _put(bar, v, verify)
                edge += 1
                delay = t0 + edge * half - clock()
                if delay > 0:
                    sleep(delay)
            n += 1
    finally:
        bar.write32(LED_REG, LED_OFF)
    if verify and bar.read32(LED_REG) & 1 != LED_OFF:
        raise ReadBackError(f"LED register {LED_REG:#x}: LED still on after the final write")
    return n


def _hz(s):
    try:
        v = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {s!r}")
    if not (MIN_HZ <= v <= MAX_HZ):                      # also rejects nan and inf
        raise argparse.ArgumentTypeError(f"must be from {MIN_HZ:g} to {MAX_HZ:g}")
    return v


def _count(s):
    try:
        v = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {s!r}")
    if v < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return v


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="blink.py", description="Blink LED0 through BAR0 register 0x100.")
    p.add_argument("--bdf", help="PCI address, e.g. 0000:01:00.0 (default: first card found)")
    p.add_argument("--hz", type=_hz, default=1.0, help=f"blink frequency, {MIN_HZ:g}..{MAX_HZ:g} (default 1)")
    p.add_argument("--count", type=_count, default=0, help="number of blinks, 0 = forever")
    p.add_argument("--verify", action="store_true", help="read the LED register back after every write")
    return p.parse_args(argv)


def open_card(bdf):
    dev = "/sys/bus/pci/devices/" + bdf
    if not os.path.exists(dev + "/driver"):
        with open(dev + "/enable", "w") as f:        # Memory Space Enable in the Command register
            f.write("1")
    return Bar(bdf)


def main(argv=None, open_bar=open_card, clock=time.monotonic, sleep=time.sleep):
    """Exit code 0, 1 = read-back mismatch, 2 = bad arguments (argparse), 130 = Ctrl+C."""
    a = parse_args(argv)
    bar = open_bar(a.bdf or find_bdf())
    try:
        blink(bar, a.hz, a.count, clock, sleep, a.verify)
    except KeyboardInterrupt:
        return 130
    except ReadBackError as e:
        print(f"blink.py: {e}", file=sys.stderr)
        return 1
    finally:
        bar.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
