#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-3-Clause
# emu.sh — PCIe card emulator: card.py (model + GUI + log) -> card_vfu (vfio-user) -> QEMU guest.
#
#   ./emu.sh [--profile pcie|m2] [--variant eerie] [--level target|led_only|led_blink]
#            [--image GUEST.qcow2] [--arch x86_64|aarch64] [--gui 127.0.0.1:8765] [--gui-host NAME]
#            [--backend model|card_io|chili|eerie] [--rtl-time real|step] [--demo|--blink-only] [--no-qemu]
#
# --backend model (default): the Python model of the card's register map (card_desc.py).
# --backend card_io (alias: rtl): the card answers from its own RTL — the generated rtl/card_io/card_io.sv
# under Verilator (rtl/card_io/rtl_sim, built on first use; needs Verilator) — instead of the Python model.
# --backend chili: the card is the openCologne-PCIE core itself (the RTL its bitstream is built from: MAC, DLL, TL,
# config space, SOC + firmware, Burst PIO, LitePCIe DMA, MSI) under Verilator behind the BFM's RC model
# (rtl/chili, GPL-3.0+; CHILI=<checkout> for make). card_vfu talks CMP v2 to it directly; the card's DMA goes into
# guest RAM. No GUI, no Python model: the logs are LOGDIR/chili-*.jsonl (witness) and chili-*.rtl_sim.log.
# --backend eerie: the card is the pci_eerie W8 endpoint (goran-mahovlic/pci_eerie, branch gatemate-w8: the ULX5M-M2
# bitstream's core, 1397:4D32, BAR0 application eerie_bar0_app) under Verilator behind the same RC model and RC
# program as chili (rtl/eerie, GPL-3.0+; EERIE=<checkout> for make). Logs LOGDIR/eerie-*.jsonl, eerie-*.rtl_sim.log.
# EMU_EERIE_MSI=1: the simulation-only build with the core's MSI capability on (rtl/eerie/run-msi; not the board).
# The chili and eerie backends differ only in the core: the same guest, QEMU, card_vfu, RC model and tests.
#
# The guest is the Debian 13 cloud image; cloud-init (NoCloud seed disk made by QEMU, no root, no ISO tools)
# sets a root password and copies the examples from guest/ to /opt/emu. Nothing is installed: lspci (pciutils),
# python3 and curl are already in the image, so the guest needs no network.
# --demo: the guest runs guest_demo.sh by itself (lspci, blink.py, waits for button clicks) and powers off.
# --blink-only: run just the finite Blink case and power off (model or card_io).
# EMU_BLINK_SCRIPT selects the input file only in this mode. The guest path stays /opt/emu/blink.py.
# Clicking "PCIe card / M.2 module" in the GUI restarts the card and QEMU with the other profile.
#
# Environment: QEMU=<qemu-system-*>, QEMU_L=<firmware dir>, EMU_DEPS=<deps.sh dir, default ./.deps>,
#              EMU_RUN=<socket dir>, EMU_LOG=<log dir>, EMU_ACCEL=kvm|tcg (default: kvm if /dev/kvm is writable),
#              EMU_MEM=1G, EMU_SMP=4, EMU_TIMEOUT (demo), EMU_EFI=<aarch64 UEFI>,
#              EMU_GUEST_PASSWORD=[A-Za-z0-9._-]+ (default: random),
#              EMU_NET=restrict (default: a NIC that reaches neither the host nor the internet) | none (no NIC)
#                     | user (internet AND every service on the host's 127.0.0.1 through 10.0.2.2 — see SECURITY.md).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
PROFILE=pcie VARIANT= LEVEL= ARCH=$(uname -m) GUI=127.0.0.1:8765 DEMO=0 NO_QEMU=0 IMAGE= BACKEND=model RTL_TIME=real
GUI_HOSTS=()
while [ $# -gt 0 ]; do
    case $1 in
    --profile) PROFILE=$2; shift ;;
    --variant) VARIANT=$2; shift ;;
    --level) LEVEL=$2; shift ;;
    --backend) BACKEND=$2; shift ;;
    --rtl-time) RTL_TIME=$2; shift ;;
    --image) IMAGE=$2; shift ;;
    --arch) ARCH=$2; shift ;;
    --gui) GUI=$2; shift ;;
    --gui-host) GUI_HOSTS+=(--gui-host "$2"); shift ;;
    --demo) DEMO=1 ;;
    --blink-only) DEMO=blink ;;
    --no-qemu) NO_QEMU=1 ;;
    -h|--help) sed -n '3,/^set -e/{/^set -e/!p}' "$0"; exit 0 ;;
    *) echo "emu.sh: unknown argument $1" >&2; exit 2 ;;
    esac
    shift
