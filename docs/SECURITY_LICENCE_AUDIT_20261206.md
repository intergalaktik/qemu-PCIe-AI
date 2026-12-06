# Security and licence audit — 2026-12-06

**Scope:** the public repository `intergalaktik/qemu-PCIe-AI`, the **whole history** (all 15 commits on all refs,
`10029be` … `a655510`) and the working tree at `a655510`. Task TASK-6371.

**Verdict:** **no secrets anywhere in the history.** No guest images, QEMU sources or other GPL-2.0 code are in
the repository. Five small issues in the working tree were fixed in the commit that adds this report. Nothing in
the history needs to be rewritten, and no key needs to be rotated.

## 1. Method

| Check | Tool / command | Result |
|---|---|---|
| Secret scanners, all refs | `gitleaks 8.21.2 git --log-opts=--all` | 1 hit, **false positive** (see 2.1) |
| | `trufflehog 3.88.0 git file://… --no-verification` | 0 verified, 0 unverified |
| Pattern grep over `git log -p --all --text` (86 500 lines) | private keys, GitHub / OpenAI-style / Slack / AWS token prefixes, password assignments, private LAN ranges, the tailnet range `100.64.0.0/10` and `ts.net` names, absolute home-directory paths (Linux and macOS), user and host names of the lab, e-mail addresses | see 2.2 |
| Every blob in the history (242 blobs, `git rev-list --all --objects`) | size, binary content, file type, PNG `tEXt`/`zTXt`/`iTXt`/`eXIf` chunks | largest 1.3 MB (board PNGs); no non-PNG binary; 0 PNG metadata chunks |
| Every terminal / log screenshot ever committed (15 PNGs, incl. both versions of `term_host_make_test.png`) | viewed one by one | only `~/qemu-PCIe-AI` paths, `root@emu-guest`, 127.0.0.1, `/run/user/1000`; the guest password shown is a random per-run throw-away |
| Deleted files in the history | `git log --all --diff-filter=D` | none |
| CI | `.github/workflows/test.yml` | `permissions: contents: read`, actions pinned by SHA, `pull_request` (not `pull_request_target`), no secrets used |

## 2. Secrets and personal data

### 2.1 Scanner hit (false positive)

| Commit | File:line | Rule | Why it is not a secret |
|---|---|---|---|
| `a7786a2` | `tests/test_card.py:262` | gitleaks `generic-api-key` | `dGhlIHNhbXBsZSBub25jZQ==` is base64 of "the sample nonce", the `Sec-WebSocket-Key` test vector of RFC 6455 §1.3 |

It is listed in `.gitleaksignore` (history and working-tree fingerprints) so later scans stay quiet.

`gitleaks dir .` on a working copy after `deps.sh` also reports `.deps/qemu/usr/share/qemu-efi-aarch64/PkKek-1-snakeoil.key`:
the public Secure Boot test key that Debian ships in `qemu-efi-aarch64`. It lives in the ignored `.deps/` directory, is
downloaded on the user's machine and has never been committed.

### 2.2 Grep findings

