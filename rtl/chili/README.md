# rtl/chili — the openCologne-PCIE core as the emulator's card (ADR-EMU-0002 step 2)

`emu.sh --backend chili` runs **the RTL the bitstream is built from** — chili-chips openCologne-PCIE: MAC, DLL, TL,
config space, the SOC with its firmware image, BAR2 Burst PIO, the LitePCIe DMA, MSI — under Verilator, at its PIPE,
behind the openPCIE_BFM RC model (pcieVHost, VProc node 2). The guest sees the core's own IDs and BARs, its MMIO
becomes TLPs, the core's DMA reads and writes guest RAM, its MSI MWr becomes an MSI in the guest.

```
QEMU guest ── vfio-user ──► vfu/card_vfu --cmp-v2 ── CMP v2 ──► rtl/chili/run/Vtb (this directory)
                             (libvfio-user, DMA via          a7rc_emu/VUserMain2.cpp: CMP -> pcieVHost TLPs
                              vfu_addr_to_sgl/vfu_sgl_get)   tb.sv: RCPIPEx1__pcieVHost ─PIPE─ chili pcie_top
```

Licence: `Makefile` and `a7rc_emu/VUserMain2.cpp` are **GPL-3.0-or-later** (they build and link pcieVHost and
VProc, GPL-3.0+; text in [COPYING](COPYING)); `VUserMain2.cpp` keeps Chili.CHIPS' BSD-3-Clause notice for the parts
that follow the BFM's A7RC tester. `guest_litepcie.sh` is BSD-3-Clause; `litepcie_util-warmup.patch` changes
LitePCIe's `litepcie_util.c` (BSD-2-Clause, Enjoy-Digital). The chili RTL, firmware and BFM are not in this
repository: they are built here from the user's checkout.

## Build

```
git clone --recursive https://github.com/chili-chips/openCologne-PCIE.git chili
git -C chili checkout 3b796bd && git -C chili submodule update --init --recursive
make -C rtl/chili prepare CHILI=$PWD/chili     # PLUS_EDUBOS5, PLUS_BAR2_BURSTPIO, PLUS_DMA = 1'b1 (upstream: 0/0/0)
make -C rtl/chili CHILI=$PWD/chili             # Verilator from PATH, or OSS=<oss-cad-suite bin dir>
cat rtl/chili/run/BUILD_INFO                   # commit, PLUS_* options, firmware sha256, BFM commit
```

Without `CHILI` the build stops with that hint, and with any of `PLUS_EDUBOS5`, `PLUS_BAR2_BURSTPIO`, `PLUS_DMA`
at `1'b0` it stops and names `make prepare`. Since chili `842cb44` (2026-12-07) upstream builds without the CPU,
BAR2 and DMA (all three 0); the emulator needs all three: the firmware answers BAR0 and the doorbell, BAR2 is
Burst PIO, the DMA and MSI tests need the DMA. `prepare` is the only change made to the checkout. The build also writes
into the checkout (`5.sim/obj/verilator_rtl_emu`) and symlinks the BFM's checker sources into `a7rc_emu/`
(ignored by git). `emu.sh --backend chili` rebuilds when `CHILI` is set and otherwise uses the built `run/` as it is.

The build calls the checkout's own `5.sim/Makefile` (`EP=rtl IFACE=pipe CPU=rtl`), only with `A7RC_DIR` pointing to
`a7rc_emu/`, so the RC program is ours and the spec checker (`a7rc_check.cpp`, symlinked) is the BFM's. The RTL,
`4.build/sw_build/firmware.hex` and the BFM are the checkout's, unchanged.

Used on 2026-12-06 (TASK-6366): branch `emu-50c0fb7-dma` = chili `50c0fb7` (origin/main; the H bit of TASK-6363 is
`50c0fb7` + a PHY-only TX_AMP patch, which is below the PIPE) + `PLUS_DMA = 1'b1` in `2.rtl/top_pkg.sv` (what
`make prepare` does; the DMA is off by default upstream). BFM `c823923`.

Used since 2026-12-08 (TASK-6384): branch `emu-3b796bd` = chili `3b796bd` (origin/main 2026-12-08: Hot Reset and
Disabled, TL.MALFORMED per DW, eduBOS5 `soc_if`) + `PLUS_EDUBOS5 = PLUS_BAR2_BURSTPIO = PLUS_DMA = 1'b1` (`make
prepare`, commit `6104efc`). BFM `e79f3b1` (the checkout's submodule; its spec checker now has 67 rules).
`firmware.hex` is byte-identical to the 50c0fb7 one (sha256 3572744…).

## The guest's driver: LitePCIe's litepcie.ko

The emulator's Debian 13 guest kernel has no `CONFIG_VFIO_NOIOMMU`, so a user-space driver (vfio-pci without an
IOMMU) cannot get the card's MSI there. The guest runs instead what chili's DMA was made for, **LitePCIe's own
Linux driver and `litepcie_util`** (chili `2.rtl/8.dma/README.md`: copy `csr.h`/`soc.h`, bind with `new_id`):