done
[ "$ARCH" = arm64 ] && ARCH=aarch64
case $BACKEND in
    model|card_io|chili|eerie) ;;
    rtl) BACKEND=card_io ;;                  # the name before 2026-12-08
    *) echo "emu.sh: unknown backend '$BACKEND': --backend must be model, card_io, chili or eerie" >&2; exit 2 ;;
esac
RTL_TOP=; case $BACKEND in chili|eerie) RTL_TOP=$BACKEND ;; esac   # a whole PCIe core behind the BFM's RC (CMP v2)
if [ "$DEMO" = blink ] && { [ -n "$RTL_TOP" ] || [ "$NO_QEMU" = 1 ]; }; then
    echo "emu.sh: --blink-only requires a QEMU guest with model or card_io" >&2
    exit 2
fi
RTL_RUN=$HERE/rtl/$BACKEND/run
[ "$BACKEND" = eerie ] && [ "${EMU_EERIE_MSI:-0}" = 1 ] && RTL_RUN=$HERE/rtl/eerie/run-msi
case $RTL_TIME in real|step) ;; *) echo "emu.sh: --rtl-time must be real or step" >&2; exit 2 ;; esac
if [ "$BACKEND" = card_io ]; then   # build the Verilator binaries before the card starts (not while QEMU waits)
    make -s -C "$HERE/rtl/card_io" >&2 || { echo "emu.sh: building the RTL backend failed (needs Verilator, see rtl/card_io/README.md)" >&2; exit 1; }
fi
if [ "$BACKEND" = chili ]; then   # the chili core + the BFM's RC under Verilator (minutes the first time)
    # CHILI=<checkout> (re)builds; without it a built run/ is used as it is (its BUILD_INFO says from what)
    if [ -n "${CHILI:-}" ] || [ ! -x "$HERE/rtl/chili/run/Vtb" ]; then
        make -s -C "$HERE/rtl/chili" >&2 || { echo "emu.sh: building the chili backend failed (rtl/chili/README.md)" >&2; exit 1; }
    fi
fi
if [ "$BACKEND" = eerie ]; then   # the pci_eerie W8 core + the same RC under Verilator (tens of seconds)
    # EERIE=<checkout> (re)builds; without it a built run/ is used as it is (its BUILD_INFO says from what)
    MSI_ARG=; [ "${EMU_EERIE_MSI:-0}" = 1 ] && MSI_ARG=MSI=1
    if [ -n "${EERIE:-}" ] || [ ! -x "$RTL_RUN/Vtb" ]; then
        make -s -C "$HERE/rtl/eerie" $MSI_ARG >&2 || { echo "emu.sh: building the eerie backend failed (rtl/eerie/README.md)" >&2; exit 1; }
    fi
fi
NO_VFU=; [ "$NO_QEMU" = 1 ] && NO_VFU=1

# ---- guest network. QEMU user networking (SLIRP) maps 10.0.2.2 to the host's 127.0.0.1, so an unrestricted
#      guest reaches every local service of the user (this GUI, databases, notebooks, ...). Default: restrict=on —
#      the guest keeps a NIC and DHCP (normal boot) but cannot open a connection to the host or the internet.
net_args() {
    case ${EMU_NET:-restrict} in
    restrict) echo "-netdev user,id=n0,restrict=on -device virtio-net-pci,netdev=n0" ;;
    none) echo "-nic none" ;;
    user)
        echo "emu.sh: WARNING: EMU_NET=user — the guest can reach the internet AND every service listening on this" \
             "machine's 127.0.0.1 (as 10.0.2.2), including the emulator GUI. Use it only with a guest you trust." >&2
        echo "-netdev user,id=n0 -device virtio-net-pci,netdev=n0" ;;
    *) echo "emu.sh: EMU_NET=${EMU_NET} — use restrict (default), none or user" >&2; return 2 ;;
    esac
}

# ---- QEMU: from the system (>= 10.1.1, with vfio-user-pci) or unpacked from .deb packages by deps.sh
DEPS=${EMU_DEPS:-$HERE/.deps}
if [ -z "${QEMU:-}" ]; then
    if [ -x "$DEPS/qemu/usr/bin/qemu-system-$ARCH" ]; then
        QEMU=$DEPS/qemu/usr/bin/qemu-system-$ARCH
        export LD_LIBRARY_PATH=$DEPS/qemu/usr/lib/$(uname -m)-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
        # modules from the same build; otherwise an installed system QEMU's /usr/lib/<arch>/qemu/*.so get loaded and abort
        export QEMU_MODULE_DIR=$DEPS/qemu/usr/lib/$(uname -m)-linux-gnu/qemu
        QEMU_L=${QEMU_L:-$DEPS/qemu/usr/share/qemu}
    else
        QEMU=$(command -v "qemu-system-$ARCH" || true)
    fi
