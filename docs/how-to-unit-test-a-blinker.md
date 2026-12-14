# How to unit-test a blinker

*"A robot wrote a script that blinks an LED and checked it by looking at it. What is the proper way to
unit-test a blinker and every detail of such a script?"*

Looking at a blinking LED proves that *something* blinks. It does not prove the order of the writes, the
half-period, the number of blinks, what happens on Ctrl+C, or that a broken card is noticed. This page uses
`guest/blink.py` as the worked example and builds a test pyramid around it: many fast tests at the bottom,
a few slow ones at the top, and every layer checks something the layer below cannot.

| layer | what runs | what it proves | time | where |
|---|---|---|---|---|
| 1. unit | `blink()` + fake BAR + fake clock | exact write sequence, spacing, count, limits, errors, Ctrl+C, read-back | 0.5 s | `tests/test_blink.py` |
| — mutation | 14 broken copies of `blink.py` | the unit tests actually catch broken code | 8 s | `tools/mutate_blink.py` |
| 2. card model | `blink()` + `card_desc.Model` | the register map turns those writes into the right LED on every profile/level | in 1 | `tests/test_blink.py` |
| 3. card process | `blink()` + `card.py` over its CMP socket | PCIe timing and M.2 LED1 output with the link up | 0.3 s | `tests/test_blink.py` |
| 4. e2e QEMU | `blink.py` in a Linux guest, MMIO through vfio-user | real kernel, real sysfs `resource0`, real `mmap`; the log holds the sequence at 5 Hz | 3–10 min | `e2e_qemu.sh` |
| 5. hardware | `blink.py --verify` on the card in a CM5 | the real RTL answers the read-back; a logic analyzer measures the LED pin | by hand | below |

`make test` runs layers 1–3 and the mutation check (no QEMU, no root, Python standard library only).

## 0. Make the script testable: separate the logic from the I/O

The first version of `blink.py` opened the BAR at import time and called `time.sleep()` directly, so the only
way to test it was to run it on a card and look. Now the blinking is one function that receives everything it
touches:

```python
def blink(bar, hz=1.0, count=0, clock=time.monotonic, sleep=time.sleep, verify=False):
    check_args(hz, count)                       # ValueError before the card is touched
    half = 0.5 / hz
    t0, edge, n = clock(), 0, 0
    try:
        while count == 0 or n < count:
            for v in (LED_ON, LED_OFF):
                _put(bar, v, verify)            # write32, and with verify a read32 that must match bit 0
                edge += 1
                delay = t0 + edge * half - clock()   # fixed grid: slow writes do not stretch the period
                if delay > 0:
                    sleep(delay)
            n += 1
    finally:
        bar.write32(LED_REG, LED_OFF)           # Ctrl+C or a failing write: the LED is left off
    ...
```

- `bar` is anything with `read32(offset)` / `write32(offset, value)`. On the card it is `bar.Bar`
  (one aligned 32-bit access through `ctypes`, see [tests](11-testing.md)); in the tests it is a fake.
- `clock` and `sleep` are injected, so a test can run 3000 seconds of blinking in a millisecond.
- `main(argv, open_bar, clock, sleep)` only parses arguments, opens the card and maps the outcome to an exit
  code (0, 1 = read-back mismatch, 2 = bad arguments, 130 = Ctrl+C). The command line is unchanged
  (`--bdf`, `--hz`, `--count`); `--verify` is new and optional.

## 1. Unit tests: a fake BAR and a fake clock

```python
class FakeClock:                       # time.monotonic + time.sleep
    def __call__(self):  return self.t
    def sleep(self, s):  self.sleeps.append(s); self.t += s        # no real waiting

class FakeBar:                         # records (op, offset, value, fake time) of every access
    def write32(self, off, v): self.ops.append(("wr", off, v, self.clock.t)); self.regs[off] = v
    def read32(self, off):     self.ops.append(("rd", off, self.regs.get(off, 0), self.clock.t)); ...
```

The tests then assert on the recording, not on a picture:

