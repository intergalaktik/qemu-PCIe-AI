# 1. Install on Linux (x86_64)

Reference platform: **Debian 13 (trixie)** on x86_64. Ubuntu 25.10 or newer works the same way. The emulator
needs **QEMU ≥ 10.1.1**, because the vfio-user PCI client (`-device vfio-user-pci`) was added in QEMU 10.1.
Debian 13 itself ships QEMU 10.0, so `deps.sh` takes QEMU from **trixie-backports**.

## Option A — without root (recommended)

Only a few standard tools must be installed system-wide:

```sh
sudo apt update
sudo apt install ca-certificates git curl gpgv xz-utils python3 python3-venv build-essential pkg-config debian-archive-keyring
git clone https://github.com/intergalaktik/qemu-PCIe-AI.git
cd qemu-PCIe-AI
./deps.sh
```

`deps.sh` puts everything into `.deps/` inside the repository (or the directory given as the first argument,
or `EMU_DEPS`):

- QEMU from trixie-backports, plus every library QEMU needs that your system does not already have,
  SeaBIOS, iPXE and the arm64 UEFI firmware — downloaded as `.deb` files and **unpacked** (`dpkg-deb -x`);
  nothing is installed system-wide and no package scripts run;
- libvfio-user, built from a pinned git commit with meson/ninja from a private venv;
- `vfu/card_vfu`, the vfio-user server of the emulator;
- the Debian 13 generic cloud image for the guest (about 400 MB).

`deps.sh` verifies the Debian `InRelease` signature with `gpgv` and checks each package against its SHA-256.
The default guest image is a dated Debian release. Its SHA-512 is pinned in `deps.sh`.
Only a custom `EMU_IMAGE_URL` uses the download server's `SHA512SUMS` (see [SECURITY.md](../SECURITY.md)).

![deps.sh output](images/term_host_deps.png)

Running `make deps` calls the same script. It reuses a matching guest image even when a newer Debian
release is available. After installation, run [Blink in QEMU](11-testing.md#blink-in-qemu) with
`make blink PROFILE=pcie` or `make blink PROFILE=m2`.

## Option B — with root

```sh
sudo apt install -t trixie-backports qemu-system-x86
sudo apt install libjson-c-dev libcmocka-dev meson ninja-build build-essential pkg-config
git clone https://github.com/nutanix/libvfio-user && cd libvfio-user
meson setup build && ninja -C build && sudo ninja -C build install && cd ..
VFU=/usr/local ./vfu/build.sh
curl -LO https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-amd64.qcow2
QEMU=qemu-system-x86_64 ./emu.sh --profile pcie --image debian-13-generic-amd64.qcow2
```

(trixie-backports must be in your apt sources: `deb http://deb.debian.org/debian trixie-backports main`.)

## KVM

`emu.sh` uses KVM when `/dev/kvm` is writable by you (add yourself to the `kvm` group and log in again):

```sh
sudo usermod -aG kvm $USER
```

Without KVM it falls back to TCG (software emulation). TCG is slower — the guest needs about 2–3 minutes to
reach the login prompt on the first boot — but LEDs and buttons behave the same. Force a mode with
`EMU_ACCEL=kvm` or `EMU_ACCEL=tcg`.

Next: [start the emulator](05-running.md).
