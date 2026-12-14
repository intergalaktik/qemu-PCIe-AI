# SPDX-License-Identifier: BSD-3-Clause
# make test      unit tests + browser tests (Playwright tests are skipped when Playwright is not installed)
#                + the mutation checks of the blink.py tests and of the generated card_io.sv (RTL backend;
#                skipped without Verilator)
# make rtl       generate rtl/card_io/card_io.sv from the map and build the Verilator RTL backend (ADR-EMU-0002)
# make check     profile/map validation, register map up to date, shell syntax
# make deps      QEMU + libvfio-user + guest image into .deps/ (no root, ~1 min + download)
# make blink     QEMU test after make deps. PROFILE=m2|pcie, optional SCRIPT=/path/to/blink.py
# make e2e       full chain with a QEMU guest for both profiles (needs `make deps`; 3–10 min each under TCG)
# make compare   e2e for every backend side by side + tools/run_backend.py, then the table OUT/backends.md/.json
#                (chili and eerie need their rtl/*/run built; 30–45 min under TCG, the runs go in parallel)
# make docs      regenerate docs/REGISTER_MAP.md
# make screenshots   regenerate docs/images/ from a running emulator (needs `make deps`, Playwright and pyte)
PYTHON ?= python3
OUT ?= out

.PHONY: test check unit mutation rtl deps vfu blink e2e e2e-pcie e2e-m2 compare docs screenshots clean
test: check unit mutation

unit:
	$(PYTHON) -m unittest discover -s tests -v

mutation:
	$(PYTHON) tools/mutate_blink.py
	@probe=$$($(MAKE) -s -C rtl/card_io has-verilator) || exit 1; \
	case "$$(printf '%s\n' "$$probe" | grep -Ex 'yes|no')" in \
	    yes) $(MAKE) -s -C rtl/card_io && $(PYTHON) tools/mutate_card_io.py ;; \
	    no) echo "mutation (card_io.sv): skipped, Verilator not available" ;; \
	    *) echo "Unexpected Verilator probe output" >&2; exit 1 ;; \
	esac

rtl:
	$(PYTHON) tools/gen_card_io.py
	$(MAKE) -C rtl/card_io all lint

check:
	$(PYTHON) card_desc.py check profiles/*/profile.json
	$(PYTHON) card_desc.py check profiles/ulx5m-m2/profile.json --variant eerie
	$(PYTHON) card_desc.py map profiles/*/profile.json | diff -u docs/REGISTER_MAP.md -
	$(PYTHON) tools/gen_card_io.py --check
	bash -n emu.sh && bash -n deps.sh && bash -n e2e_qemu.sh && bash -n vfu/build.sh && bash -n guest/guest_demo.sh && bash -n guest/chili_demo.sh && bash -n guest/eerie_demo.sh

deps:
	./deps.sh

vfu:
	./vfu/build.sh

# Only an explicit SCRIPT= selects another file. Keep paths out of the shell command.
unexport SCRIPT PROFILE
blink: export EMU_BLINK_PROFILE := $(if $(filter command line,$(origin PROFILE)),$(value PROFILE),m2)
blink: export EMU_BLINK_SCRIPT := $(if $(filter command line,$(origin SCRIPT)),$(value SCRIPT),guest/blink.py)
blink:
	$(PYTHON) tests/blink_qemu.py

e2e: e2e-pcie e2e-m2

e2e-pcie:
	./e2e_qemu.sh $(OUT)/e2e-pcie --profile pcie

e2e-m2:
	./e2e_qemu.sh $(OUT)/e2e-m2 --profile m2

BACKENDS ?= model card_io chili eerie
compare:
	@if [ -d "$(OUT)/cmp" ]; then \
	    previous=$$(mktemp -d "$(OUT)/previous.XXXXXXXX") && mv "$(OUT)/cmp" "$$previous/"; \
	fi
	@mkdir -p $(OUT)/cmp
	@for b in $(BACKENDS); do ./e2e_qemu.sh $(OUT)/cmp/$$b --backend $$b > $(OUT)/cmp/$$b.out 2>&1 & done; wait
	@for b in $(filter chili eerie,$(BACKENDS)); do $(PYTHON) tools/run_backend.py --backend $$b --out $(OUT)/cmp/rb_$$b || true; done
	@[ ! -x rtl/eerie/run-msi/Vtb ] || $(PYTHON) tools/run_backend.py --backend eerie --msi --out $(OUT)/cmp/rb_eerie_msi || true
	@set --; for d in "$(OUT)"/cmp/rb_*; do [ ! -d "$$d" ] || set -- "$$@" "$$d"; done; \
	$(PYTHON) tools/compare_backends.py --e2e $(addprefix $(OUT)/cmp/,$(BACKENDS)) \
	    --rb "$$@" --md $(OUT)/backends.md --json $(OUT)/backends.json

docs:
	$(PYTHON) card_desc.py map profiles/*/profile.json > docs/REGISTER_MAP.md

screenshots:
	$(PYTHON) tools/capture_docs.py --out docs/images

clean:
	rm -rf $(OUT) logs vfu/card_vfu
	$(MAKE) -C rtl/card_io clean
