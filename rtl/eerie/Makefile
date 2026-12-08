# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Intergalaktik d.o.o.
# rtl_sim --top eerie (emulator backend "eerie"): the pci_eerie W8 endpoint RTL (goran-mahovlic/pci_eerie, branch
# gatemate-w8) under Verilator, at its PIPE, behind openPCIE_BFM's RC model (pcieVHost, VProc node 2). The RC program
# is the chili backend's ../chili/a7rc_emu/VUserMain2.cpp, built with EMU_TOP="eerie": the same CMP v2 server.
#
#   git clone -b gatemate-w8 https://github.com/goran-mahovlic/pci_eerie.git <dir>
#   make EERIE=<dir> [BFM=<openPCIE_BFM checkout>] [MSI=1]     build obj/Vtb and the run directory run/ (run-msi/)
#   make check EERIE=<dir>                                     the checkout's commit, as the run will use it
#
# BFM: an openPCIE_BFM checkout (pcieVHost, VProc, the A7RC spec checker). Default: the one the chili backend was
# built with (rtl/chili/run/BUILD_INFO chili_dir + 5.sim/vip/openPCIE_BFM), so both RTL backends run behind the
# same RC model, checker and VIP build; otherwise the eerie checkout's own submodule gatemate/ext/openPCIE_BFM.
# DEFS: the core options of the ULX5M-M2 bitstream M2G_s3 (gatemate/syn/m2_pcie.sh DEFS + the t6239 recipe) that act
# above the PIPE. EERIE_SKP_EB2 / EERIE_SKP_EBB (elastic buffer) and EERIE_ALIGN_L0 / EERIE_EQA_POLL are in the
# CC_SERDES glue below the PIPE and are not simulated.
# MSI=1 (simulation only, not the board): MSI_CAP_ON("TRUE") and CFGINTERRUPTN from tb_eerie.sv's doorbell, in a
# generated copy of eerie_w8_core.v (obj-msi/); the checkout is not changed.
# GPL-3.0-or-later: pcieVHost, VProc. pci_eerie: its own licence (CERN-OHL-P-2.0 / the checkout's LICENSE).
EERIE    ?=
BFM      ?=
OSS      ?=
MSI      ?= 0
HERE     := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
CHILI_INFO = $(HERE)/../chili/run/BUILD_INFO
ifeq ($(BFM),)
  BFM := $(shell d=$$(sed -n 's/^chili_dir=//p' $(CHILI_INFO) 2>/dev/null); \
                 [ -n "$$d" ] && [ -f $$d/5.sim/vip/openPCIE_BFM/4.build/build-vip.sh ] && echo $$d/5.sim/vip/openPCIE_BFM)
endif
ifeq ($(BFM),)
  BFM := $(EERIE)/gatemate/ext/openPCIE_BFM
endif
SFX      := $(if $(filter 1,$(MSI)),-msi)
OBJ       = $(HERE)/obj$(SFX)
RUN       = $(HERE)/run$(SFX)
EMU_SRC   = $(HERE)/../chili/a7rc_emu/VUserMain2.cpp
A7RC_SRC  = $(BFM)/3.sw/a7rc
GM        = $(EERIE)/gatemate
SIM_US   ?= 2000000000
VLT_J    ?= 0
DEFS      = EERIE_W8 EERIE_DLL_CRCPRE EERIE_ML_CRCMAT EERIE_ML_DLCPRE EERIE_ML_QREG EERIE_W8_IDLEPRE EERIE_W8_PAPRE \
            EERIE_SCR8_MAT EERIE_SCR8_PTREE EERIE_ML_ADUP EERIE_ML_KPRE EERIE_ML_CDUP EERIE_W8_SKP1 EERIE_DLL_FCSET \
            EERIE_DBGCNT EERIE_1CLK EERIE_ACK0 EERIE_RPLY_ON EERIE_RIDLE_RETRY EERIE_RXLOCK_REC
CDEFS     = -DVPROC_SV -DVPROC -DEXCLUDE_LTSSM -DRC_GEN=2 -DA7RC_LITERAL=0 -DA7RC_PIPE_SCRAMBLE -DEMU_TOP='"eerie"'
INC       = -I$(A7RC_SRC) -I$(VIP_DIR)/include
VIP_ENV   = VIP_PATCH=$(BFM)/1.upstream/patches/pcievhost-speed.patch \
            VPROC_PATCH=$(BFM)/1.upstream/patches/vproc-coroutine.patch \
            VIP_BUILD=$(HOME)/.cache/opencologne-pcie/vip

ifneq ($(OSS),)
export PATH := $(OSS):$(PATH)
endif

.PHONY: all check clean eerie-ok
all: $(RUN)/Vtb $(RUN)/BUILD_INFO $(RUN)/ep-link-test

eerie-ok:
	@if [ -z "$(EERIE)" ]; then \
	    echo "rtl/eerie: set EERIE=<pci_eerie checkout, branch gatemate-w8> (see the top of this Makefile)" >&2; exit 2; fi
	@if [ ! -f "$(GM)/rtl/eerie_w8_ep.v" ] || [ ! -f "$(EERIE)/rtl/files.f" ]; then \
	    echo "rtl/eerie: EERIE=$(EERIE) is not a pci_eerie gatemate-w8 checkout (no gatemate/rtl/eerie_w8_ep.v)" >&2; exit 2; fi
	@grep -q "EERIE_DEVID" "$(GM)/rtl/eerie_w8_core.v" || { \
	    echo "rtl/eerie: $(GM)/rtl/eerie_w8_core.v has no EERIE_DEVID (1397:4D32): needs gatemate-w8 at 779286f or later" >&2; exit 2; }
	@if [ ! -f "$(BFM)/4.build/build-vip.sh" ] || [ ! -f "$(A7RC_SRC)/a7rc_check.cpp" ]; then \
	    echo "rtl/eerie: BFM=$(BFM) is not an openPCIE_BFM checkout (set BFM=, or build rtl/chili first)" >&2; exit 2; fi

# the VIP (pcieVHost + VProc libraries and HDL), built once by openPCIE_BFM into ~/.cache, as the chili backend
$(OBJ)/vip.dir: eerie-ok FORCE
	@mkdir -p $(OBJ)
	@d=$$($(VIP_ENV) bash $(BFM)/4.build/build-vip.sh) && [ -n "$$d" ] || { echo "rtl/eerie: build-vip.sh failed" >&2; exit 1; }; \
	 [ "$$(cat $@ 2>/dev/null)" = "$$d" ] || echo "$$d" > $@

VIP_DIR = $(shell cat $(OBJ)/vip.dir 2>/dev/null)

$(OBJ)/libuser.a: $(OBJ)/vip.dir $(EMU_SRC)
	g++ -c -fPIC -O2 -std=c++20 -Wno-write-strings $(CDEFS) $(INC) $(EMU_SRC) -o $(OBJ)/VUserMain2.o
	g++ -c -fPIC -O2 -std=c++20 -Wno-write-strings $(CDEFS) $(INC) $(A7RC_SRC)/a7rc_check.cpp -o $(OBJ)/a7rc_check.o
	gcc -c -fPIC -O2 $(CDEFS) $(INC) $(BFM)/3.sw/ltssm/ltssm.c -o $(OBJ)/ltssm.o
	rm -f $@ && ar cr $@ $(OBJ)/VUserMain2.o $(OBJ)/a7rc_check.o $(OBJ)/ltssm.o

# MSI=1: eerie_w8_core.v with the MSI capability on and CFGINTERRUPTN / CFGINTERRUPTRDYN to the bench (generated)
$(OBJ)/eerie_w8_core.v: eerie-ok
	@mkdir -p $(OBJ)
	@if [ "$(MSI)" = 1 ]; then \
	    sed -e 's/\.MSI_CAP_ON("FALSE")/.MSI_CAP_ON("TRUE")/' \
	        -e 's/`include "eerie_ties_w8.vh"/`include "eerie_ties_w8_msi.vh"\n        .CFGINTERRUPTN(tb.emu_int_n), .CFGINTERRUPTRDYN(tb.emu_int_rdy_n),/' \
	        $(GM)/rtl/eerie_w8_core.v > $@; \
	    grep -v -e '\.CFGINTERRUPTN(' $(GM)/rtl/eerie_ties_w8.vh > $(OBJ)/eerie_ties_w8_msi.vh; \
	    grep -q 'MSI_CAP_ON("TRUE")' $@ || { echo "rtl/eerie: MSI_CAP_ON not found in eerie_w8_core.v" >&2; exit 2; }; \
	 else cp $(GM)/rtl/eerie_w8_core.v $@; fi

$(OBJ)/files.f: $(OBJ)/vip.dir $(OBJ)/eerie_w8_core.v FORCE
	@{ for d in $(DEFS); do echo "+define+$$d"; done; \
	   [ "$(MSI)" = 1 ] && echo "+define+EMU_EERIE_MSI"; \
	   echo "+incdir+$(VIP_DIR)/hdl/headers"; echo "+incdir+$(VIP_DIR)/hdl"; \
	   echo "$(BFM)/2.rtl/openPCIE_BFM_pkg.sv"; \
	   echo "$(VIP_DIR)/hdl/f_VProc.sv"; echo "$(VIP_DIR)/hdl/clkmux.sv"; echo "$(VIP_DIR)/hdl/Serialiser.sv"; \
	   echo "$(VIP_DIR)/hdl/pcieVHost.sv"; echo "$(VIP_DIR)/hdl/pcieVHostPipex1.sv"; \
	   echo "$(BFM)/2.rtl/PIPEx1__pcieVHost.sv"; echo "$(BFM)/2.rtl/RCPIPEx1__pcieVHost.sv"; echo "$(BFM)/2.rtl/pipe_phy_core.sv"; \
	   echo "+incdir+$(OBJ)"; echo "+incdir+$(EERIE)/rtl"; echo "+incdir+$(GM)/rtl"; \
	   sed "s|^|$(EERIE)/rtl/|" $(EERIE)/rtl/files.f; \
	   for f in eerie_ram_sdp.v eerie_bar0_app.v eerie_w8_ep.v; do echo "$(GM)/rtl/$$f"; done; \
	   echo "$(OBJ)/eerie_w8_core.v"; echo "$(HERE)/tb_eerie.sv"; } > $@

$(OBJ)/Vtb: $(OBJ)/libuser.a $(OBJ)/files.f $(HERE)/tb_eerie.sv FORCE
	verilator --binary -sv --timing --timescale 1ns/10ps --top-module tb -Mdir $(OBJ)/vlt -j $(VLT_J) \
	    -Wno-fatal -Wno-WIDTH -Wno-lint -Wno-style -Wno-MULTIDRIVEN -Wno-UNOPTFLAT \
	    +define+VPROC_SV +define+VPROC_BYTE_ENABLE -GRUN_SIM_US=$(SIM_US) \
	    -f $(OBJ)/files.f -MAKEFLAGS "--quiet CFG_LDFLAGS_VERILATED=" -CFLAGS "-std=c++20 -Wno-attributes" \
	    -LDFLAGS "-Wl,-whole-archive $(OBJ)/libuser.a -Wl,-no-whole-archive -L$(VIP_DIR)/lib -lcosimlnx -lpcielnx -lpthread -lrt -ldl -rdynamic" \
	    > $(OBJ)/verilator.log 2>&1 || { tail -40 $(OBJ)/verilator.log; exit 1; }
	cp $(OBJ)/vlt/Vtb $@

$(RUN)/Vtb: $(OBJ)/Vtb
	@mkdir -p $(RUN)/hex
	cp $(BFM)/5.sim-regression/hex/ContDisps.hex $(RUN)/hex/ 2>/dev/null || cp $(BFM)/../../hex/ContDisps.hex $(RUN)/hex/
	cp $(OBJ)/Vtb $@

$(RUN)/BUILD_INFO: $(RUN)/Vtb
	@{ echo "eerie_dir=$(EERIE)"; \
	   echo "eerie_commit=$$(git -C $(EERIE) rev-parse HEAD)"; \
	   echo "eerie_describe=$$(git -C $(EERIE) log -1 --format='%h %s' | cut -c1-120)"; \
	   echo "eerie_dirty=$$(git -C $(EERIE) status --porcelain --untracked-files=no | wc -l)"; \
	   echo "eerie_defs=$(DEFS)"; \
	   echo "msi_sim=$(MSI)"; \
	   echo "bfm_dir=$(BFM)"; \
	   echo "bfm_commit=$$(git -C $(BFM) rev-parse HEAD)"; \
	   echo "verilator=$$(verilator --version)"; } > $@
	@cat $@

# the lab's link test, the same binary as the chili backend's (chili 6.test/1.sw/host, BSD-3): -d BDF for any EP
$(RUN)/ep-link-test:
	@mkdir -p $(RUN)
	@if [ -f $(HERE)/../chili/run/ep-link-test ]; then cp $(HERE)/../chili/run/ep-link-test $@; \
	 else echo "rtl/eerie: no ../chili/run/ep-link-test (build rtl/chili first); the guest runs without it" >&2; fi

check: eerie-ok $(RUN)/BUILD_INFO

clean:
	rm -rf $(HERE)/obj $(HERE)/obj-msi $(HERE)/run $(HERE)/run-msi

FORCE:
