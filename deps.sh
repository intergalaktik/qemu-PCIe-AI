#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-3-Clause
# deps.sh — emulator dependencies WITHOUT root (Debian 13 trixie / Raspberry Pi OS trixie, amd64 or arm64):
#   QEMU >= 10.1.1 from trixie-backports (has vfio-user-pci) + every library it needs that is not installed
#   + SeaBIOS/iPXE/UEFI, unpacked from .deb files; libvfio-user (git, pinned revision, meson/ninja pinned by hash in a venv);
#   card_vfu; the Debian 13 cloud image for the guest.
#   ./deps.sh [DEST]        (default ./.deps; emu.sh looks there or in EMU_DEPS)
# With root it is shorter: apt install -t trixie-backports qemu-system-x86|qemu-system-arm qemu-efi-aarch64 \
#   libjson-c-dev libcmocka-dev meson ninja-build — then libvfio-user and ./vfu/build.sh (docs/01-install-linux.md).
#
# Integrity: everything is downloaded over https; InRelease is verified with gpgv against the Debian archive
# keyring, Packages.xz by the SHA256 from the signed part of InRelease, every .deb by the SHA256 from Packages;
# libvfio-user is a pinned git commit; the guest image is a dated Debian release whose SHA512 is kept in this file
# (a mismatch stops the script). QEMU is deliberately the current trixie-backports package (security fixes).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
D=${1:-${EMU_DEPS:-$HERE/.deps}}
mkdir -p "$D"
D=$(cd "$D" && pwd)
LIBVFIO_USER_REV=${LIBVFIO_USER_REV:-36e7d004965182d4e13a159a14c590c00a88c029}
# Debian 13 generic cloud image, https://cloud.debian.org/images/cloud/trixie/<release>/ — to update, take a new
# release and copy its SHA512 values from that directory's SHA512SUMS (and run make e2e)
GUEST_IMAGE_RELEASE=20261130-2678
GUEST_IMAGE_SHA512_amd64=34df5beb4e112480ee30c205083cc0890ca2b9f27471b15dcf183799c3c5a547ce0b5fa75fcf1447a353ba077a9da1fee2820ef147027a977c57ffc3f8fe7af0
GUEST_IMAGE_SHA512_arm64=cb7b8eeebba4ba932fbae212e4753d01ea6df1886d896ce8aee90200744bae7ef9b737de117ac9c3fd89b65a1c282f0fbaf3143769d00c619390c9c3117c052f
A=$(dpkg --print-architecture)                       # amd64 | arm64
case $A in amd64) QS=qemu-system-x86; ML=x86_64-linux-gnu; SL=amd64; QA=x86_64 ;;
           arm64) QS=qemu-system-arm; ML=aarch64-linux-gnu; SL=arm64; QA=aarch64 ;;
    *) echo "deps.sh: architecture $A is not supported" >&2; exit 1 ;; esac
for t in curl gpgv xz dpkg-deb git python3 cc pkg-config; do
    command -v "$t" >/dev/null || { echo "deps.sh: missing tool '$t' (apt install curl gpgv xz-utils git python3-venv build-essential pkg-config)" >&2; exit 1; }