| What | Where | Assessment |
|---|---|---|
| Private keys, API tokens, passwords | — | **none**. The guest root password is generated per run (`secrets.token_urlsafe(9)`); SSH password login in the guest is off |
| Lab IP addresses (`192.168.*`, tailnet `100.64.0.0/10`) | — | **none**. The only addresses are `127.0.0.1` and `10.0.2.2` (QEMU user-network default gateway) |
| Absolute home-directory paths, lab user and host names | — | **none** in the history |
| `$HOME/app/raid/...` (local directory layout, no user name) | build defaults in `a7786a2`…`9540ca9` | removed from the working tree in `d8cc03a`; still in old commits. Not a secret, no user or host name → **accepted, no rewrite** |
| E-mail addresses | commit metadata and `Co-Authored-By` trailers | only commit authors and `noreply@anthropic.com`. Commit `43a2c6c` has the author `REGOC AI <regoc_ai@intergalaktik.hr>` (the company's automation identity) — a commit author, allowed by the audit brief; noted for the owner |
| Internal tracker references (`TASK-63xx`, `PRJ-051`, internal finding names) | docs, comments | task numbers are kept as provenance; `PRJ-051` and the internal finding names were replaced by plain English (fix F2) |

## 3. Licences

The repository is **BSD-3-Clause** (`LICENSE`, © 2026 Intergalaktik d.o.o.), with two GPL-3.0-or-later files
that build and link the GPL RC model (see `THIRD_PARTY_NOTICES.md`).

| Component | Licence | How it is included | Compatible? |
|---|---|---|---|
| Emulator code (`card.py`, `card_desc.py`, `cmproto.py`, `rtl_backend.py`, `vfu/card_vfu.c`, `guest/`, `tools/`, `tests/`, scripts, `rtl/card_io/*`) | BSD-3-Clause | own code, every source file has an SPDX header (checked by `tests/test_repo_hygiene.py`) | yes |
| `rtl/chili/Makefile`, `rtl/chili/a7rc_emu/VUserMain2.cpp` | GPL-3.0-or-later (+ BSD-3 notice of the parts that follow openPCIE_BFM) | own code; `rtl/chili/COPYING` is the GPL-3.0 text | yes — separate files; the GPL binary is built only on the user's machine and not distributed |
| QEMU | GPL-2.0 | **not in the repository**: separate process; `deps.sh` downloads the Debian trixie-backports package. No QEMU source or header is copied (no QEMU copyright line in any tracked file) | yes (no linking, no copy) |
| libvfio-user (Nutanix) | BSD-3-Clause | **reference**: `deps.sh` clones a pinned revision and builds it locally; `card_vfu` links it dynamically. Not copied | yes |
| SeaBIOS / iPXE / EDK2 firmware | LGPL-3.0 / GPL-2.0 / BSD-2-Clause-Patent | Debian packages loaded by QEMU on the user's machine; not in the repository | yes (not distributed) |
| Debian cloud image (guest) | DFSG-free, various | downloaded by `deps.sh` with a pinned SHA-512; **no qcow2/img in the history** (largest blob 1.3 MB); `*.qcow2`, `*.img`, `*.iso` now in `.gitignore`, test `test_no_guest_images` | yes (not distributed) |
| openCologne-PCIE (Chili.CHIPS) — "chili" RTL | BSD-3-Clause (`LICENSE` of the checkout, REUSE.toml) | **reference only**: the user's own checkout via `make -C rtl/chili CHILI=...`; not a submodule, no RTL copied | yes |
| openPCIE_BFM (submodule of openCologne-PCIE) | BSD-3-Clause; pcieVHost/VProc (Simon Southwell) GPL-3.0-or-later | `a7rc_check.cpp` and 4 headers are **symlinked at build time** from the user's checkout and are in `rtl/chili/.gitignore` (never committed) | yes |
| LitePCIe (Enjoy-Digital) | BSD-2-Clause | `guest_litepcie.sh` clones a pinned revision; `litepcie_util-warmup.patch` is our 5-line change, now with an SPDX header (BSD-2-Clause, the licence of the patched file) | yes |
| Debian kernel headers (guest module build) | GPL-2.0 | `apt-get download` on the user's machine; not distributed | yes |
| Verilator-generated C++ (`obj_*`) | Verilator permits any licence for its output; runtime LGPL-3.0 / Artistic-2.0 | build output, ignored (`obj_*/`), never committed | yes |
| `rtl/card_io/card_io.sv`, `card_bar0.sv` | BSD-3-Clause | generated by our own `tools/gen_card_io.py` from `maps/`, header carries SPDX | yes |
| Web GUI (`gui/`) | BSD-3-Clause | no bundled fonts or images; CSS names IBM Plex / DejaVu fonts by name only (system fonts, nothing loaded from the network) | yes |
| Board artwork and screenshots (`profiles/*/*.png`, `docs/images/`) | BSD-3-Clause, © Intergalaktik d.o.o. | rendered from the company's own KiCad designs (THIRD_PARTY_NOTICES.md) | yes |
| Python test tools (Pillow, Playwright, pyte) | MIT-CMU / Apache-2.0 / LGPL-3.0 | installed by the user / CI; not in the repository | yes |

## 4. Fixes in this commit

| # | Issue | Fix |
|---|---|---|
| F1 | `rtl/chili/litepcie_util-warmup.patch` had no licence header | SPDX header `BSD-2-Clause` before the diff; checked that `patch -p1` still applies it to LitePCIe `2d7377ad` |
| F2 | internal project code and internal finding names in `docs/ADR-EMU-0002-rtl-backend.md` and `rtl/chili/README.md` | replaced by plain English |
| F3 | nothing stopped a guest disk image from being committed | `*.qcow2`, `*.img`, `*.iso` in `.gitignore` |
| F4 | scanner false positive would recur in every scan | `.gitleaksignore` with the RFC 6455 fingerprint |
| F5 | licence/leak rules were only checked by hand | `tests/test_repo_hygiene.py` (part of `make test`, also in CI): SPDX on every source file, GPL only in the two listed files, licence files present, no disk images, no file > 2 MB, no absolute home-directory paths, no private LAN addresses, private keys or common token prefixes |

## 5. Recommendations for the owner (not done by this audit)

- Enable GitHub **secret scanning and push protection** for the repository (Settings → Code security).
- The deploy key used for pushes should stay **repository-scoped** and outside the working tree (it is).
- Re-run `gitleaks git --log-opts=--all` before every release tag.