| detail | test | expected |
|---|---|---|
| order and values | `test_exact_write_sequence` | `count=3` writes exactly `0x100←1, 0x100←0` ×3, then `0x100←0` |
| spacing | `test_half_period_spacing`, `test_speed` | write times `0, 0.25, 0.5 … 1.5` s at 2 Hz; every gap `0.5/hz` for 0.5–100 Hz |
| no drift | `test_slow_writes_do_not_stretch_the_period` | every write takes 10 ms, edges still on the 0.1 s grid |
| repeat count | `test_repeat_count` | 1, 2, 5, 17 blinks → that many `1` writes |
| 0 = forever | `test_count_zero_runs_until_interrupted` | 500 periods until the fake sleep raises Ctrl+C |
| speed limits | `test_extreme_speeds`, `test_no_real_waiting` | 0.001 Hz (3000 s of fake time in < 0.5 s real) and 1000 Hz |
| invalid arguments | `test_invalid_arguments_write_nothing`, `test_invalid_arguments_exit_2_…` | hz 0, −1, NaN, ∞, out of range, a string; count −1, 1.5 → error, the card is not touched; CLI exit 2 |
| Ctrl+C | `test_ctrl_c_at_any_point_leaves_led_off` | interrupted in each of the 6 sleeps → last write is `0x100←0` |
| failing write | `test_failing_write_still_tries_to_turn_led_off` | an `OSError` on a write → LED still written off |
| read-back | `test_verify_reads_after_every_write`, `test_dead_register_is_detected_…` | `--verify` reads after every write; a register that ignores writes → `ReadBackError`, exit 1, LED off |

The following sample output predates the M.2 process test. Run the suite for current counts.

```text
$ python3 -m pytest -v tests/test_blink.py
platform linux -- Python 3.13.5, pytest-9.1.1, pluggy-1.6.0
collected 24 items
tests/test_blink.py::TestSequence::test_count_zero_runs_until_interrupted PASSED
tests/test_blink.py::TestSequence::test_exact_write_sequence PASSED
tests/test_blink.py::TestSequence::test_led_register_is_0x100 PASSED
tests/test_blink.py::TestSequence::test_repeat_count PASSED
tests/test_blink.py::TestTiming::test_extreme_speeds PASSED
tests/test_blink.py::TestTiming::test_half_period_spacing PASSED
tests/test_blink.py::TestTiming::test_no_real_waiting PASSED
tests/test_blink.py::TestTiming::test_slow_writes_do_not_stretch_the_period PASSED
tests/test_blink.py::TestTiming::test_speed PASSED
tests/test_blink.py::TestTiming::test_writes_slower_than_half_period_never_sleep_negative PASSED
tests/test_blink.py::TestArguments::test_int_hz_is_fine PASSED
tests/test_blink.py::TestArguments::test_invalid_arguments_write_nothing PASSED
tests/test_blink.py::TestKnownStateOnExit::test_ctrl_c_at_any_point_leaves_led_off PASSED
tests/test_blink.py::TestKnownStateOnExit::test_failing_write_still_tries_to_turn_led_off PASSED
tests/test_blink.py::TestReadBack::test_dead_register_is_detected_and_led_off_written PASSED
tests/test_blink.py::TestReadBack::test_verify_only_compares_bit_0 PASSED
tests/test_blink.py::TestReadBack::test_verify_reads_after_every_write PASSED
tests/test_blink.py::TestCli::test_ctrl_c_exits_130_with_led_off_and_bar_closed PASSED
tests/test_blink.py::TestCli::test_defaults PASSED
tests/test_blink.py::TestCli::test_invalid_arguments_exit_2_without_opening_the_card PASSED
tests/test_blink.py::TestCli::test_readback_error_exits_1 PASSED
tests/test_blink.py::TestCli::test_runs_on_the_given_card PASSED
tests/test_blink.py::TestOnCardModel::test_every_profile_and_level PASSED
tests/test_blink.py::TestOnCardProcess::test_log_has_the_sequence PASSED
==================== 24 passed, 44 subtests passed in 0.52s ====================
```

