#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-3-Clause
# emu.sh — PCIe card emulator: card.py (model + GUI + log) -> card_vfu (vfio-user) -> QEMU guest.
#
#   ./emu.sh [--profile pcie|m2] [--variant eerie] [--level target|led_only|led_blink]
#            [--image GUEST.qcow2] [--arch x86_64|aarch64] [--gui 127.0.0.1:8765] [--demo] [--no-qemu]
#
# The guest is the Debian 13 cloud image; cloud-init (NoCloud over HTTP, no root and no ISO needed)
# sets a root password, installs pciutils and copies the examples from guest/ to /opt/emu.
# --demo: the guest runs guest_demo.sh by itself (lspci, blink.py, waits for button clicks) and powers off.
# Clicking "PCIe card / M.2 module" in the GUI restarts the card and QEMU with the other profile.
#
# Environment: QEMU=<qemu-system-*>, QEMU_L=<firmware dir>, EMU_DEPS=<deps.sh dir, default ./.deps>,
#              EMU_RUN=<socket dir>, EMU_LOG=<log dir>, EMU_ACCEL=kvm|tcg (default: kvm if /dev/kvm is writable),
#              EMU_MEM=1G, EMU_SMP=4, EMU_TIMEOUT (demo), EMU_EFI=<aarch64 UEFI>, EMU_GUEST_PASSWORD (default: random).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
PROFILE=pcie VARIANT= LEVEL= ARCH=$(uname -m) GUI=127.0.0.1:8765 DEMO=0 NO_QEMU=0 IMAGE=
while [ $# -gt 0 ]; do
    case $1 in
    --profile) PROFILE=$2; shift ;;
    --variant) VARIANT=$2; shift ;;
    --level) LEVEL=$2; shift ;;
    --image) IMAGE=$2; shift ;;
    --arch) ARCH=$2; shift ;;
    --gui) GUI=$2; shift ;;
    --demo) DEMO=1 ;;
    --no-qemu) NO_QEMU=1 ;;
    -h|--help) sed -n '3,17p' "$0"; exit 0 ;;
    *) echo "emu.sh: unknown argument $1" >&2; exit 2 ;;
    esac
    shift
done
[ "$ARCH" = arm64 ] && ARCH=aarch64
NO_VFU=; [ "$NO_QEMU" = 1 ] && NO_VFU=1

# ---- QEMU: from the system (>= 10.1.1, with vfio-user-pci) or unpacked from .deb packages by deps.sh
DEPS=${EMU_DEPS:-$HERE/.deps}
if [ -z "${QEMU:-}" ]; then
    if [ -x "$DEPS/qemu/usr/bin/qemu-system-$ARCH" ]; then
        QEMU=$DEPS/qemu/usr/bin/qemu-system-$ARCH
        export LD_LIBRARY_PATH=$DEPS/qemu/usr/lib/$(uname -m)-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
        QEMU_L=${QEMU_L:-$DEPS/qemu/usr/share/qemu}
    else
        QEMU=$(command -v "qemu-system-$ARCH" || true)
    fi
fi
if [ "$NO_QEMU" = 0 ]; then
    [ -n "$QEMU" ] && [ -x "$QEMU" ] || { echo "emu.sh: qemu-system-$ARCH not found (docs/01-install-linux.md: QEMU >= 10.1.1)" >&2; exit 1; }
    "$QEMU" ${QEMU_L:+-L "$QEMU_L"} -device help 2>/dev/null | grep -q '"vfio-user-pci"' \
        || { echo "emu.sh: $QEMU has no vfio-user-pci (needs QEMU >= 10.1.1 on a Linux host)" >&2; exit 1; }
    [ -x "$HERE/vfu/card_vfu" ] || EMU_DEPS=$DEPS "$HERE/vfu/build.sh"
    if [ -z "$IMAGE" ]; then
        IMAGE=$DEPS/guest/debian-13-generic-$([ "$ARCH" = aarch64 ] && echo arm64 || echo amd64).qcow2
    fi
    [ -f "$IMAGE" ] || { echo "emu.sh: guest image $IMAGE not found (run ./deps.sh, docs/01-install-linux.md)" >&2; exit 1; }
fi

