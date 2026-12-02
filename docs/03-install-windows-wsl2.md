# 3. Install on Windows 11 (WSL2)

> **Status: not yet verified on Windows.** These steps follow the standard WSL2 setup; there are no
> Windows screenshots yet. Reports and screenshots are welcome — please open an issue.

QEMU's vfio-user client only exists on Linux, so on Windows the emulator runs inside **WSL2** (a real Linux
kernel in a light VM). The browser stays on Windows.

1. In PowerShell as administrator:
   ```powershell
   wsl --install -d Debian
   ```
   Restart if asked, then open the *Debian* app and create a user.
2. Inside Debian (WSL):
   ```sh
   sudo apt update
   sudo apt install git curl gpgv xz-utils python3 python3-venv build-essential pkg-config debian-archive-keyring
   git clone https://github.com/intergalaktik/qemu-PCIe-AI.git && cd qemu-PCIe-AI
   ./deps.sh
   ./emu.sh --profile pcie
   ```
   WSL's Debian image is minimal; `deps.sh` resolves and unpacks every library QEMU needs that is missing.
3. Open **http://localhost:8765/** in a Windows browser — WSL2 forwards `localhost` to Windows.
4. KVM: WSL2 on Windows 11 x86_64 supports nested virtualization; if `/dev/kvm` exists and is writable,
   `emu.sh` uses it, otherwise TCG. On Windows on ARM only TCG is available.

Keep the repository inside the WSL file system (`~/…`), not under `/mnt/c`, for speed and for the unix sockets.

Next: [start the emulator](05-running.md).
