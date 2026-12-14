#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Guest BAR0 access (guest/bar.py) and the rule that keeps arm64 KVM guests working.

Regression: on an arm64 host with KVM, struct.pack_into() on the BAR0 mmap raised SIGBUS in the guest
(the store instruction it compiles to has no valid syndrome for MMIO emulation); a single 32-bit store
through ctypes works. So every guest example must go through bar.Bar, and bar.Bar must use c_uint32.
  python3 -m unittest -v tests.test_guest_bar"""
import ast, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUEST = os.path.join(ROOT, "guest")
sys.path.insert(0, GUEST)
import bar  # noqa: E402


class TestBar(unittest.TestCase):
    def test_rd_wr_are_32_bit_words_at_the_offset(self):
        with tempfile.TemporaryDirectory() as d:
            res = os.path.join(d, "resource0")
            with open(res, "wb") as f:
                f.write(b"\0" * 4096)
            # Redirect just the sysfs open. The mmap and 32-bit accesses use a real file on any host.
            real_open = os.open
            with patch.object(bar.os, "open", side_effect=lambda path, flags: real_open(res, flags)) as opened:
                b = bar.Bar("0000:01:00.0")
            opened.assert_called_once_with("/sys/bus/pci/devices/0000:01:00.0/resource0", os.O_RDWR | os.O_SYNC)
            b.wr(0x100, 0xA5)
            b.wr(0x13C, 0x1_494F0001)                                   # masked to 32 bits
            self.assertEqual(b.rd(0x100), 0xA5)
            self.assertEqual(b.rd(0x13C), 0x494F0001)
            b.close()
            with open(res, "rb") as f:
                data = f.read()
            self.assertEqual(data[0x100:0x104], b"\xa5\0\0\0")
            self.assertEqual(data[0x13C:0x140], bytes.fromhex("01004f49"))
            self.assertEqual(data.count(0), 4096 - 4, "nothing else written (1 + 3 non-zero bytes)")

    def test_bar_uses_ctypes_uint32(self):
        src = Path(GUEST, "bar.py").read_text(encoding="utf-8")
        self.assertIn("ctypes.c_uint32", src)


# chili_test.py maps the BARs itself — through the VFIO device (vfio-pci, no IOMMU) or sysfs resourceN (SysfsDev,
# when the kernel has no no-IOMMU VFIO) — and a huge page for DMA, so it imports mmap; its register accesses are
# single ctypes loads/stores (VfioDev.rd/wr, which SysfsDev inherits), checked below
# backend_test.py (the same BAR tests for every backend) maps BAR0 and BAR2 (chili's Burst PIO) and makes one
# deliberate 8-byte load (the 2-DW read test); every access is a single ctypes c_uint32 / c_uint64, checked below
OWN_MMAP = {"chili_test.py", "backend_test.py"}


class TestGuestScriptsUseBar(unittest.TestCase):
    """No guest script touches the BAR mmap directly (pack_into/unpack_from, slices, its own mmap)."""

    def test_no_direct_mmio(self):
        for name in sorted(os.listdir(GUEST)):
            if not name.endswith(".py") or name == "bar.py":
                continue
            with self.subTest(script=name):
                tree = ast.parse(Path(GUEST, name).read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Attribute):
                        banned = ("pack_into", "unpack_from") + (() if name in OWN_MMAP else ("mmap",))
                        self.assertNotIn(node.attr, banned, f"{name}:{node.lineno}")
                    if isinstance(node, (ast.Import, ast.ImportFrom)) and name not in OWN_MMAP:
                        mods = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
                        self.assertNotIn("mmap", mods, f"{name}:{node.lineno} imports mmap")
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        self.assertNotIn("resource0", node.value, f"{name}:{node.lineno} opens BAR0 itself")


    def test_backend_test_accesses_are_single_ctypes_loads_and_stores(self):
        src = Path(GUEST, "backend_test.py").read_text(encoding="utf-8")
        self.assertIn("ctypes.c_uint32 * (n // 4)", src)
        self.assertIn("ctypes.c_uint64.from_buffer", src)
        self.assertNotIn("struct.", src)

    def test_chili_test_registers_are_ctypes(self):
        """chili_test.VfioDev: BAR registers only through ctypes integers on the VFIO mapping."""
        tree = ast.parse(Path(GUEST, "chili_test.py").read_text(encoding="utf-8"))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "VfioDev")
        for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in ("rd", "wr")):
            src = ast.unparse(fn)
            self.assertIn("ctypes.c_uint", src)
            self.assertNotIn("self.mm[bar][", src, "no slice of the BAR mapping")
        sysfs = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SysfsDev")
        self.assertEqual([b.id for b in sysfs.bases], ["VfioDev"])
        self.assertFalse({"rd", "wr"} & {n.name for n in sysfs.body if isinstance(n, ast.FunctionDef)},
                         "SysfsDev keeps VfioDev's ctypes rd/wr")


if __name__ == "__main__":
    unittest.main()
