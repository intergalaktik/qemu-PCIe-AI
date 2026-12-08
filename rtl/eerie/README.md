# rtl/eerie — the pci_eerie W8 endpoint as the emulator's card (`--backend eerie`)

`emu.sh --backend eerie` runs the RTL of the **ULX5M-M2 bitstream's PCIe core**: pci_eerie (regymm) as forked in
[goran-mahovlic/pci_eerie](https://github.com/goran-mahovlic/pci_eerie), branch `gatemate-w8` — x1 Gen1 on a 64-bit
PIPE at 31.25 MHz (`EERIE_W8`), Vendor/Device ID **1397:4D32**, BAR0 4 KiB with the BAR0 application
`gatemate/rtl/eerie_bar0_app.v`. It runs under Verilator at its PIPE, behind **the same RC model and the same RC
program as `--backend chili`** (openPCIE_BFM's `RCPIPEx1__pcieVHost`, `../chili/a7rc_emu/VUserMain2.cpp` built with
`EMU_TOP="eerie"`), so the two RTL backends differ only in the core: same guest, QEMU, card_vfu, CMP v2, RC model,
spec checker, VIP build and PIPE clock (31.25 MHz, 8 symbols per clock).

```
QEMU guest ── vfio-user ──► vfu/card_vfu --cmp-v2 ── CMP v2 ──► rtl/eerie/run/Vtb (this directory)
                                                    VUserMain2.cpp (EMU_TOP=eerie): CMP -> pcieVHost TLPs
                                                    tb_eerie.sv: RCPIPEx1__pcieVHost ─ pipe_phy_core ─PIPE─ eerie_w8_ep
```

Licence: `Makefile` and `tb_eerie.sv` are **GPL-3.0-or-later** (they build and link pcieVHost and VProc,
GPL-3.0+; [../chili/COPYING](../chili/COPYING)). pci_eerie and its GateMate files are not in this repository: they
are built here from the user's checkout (pci_eerie's own licence).

## Build

```
git clone -b gatemate-w8 https://github.com/goran-mahovlic/pci_eerie.git eerie   # 41251a7 since 2026-12-08 (TASK-6384)
make -C rtl/eerie EERIE=$PWD/eerie [OSS=<oss-cad-suite bin dir>]               # ~20 s
make -C rtl/eerie EERIE=$PWD/eerie MSI=1                                        # simulation-only MSI build (run-msi/)
cat rtl/eerie/run/BUILD_INFO                    # eerie commit, defines, BFM commit, Verilator
```

`BFM` defaults to the openPCIE_BFM checkout the chili backend was built with (`../chili/run/BUILD_INFO`), so both
RTL backends use the same RC model and checker; otherwise the eerie checkout's submodule `gatemate/ext/openPCIE_BFM`.
The checkout is never changed: `MSI=1` writes a modified copy of `eerie_w8_core.v` into `obj-msi/`.

### The PIPE adapter

eerie has raw PIPE ports, chili a `pipe_if` interface. Both meet the RC through openPCIE_BFM's `pipe_phy_core`
(chili wraps it in its `phy_vproc_rc`; `tb_eerie.sv` instantiates it directly): PhyStatus, receiver detection,
RxValid, electrical idle as NOSIG symbols, symbol *i* of a PCLK in bits `[8i+7:8i]` on both sides — no reordering
was needed. eerie's reset is `m2_pcie_top`'s (PHY ready, then 255 PCLK with PhyStatus low). Everything below the
PIPE on the board — the CC_SERDES glue `eerie_ccs_phy`, its SKP elastic buffer (`EERIE_SKP_EB2/EBB`), `EERIE_ALIGN_L0`,
`EERIE_EQA_POLL` and its counters (`phy_dbgc` = 0 here) — is not simulated. The analog RX problems of the board are
out of scope, as for chili.

### Core options = the M2 bitstream

`DEFS` in the Makefile are the M2G_s3 bitstream's (`gatemate/syn/m2_pcie.sh` + the t6239 recipe) that act above
the PIPE: `EERIE_W8`, the timing options, `EERIE_W8_SKP1 EERIE_DLL_FCSET EERIE_DBGCNT EERIE_1CLK EERIE_ACK0
EERIE_RPLY_ON EERIE_RIDLE_RETRY EERIE_RXLOCK_REC`. `ADDR_XOR = 8` as `m2_pcie_top`: BAR0 0x00–0x1C read/write,
0x20 ID `0x4C440E1E`, 0x24 clock, 0x28 status, 0x2C–0x3C the `EERIE_DBGCNT` counters, mirrored every 64 bytes.

### Interrupts and DMA

