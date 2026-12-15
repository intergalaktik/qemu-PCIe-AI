#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Unit tests of guest/blink.py — the first three layers of docs/how-to-unit-test-a-blinker.md.

1. unit:  blink() against a fake BAR that records every access (offset, value, fake-clock time) and a fake
          clock whose sleep() only advances the time — the exact write sequence, the spacing, the count, the
          speed limits, invalid arguments, Ctrl+C and errors (LED left off), read-back; no real waiting.
2. model: the same blink() against the reference register model (card_desc.Model) on every profile/level:
          the LED the GUI shows and the log line of every write.
3. card:  the same blink() against the running card.py process over its CMP socket (as QEMU's guest would),
          the JSONL log must contain the sequence.
BLINK_PY=<file> tests another blink.py (tools/mutate_blink.py uses it to show that broken copies fail).
  python3 -m unittest -v tests.test_blink        or        python3 -m pytest -v tests/test_blink.py"""
import importlib.util, io, json, math, os, sys, tempfile, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from blink_qemu import card_trace, check_blink_trace  # noqa: E402

BLINK_PY = os.environ.get("BLINK_PY") or os.path.join(ROOT, "guest", "blink.py")
_spec = importlib.util.spec_from_file_location("blink_under_test", BLINK_PY)
blink = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(blink)

LED = 0x100
P1X = os.path.join(ROOT, "profiles/ulx5-pcie-1x/profile.json")
M2 = os.path.join(ROOT, "profiles/ulx5m-m2/profile.json")


class FakeClock:
    """time.monotonic + time.sleep stand-in: sleep() advances the time instantly and is recorded."""

    def __init__(self, interrupt_after=None):
        self.t, self.sleeps, self.interrupt_after = 0.0, [], interrupt_after

    def __call__(self):
        return self.t

    def sleep(self, s):
        if self.interrupt_after is not None and len(self.sleeps) >= self.interrupt_after:
            raise KeyboardInterrupt                      # Ctrl+C arrives while blink.py sleeps
        assert s >= 0 and math.isfinite(s), s
        self.sleeps.append(s)
        self.t += s


class FakeBar:
    """Records every access as (op, offset, value, time). `latency` = seconds one access takes;
    `stuck` = the register ignores writes (a dead card); `fail_write` = the n-th write (1-based) raises OSError."""

    def __init__(self, clock, latency=0.0, stuck=False, fail_write=None):
        self.clock, self.latency, self.stuck, self.fail_write = clock, latency, stuck, fail_write
        self.regs, self.ops, self.closed = {}, [], False

    def write32(self, off, v):
        if len(self.ops) > 100_000:
            raise AssertionError("runaway: more than 100000 accesses (a loop that never sleeps or ends)")
        self.clock.t += self.latency
        self.ops.append(("wr", off, v, round(self.clock.t, 9)))
        if self.fail_write is not None and len(self.writes()) == self.fail_write:
            raise OSError("MMIO write failed")
        if not self.stuck:
            self.regs[off] = v & 0xFFFFFFFF

    def read32(self, off):
        self.clock.t += self.latency
        v = self.regs.get(off, 0)
        self.ops.append(("rd", off, v, round(self.clock.t, 9)))
        return v

    def close(self):
        self.closed = True

    def writes(self):
        return [(off, v) for op, off, v, _ in self.ops if op == "wr"]

    def write_times(self):
        return [t for op, _, _, t in self.ops if op == "wr"]


def first_difference(got, want):
    """Short failure message for long write lists (assertEqual's diff of 1000 items takes minutes)."""
    i = next((i for i, (a, b) in enumerate(zip(got, want)) if a != b), min(len(got), len(want)))
    return f"lengths {len(got)}/{len(want)}, first difference at #{i}: got {got[i:i + 3]}, want {want[i:i + 3]}"


def expected(count):
    """What blink.py --count N must write: N x (on, off), then off once more (the finally)."""
    return [(LED, 1), (LED, 0)] * count + [(LED, 0)]


def run(hz=2.0, count=3, verify=False, **bar_kw):
    clock = FakeClock(bar_kw.pop("interrupt_after", None))
    bar = FakeBar(clock, **bar_kw)
    n = blink.blink(bar, hz=hz, count=count, clock=clock, sleep=clock.sleep, verify=verify)
    return n, bar, clock


class TestSequence(unittest.TestCase):
    def test_led_register_is_0x100(self):
        self.assertEqual(blink.LED_REG, LED)

    def test_exact_write_sequence(self):
        n, bar, _ = run(hz=2, count=3)
        self.assertEqual(n, 3)
        self.assertEqual(bar.writes(), expected(3))
        self.assertEqual([op for op, *_ in bar.ops], ["wr"] * 7, "no reads without --verify")

    def test_repeat_count(self):
        for count in (1, 2, 5, 17):
            with self.subTest(count=count):
                n, bar, _ = run(hz=10, count=count)
                self.assertEqual(n, count)
                self.assertEqual(bar.writes(), expected(count))
                self.assertEqual(sum(1 for _, v in bar.writes() if v == 1), count)

    def test_count_zero_runs_until_interrupted(self):
        clock = FakeClock(interrupt_after=1000)
        bar = FakeBar(clock)
        with self.assertRaises(KeyboardInterrupt):
            blink.blink(bar, hz=50, count=0, clock=clock, sleep=clock.sleep)
        want = [(LED, 1), (LED, 0)] * 500 + [(LED, 1), (LED, 0)]     # the on before sleep 1001, then the final off
        self.assertTrue(bar.writes() == want, first_difference(bar.writes(), want))


class TestTiming(unittest.TestCase):
    def test_half_period_spacing(self):
        _, bar, clock = run(hz=2, count=3)
        self.assertEqual(bar.write_times(), [0.0, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5])
        self.assertEqual(clock.sleeps, [0.25] * 6)

    def test_speed(self):
        for hz in (0.5, 1, 5, 7.3, 100):
            with self.subTest(hz=hz):
                _, bar, _ = run(hz=hz, count=4)
                t = bar.write_times()
                for a, b in zip(t, t[1:]):
                    self.assertAlmostEqual(b - a, 0.5 / hz, places=7)
                self.assertAlmostEqual(t[-1] - t[0], 4 / hz, places=9)

    def test_extreme_speeds(self):
        for hz in (blink.MIN_HZ, blink.MAX_HZ):
            with self.subTest(hz=hz):
                _, bar, clock = run(hz=hz, count=2)
                self.assertEqual(bar.writes(), expected(2))
                self.assertAlmostEqual(clock.t, 2 / hz, places=9)

    def test_no_real_waiting(self):
        t = time.monotonic()
        _, _, clock = run(hz=blink.MIN_HZ, count=3)          # 3 periods = 3000 s of fake time
        self.assertAlmostEqual(clock.t, 3 / blink.MIN_HZ)
        self.assertLess(time.monotonic() - t, 0.5)

    def test_slow_writes_do_not_stretch_the_period(self):
        """Every MMIO access takes 10 ms (slow guest under TCG): edges stay on the 0.1 s grid, no drift."""
        _, bar, _ = run(hz=5, count=10, latency=0.01)
        t = bar.write_times()
        for k, tk in enumerate(t):
            self.assertAlmostEqual(tk, k * 0.1 + 0.01, places=9, msg=f"write {k}")

    def test_writes_slower_than_half_period_never_sleep_negative(self):
        _, bar, clock = run(hz=blink.MAX_HZ, count=3, latency=0.01)     # 10 ms write, 0.5 ms half period
        self.assertEqual(bar.writes(), expected(3))
        self.assertTrue(all(s >= 0 for s in clock.sleeps))


class TestArguments(unittest.TestCase):
    def test_invalid_arguments_write_nothing(self):
        bad = [dict(hz=0), dict(hz=-1), dict(hz=float("nan")), dict(hz=float("inf")),
               dict(hz=blink.MAX_HZ * 1.001), dict(hz=blink.MIN_HZ / 2), dict(hz="2"), dict(hz=True),
               dict(count=-1), dict(count=1.5), dict(count="3"), dict(count=True)]
        for kw in bad:
            with self.subTest(**{k: repr(v) for k, v in kw.items()}):
                clock = FakeClock()
                bar = FakeBar(clock)
                with self.assertRaises(ValueError):
                    blink.blink(bar, **{"hz": 1.0, "count": 1, **kw}, clock=clock, sleep=clock.sleep)
                self.assertEqual(bar.ops, [], "the card is not touched")

    def test_int_hz_is_fine(self):
        _, bar, _ = run(hz=1, count=1)
        self.assertEqual(bar.writes(), expected(1))


class TestKnownStateOnExit(unittest.TestCase):
    def test_ctrl_c_at_any_point_leaves_led_off(self):
        for k in range(6):                              # count=3 -> 6 sleeps; interrupt in each of them
            with self.subTest(interrupted_in_sleep=k):
                clock = FakeClock(interrupt_after=k)
                bar = FakeBar(clock)
                with self.assertRaises(KeyboardInterrupt):
                    blink.blink(bar, hz=2, count=3, clock=clock, sleep=clock.sleep)
                self.assertEqual(bar.writes()[-1], (LED, 0))
                self.assertEqual(bar.regs[LED], 0)
                self.assertEqual(bar.writes()[:-1], [(LED, (i + 1) % 2) for i in range(k + 1)])

    def test_failing_write_still_tries_to_turn_led_off(self):
        clock = FakeClock()
        bar = FakeBar(clock, fail_write=3)               # the second "on" fails
        with self.assertRaises(OSError):
            blink.blink(bar, hz=2, count=3, clock=clock, sleep=clock.sleep)
        self.assertEqual(bar.writes(), [(LED, 1), (LED, 0), (LED, 1), (LED, 0)])
        self.assertEqual(bar.regs[LED], 0)


class TestReadBack(unittest.TestCase):
    def test_verify_reads_after_every_write(self):
        _, bar, _ = run(hz=2, count=2, verify=True)
        self.assertEqual([(op, off, v) for op, off, v, _ in bar.ops],
                         [("wr", LED, 1), ("rd", LED, 1), ("wr", LED, 0), ("rd", LED, 0)] * 2
                         + [("wr", LED, 0), ("rd", LED, 0)])

    def test_verify_only_compares_bit_0(self):
        """led_only RTL keeps 0x100 as plain RAM, the target block masks reserved bits: bit 0 is what lights LED0."""
        clock = FakeClock()
        bar = FakeBar(clock)
        bar.read32 = lambda off: 0xA4 | (bar.regs.get(off, 0) & 1)
        blink.blink(bar, hz=2, count=1, clock=clock, sleep=clock.sleep, verify=True)

    def test_dead_register_is_detected_and_led_off_written(self):
        clock = FakeClock()
        bar = FakeBar(clock, stuck=True)
        with self.assertRaises(blink.ReadBackError) as e:
            blink.blink(bar, hz=2, count=3, clock=clock, sleep=clock.sleep, verify=True)
        self.assertIn("0x100", str(e.exception))
        self.assertEqual(bar.writes(), [(LED, 1), (LED, 0)], "stops at the first mismatch, then writes off")


class TestCli(unittest.TestCase):
    def main(self, *argv, interrupt_after=None, **bar_kw):
        clock = FakeClock(interrupt_after)
        bar = FakeBar(clock, **bar_kw)
        opened = []
        rc = blink.main(list(argv), open_bar=lambda bdf: opened.append(bdf) or bar, clock=clock, sleep=clock.sleep)
        return rc, bar, opened

    def test_defaults(self):
        a = blink.parse_args([])
        self.assertEqual((a.bdf, a.hz, a.count, a.verify), (None, 1.0, 0, False))

    def test_runs_on_the_given_card(self):
        rc, bar, opened = self.main("--bdf", "0000:01:00.0", "--hz", "5", "--count", "5")
        self.assertEqual(rc, 0)
        self.assertEqual(opened, ["0000:01:00.0"])
        self.assertEqual(bar.writes(), expected(5))           # what guest_demo.sh runs
        self.assertAlmostEqual(bar.write_times()[-1], 1.0)
        self.assertTrue(bar.closed)

    def test_invalid_arguments_exit_2_without_opening_the_card(self):
        for argv in (["--hz", "0"], ["--hz", "-1"], ["--hz", "nan"], ["--hz", "inf"], ["--hz", "abc"],
                     ["--hz", "1e9"], ["--count", "-1"], ["--count", "1.5"], ["--count", "x"], ["--bogus"]):
            with self.subTest(argv=argv):
                stderr, sys.stderr = sys.stderr, io.StringIO()
                try:
                    with self.assertRaises(SystemExit) as e:
                        self.main("--bdf", "x", *argv)
                finally:
                    sys.stderr = stderr
                self.assertEqual(e.exception.code, 2)

    def test_ctrl_c_exits_130_with_led_off_and_bar_closed(self):
        rc, bar, _ = self.main("--bdf", "x", "--hz", "2", interrupt_after=3)
        self.assertEqual(rc, 130)
        self.assertEqual(bar.writes()[-1], (LED, 0))
        self.assertTrue(bar.closed)

    def test_readback_error_exits_1(self):
        stderr, sys.stderr = sys.stderr, io.StringIO()
        try:
            rc, bar, _ = self.main("--bdf", "x", "--count", "2", "--verify", stuck=True)
            msg = sys.stderr.getvalue()
        finally:
            sys.stderr = stderr
        self.assertEqual(rc, 1)
        self.assertIn("read back", msg)
        self.assertTrue(bar.closed)


# ---------------------------------------------------------------- layer 2: the reference register model

class ModelBar:
    """read32/write32 on BAR0 of card_desc.Model — what the emulator answers to the guest."""

    def __init__(self, m):
        self.m = m

    def read32(self, off):
        return self.m.read(0, off)

    def write32(self, off, v):
        self.m.write(0, off, v)


class TestOnCardModel(unittest.TestCase):
    def test_stuck_led_fails_despite_correct_readback(self):
        import card_desc as cd
        clock = FakeClock()
        card = cd.Model(cd.load(P1X), "target", clock=clock)
        card.write(0, 0x104, 1)  # BLINK override with period zero holds LED0 on.
        with tempfile.TemporaryDirectory() as log_dir:
            with open(os.path.join(log_dir, "card-pcie.jsonl"), "w", encoding="utf-8") as log:
                log.write('{"src":"card","op":"start","backend":"model","v":"pcie","reg":"target"}\n')
                card.log = log
                blink.blink(ModelBar(card), hz=5, count=5, clock=clock, sleep=clock.sleep, verify=True)
            self.assertEqual(card.led(), 1)
            with self.assertRaisesRegex(AssertionError, "LED output"):
                check_blink_trace(self, log_dir, "pcie")

    def test_every_profile_and_level(self):
        import card_desc as cd
        # (profile, variant, level, mask of the LED that blink.py drives, LEDs lit regardless)
        cases = [(P1X, None, "target", 0b01, 0), (M2, None, "target", 0b01, 0), (M2, "eerie", "target", 0b01, 0),
                 (M2, None, "led_only", 0b10, 0b01), (M2, None, "led_blink", 0b10, 0b01)]
        for path, variant, level, bit, fixed in cases:
            with self.subTest(profile=os.path.basename(os.path.dirname(path)), variant=variant, level=level):
                clock, ev, log = FakeClock(), [], io.StringIO()
                m = cd.Model(cd.load(path, variant), level, clock=clock, on_event=ev.append, log=log)
                ev.clear()
                seen = []                              # the LEDs the GUI shows right after each sleep
                real_sleep = clock.sleep

                def sleep(s):
                    seen.append(m.led())
                    real_sleep(s)
                blink.blink(ModelBar(m), hz=5, count=3, clock=clock, sleep=sleep, verify=True)
                self.assertEqual(seen, [bit | fixed, fixed] * 3)
                self.assertEqual(m.led(), fixed, "LED off at the end")
                recs = [json.loads(x) for x in log.getvalue().splitlines()]
                wr = [(r["t"], int(r["v"], 16)) for r in recs if r["op"] == "wr" and r["reg"] == "LED"]
                self.assertEqual([v for _, v in wr], [1, 0] * 3 + [0])
                for k, (t, _) in enumerate(wr):
                    self.assertAlmostEqual(t, k * 0.1, places=6)
                self.assertEqual(sum(1 for r in recs if r["op"] == "rd" and r["reg"] == "LED"), 7, "read-back")


class TestBlinkGuestMarkers(unittest.TestCase):
    def test_success_marker_cannot_hide_a_wrong_digest(self):
        from blink_qemu import check_blink_markers
        script, helper, wrong = "a" * 64, "b" * 64, "c" * 64
        source = f"EMU: BLINK_SOURCE {script} {helper}".encode()
        check_blink_markers(self, [source, b"EMU: BLINK_OK"], script, helper)
        for name, first, second in (("blink.py", wrong, helper), ("bar.py", script, wrong)):
            with self.subTest(file=name):
                source = f"EMU: BLINK_SOURCE {first} {second}".encode()
                with self.assertRaisesRegex(AssertionError, "SHA-256"):
                    check_blink_markers(self, [source, b"EMU: BLINK_OK"], script, helper)


# ---------------------------------------------------------------- layer 3: the card.py process

class CmpBar:
    """read32/write32 over the CMP socket of a running card.py — the path card_vfu takes for a guest access."""

    def __init__(self, client):
        self.c = client

    def read32(self, off):
        return self.c.read(off)

    def write32(self, off, v):
        self.c.write(off, v)


class TestOnCardProcess(unittest.TestCase):
    def connect(self, *args):
        import cmproto
        from test_card import Running
        card = Running(*args)
        self.addCleanup(card.close)
        client = cmproto.Client(card.cmp_sock, 0xCC00CC00)
        self.addCleanup(client.close)
        return card, CmpBar(client)

    def test_log_has_the_sequence(self):
        card, bar = self.connect("--profile", "pcie")
        blink.blink(bar, hz=20, count=3, verify=True)  # real clock
        self.assertEqual(card.state()["led"], 0)
        led = [r for r in card_trace(card.log) if r.get("reg") == "LED"]
        self.assertEqual([(r["op"], int(r["v"], 16)) for r in led],
                         [(op, v) for _, v in expected(3) for op in ("wr", "rd")])
        self.assertGreaterEqual(led[-2]["t"] - led[0]["t"], 0.14, "6 half periods of 25 ms = 0.15 s")

    def test_blink_led1_preserves_link(self):
        card, bar = self.connect("--profile", "m2", "--level", "led_only")
        self.assertEqual(card.state()["led"], 0b01)
        clock = FakeClock()
        blink.blink(bar, hz=5, count=5, clock=clock, sleep=clock.sleep, verify=True)
        self.assertEqual(card.state()["led"], 0b01)
        self.assertEqual([round(s, 6) for s in clock.sleeps], [0.1] * 10)
        check_blink_trace(self, card.log, "m2")


if __name__ == "__main__":
    unittest.main()
