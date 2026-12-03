# 2. Install on Raspberry Pi 5 / Compute Module 5 (arm64)

> **Status:** verified on a Raspberry Pi CM5 (2 GB, Debian 13 trixie, arm64) **with KVM**: `./deps.sh` without root,
> then `./e2e_qemu.sh` for both boards — every check PASS, the guest reaches `lspci` in about 25 s.
> The screenshots in these docs were taken on x86_64; the GUI and the guest console look the same on arm64.

Raspberry Pi OS trixie ships QEMU 10.0 without the vfio-user client, so `deps.sh` takes **QEMU 11 from
trixie-backports**, exactly as on x86_64:

```sh
sudo apt install git curl gpgv xz-utils python3 python3-venv build-essential pkg-config debian-archive-keyring
git clone https://github.com/intergalaktik/qemu-PCIe-AI.git && cd qemu-PCIe-AI
./deps.sh                    # arm64 packages: qemu-system-arm, qemu-efi-aarch64, debian-13-generic-arm64.qcow2
./emu.sh --profile m2        # the architecture is chosen automatically (aarch64, -machine virt, UEFI)
```

With root instead: `sudo apt install -t trixie-backports qemu-system-arm qemu-efi-aarch64`, then libvfio-user
as in [Linux option B](01-install-linux.md#option-b--with-root).

- **KVM:** with your user in the `kvm` group the guest runs with `-cpu host` (`EMU_ACCEL=tcg` forces emulation,
  about 8× slower).
- **INTx under KVM:** QEMU routes the legacy interrupt through KVM and reports the guest's EOI on an eventfd that
  libvfio-user does not read. `card_vfu` therefore re-arms INTx when the card drops the line or when the guest
  re-enables INTx in the Command register, so every button press and release reaches the guest.
- **Memory:** a 2 GB board has room for the default 1 GB guest only if `/tmp` is not a large tmpfs in use; if
  the kernel kills QEMU (`Killed` on the console), start with `EMU_MEM=768M`.
- **UEFI firmware:** `emu.sh` uses `.deps/qemu/usr/share/qemu-efi-aarch64/QEMU_EFI.fd` (from `deps.sh`) or the
  system file `/usr/share/qemu-efi-aarch64/QEMU_EFI.fd`; `EMU_EFI=<file>` overrides both.
- **Guest examples under KVM:** every register access in `guest/` is a single 32-bit load/store through
  `ctypes` (`guest/bar.py`). KVM on arm64 cannot emulate some instructions on MMIO (for example the ones
  `struct.pack_into` may use) and the guest would get `SIGBUS`; keep that in mind for your own scripts.
- **GUI on the Pi's own screen:** `chromium --kiosk http://127.0.0.1:8765/`.
- **Disk space:** QEMU's `snapshot=on` writes a temporary overlay to `/var/tmp`; it needs a writable `/var/tmp`.

Next: [start the emulator](05-running.md).
