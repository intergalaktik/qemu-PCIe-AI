#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Tests of the card description and the reference model.  python3 -m unittest -v tests.test_card_desc"""
import copy, io, json, os, re, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import card_desc as cd  # noqa: E402

P1X = os.path.join(ROOT, "profiles/ulx5-pcie-1x/profile.json")
M2 = os.path.join(ROOT, "profiles/ulx5m-m2/profile.json")
HZ = 31250000


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def model(path=P1X, level=None, mode="msi"):
    clock, ev, log = Clock(), [], io.StringIO()
    m = cd.Model(cd.load(path), level, clock=clock, on_event=ev.append, log=log)
    m.set_irq_mode(mode)
    ev.clear()
    return m, clock, ev, log


def irqs(ev):
    return [d for d in ev if d["kind"] == "irq"]


class Profiles(unittest.TestCase):
    def test_both_profiles_pass(self):
        for path in (P1X, M2):
            d = cd.load(path)
            self.assertEqual(len(d["profile"]["pins"]["led"]), 8)
            self.assertEqual(len(d["profile"]["pins"]["btn"]), 3)

    def test_same_pins_on_both_boards(self):
        a, b = (cd.load(p)["profile"]["pins"] for p in (P1X, M2))
        for g in ("led", "btn"):
            self.assertEqual([x["fpga"] for x in a[g]], [x["fpga"] for x in b[g]])

    def test_variant_eerie(self):
        pc = cd.load(M2, "eerie")["profile"]["pcie"]
        self.assertEqual((cd.num(pc["vendor_id"]), cd.num(pc["device_id"])), (0x1397, 0x4D32))

    def test_guest_blink_py_matches_map(self):
        """guest/blink.py must work unchanged: same LED register address, and the guest helpers find every vendor."""
        with open(os.path.join(ROOT, "guest/blink.py")) as f:
            led_reg = int(re.search(r"LED_REG = (0x[0-9a-fA-F]+)", f.read()).group(1), 16)
        with open(os.path.join(ROOT, "guest/bar.py")) as f:
            vendors = re.search(r"VENDORS = \(([^)]*)\)", f.read()).group(1)
        for path, variant in ((P1X, None), (M2, None), (M2, "eerie")):
            d = cd.load(path, variant)
            m = d["maps"][0]
            led = next(r for r in m["registers"] if r["name"] == "LED")
            self.assertEqual(cd.num(m["base"]) + cd.num(led["offset"]), led_reg)
            self.assertIn(f'"{cd.num(d["profile"]["pcie"]["vendor_id"]):#06x}"', vendors)

    def _errors(self, change):
        d = cd.load(P1X)
        p, maps = copy.deepcopy(d["profile"]), copy.deepcopy(d["maps"])
        change(p, maps)
        return cd.check(p, maps, d["dir"])

    def test_error_repeated_offset(self):
        e = self._errors(lambda p, m: m[0]["registers"][1].update(offset="0x00"))
        self.assertTrue(any("repeated" in x for x in e), e)

    def test_error_pin_count(self):
        e = self._errors(lambda p, m: p["pins"]["led"].pop())
        self.assertTrue(any("the map requires 8" in x for x in e), e)

    def test_error_image_size(self):
        e = self._errors(lambda p, m: p["image"].update(width=100))
        self.assertTrue(any("actual size" in x for x in e), e)

    def test_error_irq_without_interrupts(self):
        e = self._errors(lambda p, m: p["pcie"].update(interrupts={"intx": False, "msi_vectors": 0}))
        self.assertTrue(any("neither INTx nor MSI" in x for x in e), e)

    def test_error_pin_outside_image(self):
        e = self._errors(lambda p, m: p["pins"]["btn"][0].update(x=5000))
        self.assertTrue(any("outside the image" in x for x in e), e)

    def test_error_block_outside_bar(self):
        e = self._errors(lambda p, m: m[0].update(base="0xFF0"))
        self.assertTrue(any("exceeds BAR0" in x for x in e), e)

    def test_register_map_md_is_generated(self):
        expected = cd.map_md([cd.load(P1X), cd.load(M2)])
        with open(os.path.join(ROOT, "docs/REGISTER_MAP.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), expected, "run: python3 card_desc.py map profiles/*/profile.json > docs/REGISTER_MAP.md")

    def test_profile_outside_repo_finds_map(self):
        import shutil, tempfile
        with tempfile.TemporaryDirectory() as t:
            dst = os.path.join(t, "mycard")
            shutil.copytree(os.path.dirname(P1X), dst)
            d = cd.load(os.path.join(dst, "profile.json"))
            self.assertEqual(d["maps"][0]["name"], "card_io")


class ModelTarget(unittest.TestCase):
    def test_led_like_blink_py(self):
        m, _, ev, _ = model()
        m.write(0, 0x100, 1)
        self.assertEqual(m.led(), 0b1)
        m.write(0, 0x100, 0xA5)
        self.assertEqual(m.led(), 0xA5)
        m.write(0, 0x100, 0)
        self.assertEqual([d["led"] for d in ev if d["kind"] == "led"], [1, 0xA5, 0])
        m.write(0, 0x100, 0xFFFFFFFF)
        self.assertEqual(m.read(0, 0x100), 0xFF, "reserved bits read as 0")

    def test_blink_register(self):
        m, clock, _, _ = model()
        m.write(0, 0x104, (HZ & ~0xFF) | 1)               # 1 Hz on LED0
        states = []
        for t in (0.1, 0.4, 0.6, 0.9, 1.1):
            clock.t = t
            states.append(m.led() & 1)
        self.assertEqual(states, [1, 1, 0, 0, 1])
        m.write(0, 0x104, 1)                              # period 0 = always on
        self.assertEqual(m.led() & 1, 1)

    def test_button_state_event_w1c(self):
        m, _, _, _ = model()
        m.set_button(1, True)
        self.assertEqual(m.read(0, 0x108), 0b010)
        self.assertEqual(m.read(0, 0x10C), 0b010)
        m.set_button(1, False)
        self.assertEqual(m.read(0, 0x108), 0)
        self.assertEqual(m.read(0, 0x10C), 0b010 | (0b010 << 8))
        m.write(0, 0x10C, 0b010)                          # W1C clears only the press
        self.assertEqual(m.read(0, 0x10C), 0b010 << 8)

    def test_msi_only_with_mask_and_on_new_bit(self):
        m, _, ev, _ = model()
        m.set_button(0, True)
        self.assertEqual(irqs(ev), [], "no interrupt without the mask")
        m.write(0, 0x110, 0b111)                          # the mask reveals an already latched event
        self.assertEqual(len(irqs(ev)), 1)
        m.set_button(0, False)                            # release is not in the mask
        m.set_button(0, True)                             # bit 0 is already pending
        self.assertEqual(len(irqs(ev)), 1)
        m.set_button(2, True)
        self.assertEqual(len(irqs(ev)), 2)
        self.assertEqual(m.read(0, 0x114), 0b101)
        self.assertEqual(m.read(0, 0x120), 2)             # CNT_IRQ

    def test_intx_level(self):
        m, _, ev, _ = model(mode="intx")
        m.write(0, 0x110, 0b001)
        m.set_button(0, True)
        m.write(0, 0x10C, 0b001)
        self.assertEqual([d["level"] for d in irqs(ev)], [1, 0])

    def test_counters_clock_id_scratch(self):
        m, clock, _, _ = model()
        self.assertEqual(m.read(0, 0x13C), 0x494F0001)
        m.write(0, 0x13C, 0)                              # RO does not change
        self.assertEqual(m.read(0, 0x13C), 0x494F0001)
        m.write(0, 0x130, 0x11223344)
        m.write(0, 0x131, 0xAB, size=1)                   # single byte write (byte enable)
        self.assertEqual(m.read(0, 0x130), 0x1122AB44)
        self.assertEqual(m.read(0, 0x132, size=2), 0x1122)
        clock.t = 0.001
        self.assertEqual(m.read(0, 0x128), HZ // 1000)
        m.set_button(2, True)
        self.assertEqual(m.read(0, 0x124), 1)
        self.assertEqual(m.read(0, 0x118), 3)             # 3 writes into the block (including the RO one)
        n = m.read(0, 0x11C)
        self.assertEqual(m.read(0, 0x11C), n + 1)
        m.write(0, 0x12C, 1)
        self.assertEqual(m.read(0, 0x118), 0)
        self.assertEqual(m.read(0, 0x12C), 0)

    def test_rest_of_bar_is_ram(self):
        m, _, _, _ = model()
        m.write(0, 0x000, 0xDEADBEEF)
        self.assertEqual(m.read(0, 0x000), 0xDEADBEEF)
        m.write(0, 0x200, 0x1122334455667788, size=8)
        self.assertEqual(m.read(0, 0x200, size=8), 0x1122334455667788)
        self.assertEqual(m.read(0, 0x204), 0x11223344)

    def test_log_is_jsonl(self):
        m, _, _, log = model()
        m.write(0, 0x100, 3)
        m.set_button(0, True)
        m.read(0, 0x108)
        z = [json.loads(x) for x in log.getvalue().splitlines()]
        self.assertEqual([(x["src"], x["op"]) for x in z], [("guest", "wr"), ("gui", "btn"), ("guest", "rd")])
        self.assertEqual(z[0]["reg"], "LED")
        self.assertEqual(z[1]["btn"], "BTN1", "the log uses the label printed on the board")
        self.assertTrue(all("t" in x for x in z))


class ModelLegacyLevels(unittest.TestCase):
    def test_led_only_like_real_hw(self):
        m, _, ev, _ = model(M2, "led_only")
        self.assertEqual(m.led(), 0b01, "LED0 = link_up")
        m.write(0, 0x100, 1)
        self.assertEqual(m.led(), 0b11, "bit 0 -> physical LED1 (fw_pass)")
        m.write(0, 0x100, 0xFE)
        self.assertEqual(m.led(), 0b01, "the other bits have no effect")
        self.assertEqual(m.read(0, 0x100), 0xFE, "PIO RAM returns what was written")
        self.assertEqual(m.read(0, 0x13C), 0, "IO_ID does not exist, RAM")
        m.write(0, 0x110, 7)
        m.set_button(0, True)
        self.assertEqual(irqs(ev), [])
        self.assertEqual(m.read(0, 0x10C), 0)

    def test_led_only_link_down_turns_led0_off(self):
        m, _, _, _ = model(M2, "led_only")
        m.set_link(False)
        self.assertEqual(m.led(), 0)

    def test_led_blink(self):
        m, clock, _, _ = model(M2, "led_blink")
        m.write(0, 0x104, (HZ & ~0xFF) | 1)
        clock.t = 0.1
        self.assertEqual(m.led(), 0b11)
        clock.t = 0.6
        self.assertEqual(m.led(), 0b01)


if __name__ == "__main__":
    unittest.main()
