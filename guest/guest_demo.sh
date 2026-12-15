#!/bin/bash
# SPDX-License-Identifier: BSD-3-Clause
# Demo inside the QEMU guest: lspci -> can the guest reach the host's 127.0.0.1? -> blink.py and the LED chaser -> wait for a button click (INTx),
# then once more through the status register. e2e_qemu.sh looks for the "EMU:" markers at the start
# of a line on the serial console. By hand: sudo bash /opt/emu/guest_demo.sh
cd /opt/emu || exit 1
T=${EMU_TIMEOUT:-300}
# Started by cloud-init at the end of boot, at the same time as the serial getty: let getty print its
# "login:" prompt first, otherwise the prompt lands in the middle of our output. "active" is not enough (a
# slow guest prints the prompt seconds later): wait until agetty waits for the user name (select or tty read).
W=none
for _ in $(seq 120); do
    u=$(systemctl list-units --state=active --no-legend --plain 'serial-getty@*' 2>/dev/null | awk '{print $1; exit}')
    p=$([ -n "$u" ] && systemctl show -p MainPID --value "$u")
    W=$( [ "${p:-0}" != 0 ] && cat "/proc/$p/wchan" 2>/dev/null || echo none)
    case $W in *wait_woken*|*tty_read*|*do_select*) break ;; esac   # not do_sys_poll: the terminal size query
    sleep 0.5
done
sleep 1
mark() { printf '\nEMU: %s\n' "$*"; }        # a marker always starts on a fresh line
blink() { python3 blink.py --hz 5 --count 5 --verify && mark BLINK_OK; }
if [ "${EMU_DEMO:-}" = blink ]; then
    script=$(sha256sum blink.py) || exit 1
    helper=$(sha256sum bar.py) || exit 1
    mark "BLINK_SOURCE ${script%% *} ${helper%% *}"
    blink || { mark BLINK_FAIL; exit 1; }
    exit 0
fi
mark "GUEST $(uname -srm) (getty: $W)"
mark "LSPCI_BEGIN"
if command -v lspci >/dev/null; then
    lspci -nn -d cc00: ; lspci -nn -d 1397:
    lspci -vv -d cc00: 2>/dev/null | sed -n '1,40p'; lspci -vv -d 1397: 2>/dev/null | sed -n '1,40p'
else                                         # your own image without pciutils: the same IDs from sysfs
    for d in /sys/bus/pci/devices/*; do
        id="$(cut -c3- "$d/vendor"):$(cut -c3- "$d/device")"
        case $id in cc00:*|1397:*) echo "${d##*/0000:} class $(cat "$d/class") [$id]" ;; esac
    done
fi
mark LSPCI_END
# QEMU user networking maps 10.0.2.2 to the host's 127.0.0.1; emu.sh restricts it by default (EMU_NET), so this
# request to the emulator GUI on the host must fail
P=${EMU_GUI_PORT:-8765}
if ! command -v curl >/dev/null; then mark "HOST_LOOPBACK_UNKNOWN (no curl in the guest)"
elif curl -s -o /dev/null --connect-timeout 5 -m 8 "http://10.0.2.2:$P/api/state"; then mark "HOST_LOOPBACK_OPEN 10.0.2.2:$P"
else mark "HOST_LOOPBACK_BLOCKED 10.0.2.2:$P (curl exit $?)"; fi
# the same BAR tests as the RTL backends (tools/compare_backends.py): SCRATCH only, the LEDs stay as they are
python3 backend_test.py --backend "${EMU_BACKEND:-model}" --n 100 --burst 500 --reads 50 && mark BT_OK || mark "BT_FAIL rc=$?"
blink
python3 led_chaser.py
mark WAIT_BUTTON_IRQ
python3 button_event.py --mode irq --count 2 --timeout "$T" && mark BUTTON_IRQ_OK
mark WAIT_BUTTON_POLL
python3 button_event.py --mode poll --count 2 --timeout "$T" && mark BUTTON_POLL_OK
grep -i uio /proc/interrupts
mark DEMO_END
