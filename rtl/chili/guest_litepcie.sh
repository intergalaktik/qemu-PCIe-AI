#!/bin/bash
# SPDX-License-Identifier: BSD-3-Clause
# guest_litepcie.sh — LitePCIe's Linux driver (litepcie.ko) and litepcie_util for the emulator's Debian 13 guest,
# built on the host (no compiler in the guest, no network needed there), with chili's csr.h/soc.h as
# chili 2.rtl/8.dma/README.md says. Output: rtl/chili/run/litepcie.ko, rtl/chili/run/litepcie_util (static);
# emu.sh --backend chili puts them in the guest's /opt/emu, chili_demo.sh loads and runs them.
#
#   CHILI=<openCologne-PCIE checkout> rtl/chili/guest_litepcie.sh [WORK_DIR]
#                                       WORK_DIR default ${EMU_DEPS:-.deps}/guest-kmod (new subdirectories only)
#
# Pinned: guest kernel 6.12.118+deb13-amd64 (the Debian cloud image emu.sh boots: uname -r in the guest),
# LitePCIe LITEPCIE_REF. One local patch, litepcie_util-warmup.patch: dma_test checks the data after
# $LITEPCIE_WARMUP_LOOPS loops of the 256-buffer ring (default 128, as upstream) — 128 loops would take about an
# hour of wall time under the RTL simulation. The driver is unchanged.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
CHILI=${CHILI:?set CHILI=<openCologne-PCIE checkout>}
KVER=${KVER:-6.12.118+deb13}
LITEPCIE_REF=${LITEPCIE_REF:-2d7377ad52eac5a0f17871f23d98e08a7cad3faf}
W=${1:-${EMU_DEPS:-$(cd "$HERE/../.." && pwd)/.deps}/guest-kmod}
OUT=$HERE/run
mkdir -p "$W/dl" "$W/root" "$OUT"
cd "$W"
if [ ! -d "root/usr/src/linux-headers-$KVER-amd64" ]; then
    (cd dl && apt-get download "linux-headers-$KVER-amd64" "linux-headers-$KVER-common" "linux-kbuild-$KVER")
    for f in dl/*"$KVER"*.deb; do dpkg-deb -x "$f" root; done
fi
H=$W/root/usr/src/linux-headers-$KVER-amd64
# the package's Makefile includes the -common tree by its absolute /usr/src path: point it at ours
sed -i "s#^include /usr/src/#include $W/root/usr/src/#" "$H/Makefile"
[ -d litepcie ] || git clone -q https://github.com/enjoy-digital/litepcie.git litepcie
git -C litepcie cat-file -e "$LITEPCIE_REF" 2>/dev/null || git -C litepcie fetch -q origin
B=build-$(git -C litepcie rev-parse --short "$LITEPCIE_REF")-$(git -C "$CHILI" rev-parse --short HEAD)
if [ ! -d "$B" ]; then
    mkdir "$B"
    git -C litepcie archive "$LITEPCIE_REF" litepcie/software | tar -x -C "$B"
    (cd "$B" && patch -s -p1 < "$HERE/litepcie_util-warmup.patch")
    for d in kernel user/liblitepcie; do cp "$CHILI/6.test/1.sw/litepcie/csr.h" "$CHILI/6.test/1.sw/litepcie/soc.h" \
        "$B/litepcie/software/$d/"; done
    printf 'obj-m := litepcie.o\nlitepcie-objs := main.o\nccflags-y += -DLITEPCIE_NAME=\\"litepcie\\"\n' \
        > "$B/litepcie/software/kernel/Kbuild"
fi
K=$W/$B/litepcie/software/kernel
# no pahole on the host: no BTF for the module (it loads without)
make -s -C "$H" M="$K" CONFIG_DEBUG_INFO_BTF_MODULES= modules
make -s -C "$W/$B/litepcie/software/user" litepcie_util LDFLAGS="-g -static"
strip --strip-debug -o "$OUT/litepcie.ko" "$K/litepcie.ko"
strip -o "$OUT/litepcie_util" "$W/$B/litepcie/software/user/litepcie_util"
{ echo "litepcie_ref=$LITEPCIE_REF"; echo "guest_kernel=$KVER-amd64"; echo "chili_commit=$(git -C "$CHILI" rev-parse HEAD)"
  echo "$(strings "$OUT/litepcie.ko" | grep -m1 '^vermagic=')"
  echo "patch=litepcie_util-warmup.patch"; } > "$OUT/LITEPCIE_INFO"
cat "$OUT/LITEPCIE_INFO"
ls -la "$OUT/litepcie.ko" "$OUT/litepcie_util"