RUN=${EMU_RUN:-$(mktemp -d "${XDG_RUNTIME_DIR:-/tmp}/pcie-emu-XXXXXX")}   # private (0700), not predictable
LOGD=${EMU_LOG:-$HERE/logs}
mkdir -p "$RUN" "$LOGD"
chmod 700 "$RUN"
PIDS=()
QPID=
cleanup() {
    [ -n "$QPID" ] && kill "$QPID" 2>/dev/null
    for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done
    wait 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

# ---- cloud-init seed (NoCloud over HTTP on 127.0.0.1; the guest sees the host as 10.0.2.2)
SEED=$RUN/seed
mkdir -p "$SEED"
chmod 700 "$SEED"
GUEST_FILES=(bar.py blink.py led_chaser.py button_event.py guest_demo.sh)
for f in "${GUEST_FILES[@]}"; do cp "$HERE/guest/$f" "$SEED/"; done
PASSWORD=${EMU_GUEST_PASSWORD:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(9))')}
SEED_PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
python3 -m http.server "$SEED_PORT" --bind 127.0.0.1 --directory "$SEED" >"$RUN/seed.log" 2>&1 &
PIDS+=($!)
{
    echo "instance-id: emu-$(date +%s)"
    echo "local-hostname: emu-guest"
} >"$SEED/meta-data"
FILES_PY=$(printf "'%s'," "${GUEST_FILES[@]}")
{
    cat <<EOF
#cloud-config
chpasswd:
  expire: false
  users:
    - {name: root, password: "$PASSWORD", type: text}
ssh_pwauth: false
package_update: true
packages: [pciutils]
write_files:
  - path: /etc/profile.d/emu.sh
    content: 'echo "PCIe card emulator examples: /opt/emu (blink.py, led_chaser.py, button_event.py, guest_demo.sh)"'
runcmd:
  - mkdir -p /opt/emu
  - [python3, -c, "import urllib.request as u; [open('/opt/emu/'+f,'wb').write(u.urlopen('http://10.0.2.2:$SEED_PORT/'+f).read()) for f in ($FILES_PY)]"]
  - chmod +x /opt/emu/*
  - [sh, -c, "echo 'EMU: READY' > /dev/console"]
EOF
    if [ "$DEMO" = 1 ]; then
        cat <<EOF
  - [sh, -c, "EMU_TIMEOUT=${EMU_TIMEOUT:-300} bash /opt/emu/guest_demo.sh > /dev/console 2>&1; sleep 1; poweroff"]
EOF
    fi
} >"$SEED/user-data"
if [ "$NO_QEMU" = 0 ]; then
    echo "emu.sh: guest login root / $PASSWORD (serial console in this terminal; Ctrl-a x quits QEMU)" >&2
fi

ACCEL=${EMU_ACCEL:-}
if [ -z "$ACCEL" ]; then if [ -w /dev/kvm ]; then ACCEL=kvm; else ACCEL=tcg; fi; fi

while :; do
    rm -f "$RUN/profile.request" "$RUN/card.sock"
    python3 "$HERE/card.py" --profile "$PROFILE" ${VARIANT:+--variant "$VARIANT"} ${LEVEL:+--level "$LEVEL"} \
        --run "$RUN" --gui "$GUI" --log "$LOGD" ${NO_VFU:+--no-vfu} &
    KPID=$!
    PIDS+=($KPID)
    if [ "$NO_QEMU" = 1 ]; then
        wait "$KPID" && rc=0 || rc=$?
    else
        for _ in $(seq 100); do [ -S "$RUN/card.sock" ] && break; sleep 0.1; done
        [ -S "$RUN/card.sock" ] || { echo "emu.sh: card_vfu did not open $RUN/card.sock" >&2; exit 1; }
        if [ "$ARCH" = aarch64 ]; then
            CPU=cortex-a72; [ "$ACCEL" = kvm ] && CPU=host
            EFI=${EMU_EFI:-}
            for f in "$DEPS/qemu/usr/share/qemu-efi-aarch64/QEMU_EFI.fd" /usr/share/qemu-efi-aarch64/QEMU_EFI.fd; do
                [ -z "$EFI" ] && [ -f "$f" ] && EFI=$f
            done
            [ -n "$EFI" ] || { echo "emu.sh: no aarch64 UEFI firmware (apt install qemu-efi-aarch64, or set EMU_EFI)" >&2; exit 1; }
            MACH=(-machine virt -cpu "$CPU" -bios "$EFI")
        else
            MACH=(-machine q35)
            [ "$ACCEL" = kvm ] && MACH+=(-cpu host)
        fi
        # profile change from the GUI: the card exits (code 3) -> stop QEMU, the loop starts it with the new profile
        ( while kill -0 "$KPID" 2>/dev/null; do sleep 0.5; done
          [ -f "$RUN/profile.request" ] && [ -f "$RUN/qemu.pid" ] && kill "$(cat "$RUN/qemu.pid")" 2>/dev/null ) &
        PIDS+=($!)
        # QEMU runs in the background so that a TERM to emu.sh is handled at once (trap -> cleanup)
        "$QEMU" ${QEMU_L:+-L "$QEMU_L"} "${MACH[@]}" -accel "$ACCEL" -m "${EMU_MEM:-1G}" -smp "${EMU_SMP:-4}" \
            -object memory-backend-memfd,id=mem,size="${EMU_MEM:-1G}",share=on -numa node,memdev=mem \
            -device pcie-root-port,id=rp0,chassis=1 \
            -device "{\"driver\":\"vfio-user-pci\",\"bus\":\"rp0\",\"socket\":{\"path\":\"$RUN/card.sock\",\"type\":\"unix\"}}" \
            -drive file="$IMAGE",if=virtio,snapshot=on \
            -smbios "type=1,serial=ds=nocloud;s=http://10.0.2.2:$SEED_PORT/" \
            -netdev user,id=n0 -device virtio-net-pci,netdev=n0 \
            -pidfile "$RUN/qemu.pid" -nographic -serial mon:stdio <&0 &
        QPID=$!
        wait "$QPID" || true
        QPID=
        if [ -f "$RUN/profile.request" ]; then rc=3; else kill "$KPID" 2>/dev/null || true; wait "$KPID" 2>/dev/null || true; rc=0; fi
    fi
    if [ "$rc" = 3 ] && [ -f "$RUN/profile.request" ]; then
        PROFILE=$(cat "$RUN/profile.request"); VARIANT=
        echo "emu.sh: new profile $PROFILE — restarting" >&2
        continue
    fi
    exit "$rc"
done
