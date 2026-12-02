#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Board image for the emulator GUI, built from the KiCad sources.

Input: the .kicad_pcb, an orthographic top render PNG (with alpha) plus a JSON-lines render log whose
line with "stage": "camera" holds the camera (lines of the form `RENDER {...}`), and the .pcb3d file of
the same render (pcb2blender export; boards/*/bounds.toml gives the board centre in Blender world space).
Output in the profile directory:
  board.png                    cropped and scaled top image (RGBA)
  overlay/led<i>_on.png        sprite of the lit LED, and _off.png (same cut-out of the base image)
  overlay/btn<i>_pressed.png   sprite of the pressed button, and _released.png
  preview_*.png                check composites (all on / pattern + pressed button)
and writes `image` + `pins.led[]`/`pins.btn[]` into profile.json (x, y = centre in px; r or w/h; sprite).

Coordinates are NOT measured on the image: footprint position and outline (F.Fab) from the .kicad_pcb are
mapped through the render camera: KiCad (mm) -> world (x-cx, -(y-cy)) -> ORTHO camera -> crop -> scale.

  python3 tools/board_from_kicad.py --pcb board.kicad_pcb --render X_top.png --log X.render.log --pcb3d X.pcb3d \
      --profile profiles/<id>/profile.json --width 1800 [--led D9,...,D16] [--btn BTN1,BTN2,BTN3]
"""
import argparse, json, math, os, re, sys, zipfile
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter

LED_DEFAULT = [f"D{9 + i}" for i in range(8)]      # D9..D16 = LED0..7 (pad 2 = /ethernet/LEDi), both boards
BTN_DEFAULT = ["BTN1", "BTN2", "BTN3"]
FPGA_LED = ["IO_EB_A7", "IO_EB_B6", "IO_EB_A6", "IO_EB_B5", "IO_EB_A5", "IO_EB_B4", "IO_EB_A4", "IO_EB_B3"]
FPGA_BTN = ["IO_EB_B7", "IO_EB_B8", "IO_EB_A8"]


# -- KiCad --
def sexpr(s):
    toks = re.findall(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()]+', s); st = [[]]
    for t in toks:
        if t == "(": st.append([])
        elif t == ")": x = st.pop(); st[-1].append(x)
        else: st[-1].append(t[1:-1] if t.startswith('"') else t)
    return st[0][0]


def _f(n, k): return [c for c in n if isinstance(c, list) and c and c[0] == k]
def _v(n, k):
    f = _f(n, k); return f[0][1:] if f else None


def footprints(pcb_text, refs):
    """{ref: {at:(x,y,rot deg), layer, outline:[(x,y)...] in board mm}}; outline = F.Fab (or CrtYd, or pads)."""
    R = sexpr(pcb_text); out = {}
    for fp in _f(R, "footprint"):
        ref = next((p[2] for p in _f(fp, "property") if p[1] == "Reference"), None)
        if ref not in refs:
            continue
        at = list(map(float, _v(fp, "at"))); fx, fy = at[0], at[1]; rot = at[2] if len(at) > 2 else 0.0
        fr = math.radians(rot)
        G = lambda px, py: (fx + px * math.cos(fr) + py * math.sin(fr), fy - px * math.sin(fr) + py * math.cos(fr))
        def points(layer):
            t = []
            for g in fp:
                if not (isinstance(g, list) and g and g[0] in ("fp_line", "fp_rect", "fp_poly", "fp_circle")):
                    continue
                if (_v(g, "layer") or [None])[0] != layer:
                    continue
                if g[0] in ("fp_line", "fp_rect"):
                    a = list(map(float, _v(g, "start"))); b = list(map(float, _v(g, "end")))
                    t += [G(*a), G(*b)] + ([G(a[0], b[1]), G(b[0], a[1])] if g[0] == "fp_rect" else [])
                elif g[0] == "fp_circle":
                    c = list(map(float, _v(g, "center"))); e = list(map(float, _v(g, "end"))); r = math.dist(c, e)
                    t += [G(c[0] + dx * r, c[1] + dy * r) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))]
                else:
                    t += [G(float(x[1]), float(x[2])) for x in _f(_f(g, "pts")[0], "xy")]
            return t
        outline = points("F.Fab") or points("F.CrtYd")
        if not outline:
            for p in _f(fp, "pad"):
                pa = list(map(float, _v(p, "at"))); sz = list(map(float, _v(p, "size")))
                outline += [G(pa[0] + sx * sz[0] / 2, pa[1] + sy * sz[1] / 2) for sx in (-1, 1) for sy in (-1, 1)]
        out[ref] = {"at": (fx, fy, rot), "layer": (_v(fp, "layer") or ["?"])[0], "outline": outline}
    missing = [r for r in refs if r not in out]
    if missing:
        raise SystemExit(f"footprints not found: {missing}")
    return out


# -- render camera --
def camera(render_log, view="top"):
    for ln in open(render_log, encoding="utf-8"):
        if ln.startswith("RENDER "):
            d = json.loads(ln[7:])
            if d.get("stage") == "camera" and d.get("view") == view:
                return d
    raise SystemExit(f"{render_log}: no 'camera' record for view {view} (render log without camera stage?)")


def board_centre(pcb3d):
    """Centre that the importer places at the origin: the boarddef (boards/*/bounds.toml), or, without a
    boarddef, the Edge.Cuts frame from layers/bounds.toml (the SVG_MARGIN border is symmetric)."""
    with zipfile.ZipFile(pcb3d) as z:
        b = [n for n in z.namelist() if n.startswith("boards/") and n.endswith("bounds.toml")] or ["layers/bounds.toml"]
        t = z.read(b[0]).decode()
    tl = [float(x) for x in re.search(r"top_left = \[([^\]]+)\]", t).group(1).split(",")]
    sz = [float(x) for x in re.search(r"size = \[([^\]]+)\]", t).group(1).split(",")]
    return (tl[0] + sz[0] / 2, tl[1] + sz[1] / 2), (tl, sz)


class Project:
    """KiCad mm -> pixel of the base render (ORTHO, sensor_fit AUTO: ortho_scale = longer side)."""
    def __init__(self, cam, centre):
        self.W, self.H = cam["res"]; self.cx, self.cy = centre
        self.c = cam["loc"]; self.th = cam["rot"][2]
        self.ppm = max(self.W, self.H) / (cam["ortho_scale"] * 1000)      # px per mm
    def __call__(self, xk, yk):
        wx, wy = (xk - self.cx) / 1000, -(yk - self.cy) / 1000              # world (m), as the pcb3d importer
        dx, dy = wx - self.c[0], wy - self.c[1]
        ct, st = math.cos(self.th), math.sin(self.th)
        u = dx * ct + dy * st; v = -dx * st + dy * ct                          # right / up in the frame
        return self.W / 2 + u * self.ppm * 1000, self.H / 2 - v * self.ppm * 1000


# -- state sprites --
def hex_rgb(h): return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def led_on(crop, cx, cy, r, color, halo=None):
    """Lit LED: body saturated with the colour + white-pink core + halo (screen), no hard edge.
    halo = glow radius (px); defaults to r, larger for tiny LEDs so the state reads at GUI scale."""
    w, h = crop.size; rgb = hex_rgb(color); hr = halo or r
    def ellipses(steps, radius, blur):
        L = Image.new("RGB", (w, h), (0, 0, 0)); d = ImageDraw.Draw(L)
        for k, a in steps:
            rr = radius * k; d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=tuple(int(c * a) for c in rgb))
        return L.filter(ImageFilter.GaussianBlur(blur))
    # halo (scale hr, wide blur) + body (scale r, slight blur) so a tiny LED stays saturated
    layer = ImageChops.screen(ellipses(((2.6, 0.22), (1.8, 0.40)), hr, hr * 0.55), ellipses(((1.15, 0.85),), r, r * 0.35))
    core = Image.new("RGB", (w, h), (0, 0, 0)); dc = ImageDraw.Draw(core); rc = r * 0.42
    dc.ellipse((cx - rc, cy - rc, cx + rc, cy + rc), fill=(255, 236, 228))
    core = core.filter(ImageFilter.GaussianBlur(r * 0.22))
    base = crop.convert("RGB")
    total = ImageChops.screen(ImageChops.screen(base, layer), core)
    # The sprite is composited "over" the base image and neighbours overlap: it must be transparent outside
    # the glow, otherwise a neighbour's off/on sprite covers this glow. Alpha = how much the light changed the pixel.
    alpha = ImageChops.lighter(ImageChops.difference(total, base).convert("L").point(lambda p: min(255, p * 4)),
                               core.convert("L"))
    out = total.convert("RGBA"); out.putalpha(alpha)
    return out


def led_off(crop, cx, cy, r):
    """Unlit LED: cut-out of the base image only inside the body (soft edge), transparent elsewhere."""
    w, h = crop.size; m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
    out = crop.convert("RGBA"); out.putalpha(ImageChops.multiply(m.filter(ImageFilter.GaussianBlur(max(1, r * 0.15))), out.getchannel("A")))
    return out


def button_pressed(crop, ring_color="#e8c37a"):
    """Pressed button: only the cap (circle in the middle of the housing) changes, not the board around it:
    darker, pushed in (shadow along the top edge of the cap) and a thin warm ring so the state reads on a small screen."""
    w, h = crop.size; base = crop.convert("RGBA"); cx, cy = w / 2, h / 2
    rk = min(w, h) * 0.30; ss = 4                                           # cap radius; edge supersampling
    def circle(r, dx=0.0, dy=0.0):
        m = Image.new("L", (w * ss, h * ss), 0)
        ImageDraw.Draw(m).ellipse(((cx + dx - r) * ss, (cy + dy - r) * ss, (cx + dx + r) * ss, (cy + dy + r) * ss), fill=255)
        return m.resize((w, h), Image.LANCZOS)
    cap = circle(rk)
    dark = ImageEnhance.Brightness(base.convert("RGB")).enhance(0.55).convert("RGBA")
    out = Image.composite(dark, base, cap)
    sh = ImageChops.subtract(cap, circle(rk, dy=rk * 0.22)).filter(ImageFilter.GaussianBlur(rk * 0.10))
    black = Image.new("RGBA", (w, h), (0, 0, 0, 255)); black.putalpha(sh.point(lambda v: v * 0.8))
    out = Image.alpha_composite(out, black)
    ring = ImageChops.subtract(circle(rk * 1.10), circle(rk * 0.98)).point(lambda v: v * 0.75)
    rl = Image.new("RGBA", (w, h), hex_rgb(ring_color) + (255,)); rl.putalpha(ring)
    return Image.alpha_composite(out, rl)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--pcb", required=True); ap.add_argument("--render", required=True)
    ap.add_argument("--log", required=True); ap.add_argument("--pcb3d", required=True)
    ap.add_argument("--profile", required=True); ap.add_argument("--width", type=int, default=1600)
    ap.add_argument("--margin-mm", type=float, default=1.5, help="empty margin around the board in mm")
    ap.add_argument("--led", default=",".join(LED_DEFAULT)); ap.add_argument("--btn", default=",".join(BTN_DEFAULT))
    ap.add_argument("--glow-px", type=float, default=14, help="minimum LED halo radius in image px")
    ap.add_argument("--color", default="#ff2a2a"); ap.add_argument("--source", default="")
    a = ap.parse_args(argv)
    led_refs, btn_refs = a.led.split(","), a.btn.split(",")

    fps = footprints(open(a.pcb, encoding="utf-8").read(), led_refs + btn_refs)
    cam = camera(a.log); centre, (tl, sz) = board_centre(a.pcb3d); P = Project(cam, centre)
    img = Image.open(a.render).convert("RGBA")
    if img.size != (P.W, P.H):
        raise SystemExit(f"render {img.size} != camera {P.W}x{P.H}")

    # crop: board (Edge) + everything with alpha (connectors over the edge), + margin
    corners = [P(x, y) for x in (tl[0], tl[0] + sz[0]) for y in (tl[1], tl[1] + sz[1])]
    bx0, by0 = min(p[0] for p in corners), min(p[1] for p in corners); bx1, by1 = max(p[0] for p in corners), max(p[1] for p in corners)
    ab = img.getchannel("A").point(lambda p: 255 if p > 128 else 0).getbbox() or (bx0, by0, bx1, by1)
    m = a.margin_mm * P.ppm
    x0 = max(0, math.floor(min(bx0, ab[0]) - m)); y0 = max(0, math.floor(min(by0, ab[1]) - m))
    x1 = min(P.W, math.ceil(max(bx1, ab[2]) + m)); y1 = min(P.H, math.ceil(max(by1, ab[3]) + m))
    k = a.width / (x1 - x0); H = round((y1 - y0) * k)
    board = img.crop((x0, y0, x1, y1)).resize((a.width, H), Image.LANCZOS)
    px = lambda xk, yk: ((P(xk, yk)[0] - x0) * k, (P(xk, yk)[1] - y0) * k)
    ppm = P.ppm * k

    pdir = os.path.dirname(os.path.abspath(a.profile)); ov = os.path.join(pdir, "overlay"); os.makedirs(ov, exist_ok=True)
    board.save(os.path.join(pdir, "board.png"), optimize=True)

    def bbox(ref):
        t = [px(*p) for p in fps[ref]["outline"]]
        return min(q[0] for q in t), min(q[1] for q in t), max(q[0] for q in t), max(q[1] for q in t)

    def sprite(cx, cy, half):
        sx0, sy0 = max(0, math.floor(cx - half)), max(0, math.floor(cy - half))
        sx1, sy1 = min(a.width, math.ceil(cx + half)), min(H, math.ceil(cy + half))
        return sx0, sy0, sx1, sy1

    led = []
    for i, ref in enumerate(led_refs):
        ox0, oy0, ox1, oy1 = bbox(ref); cx, cy = px(*fps[ref]["at"][:2])
        r = max(ox1 - ox0, oy1 - oy0) / 2; hr = max(r, a.glow_px)
        s = sprite(cx, cy, hr * 3.2); cut = board.crop(s)
        led_off(cut, cx - s[0], cy - s[1], r).save(os.path.join(ov, f"led{i}_off.png"))
        led_on(cut, cx - s[0], cy - s[1], r, a.color, hr).save(os.path.join(ov, f"led{i}_on.png"))
        led.append({"i": i, "label": f"D{i}", "ref": ref, "fpga": FPGA_LED[i] if i < 8 else None,
                    "x": round(cx), "y": round(cy), "color": a.color, "r": max(3, round(r)),
                    "mm": [round(fps[ref]["at"][0], 3), round(fps[ref]["at"][1], 3)],
                    "sprite": {"x": s[0], "y": s[1], "w": s[2] - s[0], "h": s[3] - s[1],
                               "on": f"overlay/led{i}_on.png", "off": f"overlay/led{i}_off.png"}})
    btn = []
    for i, ref in enumerate(btn_refs):
        ox0, oy0, ox1, oy1 = bbox(ref); cx, cy = px(*fps[ref]["at"][:2])
        s = (max(0, math.floor(ox0)), max(0, math.floor(oy0)), min(a.width, math.ceil(ox1)), min(H, math.ceil(oy1)))
        cut = board.crop(s)
        cut.save(os.path.join(ov, f"btn{i}_released.png")); button_pressed(cut).save(os.path.join(ov, f"btn{i}_pressed.png"))
        btn.append({"i": i, "label": ref, "ref": ref, "fpga": FPGA_BTN[i] if i < 3 else None,
                    "x": round(cx), "y": round(cy), "w": s[2] - s[0], "h": s[3] - s[1],
                    "mm": [round(fps[ref]["at"][0], 3), round(fps[ref]["at"][1], 3)],
                    "sprite": {"x": s[0], "y": s[1], "w": s[2] - s[0], "h": s[3] - s[1],
                               "pressed": f"overlay/btn{i}_pressed.png", "released": f"overlay/btn{i}_released.png"}})

    # check composites
    def composite(led_mask, pressed):
        c = board.copy()
        for L in led:
            if led_mask >> L["i"] & 1:
                c.alpha_composite(Image.open(os.path.join(pdir, L["sprite"]["on"])), (L["sprite"]["x"], L["sprite"]["y"]))
        for B in btn:
            if B["i"] in pressed:
                c.alpha_composite(Image.open(os.path.join(pdir, B["sprite"]["pressed"])), (B["sprite"]["x"], B["sprite"]["y"]))
        return c
    composite(0xFF, {0, 1, 2}).save(os.path.join(pdir, "preview_all_on.png"), optimize=True)
    composite(0xA5, {1}).save(os.path.join(pdir, "preview_A5_btn2.png"), optimize=True)

    p = json.load(open(a.profile, encoding="utf-8"))
    p["image"] = {"file": "board.png", "width": a.width, "height": H,
                  "source": a.source or f"{os.path.basename(a.render)} (top view, orthographic camera)",
                  "calibration": f"LED and button positions are computed from the KiCad footprints (F.Fab) through the render camera, {ppm:.2f} px/mm (tools/board_from_kicad.py)",
                  "px_per_mm": round(ppm, 4), "anchor": "x,y = centre; LED r = half of the longer body side; button w,h = F.Fab outline",
                  "states": "overlay/: led<i>_on|off, btn<i>_pressed|released; sprite.x,y = top-left corner on board.png; RGBA composited 'over' the base image"}
    p["pins"] = {"led": led, "btn": btn}
    json.dump(p, open(a.profile, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"board.png {a.width}x{H}, {ppm:.2f} px/mm, crop ({x0},{y0})-({x1},{y1}) of {P.W}x{P.H}")
    for L in led: print(f"  {L['label']:5s} {L['ref']:6s} mm{tuple(L['mm'])} -> px({L['x']},{L['y']}) r{L['r']}")
    for B in btn: print(f"  {B['label']:5s} {B['ref']:6s} mm{tuple(B['mm'])} -> px({B['x']},{B['y']}) {B['w']}x{B['h']}")


if __name__ == "__main__":
    main()
