# Choosing a backend and comparing them

`emu.sh` and `e2e_qemu.sh` take one option for what answers the guest:

| `--backend` | what the card is | needs |
|---|---|---|
| `model` (default) | the Python model of the `card_io` register map (`card_desc.py`) | nothing |
| `card_io` (alias `rtl`) | the generated `rtl/card_io/card_io.sv` under Verilator, behind a CSR adapter (no PCIe layers) | Verilator |
| `chili` | the openCologne-PCIE core (MAC, DLL, TL, config space, SOC + firmware, Burst PIO, LitePCIe DMA, MSI) at its PIPE behind openPCIE_BFM's RC model — [rtl/chili/README.md](../rtl/chili/README.md) | a chili checkout, Verilator (GPL-3.0+ part) |
| `eerie` | the pci_eerie W8 core of the ULX5M-M2 bitstream (1397:4D32) behind **the same** RC model and RC program — [rtl/eerie/README.md](../rtl/eerie/README.md) | a pci_eerie `gatemate-w8` checkout, Verilator (GPL-3.0+ part) |

Any other name stops with `unknown backend '…'` and exit code 2, before a guest or a simulator starts.

**chili vs eerie: only the core differs.** The guest image and its scripts, QEMU, `card_vfu`, CMP v2, the RC model
(`RCPIPEx1__pcieVHost`), the RC program (`rtl/chili/a7rc_emu/VUserMain2.cpp`, one source built twice), the BFM
checkout and its 64-rule spec checker, the PIPE adapter (`pipe_phy_core`) and the PIPE clock (31.25 MHz, 8 symbols
per clock, Gen1 x1) are the same. A difference in the table below is a difference of the cores (and of what their
BARs contain).

## The same tests for every backend

- `guest/backend_test.py` — run by every demo script in the guest: `cfg` (IDs, BARs, capability chain as the guest
  sees them), `pio` (4-byte write + read back), `burst` (posted writes, then read back), `rdlat` (single reads),
  `rd64` (one 8-byte load = a 2-DW memory read). Which registers it may write is a per-backend profile
  (`PROFILES`); the access pattern is the same.
- Backend-specific checks stay where they are: the lab's `ep-link-test` (chili and eerie), the LED/button flow
  (model, card_io), LitePCIe's driver and `dma_test` (chili). A test a card cannot run is **N/A**, never FAIL.
- `tools/run_backend.py --backend chili|eerie [--msi]` — the same tests without QEMU, back to back over CMP, timed in
  **simulated** time (MB/s, MRd→CplD latency) and with the RTL's own config space (in QEMU the guest reads
  card_vfu's copy, which takes the IDs, class and BAR sizes from the RTL).
- `tools/compare_backends.py --e2e OUT… --rb RB… --md T.md --json T.json` — the table; `make compare` runs it all.
  A row takes the worst of the lines it matches (FAIL > PASS > N/A). The "e2e verdict" row is `e2e_qemu.sh`'s own
  verdict (the `e2e: PASS|FAIL` line it appends to `e2e_result.txt`, or `OUT.out` next to the directory); a run
  without a verdict is FAIL. A `--rb` directory without `result.json` is a FAIL cell. `run_backend.py --out` may be
  relative (it is made absolute before the simulator starts in `rtl/<top>/run`).
- `tests/log_diff.py --collapse-poll` — model ↔ card_io (the same register map): their e2e logs must be equal.
  The RTL cores have other register maps, so their logs are compared per test in the table, not record by record;
  repeated `run_backend.py` runs of one core give equal logs (op, offset, value).

## Result (2026-12-08, x86_64 host, QEMU TCG, chili `50c0fb7`+PLUS_DMA, eerie `604abb5`, BFM `c823923`)

"eerie+MSI(sim)" is the simulation-only build with the core's MSI capability on (`MSI=1`); the other eerie column is
the core **as on the board**. Wall-clock numbers are TCG guest numbers, not hardware speed; simulated-time numbers
come from `run_backend.py`.

