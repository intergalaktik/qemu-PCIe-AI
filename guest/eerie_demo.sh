#!/bin/bash
# SPDX-License-Identifier: BSD-3-Clause
# Demo of the eerie RTL backend inside the QEMU guest (emu.sh --backend eerie --demo): the card is the pci_eerie W8
# endpoint's own RTL (ULX5M-M2 bitstream options) under Verilator. The same test set as chili_demo.sh where the
# core has the feature: lspci -> the lab's ep-link-test (BAR0; BAR2 does not exist in this core) ->
# backend_test.py (cfg, PIO, burst, read latency, 8-byte read) -> interrupt and DMA: not in this core (N/A).
# e2e_qemu.sh --backend eerie looks for the "EMU:" markers.
cd /opt/emu || exit 1
for _ in $(seq 120); do                     # let the serial getty print its prompt first (see guest_demo.sh)
    u=$(systemctl list-units --state=active --no-legend --plain 'serial-getty@*' 2>/dev/null | awk '{print $1; exit}')
    p=$([ -n "$u" ] && systemctl show -p MainPID --value "$u")
    W=$( [ "${p:-0}" != 0 ] && cat "/proc/$p/wchan" 2>/dev/null || echo none)
    case $W in *wait_woken*|*tty_read*|*do_select*) break ;; esac
    sleep 0.5
done
sleep 1
mark() { printf '\nEMU: %s\n' "$*"; }
mark "GUEST $(uname -srm)"
mark LSPCI_BEGIN
lspci -nn -d 1397:
lspci -vvv -d 1397: | sed -n '1,60p'
mark LSPCI_END
BDF=$(lspci -D -d 1397: | awk '{print $1; exit}')
[ -n "$BDF" ] || { mark "NO_CARD"; mark DEMO_END; exit 1; }
setpci -s "$BDF" COMMAND=0x0006           # as the lab script does before ep-link-test
chmod +x ep-link-test 2>/dev/null
if [ -x ep-link-test ]; then
    if [ -e "/sys/bus/pci/devices/$BDF/resource2" ] && [ -s "/sys/bus/pci/devices/$BDF/resource2" ]; then
        ./ep-link-test -d "$BDF" -b 2 -i ${EPLT_I:-10} -t ${EPLT_T:-120}; mark "EPLT_B2 rc=$?"
    else
        mark "EPLT_B2 NA (the core has no BAR2)"
    fi
    ./ep-link-test -d "$BDF" -b 0 -i ${EPLT_I:-10} -t ${EPLT_T0:-60} -n 2000 -m 100; mark "EPLT_B0 rc=$?"
else
    mark "EPLT_MISSING"
fi
python3 backend_test.py --backend eerie --bdf "$BDF" --json /root/backend_test.json && mark BT_OK || mark "BT_FAIL rc=$?"
# interrupts: as on the board the core has neither MSI (MSI_CAP_ON FALSE) nor INTx (Interrupt Pin 0)
pin=$(setpci -s "$BDF" INTERRUPT_PIN 2>/dev/null)
msi=$(lspci -vv -s "$BDF" | grep -c 'MSI:')
mark "EERIE_IRQ interrupt_pin=${pin:-?} msi_caps=$msi"
mark DEMO_END
