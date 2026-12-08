# ADR-EMU-0002: Phase 2 — the card's own RTL behind the emulator (Verilator)

**Status:** PROPOSED (plan only; no implementation code is part of this ADR).
**Date:** 2026-12-06 · task TASK-6364 (ULX5M-M2 SerDes/PCIe)
**Extends:** ADR-EMU-0001 §3 (CMP, the card/model protocol; "KMP" in the Croatian original) and §8 (Phase 2).
**Goal (2026-12-06):** in the QEMU emulator, run *the same RTL the bitstream is built from* in place of the Python
model, so a card design can be tested with the real guest driver before anything is flashed.

Names used below: **CMP** = the 24-byte card/model protocol of `cmproto.py` / `vfu/card_vfu.c` (ADR-EMU-0001 §3);
**chili** = openCologne-PCIE (chili-chips), the EP core; **BFM** = openPCIE_BFM (pcieVHost + VProc + mem_model);
**vfu** = libvfio-user.

---

## 1. What was checked in the sources (2026-12-06)

| Fact | Evidence | Consequence |
|---|---|---|
| `card_vfu` lets libvfio-user emulate the whole config space (IDs, PM/MSI/PCIe caps) and registers DMA with **no-op callbacks** | `vfu/card_vfu.c` r.321–351 (`no_dma`, "the card itself does no DMA") | Step 1 needs nothing new in vfu. Step 2 needs real DMA and a config space that comes from the RTL |
| libvfio-user can forward **every** config access to a callback (`VFU_REGION_FLAG_ALWAYS_CB` on `VFU_PCI_DEV_CFG_REGION_IDX`) | `src-libvfio-user` 36e7d00, `include/libvfio-user.h` r.251, 286–299 | Config pass-through to the RTL's `config_space.sv` is possible without patching vfu |
| vfu DMA: `vfu_addr_to_sgl` + `vfu_sgl_read/write` (`vfu_sgl_get` for a direct mapping) | same header r.701–806 | Bus-master traffic of the RTL lands in guest RAM. `emu.sh` already runs QEMU with `memory-backend-memfd,share=on` (r.174), so guest RAM is mapped in the server |
| `Model` time is wall clock: `_cycles() = (clock() − t0) · 31.25 MHz`; TAKT and BLINK depend on it | `card_desc.py` r.248–279, 323, 429 | RTL time is simulation cycles. TAKT values and blink phases cannot match between the two logs — they are excluded from the diff (§4.3) |
| `card.py` is the CMP server; `card_vfu` connects as the client; every BAR access goes through `Model.read/write`, which also writes the JSONL log | `card.py` r.153–197, `card_desc.py` r.291–410 | The RTL backend plugs in under `card.py` (same log writer, same GUI); see §3 |
| The BFM host `RCPIPEx1__pcieVHost` (VProc node 2) drives the EP at its 64-bit PIPE; `make EP=rtl run` builds MAC+DLL+TL+SOC+firmware with Verilator | `5.sim/tb.sv` r.40–43, 404–422; `5.sim/Makefile` r.35–72 | The TLP injection point exists and is proven (TASK-6362: 3/3 PASS) |
| pcieVHost answers the EP's MWr/MRd from its own sparse memory **unless** `CONFIG_DISABLE_MEM`; then they reach the user callback | `1.upstream/vip/pcievhost/src/pcie_utils.c` r.752–816, `pcie.c` r.2265 | With `CONFIG_DISABLE_MEM` the RTL's DMA requests arrive in our `VUserInput_2` and can be sent to guest RAM |
| pcieVHost API: `memRead/memWrite` (with byte enables), `cfgRead/cfgWrite`, `completion/partCompletion`, `sendIdle` | `pcieModelClass.h` r.53–164; used in `3.sw/a7rc/VUserMain2.cpp` | Every MMIO and config access of the guest maps to one existing API call |
| chili `91facca` (our build branch `t6336-txamp-dma`, `f160dd7`): VID:DID **1397:CC00**, BAR0 **64 KiB** (`BAR0_SIZE_BITS=16`), BAR2 64 KiB Burst PIO, `PLUS_DMA=1` | `2.rtl/top_pkg.sv` r.49–88 | ADR-EMU-0001 §1 (CC00:CC00, BAR0 4 KiB) is out of date for this core. In step 2 the profile **must come from the RTL**, not be typed by hand |
| chili `91facca`: **MSI capability at 0x90** (done 2026-12-01); DMA = LitePCIe port, registers at BAR0 `0x8000–0xFFFF`, firmware PIO at `0x0000–0x7FFF`; LitePCIe's `litepcie.ko` + `litepcie_util dma_test` pass in their co-sim (`make EP=rtl LITEPCIE=1 run`) | `2.rtl/README.md` (branch) r.359–383; `2.rtl/8.dma/README.md` r.4–56, 202 | There is a ready-made guest driver and a pass/fail DMA test for step 2b. The ADR-EMU-0001 §1 row "chili has no INTx or MSI" holds only for `3b57e37` |
| Our BFM submodule is `b674c8a` (16 behind `9fa8a38` in TASK-6329; upstream `main` is now `1c93155`); `3.sw/a7rc/litepcie_host.h` is only in upstream | `ls 3.sw/a7rc`, `git show origin/main:3.sw/a7rc/litepcie_host.h` in `5.sim/vip/openPCIE_BFM` | Step 2b needs the BFM bump (openPCIE_BFM issue 87) |
| pcieVHost, VProc, mem_model: **GPL-3.0-or-later**; this repo: BSD-3-Clause | `openPCIE_BFM/REUSE.toml` r.24–27; `LICENSE` | The step-2 simulator binary is GPL. It must stay a separate, optional component (§6, R8) |
| Verilator 5.055 (devel) and Icarus are in the lab's oss-cad-suite `bin` directory | `verilator --version` | No new toolchain needed |

