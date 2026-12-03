#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Guest BAR0 access (guest/bar.py) and the rule that keeps arm64 KVM guests working.

Regression: on an arm64 host with KVM, struct.pack_into() on the BAR0 mmap raised SIGBUS in the guest
(the store instruction it compiles to has no valid syndrome for MMIO emulation); a single 32-bit store
through ctypes works. So every guest example must go through bar.Bar, and bar.Bar must use c_uint32.
  python3 -m unittest -v tests.test_guest_bar"""
import ast, os, sys, tempfile, unittest
from pathlib import Path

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
            b = bar.Bar(os.path.relpath(d, "/sys/bus/pci/devices"))     # a file stands in for sysfs resource0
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
                        self.assertNotIn(node.attr, ("pack_into", "unpack_from", "mmap"), f"{name}:{node.lineno}")
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        mods = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
                        self.assertNotIn("mmap", mods, f"{name}:{node.lineno} imports mmap")
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        self.assertNotIn("resource0", node.value, f"{name}:{node.lineno} opens BAR0 itself")


if __name__ == "__main__":
    unittest.main()
