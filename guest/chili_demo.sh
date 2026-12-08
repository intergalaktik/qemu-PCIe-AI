#!/bin/bash
# SPDX-License-Identifier: BSD-3-Clause
# Demo of the chili RTL backend inside the QEMU guest (emu.sh --backend chili --demo): the card is the
# openCologne-PCIE core's own RTL under Verilator. lspci -> the lab's ep-link-test (the same program and options
# as the hardware runs of TASK-6336/6363, BAR0 and BAR2) -> chili_test.py over sysfs (IDs, PIO, Burst PIO) ->
# LitePCIe's litepcie.ko + litepcie_util (info, scratch_test, dma_test: DMA both ways, MSI) -> chili_test.py
# doorbell (firmware MSI) and bme (no DMA without Bus Master Enable), MSIs counted by the kernel.
# e2e_qemu.sh --backend chili looks for the "EMU:" markers.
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
BDF=$(lspci -D -d 1397:cc00 | awk '{print $1; exit}')
[ -n "$BDF" ] || { mark "NO_CARD"; mark DEMO_END; exit 1; }
setpci -s "$BDF" COMMAND=0x0006           # as the lab script does before ep-link-test
chmod +x ep-link-test 2>/dev/null
if [ -x ep-link-test ]; then
    ./ep-link-test -d "$BDF" -b 2 -i ${EPLT_I:-10} -t ${EPLT_T:-120}; mark "EPLT_B2 rc=$?"
    ./ep-link-test -d "$BDF" -b 0 -i ${EPLT_I:-10} -t ${EPLT_T0:-60} -n 2000 -m 100; mark "EPLT_B0 rc=$?"
    ./ep-link-test -d "$BDF" -c; mark "EPLT_C rc=$?"
else
    mark "EPLT_MISSING"
fi
# 1) no driver: config space and BARs from user space (sysfs), as ep-link-test
if python3 chili_test.py --access sysfs --bdf "$BDF" id pio burst --json /root/chili_pio.json; then mark CHILI_PIO_OK
else mark "CHILI_PIO_FAIL rc=$?"; fi
# the same BAR tests for every backend (tools/compare_backends.py); before litepcie.ko binds (it blocks sysfs mmap)
python3 backend_test.py --backend chili --bdf "$BDF" --json /root/backend_test.json && mark BT_OK || mark "BT_FAIL rc=$?"
# 2) LitePCIe's own Linux driver (litepcie.ko, built for this kernel with chili's csr.h/soc.h) and litepcie_util:
#    DMA both ways with MSI, as chili 2.rtl/8.dma/README.md says to run it on a board
echo 16 > /proc/sys/vm/nr_hugepages
if [ -f litepcie.ko ] && insmod ./litepcie.ko; then
    echo "1397 cc00" > /sys/bus/pci/drivers/litepcie/new_id
    sleep 2
    dmesg | grep -i litepcie | tail -20 | sed 's/^/DMESG /'
    if [ -c /dev/litepcie0 ]; then mark "LITEPCIE_BOUND $(basename "$(readlink -f /sys/bus/pci/devices/$BDF/driver)")"
    else mark LITEPCIE_NO_DEV; fi
    chmod +x litepcie_util
    msi0=$(awk '$NF=="litepcie" {s=0; for(i=2;i<=NF;i++) if ($i ~ /^[0-9]+$/) s+=$i; print s; exit}' /proc/interrupts)
    ./litepcie_util info; mark "LP_INFO rc=$?"
    ./litepcie_util scratch_test; mark "LP_SCRATCH rc=$?"
    LITEPCIE_WARMUP_LOOPS=${LP_WARMUP:-2} timeout $(( ${LP_T:-300} + 60 )) ./litepcie_util -t ${LP_T:-300} dma_test \
        | tee /root/dma_test.log; rc=${PIPESTATUS[0]}
    msi1=$(awk '$NF=="litepcie" {s=0; for(i=2;i<=NF;i++) if ($i ~ /^[0-9]+$/) s+=$i; print s; exit}' /proc/interrupts)
    # rows: speed tx_buffers rx_buffers diff errors; data is checked once the Writer passed the warm-up loops
    sed 's/\x1b\[[0-9;]*m//g' /root/dma_test.log | awk -v w=${LP_WARMUP:-2} -v rc=$rc -v m0=${msi0:-0} -v m1=${msi1:-0} '
        NF==5 && $1 ~ /^[0-9.]+$/ {n++; tx=$2; rx=$3; e+=$5; if ($3 > (w+1)*256) chk++}
        END {printf "\nEMU: LP_DMA_TEST rc=%d rows=%d tx_buffers=%d rx_buffers=%d checked_rows=%d errors=%d msi=%d\n",
             rc, n, tx, rx, chk, e, m1-m0}'
    python3 chili_test.py --access litepcie --bdf "$BDF" doorbell bme --json /root/chili_msi.json \
        && mark CHILI_MSI_OK || mark "CHILI_MSI_FAIL rc=$?"
else
    mark LITEPCIE_MISSING
fi
grep -iE 'litepcie|vfio' /proc/interrupts | sed 's/^/IRQ /'
mark "MSI_GUEST $(awk '$NF=="litepcie" {s=0; for(i=2;i<=NF;i++) if ($i ~ /^[0-9]+$/) s+=$i; print s; exit}' /proc/interrupts)"
mark DEMO_END