## 2. Decision in one paragraph

The RTL runs in a **separate simulator process** (`rtl_sim`, Verilator, C++ wrapper) that speaks **CMP** to `card.py`.
`card.py` keeps the GUI, the JSONL log and the connection to `card_vfu`; its `Model` is replaced by a thin
`RtlBackend` that forwards each operation to `rtl_sim` and waits for the answer. Step 1 puts only the generated
`card_io.sv` block behind a CSR adapter (no PCIe layers). Step 2 puts the chili EP (MAC+DLL+TL+SOC+firmware+DMA)
behind the BFM's RC model at the PIPE: the RC node program turns CMP reads/writes into MRd/MWr TLPs, the RTL's own
MRd/MWr become DMA frames that `card_vfu` executes in guest RAM, and its MSI MWr becomes a vfu IRQ. CMP goes
to **version 2** (new frame types, the 24-byte header stays). QEMU, `card_vfu`'s core loop, the GUI and the log
format stay as in Phase 1.

```
 QEMU guest ── vfio-user ──► card_vfu (C, libvfio-user)
                                │  CMP v2: RD/WR, IRQ, RESET   (+ step 2: CFG_RD/CFG_WR, DMA_RD/DMA_WR)
                                ▼
                             card.py  ── GUI (WebSocket), JSONL log (unchanged format)
                                │  backend = model  → card_desc.Model            (Phase 1)
                                │  backend = rtl    → RtlBackend ── CMP v2 ──┐
                                                                             ▼
                      rtl_sim  (Verilator binary, C++ wrapper; one per run)
                        step 1:  cmp_srv ─► csr_adapter ─► card_io.sv           (31.25 MHz model clock)
                        step 2:  cmp_srv ─► VUserMain2_emu (VProc node 2, RC)  ─► RCPIPEx1__pcieVHost
                                            ─► PIPE ─► chili pcie_core (MAC, DLL, TL, cfg space, SOC+fw, DMA, card_io)
```

**Why `card.py` stays in the middle** (and `rtl_sim` does not talk to `card_vfu` directly): the GUI, the log, the
button input and the profile switch are already in `card.py` and tested (ADR-EMU-0001 K1–K3). One log writer for
both backends is what makes the §4.3 diff meaningful. The price is one extra unix-socket hop per access; Phase 1
already accepted one hop. If measurement shows the hop matters (it should not next to simulation time, §5 R1),
step 2 may let `rtl_sim` take DMA frames on a second socket straight from `card_vfu`, with `card.py` logging only
a summary.

**Rejected:**
- *Linking libvfio-user into the Verilator binary* (one process, no CMP). Fewer hops, but it duplicates GUI/log in
  C++, breaks the ADR-EMU-0001 promise that the model is swappable at CMP, and puts vfu's blocking socket calls
  into VProc's user thread (R3).
