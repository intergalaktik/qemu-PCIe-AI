#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-3-Clause
# Builds card_vfu against libvfio-user.
#   VFU=<libvfio-user install prefix> (default: the one deps.sh installed, else the system pkg-config)
set -euo pipefail
cd "$(dirname "$0")"
VFU=${VFU:-${EMU_DEPS:-$(cd .. && pwd)/.deps}/vfu}
if [ -d "$VFU/include/vfio-user" ]; then
    LIBDIR=$(dirname "$(find "$VFU" -name 'libvfio-user.so' | head -1)")
    CFLAGS="-I$VFU/include/vfio-user"
    LIBS="-L$LIBDIR -Wl,-rpath,$LIBDIR -lvfio-user"
else
    CFLAGS=$(pkg-config --cflags libvfio-user)
    LIBS=$(pkg-config --libs libvfio-user)
fi
# shellcheck disable=SC2086
${CC:-cc} -O2 -g -Wall -Wextra -std=gnu11 -D_FORTIFY_SOURCE=2 -fstack-protector-strong $CFLAGS -o card_vfu card_vfu.c $LIBS
echo "OK $(pwd)/card_vfu"
