# SPDX-License-Identifier: BSD-3-Clause
# make test      unit tests + browser tests (Playwright tests are skipped when Playwright is not installed)
#                + the mutation check of the blink.py tests
# make check     profile/map validation, register map up to date, shell syntax
# make deps      QEMU + libvfio-user + guest image into .deps/ (no root, ~1 min + download)
# make e2e       full chain with a QEMU guest for both profiles (needs `make deps`; 3–10 min each under TCG)
# make docs      regenerate docs/REGISTER_MAP.md
# make screenshots   regenerate docs/images/ from a running emulator (needs `make deps`, Playwright and pyte)
PYTHON ?= python3
OUT ?= out

.PHONY: test check unit mutation deps vfu e2e e2e-pcie e2e-m2 docs screenshots clean
test: check unit mutation

unit:
	$(PYTHON) -m unittest discover -s tests -v

mutation:
	$(PYTHON) tools/mutate_blink.py

check:
	$(PYTHON) card_desc.py check profiles/*/profile.json
	$(PYTHON) card_desc.py check profiles/ulx5m-m2/profile.json --variant eerie
	$(PYTHON) card_desc.py map profiles/*/profile.json | diff -u docs/REGISTER_MAP.md -
	bash -n emu.sh && bash -n deps.sh && bash -n e2e_qemu.sh && bash -n vfu/build.sh && bash -n guest/guest_demo.sh

deps:
	./deps.sh

vfu:
	./vfu/build.sh

e2e: e2e-pcie e2e-m2

e2e-pcie:
	./e2e_qemu.sh $(OUT)/e2e-pcie --profile pcie

e2e-m2:
	./e2e_qemu.sh $(OUT)/e2e-m2 --profile m2

docs:
	$(PYTHON) card_desc.py map profiles/*/profile.json > docs/REGISTER_MAP.md

screenshots:
	$(PYTHON) tools/capture_docs.py --out docs/images

clean:
	rm -rf $(OUT) logs vfu/card_vfu