- *Injecting at TRN (the TL's user side) instead of PIPE.* Faster, but it bypasses the TL, the config space and the
  DLL — exactly the parts that differ between the emulator's idea of the card and the bitstream. Kept only as the
  fallback of R1 (§5).
- *Serial line with the GateMate PHY (`IFACE=serial`).* Slowest, and the PHY's problem on the board (RX lottery per
  load, the open receiver finding) is analog; a simulation without noise does not cover it (TASK-6362). Out of scope.

## 3. The Verilator backend as a CMP server (part 1 of the task)

### 3.1 Process and C++ wrapper

`rtl_sim --cmp $RUN/rtl.sock --top card_io|chili [--time step|real] [--trace out.fst] [--log $RUN/rtl.jsonl]`

- `card.py --backend rtl` starts `rtl_sim` (like it starts `card_vfu`), connects as the CMP client and does the
  HELLO exchange with the profile's VID:DID. In step 2 the VID:DID **and BAR sizes** come back from the RTL
  (§4.2 of step 2 below) and `card.py` refuses to start if the profile disagrees — the profile cannot drift from the RTL.
- The wrapper owns the Verilator model (`Vcard_io` / `Vtb`), one `VerilatedContext`, and a non-blocking CMP socket.
  Main loop: *poll socket → apply at most one request to the RTL → tick until it is answered → send answer →
  emit edges of interrupt outputs → idle ticks per time policy*.
- `rtl_sim` writes its **own** JSONL log from what it observes at the RTL boundary (the CSR bus in step 1, the TLPs
  in step 2), in the ADR-EMU-0001 §6 format, with `"src":"rtl"`. This is the independent witness of §4.3: the
  `card.py` log says what the guest asked, the `rtl_sim` log says what the RTL actually saw and answered.

### 3.2 Clock and time

The RTL counts simulation cycles; `Model` counts wall-clock time. Two policies, chosen per run:

| `--time` | Behaviour | Use |
|---|---|---|
| `step` (default for tests) | the clock only runs while a request is in flight, plus a fixed `--idle N` cycles (default 16) after each one; nothing runs between requests | **deterministic** logs: same guest script → byte-identical RTL log, run after run |
| `real` | between requests the wrapper keeps ticking, paced so simulated time never runs *ahead* of wall time (it may lag) | GUI: BLINK visibly blinks, TAKT advances, buttons are sampled |

- Step 1: one clock, 31.25 MHz (`clock_hz` of the map). Step 2: the BFM's PIPE clock and the core clocks of `tb.sv`;
  "one cycle" = one 31.25 MHz core cycle; the RC node advances with `sendIdle(ticks)`.
- Simulated time is reported in every `rtl_sim` log line (`"sim_ns"`), so latency questions can be answered in
  simulated and wall time separately.

### 3.3 Reset

- CMP `RESET` (FLR, lost guest, profile restart) → the wrapper holds `rst_n` low for 16 cycles, releases it, and in
  step 2 waits for the link to return to L0 (LTSSM, `link_up`) and **replays the config state** (§4.2 of step 2)
  before it answers any further request. Requests that arrive meanwhile wait in the socket (vfu already blocks on
  reads; writes are posted and ordered by the stream).
- A power-on reset happens at `rtl_sim` start, before HELLO is answered. In step 2 HELLO is answered only once
  the link is in L0 and the bridge's own enumeration (BAR sizing, §4.2) is done — `card_vfu` does not realize the
  device before that, so the guest never sees a half-trained card.

### 3.4 Interrupts

- Step 1: `card_io` has two outputs, `irq_level` (INTx semantics: `IRQ_STATUS ≠ 0`) and `irq_msi` (one-cycle pulse
  per **new** bit). The wrapper samples them every cycle and sends CMP `IRQ` frames: MSI per pulse when the mode is
  MSI, INTx assert/deassert on level edges when the mode is INTx — the same rule `Model.refresh()` applies today.
  `IRQ_MODE` from vfu drives an input `irq_mode[1:0]` so the RTL and the model gate the same way.
- Step 2: the RTL sends a real MSI MWr (its MSI cap at 0x90). The RC node recognises it by comparing the MWr's
  address/data with the MSI address/data the guest programmed (shadowed from config writes, §4.2 of step 2) and
  sends `IRQ adr=0, pod=vector` instead of writing guest RAM. An MWr to that address with other data is logged as an
  error. chili has no INTx; the profile says so and vfu offers none.
