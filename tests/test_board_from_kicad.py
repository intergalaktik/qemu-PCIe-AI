# SPDX-License-Identifier: BSD-3-Clause
"""Tests for tools/board_from_kicad.py: KiCad mm -> px mapping, footprint outline, state sprites,
and consistency of the shipped profiles with their images and sprites. Needs PIL."""
import json, math, os, sys, unittest
try:
    from PIL import Image
except ImportError:
    raise unittest.SkipTest("PIL (Pillow) not installed")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import board_from_kicad as bk

PROFILES = [os.path.join(ROOT, "profiles", d, "profile.json") for d in ("ulx5-pcie-1x", "ulx5m-m2")]

FP = """(kicad_pcb (footprint "LED_SMD:LED_0603_1608Metric" (layer "F.Cu") (at 10 20 90)
  (property "Reference" "D9" (at 0 0 0) (layer "F.SilkS"))
  (fp_rect (start -0.8 -0.4) (end 0.8 0.4) (layer "F.Fab"))
  (pad "1" smd roundrect (at -0.7875 0 90) (size 0.875 0.95) (layers "F.Cu")))
 (footprint "X" (layer "F.Cu") (at 5 5)
  (property "Reference" "BTN1" (at 0 0 0) (layer "F.SilkS"))
  (pad "1" smd rect (at 0 0) (size 2 1) (layers "F.Cu"))))"""


class TestProject(unittest.TestCase):
    def cam(self, rot):
        return {"res": [2000, 1000], "loc": [0, 0, 1], "rot": [0, 0, rot], "ortho_scale": 0.1}   # 20 px/mm

    def test_board_centre_is_image_centre(self):
        P = bk.Project(self.cam(0), (50, 80))
        self.assertEqual(P(50, 80), (1000, 500))
        self.assertAlmostEqual(P.ppm, 20)

    def test_rot0_like_kicad(self):
        P = bk.Project(self.cam(0), (0, 0))
        x, y = P(1, 2)                                   # KiCad +x right, +y down
        self.assertAlmostEqual(x, 1020); self.assertAlmostEqual(y, 540)

    def test_rot90_kicad_x_goes_down_y_left(self):
        P = bk.Project(self.cam(math.pi / 2), (0, 0))
        x, y = P(1, 0); self.assertAlmostEqual(x, 1000); self.assertAlmostEqual(y, 520)
        x, y = P(0, 1); self.assertAlmostEqual(x, 980); self.assertAlmostEqual(y, 500)


class TestCentre(unittest.TestCase):
    def _zip(self, data):
        import io, zipfile
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            for k, v in data.items(): z.writestr(k, v)
        b.seek(0); return b

    def test_boarddef_takes_precedence(self):
        z = self._zip({"layers/bounds.toml": "top_left = [ 0, 0 ]\nsize = [ 100, 50 ]\n",
                       "boards/X/bounds.toml": "top_left = [ 10, 10 ]\nsize = [ 20, 10 ]\n"})
        self.assertEqual(bk.board_centre(z)[0], (20, 15))

    def test_without_boarddef_uses_layers(self):
        z = self._zip({"layers/bounds.toml": "top_left = [ 0, 0 ]\nsize = [ 100, 50 ]\n"})
        self.assertEqual(bk.board_centre(z)[0], (50, 25))


class TestFootprint(unittest.TestCase):
    def test_fab_outline_rotated(self):
        f = bk.footprints(FP, ["D9", "BTN1"])
        xs = [p[0] for p in f["D9"]["outline"]]; ys = [p[1] for p in f["D9"]["outline"]]
        self.assertAlmostEqual(max(xs) - min(xs), 0.8); self.assertAlmostEqual(max(ys) - min(ys), 1.6)   # 90 deg turn
        self.assertEqual(f["D9"]["at"], (10.0, 20.0, 90.0))

    def test_without_fab_uses_pads(self):
        f = bk.footprints(FP, ["BTN1"])
        xs = [p[0] for p in f["BTN1"]["outline"]]
        self.assertAlmostEqual(max(xs) - min(xs), 2.0)

    def test_missing_ref(self):
        with self.assertRaises(SystemExit):
            bk.footprints(FP, ["D99"])