As on the board the core has **no MSI and no INTx**: `eerie_w8_core.v` sets `MSI_CAP_ON("FALSE")` and ties
`CFGINTERRUPTN` high. `MSI=1` is a simulation-only build (not the board): the MSI capability on, and `tb_eerie.sv`
pulses `CFGINTERRUPTN` when BAR0 0x3C is written with `0x4D534921` ("MSI!"). With it `tools/run_backend.py
--backend eerie --msi` gets one MSI per doorbell through the RC model (the checker's TL.MSI rule passes). In QEMU
no guest driver owns this card's MSI (Debian's kernel has no vfio no-IOMMU), so the guest only sees the capability.
The `gatemate-w8` core has no bus-master DMA (`EERIE_DMA` with `eerie_dma` is the ULX4M-LD branch): DMA is N/A.

## Run

```
./emu.sh --backend eerie [--demo]               # guest /opt/emu: eerie_demo.sh, backend_test.py, ep-link-test
./e2e_qemu.sh OUT --backend eerie               # whole chain with a verdict (~10 min under TCG)
EMU_EERIE_MSI=1 ./emu.sh --backend eerie        # the MSI=1 build
python3 tools/run_backend.py --backend eerie [--msi]   # no QEMU: the tests back to back, simulated time
python3 -m unittest -v tests.test_eerie_rtl     # the same as unit tests (skipped when run/Vtb is not built)
```

Logs (`EMU_LOG`, default `logs/`): `eerie-<time>.jsonl` (the RTL witness, as chili's) and `eerie-<time>.rtl_sim.log`
(the RC's counters, the spec checker's table and `tb: eerie end:` with receiver errors and L0 exits).

## What the simulation finds (2026-12-08, 604abb5)

Re-run on `41251a7` (TASK-6384, `gatemate-w8` + upstream main 4239c5f/10c85f2: openXC7 root-port files and the
README only, `gatemate/` and `rtl/` unchanged) behind BFM `e79f3b1`: the same four failures, the same numbers
(MRd→CplD 1600 / 1664 / 4576 ns, posted writes 30.99 MB/s). The newer checker (67 rules) also counts
`DL.ACK-LAT` 2 and `FC.UPDATE-PERIOD` 4 in the QEMU run (`TL.ORDER` 12204 as before).

| finding | evidence in the simulation | on the board |
|---|---|---|
| **A 2-DW memory read is never completed.** `eerie_bar0_app` answers only 1-DW MRd; a longer MRd gets no CplD, no UR, no CA, so the requester waits for its Completion Timeout (the RC's 2.18 ms; then all ones) | checker `TL.CPL-ALL` (PCIe 2.1 §2.3.1); `backend_test.py rd64`: `0xffffffffffffffff` after 2179 µs simulated | not tested on the board (no 8-byte reads in the lab scripts) |
| **The PCI Express capability is not in the capability list.** With `MSI_CAP_ON("FALSE")` the PM capability at 0x40 still points to 0x48 (where MSI would be), which reads 0: the chain ends there and the PCIe capability at 0x60 is unreachable | checker `CFG.CAP-LIST` (§7.6): "ends at 00h, PM found, PCIe missing"; with `MSI=1` the chain is 40 → 48 → 60 and the rule passes | **yes**: CM5 `lspci -vv` of 1397:4d32 shows `Capabilities: [40] Power Management`, `[48] Null` (TASK-6177 `s2_lspci_bar0.txt`) |
| The extended capability at 0x100 (Device Serial Number, `0x10C10003`) points to 0x10C, which reads 0 | checker `CFG.EXT-CAPS` (§7.9.1); only when the guest's kernel reads 0x100 | not read on the board (lspci without root) |
| UpdateFC for posted credits twice ~46 µs apart (limit 30 µs + 50 %); the core's period is 750 clocks = 24 µs | checker `FC.UPDATE-PERIOD` (§2.6.1.2): 46.85 and 46.08 µs, in the QEMU run (long idle stretches); not in the back-to-back run | not observable without a protocol analyzer |
| `ep-link-test -b 0` (the chili lab test) fails: it treats BAR0 as 4 KiB of memory, eerie's BAR0 is 8 read/write registers mirrored every 64 bytes plus read-only ones | 12 192 mismatches; the checker's `TL.ORDER` (which also treats BAR space as memory) counts the same aliasing | the M2 bitstream was tested on the board with its own BAR0 scripts, not with ep-link-test |

`backend_test.py` (cfg, PIO, burst, read latency) passes. `DL.ACK-LAT` failed in 2 of 4 back-to-back runs of
`tools/run_backend.py` (one TLP Acked after 2700–2732 ns, limit 1688 ns, during the write + read pairs); the access logs
of the 4 runs are equal (`tests/log_diff.py`), only the RC's pacing in simulated time differs. Cause not isolated.
The FC.UPDATE-PERIOD and EXT-CAPS causes in the core are not isolated either; the first two rows are.