- The ADR-EMU-0001 §3 rule stays: IRQ frames may arrive while vfu waits for `RD_RESP`; vfu queues them.

## 4. Steps, interfaces and acceptance

### 4.0 CMP version 2 (only additions; v1 frames unchanged)

| type | direction | meaning |
|---|---|---|
| `0x40 CFG_RD` | vfu → model | config read, `adr` = offset, `sir` = 1/2/4; answered by `0xC0 CFG_RD_RESP` with the same `seq` |
| `0x41 CFG_WR` | vfu → model | config write; **non-posted**: answered by `0xC1 CFG_WR_RESP` (a CfgWr has a Completion; ordering with MMIO must hold) |
| `0x50 DMA_RD` | model → vfu | the card reads guest memory: `adr` = bus address, `pod` = length (≤ 4096); answered by `0xD0 DMA_RD_RESP` + `length` bytes of payload, `zast` bit0 = error (unmapped → the RC answers the RTL with UR) |
| `0x51 DMA_WR` | model → vfu | the card writes guest memory: header + `pod` bytes of payload; posted |
| `0x60 PINS` | both | model → card: `pod` = LED vector (+ link_up in bit 31); card → model: `adr` = button index, `pod` = 0/1 |
| `0x30 HELLO` | both | `adr` = 2; v2 adds a second frame from the model with `adr` = BAR0 size, `pod` = BAR2 size (0 = absent) |

Rules added for v2:
- **No deadlock while vfu waits for a read.** While `card_vfu` waits for `RD_RESP`/`CFG_*_RESP`, it must serve
  `DMA_RD`/`DMA_WR` frames *inline, in arrival order* (not queue them as it queues IRQs). The RTL may need a DMA
  completion before it can answer the MMIO read, and PCIe ordering requires the card's earlier posted MWr to land
  in guest RAM before the CplD of a later read is seen (PCIe 2.1 §2.4.1).
- **DMA only through mapped memory.** `vfu_sgl_read/write` on unmapped regions sends a message to QEMU, which at
  that moment is blocked in our region access → deadlock. `card_vfu` therefore uses `vfu_sgl_get` on regions QEMU
  shares (`share=on`) and answers `DMA_RD` with the error bit otherwise; it logs `op:"dma_unmapped"`.
- Log lines for DMA carry `op` `dma_rd|dma_wr`, `adr`, `len` and `crc32` of the payload, not the payload.

### 4.1 Step 1 — `card_io.sv` generated from the map, behind a CSR adapter (part 2)

**What is built**
1. `tools/gen_card_io.py` (ADR-EMU-0001 K5, not written yet): `maps/card_io_v1.json` (the Croatian copy
   `mape/kartica_io_v1.json` is the same map) → `card_io.sv` (registers, W1C, mask/status, counters, TAKT, BLINK,
   debounced buttons with a polarity parameter, `irq_level`/`irq_msi`) + `card_io.h` (C) + Python constants.
   Levels (`target`, `led_only`, `led_blink`) are a SV parameter `LEVEL`, generated from `levels` in the map.
   **The generated file is the one that later goes into the bitstream** (chili `soc_csr` / BAR0 0x100, or the
   pci_eerie BAR0 application); no hand-edited copy exists.
2. `csr_adapter.sv`: a minimal bus — `req, we, addr[11:0], be[3:0], wdata, rdata, rvalid` — the shape both cores
   give a BAR0 application. 8-byte CMP accesses are split into two 4-byte bus cycles; 1/2-byte accesses become
   byte enables (same rules as `Model._write_dw`).
3. `rtl_sim --top card_io` (§3). No PCIe layers, no BFM, **no GPL code** in this step.
4. `card.py --backend rtl` + `emu.sh --backend rtl`.

**Acceptance (all measured, each with a command and its output in the test log)**