done
mkdir -p "$D"/{dl,qemu,guest}
cd "$D/dl"
M=https://deb.debian.org/debian
KR=${DEBIAN_KEYRING:-/usr/share/keyrings/debian-archive-keyring.gpg}
[ -f "$KR" ] || { echo "deps.sh: $KR not found (apt install debian-archive-keyring, or DEBIAN_KEYRING=…)" >&2; exit 1; }
one_hash() {  # one_hash HASH WHAT — exactly one SHA256 (64 hex digits)
    [[ $1 =~ ^[0-9a-f]{64}$ ]] || { echo "deps.sh: no unambiguous SHA256 for $2" >&2; exit 1; }
}
index() {  # index SUITE SHORT
    curl -sfo "InRelease.$2" "$M/dists/$1/InRelease"
    rm -f "InRelease.$2.ok"
    # only the SIGNED content is parsed (gpgv --output), never the raw file with possible unsigned additions
    gpgv --keyring "$KR" --output "InRelease.$2.ok" "InRelease.$2" 2>/dev/null \
        || { echo "deps.sh: bad signature on $1/InRelease" >&2; exit 1; }
    local h
    h=$(awk -v F="main/binary-$A/Packages.xz" '/^SHA256:/{s=1;next} /^[A-Za-z]/{s=0} s&&$3==F{print $1}' "InRelease.$2.ok")
    one_hash "$h" "Packages.xz ($1)"
    # by-hash (like apt): the mirror's CDN may serve a Packages.xz newer or older than the cached InRelease
    curl -sfo "Packages.$2.xz" "$M/dists/$1/main/binary-$A/by-hash/SHA256/$h"
    echo "$h  Packages.$2.xz" | sha256sum -c --strict --quiet || { echo "deps.sh: SHA256 of Packages.xz ($1)" >&2; exit 1; }
    xz -dc "Packages.$2.xz" >"Packages.$2"
}
index trixie-backports bpo
index trixie main
fetch() {  # fetch INDEX PACKAGE
    local f h
    f=$(awk -v P="$2" '$1=="Package:"{x=($2==P)} x&&$1=="Filename:"{print $2;exit}' "Packages.$1")
    h=$(awk -v P="$2" '$1=="Package:"{x=($2==P)} x&&$1=="SHA256:"{print $2;exit}' "Packages.$1")
    [ -n "$f" ] && [ -n "$h" ] || { echo "deps.sh: package $2 not in $1" >&2; exit 1; }
    one_hash "$h" "$2"
    [[ $f =~ ^pool/[A-Za-z0-9._+~/-]+\.deb$ ]] || { echo "deps.sh: unexpected file name $f" >&2; exit 1; }
    [ -f "$(basename "$f")" ] || curl -sfO "$M/$f"
    echo "$h  $(basename "$f")" | sha256sum -c --strict --quiet || { echo "deps.sh: SHA256 of $(basename "$f") does not match" >&2; exit 1; }
    dpkg-deb -x "$(basename "$f")" "$D/qemu"
}
QV=$(awk -v P="$QS" '$1=="Package:"{x=($2==P)} x&&$1=="Version:"{print $2;exit}' Packages.bpo)
dpkg --compare-versions "${QV:-0}" ge 1:10.1.1 || { echo "deps.sh: $QS in trixie-backports is $QV, need >= 10.1.1" >&2; exit 1; }
# QEMU + whatever it needs that this system does not have (a minimal WSL/Lima Debian lacks many libraries)
python3 "$HERE/tools/deb_deps.py" --index bpo=Packages.bpo --index main=Packages.main --prefer qemu- \
    "$QS" qemu-system-common qemu-system-data seabios ipxe-qemu qemu-efi-aarch64 >packages.txt
# build dependencies of libvfio-user (headers + .pc files, also when the runtime library is installed)
for p in libjson-c-dev libjson-c5 libcmocka-dev libcmocka0; do grep -q " $p\$" packages.txt || echo "main $p" >>packages.txt; done
# QEMU's loadable modules (ui-*, audio-*, hw-display-*-gl, block-*) from the SAME build, without their libraries:
# QEMU looks for a module in QEMU_MODULE_DIR first and falls back to /usr/lib/<arch>/qemu, so a module missing
# here would be taken from a distro QEMU installed on this machine (another version: undefined symbol, abort)
for p in qemu-system-gui qemu-system-modules-opengl qemu-system-modules-spice qemu-block-extra; do
    v=$(awk -v P="$p" '$1=="Package:"{x=($2==P)} x&&$1=="Version:"{print $2;exit}' Packages.bpo)
    [ "$v" = "$QV" ] && ! grep -q " $p\$" packages.txt && echo "bpo $p" >>packages.txt