fi
if [ "$NO_QEMU" = 0 ]; then
    [ -n "$QEMU" ] && [ -x "$QEMU" ] || { echo "emu.sh: qemu-system-$ARCH not found (docs/01-install-linux.md: QEMU >= 10.1.1)" >&2; exit 1; }
    "$QEMU" ${QEMU_L:+-L "$QEMU_L"} -device vfio-user-pci,help 2>&1 | grep -q '^vfio-user-pci options' \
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
    if [ "${#PIDS[@]}" -gt 0 ]; then
        for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done
    fi
    wait 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

# ---- cloud-init seed: a read-only FAT disk labelled "cidata" (NoCloud), made by QEMU's vvfat driver from a
#      directory inside the private run directory — no network service, nothing other local users can reach
SEED=$RUN/seed
mkdir -p "$SEED"
chmod 700 "$SEED"
PASSWORD=${EMU_GUEST_PASSWORD:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(9))')}
[[ $PASSWORD =~ ^[A-Za-z0-9._-]+$ ]] \
    || { echo "emu.sh: EMU_GUEST_PASSWORD may only contain A-Z a-z 0-9 . _ - (it is written into cloud-init YAML)" >&2; exit 2; }
{
    echo "instance-id: emu-$(date +%s)"
    echo "local-hostname: emu-guest"
} >"$SEED/meta-data"
{
    cat <<EOF
#cloud-config
chpasswd:
  expire: false
  users:
    - {name: root, password: "$PASSWORD", type: text}
ssh_pwauth: false
write_files:
  - path: /etc/profile.d/emu.sh
    content: 'echo "PCIe card emulator examples: /opt/emu (blink.py, led_chaser.py, button_event.py, guest_demo.sh)"'
EOF
    for f in bar.py blink.py led_chaser.py button_event.py guest_demo.sh chili_test.py chili_demo.sh backend_test.py \
             eerie_demo.sh; do
        src=$HERE/guest/$f
        if [ "$DEMO" = blink ] && [ "$f" = blink.py ]; then
            src=${EMU_BLINK_SCRIPT-"$src"}
            [ -f "$src" ] && [ -s "$src" ] || { echo "emu.sh: missing or empty Blink script" >&2; exit 2; }
        fi
        encoded=$(base64 -w0 < "$src")
        printf '  - path: /opt/emu/%s\n    permissions: "0755"\n    encoding: b64\n    content: %s\n' \
            "$f" "$encoded"
    done
    # chili: the lab's test program (static) and LitePCIe's driver + litepcie_util (rtl/chili/guest_litepcie.sh)
    [ -n "$RTL_TOP" ] && for f in ep-link-test litepcie.ko litepcie_util; do
        [ -f "$RTL_RUN/$f" ] || continue
        printf '  - path: /opt/emu/%s\n    permissions: "0755"\n    encoding: b64\n    content: %s\n' \
            "$f" "$(base64 -w0 "$RTL_RUN/$f")"
    done
    cat <<EOF
runcmd:
  - [sh, -c, "echo 'EMU: READY' > /dev/console"]
EOF
    if [ "$DEMO" != 0 ]; then
        cat <<EOF
  - [sh, -c, "EMU_DEMO=$DEMO EMU_BACKEND=$BACKEND EMU_TIMEOUT=${EMU_TIMEOUT:-300} EMU_GUI_PORT=${GUI##*:} bash /opt/emu/${RTL_TOP:-guest}_demo.sh > /dev/console 2>&1; sleep 1; poweroff"]
EOF
    fi
} >"$SEED/user-data"
chmod 600 "$SEED/user-data"
if [ "$NO_QEMU" = 0 ]; then
    read -ra NET < <(net_args) && [ ${#NET[@]} -gt 0 ] || exit 2
    if [ "$DEMO" = 0 ]; then
        echo "emu.sh: guest login root / $PASSWORD (serial console in this terminal; Ctrl-a x quits QEMU)" >&2
    fi
fi

ACCEL=${EMU_ACCEL:-}
if [ -z "$ACCEL" ]; then if [ -w /dev/kvm ]; then ACCEL=kvm; else ACCEL=tcg; fi; fi

while :; do
    rm -f "$RUN/profile.request" "$RUN/card.sock" "$RUN/rtl.sock"
    SPID=
    if [ -n "$RTL_TOP" ]; then
        TS=$(date +%Y%m%d-%H%M%S)
        ( cd "$RTL_RUN" && EMU_CMP=$RUN/rtl.sock EMU_LOG=$LOGD/$RTL_TOP-$TS.jsonl \
              exec ./Vtb +verilator+rand+reset+2 +verilator+seed+1 >"$LOGD/$RTL_TOP-$TS.rtl_sim.log" 2>&1 ) &
        SPID=$!
        PIDS+=($SPID)
        for _ in $(seq 1200); do [ -S "$RUN/rtl.sock" ] && break; kill -0 "$SPID" 2>/dev/null || break; sleep 0.1; done
        [ -S "$RUN/rtl.sock" ] || { echo "emu.sh: rtl_sim ($RTL_TOP) did not start: $LOGD/$RTL_TOP-$TS.rtl_sim.log" >&2; exit 1; }
        echo "emu.sh: $RTL_TOP RTL ready ($(grep -m1 "${RTL_TOP}_commit" "$RTL_RUN/BUILD_INFO")); log $LOGD/$RTL_TOP-$TS.jsonl" >&2
        # the IDs card_vfu asks for; the RTL's HELLO must match them (MSI, BARs and class come from the RTL)
        DID=0xcc00; [ "$RTL_TOP" = eerie ] && DID=0x4d32
        "$HERE/vfu/card_vfu" --vfu "$RUN/card.sock" --cmp "$RUN/rtl.sock" --cmp-v2 --vid 0x1397 --did $DID --msi &
        KPID=$!
    else
        python3 "$HERE/card.py" --profile "$PROFILE" ${VARIANT:+--variant "$VARIANT"} ${LEVEL:+--level "$LEVEL"} \
            --backend "$([ "$BACKEND" = card_io ] && echo rtl || echo "$BACKEND")" --rtl-time "$RTL_TIME" \
            --run "$RUN" --gui "$GUI" "${GUI_HOSTS[@]}" --log "$LOGD" ${NO_VFU:+--no-vfu} &
        KPID=$!
    fi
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
        # chili: a read waits for the RTL to drain the posted writes before it (a burst of 2000 firmware-PIO writes
        # is seconds of wall time); QEMU's vfio-user reply timeout (5 s) would cut the connection
        MSG_TO=; [ -n "$RTL_TOP" ] && MSG_TO=",\"x-msg-timeout\":${EMU_MSG_TIMEOUT_MS:-600000}"
        # QEMU runs in the background so that a TERM to emu.sh is handled at once (trap -> cleanup)
        "$QEMU" ${QEMU_L:+-L "$QEMU_L"} "${MACH[@]}" -accel "$ACCEL" -m "${EMU_MEM:-1G}" -smp "${EMU_SMP:-4}" \
            -object memory-backend-memfd,id=mem,size="${EMU_MEM:-1G}",share=on -numa node,memdev=mem \
            -device pcie-root-port,id=rp0,chassis=1 \
            -device "{\"driver\":\"vfio-user-pci\",\"bus\":\"rp0\",\"socket\":{\"path\":\"$RUN/card.sock\",\"type\":\"unix\"}$MSG_TO}" \
            -drive file="$IMAGE",if=virtio,snapshot=on \
            -drive driver=vvfat,dir="$SEED",label=cidata,read-only=on,if=virtio \
            "${NET[@]}" \
            -pidfile "$RUN/qemu.pid" -nographic -serial mon:stdio <&0 &
        QPID=$!
        wait "$QPID" && rc=0 || rc=$?
        QPID=
        if [ -f "$RUN/profile.request" ]; then
            rc=3
        else
            kill "$KPID" 2>/dev/null || true
            wait "$KPID" 2>/dev/null && card_rc=0 || card_rc=$?
            if [ "$DEMO" = blink ] && [ "$rc" = 0 ]; then
                rc=$card_rc
            fi
        fi
        # chili/eerie: card_vfu closed CMP -> rtl_sim prints its counters and the spec checker's table, then ends
        if [ -n "$SPID" ]; then for _ in $(seq 300); do kill -0 "$SPID" 2>/dev/null || break; sleep 0.1; done; fi
    fi
    if [ "$rc" = 3 ] && [ -f "$RUN/profile.request" ]; then
        PROFILE=$(cat "$RUN/profile.request"); VARIANT=
        echo "emu.sh: new profile $PROFILE — restarting" >&2
        continue
    fi
    exit "$rc"
done
