#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""The emulator GUI in a real browser (Playwright, headless Chromium).
Checks: LED images follow the LED register, a mouse click on a board button becomes BTN_EVENT in the card,
both profiles render, switching the profile from the GUI, the live log, no console errors (CSP).
Skipped when Playwright is not installed (pip install playwright && playwright install chromium).
  python3 -m unittest -v tests.test_gui_browser          SCREENSHOTS=dir to keep screenshots"""
import os, sys, tempfile, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    raise unittest.SkipTest("Playwright not installed")
import cmproto  # noqa: E402
from test_card import Running  # noqa: E402

LED, BTN_EV, IO_ID = 0x100, 0x10C, 0x13C


def leds_on(page, n=8):
    return [page.locator(f"#led{i}").get_attribute("src").endswith("_on.png") for i in range(n)]


class TestGuiBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shots = os.environ.get("SCREENSHOTS") or tempfile.mkdtemp()
        os.makedirs(cls.shots, exist_ok=True)
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch()
        except Exception as e:                       # browser binary missing
            cls.pw.stop()
            raise unittest.SkipTest(f"Chromium for Playwright not available: {e}")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def run_profile(self, profile):
        k = Running("--profile", profile)
        c = cmproto.Client(k.cmp_sock, 0xCC00CC00)
        page = self.browser.new_page(viewport={"width": 1600, "height": 1200})
        errors = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            page.goto(k.url("/"))
            # locator assertions instead of wait_for_function: string predicates are eval() and the CSP forbids it
            expect(page.locator("#pid")).to_contain_text(":")
            c.write(LED, 0xA5)
            expect(page.locator("#hex")).to_have_text("0xA5", timeout=3000)
            time.sleep(0.3)
            self.assertEqual(leds_on(page), [bool(0xA5 >> i & 1) for i in range(8)], "LED images follow 0xA5")
            page.screenshot(path=os.path.join(self.shots, f"gui_{profile}_led_a5.png"))
            c.write(BTN_EV, 0x707)
            c.read(IO_ID)
            b = page.locator('.hot[data-btn="1"]').bounding_box()
            page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
            page.mouse.down()
            expect(page.locator("#btn")).to_have_text("BTN2", timeout=3000)
            self.assertTrue(page.locator("#btn1").get_attribute("src").endswith("_pressed.png"))
            page.screenshot(path=os.path.join(self.shots, f"gui_{profile}_btn2_pressed.png"))    # not full_page: a resize
            self.assertEqual(c.read(0x108), 0x2, "BTN2 still held while the screenshot is taken")  # would release it
            page.mouse.up()
            time.sleep(0.3)
            self.assertEqual(c.read(BTN_EV), 0x202, "mouse click on BTN2 -> BTN_EVENT = 0x202 (press + release)")
            log = page.locator("#log").inner_text()
            self.assertIn("BTN2", log)
            self.assertIn("LED", log)
            if profile == "pcie":
                page.get_by_role("button", name="M.2 module").click()
                self.assertEqual(k.p.wait(5), 3, "the 'M.2 module' button asks for a restart with profile m2")
            self.assertEqual(errors, [], "no console errors (CSP, JS)")
        finally:
            page.close()
            c.close()
            k.close()

    def test_pcie_card(self):
        self.run_profile("pcie")

    def test_m2_module(self):
        self.run_profile("m2")


if __name__ == "__main__":
    unittest.main()