![pytest tests/test_blink.py](images/term_host_pytest_blink.png)

(`python3 -m unittest -v tests.test_blink` runs the same tests without pytest.)

## Do the tests catch a broken blinker? Mutation check

Passing tests only matter if they fail on wrong code. `tools/mutate_blink.py` makes one broken copy of
`blink.py` per row, runs `tests/test_blink.py` against it (`BLINK_PY=<copy>`), and fails if any copy still passes:

```text
$ python3 tools/mutate_blink.py
original blink.py: PASS (OK)
mutant  1: killed    order: off before on                          (FAILED (failures=26))
mutant  2: killed    spacing: full period instead of half          (FAILED (failures=16))
mutant  3: killed    spacing: relative sleep (slow writes drift)   (FAILED (failures=1))
mutant  4: killed    spacing: no sleep at all                      (FAILED (failures=25))
mutant  5: killed    count: one blink too many                     (FAILED (failures=24))
mutant  6: killed    count: 0 means none instead of forever        (FAILED (failures=2))
mutant  7: killed    exit: LED not turned off at the end           (FAILED (failures=32))
mutant  8: killed    register: wrong offset                        (FAILED (failures=28))
mutant  9: killed    value: LED on writes 0xFF                     (FAILED (failures=19, errors=8))
mutant 10: killed    read-back: mismatch ignored                   (FAILED (failures=2))
mutant 11: killed    read-back: never reads                        (FAILED (failures=9))
mutant 12: killed    args: hz = 0 accepted                         (FAILED (failures=1, errors=1))
mutant 13: killed    args: negative count accepted                 (FAILED (failures=1))
mutant 14: killed    cli: Ctrl+C exit code                         (FAILED (failures=1))
mutation: 14/14 killed
```

![tools/mutate_blink.py: 14/14 mutants killed](images/term_host_mutate_blink.png)

Mutant 3 is the old `time.sleep(half)` loop: it blinks fine on a desk, but every slow MMIO write adds to the
period. Only `test_slow_writes_do_not_stretch_the_period` notices — that is the kind of test a visual check
never replaces. When you add a feature to the blinker, add the mutant that breaks it.

## 2. Card model: the same writes through the register map

`card_desc.Model` is the reference model the emulator answers with. A tiny adapter gives it `read32`/`write32`,
and the *unchanged* `blink()` runs against it with the fake clock on every profile and level:

| profile / level | LEDs while on / off | why it matters |
|---|---|---|
| ulx5-PCIe-1x, ULX5M-M2, M2 `eerie` — `target` | `0b01` / `0b00` | bit 0 of 0x100 is LED0 |
| ULX5M-M2 — `led_only`, `led_blink` | `0b11` / `0b01` | the openCologne level-A RTL drives physical LED1 from bit 0, LED0 is `link_up` |

The test also checks that the model's log has the 7 writes at `0, 0.1 … 0.6` s and 7 read-backs. A unit test
with a fake BAR cannot know that on the level-A bitstream "LED0" is a different pin; this layer does.

## 3. Card process: the emulator itself

`TestOnCardProcess` starts `card.py --no-vfu` and connects to its CMP socket the way `card_vfu` does for QEMU.
`blink()` runs with the real clock (20 Hz, 3 blinks, `verify=True`); the JSONL log must contain
`1,0,1,0,1,0,0`, ≥ 0.14 s from first to last write, and 7 read-backs. The GUI follows the same writes:

![GUI while blink() drives card.py over CMP: every write followed by its read-back, 0.1 s apart](images/gui_pcie_blink_unit_layer3.png)