| test | model | card_io | chili | eerie | eerie+MSI(sim) |
|---|---|---|---|---|---|
| guest boots, lspci finished | **PASS** guest booted and lspci finished (84 s) | **PASS** guest booted and lspci finished (85 s) | **PASS** guest booted and lspci finished (335 s) | **PASS** guest booted and lspci finished (213 s) | — |
| lspci shows the card (IDs from the backend) | **PASS** lspci output in the guest shows the card | **PASS** lspci output in the guest shows the card | **PASS** lspci in the guest shows 1397:cc00 (IDs from the RTL) | **PASS** lspci in the guest shows 1397:4d32 (IDs from the RTL) | — |
| cfg: IDs, BARs, capability chain (guest view) | **PASS** cc00:cc00 class ff0000 BAR0 4096 BAR2 0 caps 01@40,05@48,10@60 | **PASS** cc00:cc00 class ff0000 BAR0 4096 BAR2 0 caps 01@40,05@48,10@60 | **PASS** 1397:cc00 class ff0000 BAR0 65536 BAR2 65536 caps 01@40,05@48,10@60,09@9c | **PASS** 1397:4d32 class ff0000 BAR0 4096 BAR2 0 caps 01@40,10@48 | — |
| ep-link-test -b 0 (BAR0, lab options) | **N/A** the lab's ep-link-test writes every DWORD of BAR0; the card_io map has control registers there | **N/A** same as model | **PASS** ep-link-test -b 0 (firmware PIO) rc=0 | **FAIL** ep-link-test -b 0 (12 bursts: 0.04 / 0.04 / 0.05 MB/s (min / mean / max); 1200 reads: 906.28 / 1211.69 / 2131.02 us; 12192 mismatches) | — |
| ep-link-test -b 2 (BAR2 Burst PIO) | **N/A** no BAR2 | **N/A** no BAR2 | **PASS** ep-link-test -b 2 (Burst PIO, the lab's b2 profile) rc=0 | **N/A** ep-link-test -b 2: the core has no BAR2 (Burst PIO is chili's) | — |
| PIO: 4-byte write + read back | **PASS** 100 write/read pairs, 0 mismatches, 2166.1 pairs/s | **PASS** 100 write/read pairs, 0 mismatches, 751.8 pairs/s | **PASS** 200 write/read pairs, 0 mismatches, 48.0 pairs/s | **PASS** 200 write/read pairs, 0 mismatches, 607.5 pairs/s | — |
| burst: posted writes, then read back | **PASS** BAR0: 500 writes over 1 offsets, 0 mismatches; 0.083 MB/s write, 0.0089 MB/s read (guest wall clock) | **PASS** BAR0: 500 writes over 1 offsets, 0 mismatches; 0.0082 MB/s write, 0.0028 MB/s read (guest wall clock) | **PASS** BAR2: 2000 writes over 1024 offsets, 0 mismatches; 0.0378 MB/s write, 0.0023 MB/s read (guest wall clock) | **PASS** BAR0: 2000 writes over 8 offsets, 0 mismatches; 0.047 MB/s write, 0.0028 MB/s read (guest wall clock) | — |
| read latency (single 4-byte reads) | **PASS** 50 reads, 0 mismatches, latency 127.5/138.6/292.9 us | **PASS** 50 reads, 0 mismatches, latency 341.2/487.5/1335.2 us | **PASS** 100 reads, 0 mismatches, latency 12535.7/13232.3/19498.2 us | **PASS** 100 reads, 0 mismatches, latency 1073.3/1238.5/1780.9 us | — |
| 8-byte read (2-DW MRd) | **N/A** the card has no two adjacent read/write registers | **N/A** the card has no two adjacent read/write registers | **PASS** 8-byte read at 0x200: 0x5566778811223344 (want 0x5566778811223344), 27076 us | **FAIL** 8-byte read at 0x0: 0xffffffffffffffff (want 0x5566778811223344), 1336732 us | — |
| LED / blink block | **PASS** LED chaser over all 8 LEDs in the guest | **PASS** LED chaser over all 8 LEDs in the guest | **N/A** no LED register in the core's BARs | **N/A** no LED register in the core's BARs | — |
| interrupt in the guest | **PASS** click BTN2 -> INTx in the guest | **PASS** click BTN2 -> INTx in the guest | **PASS** MSI in the guest during dma_test: 398 (litepcie IRQ handler, /proc/interrupts) | **N/A** interrupt: the core has no MSI and no INTx, as on the board (EMU: EERIE_IRQ interrupt_pin=00 msi_caps=0) | — |
| DMA (bus master) in the guest | **N/A** no bus master | **N/A** no bus master | **PASS** litepcie_util dma_test: 6336 RX buffers, 1246 rows checked, 0 errors | **N/A** DMA: the gatemate-w8 core has no bus-master DMA (EERIE_DMA is the ULX4M-LD build) | — |
| BFM spec checker (rules / violations) | **N/A** no PCIe link simulated | **N/A** no PCIe link simulated | **PASS** spec checker: Checker: 64 rules, 0 violations | **FAIL** spec checker: Checker: 64 rules, 12209 violations — TL.CPL-ALL 1, FC.UPDATE-PERIOD 2, CFG.CAP-LIST 1, CFG.EXT-CAPS 1, TL.ORDER 12204 | — |
| e2e verdict (QEMU, TCG) | **PASS** 16 PASS / 0 FAIL / 1 N/A (script verdict PASS) | **PASS** 16 PASS / 0 FAIL / 1 N/A (script verdict PASS) | **PASS** 22 PASS / 0 FAIL / 0 N/A (script verdict PASS) | **FAIL** 6 PASS / 4 FAIL / 3 N/A (script verdict FAIL) | — |
| guest wall clock | PIO 2166.1 pairs/s, read 138.6 us median (guest wall clock, TCG) | PIO 751.8 pairs/s, read 487.5 us median (guest wall clock, TCG) | PIO 48.0 pairs/s, read 13232.3 us median (guest wall clock, TCG) | PIO 607.5 pairs/s, read 1238.5 us median (guest wall clock, TCG) | — |
| simulated time per wall second (in QEMU) | — | — | 0.685 ms simulated per s, 580 MMIO/s (612.0 ms in 894 s) | 0.293 ms simulated per s, 138 MMIO/s (85.2 ms in 291 s) | — |
| RTL config space (read by the RC, not card_vfu) | — | — | **PASS** 1397:cc00 BAR0 65536 BAR2 65536; capability chain 01@40,10@50,05@90,09@a0 | **FAIL** 1397:4d32 BAR0 4096 BAR2 0; capability chain 01@40,00@48 — the PCI Express capability is not reachable from the chain | **PASS** 1397:4d32 BAR0 4096 BAR2 0; capability chain 01@40,05@48,10@60,00@9c |
| PIO write+read pair, simulated time | — | — | **PASS** 26.166 us per write+read pair | **PASS** 2.069 us per write+read pair | **PASS** 2.048 us per write+read pair |
| posted 4-byte writes, MB/s simulated | — | — | **PASS** 39.31 MB/s (BAR2, 2000 x 4 B posted) | **PASS** 30.98 MB/s (BAR0, 2000 x 4 B posted) | **PASS** 30.99 MB/s (BAR0, 2000 x 4 B posted) |
| 4-byte reads, MB/s simulated | — | — | **PASS** 2.72 MB/s (single 4-byte reads, back to back) | **PASS** 2.11 MB/s (single 4-byte reads, back to back) | **PASS** 2.11 MB/s (single 4-byte reads, back to back) |
| MRd -> CplD, ns simulated (min / median / max) | — | — | **PASS** 1204 / 1216.0 / 456880 ns | **PASS** 1600 / 1664 / 4640 ns | **PASS** 1600 / 1664.0 / 4640 ns |
| 8-byte read over CMP | — | — | **PASS** 8-byte read 0x5566778811223344 after 32.9 us simulated | **FAIL** 8-byte read 0xffffffffffffffff after 2179.0 us simulated (all ones: no Completion, the RC's Completion timeout) | **FAIL** 8-byte read 0xffffffffffffffff after 2179.0 us simulated (all ones: no Completion, the RC's Completion timeout) |
| MSI from the core (doorbell) | — | — | **PASS** 1 MSI for 1 doorbell | **N/A** the core has no MSI capability (MSI_CAP_ON FALSE), as on the board | **PASS** 1 MSI for 1 doorbell (simulation-only MSI=1 build) |
| spec checker, back-to-back run | — | — | **PASS** 64 rules, 0 violations | **FAIL** 64 rules, 3 violations (TL.CPL-ALL, DL.ACK-LAT, CFG.CAP-LIST) | **FAIL** 64 rules, 1 violations (TL.CPL-ALL) |
| simulated time per wall second (no guest) | — | — | 1.181 ms simulated per s, 473 MMIO/s | 1.827 ms simulated per s, 1398 MMIO/s | 1.943 ms simulated per s, 1466 MMIO/s |


