# SPDX-License-Identifier: GPL-3.0-or-later
# rtl_sim --top chili (ADR-EMU-0002 step 2): the chili openCologne-PCIE EP RTL under Verilator, at its PIPE,
# behind the BFM's RC model (pcieVHost, VProc node 2), whose program is a7rc_emu/VUserMain2.cpp (CMP v2 server).
#
#   make CHILI=<openCologne-PCIE checkout>        build obj/Vtb and the run directory run/
#   make check                                    the checkout's commit and PLUS_DMA, as the run will use them
#
# The RTL, the firmware image (4.build/sw_build/firmware.hex) and the BFM are the checkout's, unchanged: the
# build calls the checkout's own 5.sim/Makefile (EP=rtl, IFACE=pipe, CPU=rtl), only with A7RC_DIR pointing here,
# so VUserMain2.cpp is ours and the spec checker (a7rc_check.cpp) theirs. GPL-3.0-or-later: pcieVHost, VProc.
CHILI    ?= $(HOME)/app/raid/projekti/openCologne-PCIE_wt/emu_50c0fb7
OSS      ?= $(HOME)/app/raid/tools/oss-cad-suite/bin
HERE     := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
A7RC_SRC  = $(CHILI)/5.sim/vip/openPCIE_BFM/3.sw/a7rc
EMU_DIR   = $(HERE)/a7rc_emu
OBJ       = $(CHILI)/5.sim/obj/verilator_rtl_emu
RUN       = $(HERE)/run
# simulated-time limit of tb.sv (int, us): 2000 s of simulated time
SIM_US   ?= 2000000000

export PATH := $(OSS):$(PATH)

.PHONY: all check clean links
all: $(RUN)/Vtb $(RUN)/BUILD_INFO $(RUN)/ep-link-test $(RUN)/litepcie.ko

links:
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
	   echo "plus_dma=$$(grep -o "PLUS_DMA = 1'b[01]" $(CHILI)/2.rtl/top_pkg.sv)"; \
	   echo "bfm_commit=$$(git -C $(CHILI)/5.sim/vip/openPCIE_BFM rev-parse HEAD)"; \
	   echo "firmware_sha256=$$(sha256sum $(RUN)/firmware.hex | cut -d' ' -f1)"; \
	   echo "verilator=$$(verilator --version)"; } > $@
	@cat $@

# the lab's link test (chili 6.test/1.sw/host, BSD-3), static, for the guest (emu.sh puts it in /opt/emu)
$(RUN)/ep-link-test: $(CHILI)/6.test/1.sw/host/ep-link-test.c
	@mkdir -p $(RUN)
	$(CC) -O2 -static -o $@ $< || $(CC) -O2 -o $@ $<

# LitePCIe's driver and litepcie_util for the Debian guest (guest kernel headers fetched with apt-get download)
$(RUN)/litepcie.ko: guest_litepcie.sh litepcie_util-warmup.patch
	CHILI=$(CHILI) ./guest_litepcie.sh

check: $(RUN)/BUILD_INFO

clean:
	rm -rf $(OBJ) $(RUN)

FORCE:
