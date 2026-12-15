#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Card description for the PCIe emulator: loading and validating profiles, an executable
reference model of the register map, and the generator of docs/REGISTER_MAP.md.

Python standard library only (runs the same on Linux, Raspberry Pi, WSL2 and Lima).

  python3 card_desc.py check profiles/ulx5-pcie-1x/profile.json
  python3 card_desc.py map profiles/*/profile.json > docs/REGISTER_MAP.md
  python3 card_desc.py demo profiles/ulx5m-m2/profile.json --level led_only
"""
import json, os, struct, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
KINDS = {"output", "blink", "input", "event", "mask", "irq", "counter", "clock",
         "clear_counters", "ram", "const"}
ACCESS = {"RO", "RW", "W1C", "WO"}
COUNTS = {"write", "read", "irq", "press"}


class DescError(ValueError):
    pass


def num(v):
    """Number from JSON: an int or a '0x..' string."""
    if isinstance(v, bool):
        raise DescError(f"bool is not a number: {v}")
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        return int(v, 0)
    raise DescError(f"not a number: {v!r}")


def bits(s):
    """'7:0' -> (7, 0); '0' -> (0, 0)."""
    hi, _, lo = str(s).partition(":")
    hi, lo = int(hi), int(lo or hi)
    if not 0 <= lo <= hi <= 31:
        raise DescError(f"bad bit range {s}")
    return hi, lo


def bit_mask(s):
    hi, lo = bits(s)
    return ((1 << (hi - lo + 1)) - 1) << lo


def image_size(path):
    """(width, height) from a PNG/JPEG header, without PIL."""
    with open(path, "rb") as f:
        b = f.read(64 * 1024)
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", b[16:24])
    if b[:2] == b"\xff\xd8":
        i = 2
        while i < len(b) - 9:
            if b[i] != 0xFF:
                i += 1
                continue
            m = b[i + 1]
            if m in (0xC0, 0xC1, 0xC2):
                h, w = struct.unpack(">HH", b[i + 5:i + 9])
                return w, h
            i += 2 + struct.unpack(">H", b[i + 2:i + 4])[0]
    raise DescError(f"cannot read the size of image {path}")


def _merge(a, b):
    """Deep merge of dicts (a profile variant on top of the base profile)."""
    out = dict(a)
    for k, v in b.items():
        out[k] = _merge(a[k], v) if isinstance(v, dict) and isinstance(a.get(k), dict) else v
    return out


def _map_path(profile_dir, name):
    """Map file relative to the profile; falls back to this repository's maps/ for profiles kept elsewhere."""
    p = os.path.normpath(os.path.join(profile_dir, name))
    if os.path.isfile(p):
        return p
    alt = os.path.join(HERE, "maps", os.path.basename(name))
    if os.path.isfile(alt):
        return alt
    raise DescError(f"map file {name} not found (looked in {p} and {alt})")


def load(profile_path, variant=None):
    """Load a profile and its maps, validate everything and return the normalised description.
    Raises DescError listing every problem found."""
    profile_path = os.path.abspath(profile_path)
    profile_dir = os.path.dirname(profile_path)
    with open(profile_path, encoding="utf-8") as f:
        p = json.load(f)
    if variant:
        if variant not in p.get("variants", {}):
            raise DescError(f"profile has no variant {variant}")
        p = _merge(p, p["variants"][variant])
    maps = []
    for m in p.get("maps", []):
        with open(_map_path(profile_dir, m["file"]), encoding="utf-8") as f:
            maps.append(json.load(f))
    e = check(p, maps, profile_dir)
    if e:
        raise DescError("\n".join(e))
    return {"profile": p, "maps": maps, "dir": profile_dir}


def check(p, maps, profile_dir):
    """Return a list of errors (empty = valid)."""
    g = []
    e = g.append
    if p.get("format") != "pcie-card-profile/1":
        e(f"profile: format must be pcie-card-profile/1, got {p.get('format')}")
    for k in ("id", "name", "pcie", "maps", "image", "pins"):
        if k not in p:
            e(f"profile: missing '{k}'")
    if g:
        return g
    pc = p["pcie"]
    for k in ("vendor_id", "device_id", "subsys_vendor_id", "subsys_id"):
        try:
            if not 0 <= num(pc[k]) <= 0xFFFF:
                e(f"pcie.{k} does not fit in 16 bits")
        except (KeyError, ValueError) as x:
            e(f"pcie.{k}: {x}")
    if num(pc.get("vendor_id", 0)) in (0, 0xFFFF):
        e("pcie.vendor_id 0x0000/0xFFFF is not allowed")
    bars = {}
    for b in pc.get("bar", []):
        v = num(b["size"])
        if v < 16 or v & (v - 1):
            e(f"BAR{b['index']}: size {v:#x} is not a power of 2 >= 16")
        bars[b["index"]] = v
    irq = pc.get("interrupts", {})
    has_irq = bool(irq.get("intx")) or num(irq.get("msi_vectors", 0)) > 0
    if irq.get("intx") not in (None, False, "A", "B", "C", "D"):
        e(f"pcie.interrupts.intx must be A..D or false, got {irq.get('intx')}")
    if p.get("bar0_rest", "ram") not in ("ram", "zero"):
        e("bar0_rest must be 'ram' or 'zero'")
    # image
    s = p["image"]
    image_path = os.path.join(profile_dir, s.get("file", ""))
    if not os.path.isfile(image_path):
        e(f"image {image_path} does not exist")
    else:
        try:
            if tuple(image_size(image_path)) != (s.get("width"), s.get("height")):
                e(f"image: actual size {image_size(image_path)} != "
                  f"({s.get('width')}, {s.get('height')}) in the profile")
        except DescError as x:
            e(str(x))
    # maps
    used = []
    groups = {}
    for m in maps:
        name = m.get("name", "?")
        if m.get("format") != "pcie-card-map/1":
            e(f"map {name}: format must be pcie-card-map/1")
            continue
        bar = m.get("bar", 0)
        if bar not in bars:
            e(f"map {name}: BAR{bar} does not exist in the profile")
            continue
        base, size = num(m["base"]), num(m["size"])
        if base % 4 or size % 4 or base + size > bars[bar]:
            e(f"map {name}: block {base:#x}+{size:#x} is not aligned or exceeds BAR{bar} ({bars[bar]:#x})")
        for z in used:
            if z[0] == bar and base < z[1] + z[2] and z[1] < base + size:
                e(f"map {name}: block overlaps block {z[3]}")
        used.append((bar, base, size, name))
        for gi, gd in m.get("groups", {}).items():
            groups[gi] = gd
        names, offsets = set(), set()
        for r in m.get("registers", []):
            rn = r.get("name", "?")
            if rn in names:
                e(f"{name}.{rn}: name is repeated")
            names.add(rn)
            o = num(r["offset"])
            if o % 4 or o >= size:
                e(f"{name}.{rn}: offset {o:#x} is not 4-aligned or is outside the block {size:#x}")
            if o in offsets:
                e(f"{name}.{rn}: offset {o:#x} is repeated")
            offsets.add(o)
            if r.get("access") not in ACCESS:
                e(f"{name}.{rn}: access {r.get('access')} is not one of {sorted(ACCESS)}")
            beh = r.get("behavior", {})
            v = beh.get("kind")
            if v not in KINDS:
                e(f"{name}.{rn}: behavior kind {v} is unknown")
            if v in ("output", "blink", "input", "event") and beh.get("group") not in m.get("groups", {}):
                e(f"{name}.{rn}: group {beh.get('group')} is not declared in the map")
            if v == "counter" and beh.get("counts") not in COUNTS:
                e(f"{name}.{rn}: counter counts {beh.get('counts')}, allowed {sorted(COUNTS)}")
            for ref in ("for", "event", "mask"):
                if v in ("mask", "irq") and ref in beh and beh[ref] not in {x["name"] for x in m["registers"]}:
                    e(f"{name}.{rn}: {ref}={beh[ref]} does not exist")
            if v == "irq" and not has_irq:
                e(f"{name}.{rn}: the map raises an interrupt, but the profile has neither INTx nor MSI")
            used_bits = 0
            for f in r.get("fields", []):
                try:
                    mb = bit_mask(f["bits"])
                except (DescError, ValueError) as x:
                    e(f"{name}.{rn}.{f.get('name')}: {x}")
                    continue
                if mb & used_bits:
                    e(f"{name}.{rn}.{f.get('name')}: field overlaps another field")
                used_bits |= mb
            for lvl in m.get("levels", {}):
                if lvl not in r.get("rtl", {}):
                    e(f"{name}.{rn}: rtl has no column for level {lvl}")
        for lvl, ld in m.get("levels", {}).items():
            act = ld.get("active")
            if act != "all":
                for rn in act or {}:
                    if rn not in names:
                        e(f"{name}: level {lvl} activates a non-existent register {rn}")
                    elif str(next(x for x in m["registers"] if x["name"] == rn)["rtl"][lvl]).startswith("no"):
                        e(f"{name}: level {lvl} activates {rn}, but its rtl column says 'no'")
    if p.get("default_level") and not all(p["default_level"] in m.get("levels", {}) for m in maps):
        e(f"default_level {p['default_level']} does not exist in every map")
    # pins <-> groups
    for gi, gd in groups.items():
        pins = p["pins"].get(gi)
        if pins is None:
            e(f"pins: profile has no group '{gi}' required by the map")
            continue
        if len(pins) != gd["count"]:
            e(f"pins.{gi}: {len(pins)} pins, the map requires {gd['count']}")
        if sorted(x["i"] for x in pins) != list(range(len(pins))):
            e(f"pins.{gi}: indices must be 0..{len(pins) - 1} without gaps")
        for x in pins:
            if not (0 <= x["x"] < s.get("width", 0) and 0 <= x["y"] < s.get("height", 0)):
                e(f"pins.{gi}[{x['i']}] ({x['x']},{x['y']}) is outside the image")
    return g


# --------------------------------------------------------------- reference model

class Model:
    """BAR behaviour as described by the profile. The emulator backend (behind the vfio-user
    server) calls read/write for every guest access and set_button for a GUI click; events
    (LED, interrupt) are delivered through the on_event(dict) callback."""

    def __init__(self, desc, level=None, clock=time.monotonic, on_event=None, log=None):
        self.p, self.maps = desc["profile"], desc["maps"]
        self.level = level or self.p.get("default_level", "target")
        self.clock, self.t0 = clock, clock()
        self.on_event = on_event or (lambda d: None)
        self.log = log
        self.link_up = True                 # drives the 'link_up' LED of the led_only/led_blink levels (card.py: guest connected)
        self.bar_size = {b["index"]: num(b["size"]) for b in self.p["pcie"]["bar"]}
        self.ram = {}                       # (bar, dword offset) -> value
        self.btn = 0
        self.irq_mode = "none"              # 'msi' | 'intx' | 'none' (config-space state reported by vfio-user)
        self.intx = False
        self.cnt = {k: 0 for k in COUNTS}
        self.registers = {}                 # (bar, absolute offset) -> (map, register)
        for m in self.maps:
            for r in m["registers"]:
                self.registers[(m.get("bar", 0), num(m["base"]) + num(r["offset"]))] = (m, r)
        self.reset()

    # -- helpers
    def _lvl(self, m):
        return m.get("levels", {}).get(self.level, {"active": "all", "led_fixed": {}, "interrupts": True})

    def _active(self, m, r):
        a = self._lvl(m)["active"]
        return a == "all" or r["name"] in a

    def _v(self, m, name):
        return self.st[(id(m), name)]

    def _cycles(self):
        return int((self.clock() - self.t0) * self.maps[0].get("clock_hz", 31250000))

    def reset(self):
        self.st = {}
        for m in self.maps:
            for r in m["registers"]:
                self.st[(id(m), r["name"])] = num(r.get("reset", 0))
        self.ram.clear()
        self.cnt = {k: 0 for k in COUNTS}
        self._old_led = None
        self._old_irq = 0

    def _log(self, **kv):
        if self.log:
            kv = {"t": round(self.clock() - self.t0, 6), **kv}
            self.log.write(json.dumps(kv, ensure_ascii=False) + "\n")

    def btn_label(self, i):
        pins = self.p["pins"].get("btn", [])
        return next((x["label"] for x in pins if x["i"] == i), f"BTN{i + 1}")

    # -- LEDs and interrupts
    def led(self):
        """LED vector as it would be seen on the board right now."""
        out = 0
        for m in self.maps:
            lvl = self._lvl(m)
            for r in m["registers"]:
                beh = r["behavior"]
                if beh["kind"] != "output" or not self._active(m, r):
                    continue
                v = self._v(m, r["name"])
                ak = lvl.get("active")
                mask, shift = (num(ak[r["name"]].get("mask", "0xFF")), ak[r["name"]].get("led_shift", 0)) \
                    if isinstance(ak, dict) else (bit_mask("7:0"), 0)
                led = (v & mask) << shift
                for rt in m["registers"]:
                    if rt["behavior"]["kind"] == "blink" and self._active(m, rt):
                        b = self._v(m, rt["name"])
                        if isinstance(ak, dict):
                            b &= num(ak[rt["name"]].get("mask", "0xFFFFFFFF"))
                        bb = rt["behavior"]
                        mt = b & bit_mask(bb["mask_bits"])
                        per = ((b & bit_mask(bb["period_bits"])) >> bits(bb["period_bits"])[1]) * bb.get("period_unit", 1)
                        phase = 1 if per == 0 else (1 if (self._cycles() // max(1, per // 2)) % 2 == 0 else 0)
                        mt <<= shift
                        led = (led & ~mt) | (mt if phase else 0)
                out |= led
            for i, source in lvl.get("led_fixed", {}).items():
                if source == "link_up" and self.link_up:
                    out |= 1 << int(i)
        return out & 0xFF

    def _irq_status(self):
        s = 0
        for m in self.maps:
            if not self._lvl(m).get("interrupts", True):
                continue
            for r in m["registers"]:
                beh = r["behavior"]
                if beh["kind"] == "irq" and self._active(m, r):
                    s |= self._v(m, beh["event"]) & self._v(m, beh["mask"])
        return s

    def refresh(self):
        led = self.led()
        if led != self._old_led:
            self._old_led = led
            self.on_event({"kind": "led", "led": led})
        s = self._irq_status()
        new = s & ~self._old_irq
        if self.irq_mode == "msi" and new:
            self.cnt["irq"] += 1
            self.on_event({"kind": "irq", "mode": "msi", "vector": 0, "bits": new})
            self._log(src="card", op="msi", v=f"{new:#x}")
        elif self.irq_mode == "intx" and bool(s) != self.intx:
            self.intx = bool(s)
            if self.intx:
                self.cnt["irq"] += 1
            self.on_event({"kind": "irq", "mode": "intx", "level": int(self.intx)})
            self._log(src="card", op="intx", v=int(self.intx))
        self._old_irq = s

    def set_irq_mode(self, mode):
        assert mode in ("msi", "intx", "none")
        self.irq_mode = mode
        self.intx = False
        self._old_irq = 0
        self.refresh()

    def set_link(self, up):
        self.link_up = bool(up)
        self.refresh()

    # -- input from the GUI
    def set_button(self, i, pressed):
        bit = 1 << i
        old = self.btn
        self.btn = (self.btn | bit) if pressed else (self.btn & ~bit)
        self._log(src="gui", op="btn", i=i, btn=self.btn_label(i), v=int(pressed))
        if old == self.btn:
            return
        if pressed:
            self.cnt["press"] += 1
        for m in self.maps:
            for r in m["registers"]:
                beh = r["behavior"]
                if beh["kind"] == "event" and self._active(m, r):
                    k = (id(m), r["name"])
                    self.st[k] |= bit << (beh["press_bit"] if pressed else beh["release_bit"])
        self.refresh()

    # -- guest access (BAR)
    def read(self, bar, off, size=4):
        v = self._read_dw(bar, off & ~3, count=True)
        if size == 8:
            return v | (self.read(bar, off + 4) << 32)
        v = (v >> (8 * (off & 3))) & ((1 << (8 * size)) - 1)
        reg = self._name(bar, off & ~3)
        # A register can read back correctly while the output is overridden.
        pins = {"led": self.led()} if reg == "LED" else {}
        self._log(src="guest", op="rd", bar=bar, off=f"{off:#05x}", size=size, v=f"{v:#x}", reg=reg, **pins)
        return v

    def write(self, bar, off, v, size=4):
        if size == 8:
            self.write(bar, off, v & 0xFFFFFFFF)
            return self.write(bar, off + 4, v >> 32)
        shift = 8 * (off & 3)
        be = (((1 << (8 * size)) - 1) << shift) & 0xFFFFFFFF
        self._log(src="guest", op="wr", bar=bar, off=f"{off:#05x}", size=size, v=f"{v:#x}",
                  reg=self._name(bar, off & ~3))
        self._write_dw(bar, off & ~3, (v << shift) & be, be)
        self.refresh()

    def _name(self, bar, off):
        x = self.registers.get((bar, off))
        return x[1]["name"] if x else None

    def _read_dw(self, bar, off, count=False):
        x = self.registers.get((bar, off))
        if x is None or not self._active(*x):
            return self.ram.get((bar, off), 0) if self._is_ram(x) else 0
        m, r = x
        kind = r["behavior"]["kind"]
        if kind == "input":
            v = self.btn
        elif kind == "irq":
            v = self._v(m, r["behavior"]["event"]) & self._v(m, r["behavior"]["mask"])
        elif kind == "counter":
            v = self.cnt[r["behavior"]["counts"]] & 0xFFFFFFFF
        elif kind == "clock":
            v = self._cycles() & 0xFFFFFFFF
        elif kind == "clear_counters" or r["access"] == "WO":
            v = 0
        else:
            v = self._v(m, r["name"])
        if count:
            self.cnt["read"] += 1
        return v & self._field_mask(r)

    def _is_ram(self, x):
        """An inactive register behaves as the level says ('other'); an address outside any block as the profile says."""
        if x is not None:
            return self._lvl(x[0]).get("other", "ram") == "ram"
        return self.p.get("bar0_rest", "ram") == "ram"

    def _field_mask(self, r):
        mb = 0
        for f in r.get("fields", []):
            if f["name"] != "rsvd":
                mb |= bit_mask(f["bits"])
        return mb or 0xFFFFFFFF

    def _write_dw(self, bar, off, v, be):
        x = self.registers.get((bar, off))
        if x is None or not self._active(*x):
            if self._is_ram(x):
                self.ram[(bar, off)] = (self.ram.get((bar, off), 0) & ~be) | v
            return
        m, r = x
        self.cnt["write"] += 1
        k = (id(m), r["name"])
        acc, kind = r["access"], r["behavior"]["kind"]
        mp = self._field_mask(r)
        if acc == "RO":
            return
        if kind == "clear_counters":
            if v & 1:
                self.cnt = {kk: 0 for kk in COUNTS}
            return
        if acc == "W1C":
            self.st[k] &= ~(v & be & mp)
        elif acc in ("RW", "WO"):
            self.st[k] = ((self.st[k] & ~be) | (v & be)) & mp


# --------------------------------------------------------------- docs/REGISTER_MAP.md

def map_md(descs):
    o = ["# PCIe card emulator — register map",
         "",
         "> GENERATED from `maps/*.json` and `profiles/*/profile.json` by "
         "`python3 card_desc.py map profiles/*/profile.json > docs/REGISTER_MAP.md`. Do not edit by hand.",
         "", "## Profiles", "",
         "| profile | name | VID:DID | rev | class | subsys | BAR0 | INTx | MSI | image | variants |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for d in descs:
        p = d["profile"]
        pc = p["pcie"]
        b0 = next(b for b in pc["bar"] if b["index"] == 0)
        o.append(f"| `{p['id']}` | {p['name']} | `{num(pc['vendor_id']):04X}:{num(pc['device_id']):04X}` | "
                 f"{num(pc['revision']):02X} | `{num(pc['class_code']):06X}` | "
                 f"`{num(pc['subsys_vendor_id']):04X}:{num(pc['subsys_id']):04X}` | "
                 f"{num(b0['size']) // 1024} KiB {b0['type']} | {pc['interrupts'].get('intx') or '—'} | "
                 f"{pc['interrupts'].get('msi_vectors', 0)} | `{p['image']['file']}` {p['image']['width']}×{p['image']['height']} | "
                 f"{', '.join(p.get('variants', {})) or '—'} |")
    seen = set()
    for d in descs:
        for m in d["maps"]:
            if m["name"] in seen:
                continue
            seen.add(m["name"])
            base = num(m["base"])
            o += ["", f"## Block `{m['name']}` v{m['version']} — BAR{m['bar']} "
                  f"`{base:#05x}`..`{base + num(m['size']) - 1:#05x}`", "", m["description"], ""]
            o += ["| group | direction | count | description |", "|---|---|---|---|"]
            for gi, gd in m["groups"].items():
                o.append(f"| `{gi}` | {gd['direction']} | {gd['count']} | {gd['description']} |")
            lvls = list(m.get("levels", {}))
            o += ["", "| BAR0 | name | access | reset | bits | field | description | " + " | ".join(lvls) + " |",
                  "|---|---|---|---|---|---|---|" + "---|" * len(lvls)]
            for r in m["registers"]:
                for j, f in enumerate(r["fields"]):
                    first = j == 0
                    o.append("| " + " | ".join(str(c).replace("|", "\\|") for c in [
                        f"`{base + num(r['offset']):#05x}`" if first else "",
                        f"**{r['name']}**" if first else "",
                        r["access"] if first else "",
                        f"`{num(r.get('reset', 0)):#x}`" if first else "",
                        f["bits"], f"`{f['name']}`", f["description"]] +
                        [str(r["rtl"][x]) if first else "" for x in lvls]) + " |")
            o += ["", "Levels (behaviour of the real RTL that the emulator reproduces with `--level`):", ""]
            for x, ld in m.get("levels", {}).items():
                o.append(f"- **{x}** — {ld['description']}")
    o += ["", "## Pins and GUI geometry", ""]
    for d in descs:
        p = d["profile"]
        o += [f"### `{p['id']}` — {p['name']}", "", "| group | i | label | FPGA | x,y on image |", "|---|---|---|---|---|"]
        for gi, pins in p["pins"].items():
            for x in sorted(pins, key=lambda z: z["i"]):
                o.append(f"| {gi} | {x['i']} | {x['label']} | `{x['fpga']}` | {x['x']},{x['y']} |")
        o.append("")
    return "\n".join(o) + "\n"


def main(argv):
    import argparse
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("command", choices=["check", "map", "demo"])
    a.add_argument("profiles", nargs="+")
    a.add_argument("--level")
    a.add_argument("--variant")
    x = a.parse_args(argv)
    if x.command == "check":
        rc = 0
        for path in x.profiles:
            try:
                d = load(path, x.variant)
                n = sum(len(m["registers"]) for m in d["maps"])
                pc = d["profile"]["pcie"]
                print(f"OK  {path}: {d['profile']['id']} {num(pc['vendor_id']):04X}:{num(pc['device_id']):04X}, "
                      f"{len(d['maps'])} map(s), {n} registers, "
                      + ", ".join(f"{k} {len(v)}" for k, v in d["profile"]["pins"].items()))
            except (DescError, OSError, KeyError, ValueError) as e:
                rc = 1
                print(f"ERROR {path}:\n  " + str(e).replace("\n", "\n  "))
        return rc
    if x.command == "map":
        sys.stdout.write(map_md([load(p) for p in x.profiles]))
        return 0
    d = load(x.profiles[0], x.variant)
    m = Model(d, x.level, on_event=lambda e: print("  event", e), log=sys.stdout)
    m.set_irq_mode("msi")
    m.write(0, 0x100, 1)
    m.write(0, 0x110, 0x1)
    m.set_button(0, True)
    print("  IRQ_STATUS =", hex(m.read(0, 0x114)), " LED =", bin(m.led()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
