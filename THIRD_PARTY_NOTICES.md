# Third-party notices

The code in this repository is licensed under the BSD 3-Clause License (see [LICENSE](LICENSE)), with one
exception: `rtl/chili/Makefile`, `rtl/chili/a7rc_emu/VUserMain2.cpp`, `rtl/eerie/Makefile` and
`rtl/eerie/tb_eerie.sv` are GPL-3.0-or-later ([rtl/chili/COPYING](rtl/chili/COPYING)), because they build, link or
instantiate the GPL-3.0+ pcieVHost/VProc RC model.
Every source file carries an `SPDX-License-Identifier` header.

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

Used only by `--backend chili` (phase 2 step 2, `rtl/chili/`), from the user's own checkout, **not included**:

| Component | Author | License | How it is used |
|---|---|---|---|
| [openCologne-PCIE](https://github.com/chili-chips/openCologne-PCIE) | Chili.CHIPS | BSD-3-Clause (RTL, firmware, `ep-link-test.c`) | Verilator builds the EP core from the user's checkout (`make -C rtl/chili CHILI=...`) |
| openPCIE_BFM (submodule of openCologne-PCIE) | Chili.CHIPS | BSD-3-Clause; pcieVHost and VProc GPL-3.0-or-later | the RC model; `a7rc_check.cpp` and headers are symlinked from the checkout at build time |
| [LitePCIe](https://github.com/enjoy-digital/litepcie) | Enjoy-Digital | BSD-2-Clause | `rtl/chili/guest_litepcie.sh` clones it at a pinned revision and builds `litepcie.ko`/`litepcie_util` for the guest; `litepcie_util-warmup.patch` is a small change to `litepcie_util.c` |
| Debian kernel headers 6.12.118+deb13 | Debian / Linux contributors | GPL-2.0 | downloaded with `apt-get download` to build `litepcie.ko` for the guest; not distributed |

Used only by `--backend eerie` (`rtl/eerie/`), from the user's own checkout, **not included**:

| Component | Author | License | How it is used |
|---|---|---|---|
| [pci_eerie](https://github.com/goran-mahovlic/pci_eerie) (branch `gatemate-w8`) | pci_eerie contributors | CERN-OHL-P-2.0 | Verilator builds the W8 endpoint core and `eerie_bar0_app` from the user's checkout (`make -C rtl/eerie EERIE=...`); with `MSI=1` a sed-edited copy of `eerie_w8_core.v` goes to `rtl/eerie/obj-msi/`, not into the repository |
| openPCIE_BFM | Chili.CHIPS | BSD-3-Clause; pcieVHost and VProc GPL-3.0-or-later | the same RC model and checkout as `--backend chili`; `tb_eerie.sv` instantiates `RCPIPEx1__pcieVHost` and `pipe_phy_core` |

`rtl/chili/a7rc_emu/VUserMain2.cpp` follows parts of openPCIE_BFM `3.sw/a7rc/VUserMain2.cpp` (link profile
constants, start-up sequence), whose notice is:

> Copyright (c) 2025-2026 Chili.CHIPS. Redistribution and use in source and binary forms, with or without
> modification, are permitted provided that the following conditions are met: 1. Redistributions of source code
> must retain the above copyright notice, this list of conditions and the following disclaimer. 2. Redistributions
> in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in
> the documentation and/or other materials provided with the distribution. 3. Neither the name of the copyright
> holder nor the names of its contributors may be used to endorse or promote products derived from this software
> without specific prior written permission. THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
> "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF
> MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR
> CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
> (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR
> BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR
> TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF
> THE POSSIBILITY OF SUCH DAMAGE.

No other code from openCologne-PCIE, openPCIE_BFM or other GPL projects is included. The register levels
`led_only` and `led_blink` only describe the observable behaviour of an existing bitstream.

## Board artwork

The board images in `profiles/*/board.png`, `profiles/*/overlay/*.png` and `profiles/*/preview_*.png`
are rendered from the KiCad designs of the ulx5-PCIe-1x card and the ULX5M-M2 module.

The board artwork is © 2026 Intergalaktik d.o.o. and is licensed under the same **BSD 3-Clause License** as
the code (see [LICENSE](LICENSE)). The screenshots in `docs/images/` were taken from the running emulator,
contain this artwork and are under the same license.
