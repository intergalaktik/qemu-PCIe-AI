#!/bin/bash
# SPDX-License-Identifier: BSD-3-Clause
# Demo inside the QEMU guest: lspci -> blink.py and the LED chaser -> wait for a button click (INTx),
# then once more through the status register. e2e_qemu.sh looks for the "EMU:" markers at the start
# of a line on the serial console. By hand: sudo bash /opt/emu/guest_demo.sh
cd /opt/emu || exit 1
T=${EMU_TIMEOUT:-300}
echo "EMU: GUEST $(uname -srm)"
echo "EMU: LSPCI_BEGIN"
lspci -nn -d cc00: ; lspci -nn -d 1397:
lspci -vv -d cc00: 2>/dev/null | sed -n '1,40p'; lspci -vv -d 1397: 2>/dev/null | sed -n '1,40p'
echo "EMU: LSPCI_END"
python3 blink.py --hz 5 --count 5 && echo "EMU: BLINK_OK"
python3 led_chaser.py
echo "EMU: WAIT_BUTTON_IRQ"
python3 button_event.py --mode irq --count 2 --timeout "$T" && echo "EMU: BUTTON_IRQ_OK"
echo "EMU: WAIT_BUTTON_POLL"
python3 button_event.py --mode poll --count 2 --timeout "$T" && echo "EMU: BUTTON_POLL_OK"
grep -i uio /proc/interrupts
echo "EMU: DEMO_END"