```
rtl/chili/guest_litepcie.sh        # part of make: apt-get download the guest kernel's headers (6.12.118+deb13),
                                   # LitePCIe 2d7377a + chili csr.h/soc.h -> run/litepcie.ko, run/litepcie_util
```

The driver is unchanged. `litepcie_util` has one patch (`litepcie_util-warmup.patch`): `dma_test` checks the data
after `$LITEPCIE_WARMUP_LOOPS` loops of its 256-buffer ring, default 128 as upstream; the demo uses 2 (128 loops
are 256 MB of DMA, about an hour of wall time at ~1 ms simulated per second). Without a driver, `chili_test.py
--access sysfs` reaches config space and the BARs through sysfs (IDs, PIO, Burst PIO); with litepcie.ko bound,
its doorbell and bme tests count MSIs from `/proc/interrupts`.

## Run

```
./emu.sh --backend chili [--demo]           # guest /opt/emu: chili_test.py, ep-link-test (lab program),
                                            # litepcie.ko, litepcie_util; --demo runs chili_demo.sh
./e2e_qemu.sh OUT --backend chili           # whole chain with a verdict (15–40 min under TCG)
python3 tools/run_chili.py [tests]          # no QEMU: cmproto.ClientV2 plays card_vfu, guest RAM in a bytearray
python3 -m unittest -v tests.test_chili_rtl # the same, as unit tests (8, about 15 s)
```

Logs (`EMU_LOG`, default `logs/`): `chili-<time>.jsonl` — the RTL witness, one line per TLP-level event with
simulated time (`rd`/`wr` with `lat_sim_ns` and `lat_us`, `cfg_rd`/`cfg_wr`, `dma_rd`/`dma_wr` with `adr`, `len`,
`crc32`, `msi`, `msi_marker`, `msi_enable`); `chili-<time>.rtl_sim.log` — the console, ending with the counters,
the simulation speed and the BFM spec checker's table (64 PCIe 2.1 rules).

## What the RC program does (a7rc_emu/VUserMain2.cpp)

- Start-up: trains the link (Artix-7 RC profile, as the A7RC tester), waits for the firmware, enumerates as a BIOS
  would (IDs, BAR sizing, BAR0 at 0x80000000, BAR2 at 0x80010000 — internal bus addresses), Memory Space Enable,
  Max_Payload_Size 256. Then it listens on `EMU_CMP` and answers HELLO v2 with the RTL's VID:DID, BAR sizes, MSI and
  Vendor-Specific capability offsets, class and subsystem.
- `RD`/`WR` (BAR0, BAR2; 1/2/4/8 bytes) → MRd/MWr (byte enables from size and alignment); a read runs the link until
  its CplD (UR/CA → all ones, as a real RC).
- `CFG_RD`/`CFG_WR` → CfgRd0/CfgWr0: the guest's Command register (Memory Space, **Bus Master Enable**), and the
  Vendor-Specific capability (the link counters `ep-link-test` reads and clears).
- `IRQ_MODE msi` → the RTL's MSI capability gets a sentinel address `0xFEE00000`/data `0x4D51` and MSI Enable. The
  RTL's MWr to the sentinel becomes an `IRQ` frame (vfu_irq_trigger → MSI in the guest), never guest RAM.
- The RTL's requests (`CONFIG_DISABLE_MEM`, so they bypass pcieVHost's own memory): MWr → `DMA_WR` + payload;
  MRd → `DMA_RD`, card_vfu answers from guest RAM, the RC sends CplDs no longer than MPS (split on MPS-aligned, so
  RCB-aligned, boundaries); an address outside guest RAM → UR Completion.
- The firmware's doorbell marker (MWr of 1 DW to `0x00200000`, the A7RC tester's RC memory) is logged as
  `msi_marker` and not written: in a guest that address is the kernel's RAM.
- When card_vfu disconnects: counters, `ms simulated / s`, MMIO/s and the checker's table; then `$finish`.

## Known limits

- Config space: libvfio-user builds the header and the PM/MSI/PCIe capabilities in card_vfu (offsets 0x40/0x48/0x60,
  DevCap MPS 128); IDs, class, subsystem, BAR sizes and the Vendor-Specific capability are the RTL's. Full
  pass-through of every config register (ADR-EMU-0002 S2a.2) is not done.
- No FLR / hot reset into the RTL: `RESET` is logged; restart the emulator for a cold reset.
- Simulated time stands still when nothing is under way (`EMU_ACTIVE_US`, default 2000 µs after the last TLP).
- The spec checker's `TL.ORDER` treats BAR space as memory: reading back a LitePCIe *control* register the guest
  wrote (e.g. DMA ENABLE at BAR0+0xC000: written 1, reads 3) is reported as a violation. chili_test.py avoids it.
- The PHY is not simulated (above the PIPE): the board's analog RX problems (RX lottery per load) are out of scope.