| # | Criterion | Pass |
|---|---|---|
| S1.1 | generator is deterministic and the SV is clean | two runs → identical `sha256`; `verilator --lint-only -Wall` 0 warnings; `yosys synth_gatemate` of the same file without errors |
| S1.2 | unit tests run on both backends | `test_card_desc.py` parameterised `backend=model|rtl`: every test that does not depend on wall time passes on `rtl` (the excluded ones listed by name in the test file) |
| S1.3 | **log equality** (the task's criterion) | the same scripted session (below) on `model` and on `rtl --time step`; `jq -c 'select(.op|test("^(rd|wr|msi|intx|btn|reset)$")) | {op,off,v}'` of both logs → `diff` empty, for each level `target`, `led_only`, `led_blink` |
| S1.4 | the diff bites | a mutant of the generated SV (BTN_EVENT W1C → RW; counter without wrap; MSI on every bit instead of new bits) → S1.3 diff **non-empty** for each mutant (3/3) |
| S1.5 | e2e in QEMU | `e2e_qemu.sh --backend rtl` PASS for `pcie` and `m2 --variant eerie`: lspci, `blink.py --hz 2 --count 5` (10 LED0 changes), 8-LED sequence, BTN2 → 2 INTx in the guest, BTN3 → status |
| S1.6 | RTL witness agrees | `rtl.jsonl` (src rtl) filtered the same way = `card.py` log of the same run |
| S1.7 | latency recorded | MMIO read round trip p50/p99 for `model` and `rtl`, 10 000 reads from the guest; target p99 < 1 ms on Linux x86 (record, do not tune) |

Scripted session for S1.3: `tests/sessions/s1.jsonl` — a fixed list of CMP operations (writes to LED/BLINK/MASK/
SCRATCH, reads of every register, W1C clears, button presses/releases through `PINS`, IRQ mode changes, one
RESET). Driven by `cmproto` without QEMU, so it runs in CI. Excluded from the diff: values of TAKT reads (`off 0x128`)
and anything derived from BLINK phase (LED events), because one side counts wall time and the other cycles (§1).

### 4.2 Step 2 — the chili core behind the BFM's RC model (part 3)

Split in two so each half has its own pass/fail: **2a** PIO and config, **2b** DMA and MSI.

**Where the TLPs are injected.** At the PIPE, between `RCPIPEx1__pcieVHost` (VProc node 2) and chili `pcie_core`,
exactly as `5.sim` does for `make EP=rtl` (`IFACE=pipe`). We replace only node 2's *program*:
`VUserMain2.cpp` (the A7RC tester) becomes `VUserMain2_emu.cpp`, whose loop is *poll CMP → issue TLPs → run the link
(`sendIdle`) until answered → reply*. MAC, DLL, TL, config space, the SOC with its firmware, BAR2 Burst PIO and the
DMA are the RTL of the build branch, unchanged. CPU = `rtl` (eduBOS5 running the same firmware image as the
bitstream), never `vproc`/`iss`, or the run is not "the same RTL".

**Start-up (before HELLO is answered).**
1. Train the link to L0 (as the A7RC tester does), Gen1 x1.
2. Enumerate as a BIOS would: CfgRd the IDs, size BAR0/BAR2 (write `0xFFFFFFFF`, read back), assign **internal**
   bus addresses (e.g. BAR0 `0x1000_0000`, BAR2 `0x2000_0000`), set Memory Space Enable.
3. HELLO v2 returns VID:DID and the BAR sizes; `card.py` checks them against the profile; `card_vfu` creates its
   regions with these sizes. A new profile `profiles/chili-rtl/` is generated from `top_pkg.sv` values
   (1397:CC00, BAR0/BAR2 64 KiB) so lspci and the image match.

**How vfu MRd/MWr become TLPs.**

| guest action | vfu callback | CMP v2 | RC node (pcieVHost) | RTL sees |
|---|---|---|---|---|
| MMIO write, 1/2/4/8 B, BAR*n* offset *o* | `bar0`/`bar2` region, `is_write` | `WR bar,sir,adr=o` | `memWrite(base_n + o, data, len, tag, RID, SEND)` with first/last BE from size and alignment; 8 B = one 2-DW MWr | MWr32 |
| MMIO read | same, read | `RD` → waits | `memRead(base_n + o, len, tag, RID, SEND)`, run the link until `VUserInput_2` gets the CplD with this tag; UR/CA → all-ones (what a real RC returns) and a log line | MRd32 → CplD |
| config read/write (guest or QEMU) | cfg region with `VFU_REGION_FLAG_ALWAYS_CB` | `CFG_RD`/`CFG_WR` | `cfgRead`/`cfgWrite` (Type 0) | CfgRd0/CfgWr0 |

Config pass-through rules (vfu no longer invents a config space in this mode):
- **BAR registers (0x10–0x24)**: guest writes are *not* forwarded — the RTL keeps the internal addresses; reads return
  what the guest wrote, masked by the BAR size (sizing works). The guest's BAR address never reaches the RTL; vfu
  hands us offsets anyway.
- **Command**: Memory Space Enable and Bus Master Enable are forwarded (the DMA must stop without BME — tested).
- **MSI cap (0x90)**: forwarded; the RC node keeps a shadow of address/data/enable for §3.4.
- **Device Control (MPS, MRRS)**: forwarded; the RTL's DMA splits by these (chili 8.dma README).
- Everything else (IDs, class, PM, PCIe cap, link status) is read from the RTL. `lspci -vvv` in the guest then shows
  *the bitstream's* config space, not the profile's.
- After every RESET the RC node replays the shadowed Command/MSI/DevCtl state so the RTL agrees with what the guest
  believes (QEMU does not re-write config after an FLR the guest did not ask for).

**DMA through `vfu_dma` (bus master into guest memory), step 2b.**
- The RC node sets `CONFIG_DISABLE_MEM`, so the EP's MWr/MRd are no longer absorbed by pcieVHost's sparse memory but
  reach `VUserInput_2`.
- EP **MWr** → if it matches the MSI shadow → `IRQ` frame (§3.4); otherwise `DMA_WR adr=<bus addr>, len, payload`
  → `card_vfu`: `vfu_addr_to_sgl` + `vfu_sgl_get` + `memcpy` + `vfu_sgl_put` (dirty marking). The bus address is the
  guest physical address (no vIOMMU in our QEMU command line), which is exactly what `dma_alloc_coherent` hands to
  LitePCIe's driver.
- EP **MRd** → `DMA_RD adr, len` → `card_vfu` reads guest RAM → `DMA_RD_RESP` + data → the RC node answers with
  `partCompletion` split at the RCB (64 B) and the RTL's MPS, tag/requester ID from the request; unmapped address →
  UR Completion (the RTL's Completion-Timeout/UR path is then exercised for free).
- Flow control is the BFM's: the RTL's MWr wait for the RC's credits as in the co-sim (`HoldFc` is not used by
  the emulator program).

**Guest side for 2b.** `litepcie.ko` and `litepcie_util` built in the guest with chili's `6.test/1.sw/litepcie/csr.h`
and `soc.h`, bound with `echo 1397 cc00 > /sys/bus/pci/drivers/litepcie/new_id` — the same software their co-sim
and their board test use (chili 8.dma README r.56, 185). The guest image needs kernel headers and a compiler; this
is a new guest variant (`EMU_GUEST=dev`), the default image stays small.

**Acceptance, step 2a (PIO + config)**

| # | Criterion | Pass |
|---|---|---|
| S2a.1 | start-up | `rtl_sim --top chili` reaches L0 and answers HELLO v2; wall time recorded (target ≤ 120 s on Linux x86, record) |
| S2a.2 | config is the RTL's | guest `lspci -vvv -d 1397:cc00` lists BAR0/BAR2 64 KiB, MSI cap at 0x90, PCIe cap; dump `lspci -xxx` equals the RC node's own CfgRd dump of the same offsets (except BARs, Command, MSI addr/data) |
| S2a.3 | PIO | 1 000 random 4-byte writes + read-backs within the first 4 KiB of BAR0 (firmware SOC RAM, which `top_pkg.sv` says is aliased over the 32 KiB PIO half — random offsets over the whole half would collide) and over BAR2: 0 mismatches; 1/2/8-byte accesses: 0 mismatches |
| S2a.4 | same scripted session as S1.3, now through the whole core | with `card_io` integrated at BAR0 0x100 (after K5) — or, before K5, level `led_only` with the firmware patch: `{op,off,v}` diff vs `Model` empty |
| S2a.5 | no guest damage from slowness | 10 min of `blink.py` + reads: guest `dmesg` has no RCU stall / soft lockup; max MMIO read latency recorded |
| S2a.6 | RESET | guest `echo 1 > /sys/bus/pci/devices/…/reset` (FLR) → link back to L0, S2a.3 passes again |
| S2a.7 | cross-check against the reference bench | the same RTL commit passes `make EP=rtl run` in `5.sim` (A7RC tester). A bridge bug and an RTL bug are then told apart |

**Acceptance, step 2b (DMA + MSI)**

| # | Criterion | Pass |
|---|---|---|
| S2b.1 | driver probes | `litepcie.ko` binds; identifier string and scratch `0x12345678` read; `pcie_phy` shows MSI and BME enabled |
| S2b.2 | DMA end to end | `litepcie_util dma_test` (Prog and Loop mode) in the guest: 0 errors over ≥ 64 buffers each way; same numbers in the `rtl_sim` log (count of `dma_wr`/`dma_rd`) |
| S2b.3 | MSI | guest `/proc/interrupts` count for litepcie = number of MSI MWr intercepted by the RC node = driver's IRQ count; 0 MSI MWr written to guest RAM as data |
| S2b.4 | BME gating | with BME cleared (`setpci COMMAND`), starting the DMA produces 0 `DMA_*` frames |
| S2b.5 | bad address | a descriptor pointing outside guest RAM → UR to the RTL, `bus_errors` (`0x8008`) non-zero, emulator keeps running |
| S2b.6 | reference bench | same commit passes `make EP=rtl LITEPCIE=1 run` (needs the BFM bump, R4) |

### 4.3 What "log equal" means, precisely

- Compared fields: `op`, `off`, `v` (and `bar`, `size` where present). Not compared: `t`, `sim_ns`, `src`, `reg` name
  (it comes from the same map anyway).
- Compared ops: `rd`, `wr`, `btn`, `msi`, `intx`, `reset`. Excluded: TAKT read values; LED events (blink phase); in
  step 2 `cfg` lines (the model has no TLP-level config).
- Tool: one script in `tests/` (`log_diff.py`) used by S1.3, S1.6, S2a.4 — so "equal" is defined once.

## 5. Risks (part 4)

| # | Risk | Likelihood / impact | How we find out early | Fallback |
|---|---|---|---|---|
| R1 | **Simulation speed of the full core.** Every MMIO read becomes TLP → firmware CPU in RTL → CplD at Verilator speed. Unknown; could be ms per read. vfio-user region access is synchronous, so a slow read stalls a guest vCPU | high / high | first act of step 2a: measure cycles/s of `make EP=rtl` and the cycles per PIO read in the A7RC log; compute ms/read before writing the bridge | (a) BAR2 Burst PIO (no CPU) for bulk tests; (b) Verilator `--threads`, `-O3`, no trace; (c) TRN-level injection as a "fast" mode, clearly labelled as not covering TL/DLL |
| R2 | **Guest kernel watchdogs** if a read takes seconds (RCU stall at 21 s, hung task at 120 s) | medium / medium | S2a.5 | TCG guest (`EMU_ACCEL=tcg`) is less sensitive; raise `rcu_cpu_stall_timeout` in the guest image |
| R3 | **VProc threading.** User code of node 2 runs in VProc's thread/coroutine; blocking socket calls there freeze the simulator | medium / high | design rule: CMP socket non-blocking in `VUserMain2_emu`, poll between `sendIdle` calls; libvfio-user stays in `card_vfu` | — |
| R4 | **BFM version lag** (`b674c8a` vs upstream `9fa8a38`, `litepcie_host.h` only upstream) | certain / medium for 2b | `git log` (done) | bump the submodule first (openPCIE_BFM issue 87); 2a can run on `b674c8a` |
| R5 | **Config ownership** between QEMU's vfio virtualisation, libvfio-user and the RTL (BARs, MSI cap, FLR). QEMU may write MSI addr/data through or keep them virtual; not verified | medium / high | first test of 2a: log every `CFG_WR` while the guest enables MSI; compare with §4.2 rules | keep libvfio-user's emulated MSI cap and drive the RTL's MSI cap from the bridge with a fixed sentinel address |
| R6 | **DMA deadlock** if guest RAM is not mapped in `card_vfu` (§4.0) | low (emu.sh uses `share=on`) / high | `card_vfu` refuses DMA without a mapping and says so; S2b.5 | none needed — fail fast |
| R7 | **False confidence about the PHY.** The emulator runs above the PIPE; the board's open problem (RX lottery per load) is analog and not modelled | certain / high if forgotten | stated in this ADR, in the README and in every step-2 test report | board tests stay mandatory for PHY/link questions |
| R8 | **Licence mixing.** pcieVHost/VProc/mem_model are GPL-3.0+; this repo is BSD-3 | certain / medium | REUSE.toml (done) | step 2 lives in `rtl/chili/` built from the openCologne-PCIE + openPCIE_BFM submodules at build time, its own `LICENSE` (GPL-3.0+), optional; step 1 stays BSD-3 (no BFM) |
| R9 | **Determinism.** Wall-clock behaviour (TAKT, BLINK, button timing, IRQ arrival vs reads) makes logs differ for reasons that are not bugs | medium / medium | S1.3 with `--time step`, run 3× → identical logs | the exclusions of §4.3, and nothing else, are allowed |
| R10 | **Two copies of the map** (`maps/card_io_v1.json` here, `mape/kartica_io_v1.json` in the Croatian tree) drift | medium / medium | a test compares them (canonical JSON, keys translated) | one source, the other generated |
| R11 | **The core moves** (chili upstream changes weekly: 3b57e37 → 91facca → c968bcc) | certain / low | the chili profile is generated from `top_pkg.sv` at build time; HELLO v2 refuses mismatches | pin the commit per run, write it in the log header |

## 6. Repository layout (planned)

```
rtl/card_io/        step 1: generated card_io.sv, csr_adapter.sv, rtl_sim.cpp, Makefile   (BSD-3)
rtl/chili/          step 2: VUserMain2_emu.cpp, Makefile using openCologne-PCIE/5.sim     (GPL-3.0+, optional)
tools/gen_card_io.py, tests/log_diff.py, tests/sessions/s1.jsonl
profiles/chili-rtl/ generated from top_pkg.sv
```

## 7. Order of work and rough effort (estimates, not measured)

| Order | Work | Effort |
|---|---|---|
| 1 | generator + `card_io.sv` + lint/synth (S1.1) | 1–2 days |
| 2 | `rtl_sim` for `card_io`, `RtlBackend`, `log_diff.py`, session (S1.2–S1.4, S1.6) | 2 days |
| 3 | QEMU e2e with `--backend rtl` (S1.5, S1.7) | 0.5 day |
| 4 | **R1 measurement** on the existing `5.sim` (go/no-go for 2a as designed) | 0.5 day |
| 5 | CMP v2 in `cmproto.py` + `card_vfu` (cfg pass-through, DMA frames, deadlock rule) with Python unit tests | 2 days |
| 6 | `VUserMain2_emu.cpp`, start-up enumeration, PIO (S2a.*) | 3–4 days |
| 7 | BFM bump, DMA/MSI path, guest `dev` image with litepcie (S2b.*) | 3–5 days |

Steps 1–3 do not depend on chili or the BFM and can start at once. Step 4 decides whether step 6 is built as
designed or with the R1 fallback.

## 8. Addendum 2026-12-08: backend selection and a second core (eerie)

Implemented after this plan (step 1 `43a2c6c`, step 2 `9540ca9`), and on 2026-12-08:

- **One option for every backend:** `emu.sh` and `e2e_qemu.sh` take `--backend model|card_io|chili|eerie`
  (`rtl` stays an alias of `card_io`); the default is still `model`; an unknown name exits with code 2 before
  anything starts.
- **`--backend eerie`** ([rtl/eerie/README.md](../rtl/eerie/README.md)): the pci_eerie W8 endpoint of the ULX5M-M2
  bitstream behind the step-2 RC model. The RC program is the same source as chili's (`VUserMain2.cpp`, compiled
  with `EMU_TOP="eerie"`), the BFM and its checker are the same checkout, the PIPE adapter is the same BFM module
  (`pipe_phy_core`). So chili and eerie differ only in the core — same guest, QEMU, card_vfu, CMP v2, RC, PCLK
  31.25 MHz, tests.
- **The same tests for every backend:** `guest/backend_test.py` (cfg, PIO, burst, read latency, 8-byte read) runs in
  every demo; `tools/run_backend.py` runs them without QEMU, timed in simulated time; `tools/compare_backends.py`
  puts e2e and run_backend results into one table ([docs/12-backends.md](12-backends.md)).
- **eerie W16** (128-bit PIPE, 5.0 GT/s) is not a backend yet: `RCPIPEx1__pcieVHost` takes at most a 64-bit PIPE, so
  it needs a 2:1 gearbox at the PIPE and a PIPE clock that follows the rate change (15.625 → 31.25 MHz on the
  128-bit side, 31.25 → 62.5 MHz on the RC side); estimate 1–2 days, not started.