The M.2 process case uses a fake clock for five cycles at 5 Hz on `led_only`. It shares the trace
check with [the isolated QEMU case](11-testing.md#blink-in-qemu). Each LED read includes the register
value (`v`) and a sample of the resolved outputs (`led`).

## 4. End to end in QEMU: the log must contain the sequence

Use `make blink PROFILE=pcie` for LED0 or `make blink PROFILE=m2` for LED1 with link up.
Both accept [a separate script via SCRIPT=](11-testing.md#blink-in-qemu). The full demo below
uses `target`, which also supports the chaser and buttons.

`e2e_qemu.sh` boots a Debian guest; `guest_demo.sh` runs `python3 blink.py --hz 5 --count 5 --verify` through
the guest kernel's sysfs `resource0` and `mmap`, vfio-user and `card_vfu`. Besides the `EMU: BLINK_OK` console
marker, the card log must contain the exact blink writes `1,0 ×5, 0` and the first-to-last span must be
0.9–3.0 s (1.0 s nominal). `tests/test_e2e_verdict.py` proves that this check fails for swapped on/off, one
blink short, no final off, 5 ms and 1 s edges. A real run (x86_64, TCG):

```text
$ ./e2e_qemu.sh out/e2e-pcie --profile pcie
PASS guest booted and lspci finished (112 s)
PASS LED chaser over all 8 LEDs in the guest
PASS blink.py in the guest
PASS click BTN2 -> INTx in the guest
PASS click BTN3 -> status register in the guest
PASS log: blink (>= 10 LED writes) and the 0xFF pattern
PASS log: blink.py sequence 1,0 x5 + 0 at 5 Hz (1.001 s, 0.9..3.0 s)
PASS log: INTx asserted on click
PASS lspci output in the guest shows the card
PASS guest: BTN2 press + release arrived by interrupt (INTx)
PASS guest: BTN3 press + release through the status register
e2e: PASS
```

The blink part of that log, with the read-backs of `--verify`:

```text
112.672921 wr 0x1   112.673892 rd 0x1
112.773771 wr 0x0   112.774173 rd 0x0
112.873262 wr 0x1   112.873653 rd 0x1
...
113.573638 wr 0x0   113.574160 rd 0x0
113.673756 wr 0x0   113.674151 rd 0x0      <- the final off
```

![blink.py in the QEMU guest: LED0 lit in the GUI, the write in the log](images/gui_pcie_blink_led0_on.png)

## 5. Hardware: read-back and a logic analyzer

On the real card (in a CM5) the emulator is gone, so check the two things only hardware can show.

**Register read-back.** `--verify` reads 0x100 back after every write and exits 1 on a mismatch:

```sh
sudo python3 blink.py --hz 5 --count 5 --verify; echo "exit $?"      # expect: exit 0
```

A read of `0xffffffff` after an OFF write fails because bit 0 is high. Ordinary RAM at the same
offset can return every written value even when there is no LED connected. On `target` a hardware
override at `0x104` can also hold the output high. Check the output separately.

**Timing on the pin.** Read-back proves the register, not the LED. Put a logic analyzer on the LED pin —
LED0 = D9 = `IO_EB_A7` on the `target` level; on the openCologne level-A bitstream (`led_only`) bit 0 drives
LED1 = D10 = `IO_EB_B6` (pins: [REGISTER_MAP.md](REGISTER_MAP.md)) — and capture one run, e.g. with sigrok:

```sh
sigrok-cli -d fx2lafw --config samplerate=1M --time 3s --channels D0 -t D0=r -o blink.sr &
sudo python3 blink.py --hz 5 --count 5 --verify
sigrok-cli -i blink.sr -P timing:data=D0 -A timing    # every high and low time
```

Expected: exactly 5 rising edges, high and low times 100 ms each (Linux scheduling adds well under a
millisecond on an idle CM5; the fixed edge grid keeps the 5 periods at 1.0 s in total), and the pin low after
the last edge. The same numbers as layers 1–4 — the pyramid checks one specification from the function
up to the copper.

## Running it

```sh
make test                                   # layers 1–3, mutation check, everything else in tests/
python3 -m pytest -v tests/test_blink.py    # just the blinker
python3 tools/mutate_blink.py -v            # mutation check with the failing test output
make e2e                                    # layer 4 (needs ./deps.sh)
```