done
echo "deps.sh: unpacking $(wc -l <packages.txt) packages (QEMU $QV)"
while read -r ix p; do fetch "$ix" "$p"; done <packages.txt
( cd "$D/qemu/usr/share/qemu" && for f in ../seabios/* ../ipxe/qemu/*; do [ -e "$(basename "$f")" ] || ln -s "$f" .; done ) 2>/dev/null || true
PC=$D/qemu/usr/lib/$ML/pkgconfig
for f in "$PC"/json-c.pc "$PC"/cmocka.pc; do
    sed -i -e "s#^prefix=.*#prefix=$D/qemu/usr#" -e "s#=/usr/include#=$D/qemu/usr/include#" -e "s#=/usr/lib#=$D/qemu/usr/lib#" "$f"
done
export LD_LIBRARY_PATH=$D/qemu/usr/lib/$ML
# load modules (ui-*, audio-*, chardev-*) from this build, not from a QEMU already installed in /usr/lib
export QEMU_MODULE_DIR=$D/qemu/usr/lib/$ML/qemu
Q=$D/qemu/usr/bin/qemu-system-$QA
if ldd "$Q" | grep 'not found'; then echo "deps.sh: QEMU is missing the libraries above" >&2; exit 1; fi
# vfio-user-pci,help (not -device help, which loads every module)
"$Q" -L "$D/qemu/usr/share/qemu" -device vfio-user-pci,help 2>&1 | grep -q "^vfio-user-pci options" \
    || { echo "deps.sh: $Q has no vfio-user-pci" >&2; exit 1; }
echo "deps.sh: $("$Q" --version | head -1), vfio-user-pci OK"

# libvfio-user (pinned commit; meson and ninja pinned in a private venv)
# (versions and SHA256 of every PyPI file in tools/build-requirements.txt; pip refuses anything else)
[ -x "$D/venv/bin/meson" ] || { python3 -m venv "$D/venv"
    "$D/venv/bin/pip" -q install --require-hashes --only-binary :all: -r "$HERE/tools/build-requirements.txt"; }
[ -d "$D/src-libvfio-user" ] || git clone -q https://github.com/nutanix/libvfio-user.git "$D/src-libvfio-user"
cd "$D/src-libvfio-user"
git fetch -q origin "$LIBVFIO_USER_REV" 2>/dev/null || true
git checkout -q "$LIBVFIO_USER_REV"
[ "$(git rev-parse HEAD)" = "$LIBVFIO_USER_REV" ] || { echo "deps.sh: libvfio-user is not at $LIBVFIO_USER_REV" >&2; exit 1; }
PATH=$D/venv/bin:$PATH PKG_CONFIG_PATH=$PC meson setup --wipe build --prefix="$D/vfu" -Dbuildtype=release -Drpath=enabled >/dev/null
PATH=$D/venv/bin:$PATH ninja -C build install >/dev/null
VFU=$D/vfu "$HERE/vfu/build.sh"

# guest image
cd "$D/guest"
G=debian-13-generic-$SL.qcow2                         # the name emu.sh looks for
if [ -n "${EMU_IMAGE_URL:-}" ]; then
    # your own choice of release (e.g. .../trixie/latest): checked only against that server's SHA512SUMS
    U=$EMU_IMAGE_URL SRC=$G
    curl -sfLo SHA512SUMS "$U/SHA512SUMS"
    H=$(awk -v F="$SRC" '$2==F{print $1}' SHA512SUMS)
    echo "deps.sh: WARNING: EMU_IMAGE_URL — the guest image is checked against $U/SHA512SUMS, not against this repository" >&2
else
    U=https://cloud.debian.org/images/cloud/trixie/$GUEST_IMAGE_RELEASE SRC=debian-13-generic-$SL-$GUEST_IMAGE_RELEASE.qcow2
    H=GUEST_IMAGE_SHA512_$SL; H=${!H}
fi
[[ $H =~ ^[0-9a-f]{128}$ ]] || { echo "deps.sh: no SHA512 for $SRC" >&2; exit 1; }
if [ -f "$G" ] && ! echo "$H  $G" | sha512sum -c --strict --quiet 2>/dev/null; then
    echo "deps.sh: $G is not $SRC — downloading again" >&2
    rm -f "$G"
fi
if [ ! -f "$G" ]; then curl -sfLo "$G.part" "$U/$SRC"; mv "$G.part" "$G"; fi
echo "$H  $G" | sha512sum -c --strict --quiet \
    || { echo "deps.sh: SHA512 of $G ($U/$SRC) does not match — refusing to use it" >&2; rm -f "$G"; exit 1; }
echo "deps.sh: done -> $D (QEMU $QV, libvfio-user $LIBVFIO_USER_REV, card_vfu, $SRC)"
