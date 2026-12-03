#!/bin/bash
# SPDX-License-Identifier: BSD-3-Clause
# Demo inside the QEMU guest: lspci -> blink.py and the LED chaser -> wait for a button click (INTx),
# then once more through the status register. e2e_qemu.sh looks for the "EMU:" markers at the start
# of a line on the serial console. By hand: sudo bash /opt/emu/guest_demo.sh
cd /opt/emu || exit 1
T=${EMU_TIMEOUT:-300}
# Started by cloud-init at the end of boot, at the same time as the serial getty: let getty print its
# "login:" prompt first, otherwise our first line lands behind the prompt and is no longer at a line start.
for _ in $(seq 30); do
    systemctl list-units --state=active --no-legend 'serial-getty@*' 2>/dev/null | grep -q . && break
    sleep 1
done
sleep 2
mark() { printf '\nEMU: %s\n' "$*"; }        # a marker always starts on a fresh line
mark "GUEST $(uname -srm)"
mark "LSPCI_BEGIN"
lspci -nn -d cc00: ; lspci -nn -d 1397:
lspci -vv -d cc00: 2>/dev/null | sed -n '1,40p'; lspci -vv -d 1397: 2>/dev/null | sed -n '1,40p'
mark LSPCI_END
python3 blink.py --hz 5 --count 5 --verify && mark BLINK_OK
python3 led_chaser.py
mark WAIT_BUTTON_IRQ
python3 button_event.py --mode irq --count 2 --timeout "$T" && mark BUTTON_IRQ_OK
mark WAIT_BUTTON_POLL
python3 button_event.py --mode poll --count 2 --timeout "$T" && mark BUTTON_POLL_OK
grep -i uio /proc/interrupts
mark DEMO_END