class TestSprites(unittest.TestCase):
    def test_led_lights_and_button_darkens(self):
        base = Image.new("RGBA", (60, 60), (40, 70, 40, 255))
        on = bk.led_on(base, 30, 30, 6, "#ff2a2a")
        r, g, b, a = on.getpixel((30, 30)); self.assertGreater(r, 200); self.assertGreater(a, 240)
        self.assertEqual(on.getpixel((0, 0))[3], 0)                           # transparent outside the glow
        self.assertGreater(on.getpixel((30, 40))[0], 40)                      # halo outside the body
        p = bk.button_pressed(base)
        self.assertLess(sum(p.getpixel((30, 30))[:3]), sum(base.getpixel((30, 30))[:3]))


class TestProfiles(unittest.TestCase):
    """Shipped profiles: image and sprites exist, sizes match, pins lie on the board (alpha > 0)."""
    def test_profiles(self):
        for pp in PROFILES:
            with open(pp, encoding="utf-8") as f:
                p = json.load(f)
            d = os.path.dirname(pp)
            with Image.open(os.path.join(d, p["image"]["file"])) as im:
                img = im.convert("RGBA")
            self.assertEqual(img.size, (p["image"]["width"], p["image"]["height"]), pp)
            self.assertEqual(len(p["pins"]["led"]), 8); self.assertEqual(len(p["pins"]["btn"]), 3)
            for g in ("led", "btn"):
                for x in p["pins"][g]:
                    self.assertGreater(img.getpixel((x["x"], x["y"]))[3], 200, (pp, g, x["i"]))
                    s = x["sprite"]
                    for st in [v for k, v in s.items() if isinstance(v, str)]:
                        with Image.open(os.path.join(d, st)) as sp:
                            self.assertEqual(sp.size, (s["w"], s["h"]), (pp, st))
                    self.assertTrue(s["x"] <= x["x"] < s["x"] + s["w"] and s["y"] <= x["y"] < s["y"] + s["h"])
            xs = [x["x"] for x in p["pins"]["led"]]; ys = [x["y"] for x in p["pins"]["led"]]
            self.assertEqual(len(set(zip(xs, ys))), 8, pp)                   # 8 distinct spots, in a row
            self.assertTrue(max(xs) - min(xs) < 3 or max(ys) - min(ys) < 3, pp)


def redness(im, L):
    """Mean R - (G+B)/2 in the +-r square around the LED centre (the hot core is white, so not just the centre)."""
    r = L["r"]; px = [im.getpixel((x, y)) for x in range(L["x"] - r, L["x"] + r + 1) for y in range(L["y"] - r, L["y"] + r + 1)]
    return sum(q[0] - (q[1] + q[2]) / 2 for q in px) / len(px)


class TestSpriteStacking(unittest.TestCase):
    """The GUI stacks sprites in order LED0..7 (on or off); neighbours overlap, so a sprite must be
    transparent outside its own LED, otherwise an unlit neighbour covers the glow (bug found in board_preview.html)."""
    def test_every_bit_lights_regardless_of_neighbours(self):
        for pp in PROFILES:
            with open(pp, encoding="utf-8") as f:
                p = json.load(f)
            d = os.path.dirname(pp)
            base = Image.open(os.path.join(d, p["image"]["file"])).convert("RGBA")
            for pattern in (0xFF, 0xA5, 0x5A, 0x01, 0x80):
                c = base.copy()
                for L in p["pins"]["led"]:                                         # same order as the DOM
                    st = L["sprite"]["on" if pattern >> L["i"] & 1 else "off"]
                    c.alpha_composite(Image.open(os.path.join(d, st)).convert("RGBA"), (L["sprite"]["x"], L["sprite"]["y"]))
                for L in p["pins"]["led"]:
                    c0, c1 = redness(base, L), redness(c, L)
                    if pattern >> L["i"] & 1:
                        self.assertGreater(c1, c0 + 25, (pp, hex(pattern), L["i"], c0, c1))
                    else:                                                          # unlit: only neighbour spill
                        self.assertLess(c1, c0 + 25, (pp, hex(pattern), L["i"], c0, c1))

    def test_sprite_edges_transparent(self):
        for pp in PROFILES:
            with open(pp, encoding="utf-8") as f:
                p = json.load(f)
            d = os.path.dirname(pp)
            for L in p["pins"]["led"]:
                for st in ("on", "off"):
                    im = Image.open(os.path.join(d, L["sprite"][st])).convert("RGBA"); w, h = im.size
                    self.assertEqual(max(im.getpixel(q)[3] for q in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))), 0, (pp, st, L["i"]))


if __name__ == "__main__":
    unittest.main()
