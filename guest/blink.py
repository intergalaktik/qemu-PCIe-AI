#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Blink LED0 of the card by writing to BAR0 over PCIe (works on the real card and in the emulator).
Run as root:  sudo python3 blink.py --hz 2 --count 20"""
import argparse, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bar import Bar, find_bdf  # noqa: E402

LED_REG = 0x100                                   # BAR0 offset the firmware watches (bit 0 = LED)

p = argparse.ArgumentParser()
p.add_argument("--bdf", help="PCI address, e.g. 0000:01:00.0 (default: first card found)")
p.add_argument("--hz", type=float, default=1.0)
p.add_argument("--count", type=int, default=0, help="0 = forever")
a = p.parse_args()
bdf = a.bdf or find_bdf()
dev = "/sys/bus/pci/devices/" + bdf
if not os.path.exists(dev + "/driver"):
    with open(dev + "/enable", "w") as f:        # Memory Space Enable in the Command register
        f.write("1")
bar = Bar(bdf)
try:
    n, half = 0, 0.5 / a.hz
    while a.count == 0 or n < a.count:
        bar.wr(LED_REG, 1); time.sleep(half); bar.wr(LED_REG, 0); time.sleep(half); n += 1
finally:
    bar.wr(LED_REG, 0); bar.close()
