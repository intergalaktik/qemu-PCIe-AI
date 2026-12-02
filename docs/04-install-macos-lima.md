# 4. Install on macOS (Lima)

> **Status: not yet verified on macOS.** These steps follow the standard Lima setup; there are no macOS
> screenshots yet. Reports and screenshots are welcome — please open an issue.

QEMU's vfio-user client only exists on Linux, so on macOS the emulator runs inside a **Lima** Linux VM.
The browser stays on macOS.

1. Install Lima and start a Debian 13 VM:
   ```sh
   brew install lima
   limactl start --name emu template://debian-13
   limactl shell emu
   ```
2. Inside the VM (arm64 on Apple silicon, x86_64 on Intel Macs):
   ```sh
   sudo apt update
   sudo apt install git curl gpgv xz-utils python3 python3-venv build-essential pkg-config debian-archive-keyring
   git clone https://github.com/intergalaktik/qemu-PCIe-AI.git && cd qemu-PCIe-AI
   ./deps.sh
   ./emu.sh --profile m2
   ```
   On Apple silicon this is the arm64 path described in [Raspberry Pi / arm64](02-install-raspberry-pi.md).
3. Lima forwards ports of the VM to macOS: open **http://localhost:8765/** in Safari or Chrome.
4. Speed: nested virtualization (KVM inside the Lima VM) needs an M3 or newer chip with macOS 15; on M1/M2 and
   Intel Macs the guest runs under TCG (2–3 minutes to the login prompt).

Next: [start the emulator](05-running.md).
