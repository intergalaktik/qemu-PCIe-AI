#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Walk a pattern over all 8 LEDs (BAR0 0x100) and print the block ID. Run as root."""
import argparse, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bar import Bar, find_bdf  # noqa: E402

LED, IO_ID = 0x100, 0x13C
PATTERN = (0x01, 0x03, 0x07, 0x0F, 0x1F, 0x3F, 0x7F, 0xFF, 0xA5, 0x5A, 0x00)

p = argparse.ArgumentParser()
p.add_argument("--bdf")
p.add_argument("--step", type=float, default=0.15, help="seconds per pattern step")
p.add_argument("--final", type=lambda s: int(s, 0), default=0xA5, help="value left on the LEDs at the end")
a = p.parse_args()
bar = Bar(a.bdf or find_bdf())
try:
    for v in PATTERN:
        bar.wr(LED, v)
        time.sleep(a.step)
    print("EMU: LED_CHASER_OK IO_ID=%#x" % bar.rd(IO_ID), flush=True)
    bar.wr(LED, a.final)
finally:
    bar.close()
