# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Intergalaktik d.o.o.
# rtl_sim --top chili (ADR-EMU-0002 step 2): the chili openCologne-PCIE EP RTL under Verilator, at its PIPE,
# behind the BFM's RC model (pcieVHost, VProc node 2), whose program is a7rc_emu/VUserMain2.cpp (CMP v2 server).
#
#   git clone --recursive https://github.com/chili-chips/openCologne-PCIE.git <dir>; git -C <dir> checkout 3b796bd
#   make prepare CHILI=<dir>                      set PLUS_EDUBOS5, PLUS_BAR2_BURSTPIO and PLUS_DMA = 1'b1 in the
#                                                 checkout (upstream ships 0/0/0 since 842cb44: no CPU, no BAR2, no DMA)
#   make CHILI=<dir>                              build obj/Vtb and the run directory run/
#   make check CHILI=<dir>                        the checkout's commit and PLUS_* options, as the run will use them
#
# The RTL, the firmware image (4.build/sw_build/firmware.hex) and the BFM are the checkout's, unchanged: the
# build calls the checkout's own 5.sim/Makefile (EP=rtl, IFACE=pipe, CPU=rtl), only with A7RC_DIR pointing here,
# so VUserMain2.cpp is ours and the spec checker (a7rc_check.cpp) theirs. GPL-3.0-or-later: pcieVHost, VProc.
# CHILI: no default — the checkout is the user's (QA TASK-6367 N1). OSS: an oss-cad-suite bin directory, put in
# front of PATH when given; otherwise verilator, iverilog etc. come from PATH.
CHILI    ?=
OSS      ?=
HERE     := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
TOP_PKG   = $(CHILI)/2.rtl/top_pkg.sv
A7RC_SRC  = $(CHILI)/5.sim/vip/openPCIE_BFM/3.sw/a7rc
EMU_DIR   = $(HERE)/a7rc_emu
OBJ       = $(CHILI)/5.sim/obj/verilator_rtl_emu
RUN       = $(HERE)/run
# simulated-time limit of tb.sv (int, us): 2000 s of simulated time
SIM_US   ?= 2000000000

ifneq ($(OSS),)
export PATH := $(OSS):$(PATH)
endif

.PHONY: all check clean links chili-ok dma-ok prepare
all: $(RUN)/Vtb $(RUN)/BUILD_INFO $(RUN)/ep-link-test $(RUN)/litepcie.ko

# the checkout must exist and be an openCologne-PCIE tree with the BFM submodule
chili-ok:
	@if [ -z "$(CHILI)" ]; then \
	    echo "rtl/chili: set CHILI=<openCologne-PCIE checkout> (see the comment at the top of this Makefile)" >&2; exit 2; fi
	@if [ ! -f "$(TOP_PKG)" ] || [ ! -f "$(A7RC_SRC)/a7rc_check.cpp" ]; then \
	    echo "rtl/chili: CHILI=$(CHILI) is not an openCologne-PCIE checkout with its submodules" \
	         "(no 2.rtl/top_pkg.sv or 5.sim/vip/openPCIE_BFM; git submodule update --init --recursive)" >&2; exit 2; fi

# the emulator needs the firmware CPU (BAR0, doorbell), BAR2 Burst PIO and the DMA (DMA and MSI tests);
# upstream builds none of them since 842cb44 (2026-12-07): defaults PLUS_EDUBOS5 / PLUS_BAR2_BURSTPIO / PLUS_DMA = 0
PLUS_NEEDED = PLUS_EDUBOS5 PLUS_BAR2_BURSTPIO PLUS_DMA
dma-ok: chili-ok
	@for o in $(PLUS_NEEDED); do grep -q "$$o = 1'b1" "$(TOP_PKG)" || { \
	    echo "rtl/chili: $(TOP_PKG) has $$o = 1'b0; run: make -C rtl/chili prepare CHILI=$(CHILI)" >&2; exit 2; }; done

prepare: chili-ok
	@for o in $(PLUS_NEEDED); do \
	    sed -i "s/localparam bit $$o = 1'b0;/localparam bit $$o = 1'b1;/" "$(TOP_PKG)"; \
	    grep -n "$$o = 1'b1" "$(TOP_PKG)" || { echo "rtl/chili: $$o not found in $(TOP_PKG)" >&2; exit 2; }; done

links: dma-ok
	@for f in a7rc_check.cpp a7rc_check.h ep_dma.h ep_msi.h litepcie_host.h; do \
	    ln -sfn $(A7RC_SRC)/$$f $(EMU_DIR)/$$f; done

$(OBJ)/Vtb: links $(EMU_DIR)/VUserMain2.cpp FORCE
	$(MAKE) -C $(CHILI)/5.sim EP=rtl IFACE=pipe CPU=rtl OBJ_TAG=emu A7RC_DIR=$(EMU_DIR) \
	    USRSIMFLAGS=-GRUN_SIM_US=$(SIM_US) all

$(RUN)/Vtb: $(OBJ)/Vtb
	@mkdir -p $(RUN)/hex
	cp $(CHILI)/5.sim/hex/ContDisps.hex $(RUN)/hex/
	cp $(CHILI)/4.build/sw_build/firmware.hex $(RUN)/firmware.hex
	cp $(OBJ)/Vtb $(RUN)/Vtb

$(RUN)/BUILD_INFO: $(RUN)/Vtb
	@{ echo "chili_dir=$(CHILI)"; \
	   echo "chili_commit=$$(git -C $(CHILI) rev-parse HEAD)"; \
	   echo "chili_describe=$$(git -C $(CHILI) log -1 --format='%h %s')"; \
	   echo "chili_dirty=$$(git -C $(CHILI) status --porcelain --untracked-files=no | wc -l)"; \
	   for o in $(PLUS_NEEDED); do echo "$$o=$$(grep -o "$$o = 1'b[01]" $(CHILI)/2.rtl/top_pkg.sv)"; done; \
	   echo "bfm_commit=$$(git -C $(CHILI)/5.sim/vip/openPCIE_BFM rev-parse HEAD)"; \
	   echo "firmware_sha256=$$(sha256sum $(RUN)/firmware.hex | cut -d' ' -f1)"; \
	   echo "verilator=$$(verilator --version)"; } > $@
	@cat $@

# the lab's link test (chili 6.test/1.sw/host, BSD-3), static, for the guest (emu.sh puts it in /opt/emu)
$(RUN)/ep-link-test: chili-ok
	@mkdir -p $(RUN)
	$(CC) -O2 -static -o $@ $(CHILI)/6.test/1.sw/host/ep-link-test.c || $(CC) -O2 -o $@ $(CHILI)/6.test/1.sw/host/ep-link-test.c

# LitePCIe's driver and litepcie_util for the Debian guest (guest kernel headers fetched with apt-get download)
$(RUN)/litepcie.ko: guest_litepcie.sh litepcie_util-warmup.patch | chili-ok
	CHILI=$(CHILI) ./guest_litepcie.sh

check: dma-ok $(RUN)/BUILD_INFO

clean:
	rm -rf $(OBJ) $(RUN)

FORCE:
