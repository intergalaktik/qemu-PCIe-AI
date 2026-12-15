# SPDX-License-Identifier: BSD-3-Clause
# RTL backend, step 1 (ADR-EMU-0002 §4.1): the generated card_io.sv under Verilator, one binary per level.
#   make            build obj_target/rtl_sim, obj_led_only/rtl_sim, obj_led_blink/rtl_sim
#   make lint       verilator --lint-only -Wall for every level (must print no warning)
#   make synth      yosys synth_gatemate of card_io.sv (the file that goes into the bitstream)
# VERILATOR / YOSYS come from OSS=<oss-cad-suite bin directory> when given, otherwise from PATH.
OSS ?=
VERILATOR ?= $(if $(OSS),$(OSS)/verilator,verilator)
YOSYS ?= $(if $(OSS),$(OSS)/yosys,yosys)
DEBOUNCE ?= 4
SV := card_io.sv card_bar0.sv
LEVELS := target:0 led_only:1 led_blink:2
BINS := $(foreach l,$(LEVELS),obj_$(word 1,$(subst :, ,$(l)))/rtl_sim)

.PHONY: all lint synth clean has-verilator
all: $(BINS)

has-verilator:
	@# Let the shell parse quoted paths and wrappers just as it does for the build.
	@set -- $(VERILATOR); \
	if command -v "$$1" >/dev/null; then echo yes; else echo no; fi

obj_%/rtl_sim: $(SV) rtl_sim.cpp Makefile
	$(VERILATOR) --cc --exe --build -O3 -j 4 -Wno-fatal --top-module card_bar0 \
	    -GLEVEL=$(word 2,$(subst :, ,$(filter $*:%,$(LEVELS)))) -GDEBOUNCE=$(DEBOUNCE) \
	    --Mdir obj_$* -o rtl_sim $(SV) rtl_sim.cpp >obj_$*.build.log 2>&1 || { cat obj_$*.build.log; exit 1; }

lint:
	@for l in 0 1 2; do $(VERILATOR) --lint-only -Wall -GLEVEL=$$l --top-module card_bar0 $(SV) || exit 1; done; \
	    echo "lint: 0 warnings (levels 0 1 2)"

synth:
	$(YOSYS) -p "read_verilog -sv card_io.sv; synth_gatemate -top card_io" >synth.log 2>&1 || { tail -20 synth.log; exit 1; }
	@grep -E "^ +[0-9]+ +(cells|CC_)" synth.log | tail -12; grep -ci "^error" synth.log || true

clean:
	rm -rf obj_* obj_*.build.log
