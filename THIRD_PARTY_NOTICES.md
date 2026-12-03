# Third-party notices

The code in this repository is licensed under the BSD 3-Clause License (see [LICENSE](LICENSE)).
Every source file carries an `SPDX-License-Identifier: BSD-3-Clause` header.

The emulator uses the following third-party software. **None of it is copied into this repository.**
`deps.sh` downloads it from its upstream source on the user's machine (Debian archive, GitHub, PyPI).

| Component | Author | License | How it is used |
|---|---|---|---|
| [libvfio-user](https://github.com/nutanix/libvfio-user) | Nutanix | BSD-3-Clause | built from git at revision `36e7d004965182d4e13a159a14c590c00a88c029` by `deps.sh`; `card_vfu` links to it dynamically |
| [QEMU](https://www.qemu.org/) | QEMU contributors | GPL-2.0 | separate process (`qemu-system-*`), talks to `card_vfu` over the vfio-user socket; **not distributed** — `deps.sh` downloads the Debian trixie-backports package |
| [SeaBIOS](https://www.seabios.org/) | SeaBIOS contributors | LGPL-3.0 | x86 guest firmware loaded by QEMU; Debian package, not distributed |
| [iPXE](https://ipxe.org/) | iPXE contributors | GPL-2.0 | QEMU network option ROMs; Debian package, not distributed |
| [EDK2 / qemu-efi-aarch64](https://github.com/tianocore/edk2) | TianoCore contributors | BSD-2-Clause-Patent | arm64 guest UEFI firmware; Debian package, not distributed |
| [Debian cloud image](https://cloud.debian.org/images/cloud/) | Debian project | DFSG-free (various) | guest operating system; downloaded by the user, not distributed |
| [json-c](https://github.com/json-c/json-c) | json-c contributors | MIT | build/runtime dependency of libvfio-user; Debian package |
| [cmocka](https://cmocka.org/) | cmocka contributors | Apache-2.0 | build dependency of libvfio-user; Debian package |
| [Meson](https://mesonbuild.com/), [Ninja](https://ninja-build.org/) | Meson / Ninja developers | Apache-2.0 | build tools for libvfio-user, installed from PyPI into a private venv |
| [Pillow](https://python-pillow.org/) | Jeffrey A. Clark and contributors | MIT-CMU | only `tools/board_from_kicad.py` and its test |
| [Playwright for Python](https://playwright.dev/python/) | Microsoft | Apache-2.0 | only the browser test and `tools/capture_docs.py` |
| [pyte](https://github.com/selectel/pyte) | pyte contributors | LGPL-3.0 | only `tools/capture_docs.py` (terminal screenshots for the docs); optional, not distributed |

No code from openCologne-PCIE, openPCIE_BFM or other GPL projects is included. The register levels
`led_only` and `led_blink` only describe the observable behaviour of an existing bitstream.

## Board artwork

The board images in `profiles/*/board.png`, `profiles/*/overlay/*.png` and `profiles/*/preview_*.png`
are rendered from the KiCad designs of the ulx5-PCIe-1x card and the ULX5M-M2 module.

The board artwork is © 2026 Intergalaktik d.o.o. and is licensed under the same **BSD 3-Clause License** as
the code (see [LICENSE](LICENSE)). The screenshots in `docs/images/` were taken from the running emulator,
contain this artwork and are under the same license.