What the eerie failures are (details and evidence: [rtl/eerie/README.md](../rtl/eerie/README.md#what-the-simulation-finds-2026-12-08-604abb5)):

- **8-byte read**: the BAR0 application answers only 1-DW reads; a 2-DW MRd gets no Completion at all (checker
  `TL.CPL-ALL`), so the requester waits for its Completion Timeout and gets all ones. Not tested on the board.
- **Capability list**: with MSI off, PM (0x40) still points to 0x48, which is empty; the PCI Express capability
  (0x60) is unreachable (checker `CFG.CAP-LIST`). **Seen on the board**: CM5 `lspci -vv` shows `[48] Null`. In QEMU
  the guest does not see it, because card_vfu builds the capability list itself.
- **ep-link-test -b 0** and the checker's `TL.ORDER`: both treat BAR0 as 4 KiB of memory; eerie's BAR0 is 8
  read/write registers mirrored every 64 bytes. A difference of the BAR0 application, not of the link.
- `CFG.EXT-CAPS` (Device Serial Number at 0x100 points to an empty 0x10C), `FC.UPDATE-PERIOD` (two UpdateFC gaps
  of ~46 µs in the QEMU run, limit 45 µs) and `DL.ACK-LAT` (in 2 of 4 back-to-back runs, ~2.7 µs against 1.69 µs)
  are timing- or reader-dependent; their cause in the core is not isolated yet.

The common BAR tests (cfg, PIO, burst, read latency) pass on all four backends. chili passes everything
(22 PASS, 0 violations). On equal terms (hardware-answered 4-byte reads, back to back) the MRd→CplD latency is
1216 ns (chili) and 1664 ns (eerie) simulated; posted writes run at 39.3 MB/s (chili BAR2) and 31.0 MB/s (eerie
BAR0). chili's BAR0 is answered by its firmware, hence 26 µs per write + read pair there.
