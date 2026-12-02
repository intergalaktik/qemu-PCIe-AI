# 11. Tests

## `make test` — fast, no QEMU, suitable for CI

```sh
make test
```

runs

- `make check`: every profile and map validates, `docs/REGISTER_MAP.md` is up to date, shell scripts parse;
- the unit tests in `tests/` (Python standard library only):
  - `test_card_desc.py` — profile validation, the reference register model (LEDs, blink, buttons, W1C,
    INTx/MSI, counters, levels);
  - `test_card.py` — the real `card.py` process with a test CMP client in place of `card_vfu`: CMP, HTTP API,
    WebSocket GUI channel, log, profile switch, and the security checks (Origin/Host, path traversal,
    input validation, body limit, socket permissions, security headers);
  - `test_board_from_kicad.py` — KiCad → image mapping and the shipped sprites (needs Pillow, skipped without);
  - `test_gui_browser.py` — the GUI in headless Chromium: LED images follow the register, a mouse click on
    the board becomes `BTN_EVENT`, the profile switch, the live log, no console errors under the CSP
    (needs Playwright, skipped without).

![make test](images/term_host_make_test.png)

To run the browser test:

```sh
python3 -m pip install pillow playwright
python3 -m playwright install chromium        # add --with-deps on a fresh machine
make test
```

GitHub Actions runs `make test` on every push (`.github/workflows/test.yml`).

## `make e2e` — the whole chain with a QEMU guest

```sh
./deps.sh
make e2e                                     # or: ./e2e_qemu.sh OUT --profile m2 [--variant eerie]
```

`e2e_qemu.sh` starts `emu.sh --demo`; the guest runs `guest_demo.sh` on the serial console, the script clicks
the buttons through the GUI's WebSocket and checks the console and the JSONL log: `lspci` shows the card,
`blink.py` and the LED chaser write the LED register, BTN2 arrives in the guest as INTx and BTN3 through the
status register. It passes only with 10 `PASS` lines and no `FAIL`; console markers are matched at the start
of a line only. Takes 3–10 minutes under TCG.

![e2e_qemu.sh result](images/term_host_e2e.png)

## Documentation screenshots

```sh
python3 -m pip install playwright pyte && python3 -m playwright install chromium
make screenshots
```

`tools/capture_docs.py` starts the emulator, logs in to the guest, types the commands from these pages, holds
the board buttons with the mouse in Chromium and saves the images in `docs/images/`.
