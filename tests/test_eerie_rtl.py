#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""The eerie RTL backend without QEMU: rtl_sim --top eerie (the pci_eerie W8 core of the ULX5M-M2 bitstream under
Verilator behind the same RC as chili) driven over CMP v2 by cmproto.ClientV2.

  python3 -m unittest -v tests.test_eerie_rtl          (about 10 s; skipped when rtl/eerie/run/Vtb is not built)

Build first: make -C rtl/eerie EERIE=<pci_eerie checkout, branch gatemate-w8>. The tests pin what the core does
today, including its two protocol findings (rtl/eerie/README.md): a 2-DW read gets no Completion, and the PCI
Express capability is not in the capability list. When the core is fixed, those two tests fail on purpose."""
import os, re, shutil, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "guest"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import backend_test as bt  # noqa: E402
import cmproto as cp  # noqa: E402
import run_backend  # noqa: E402

RUN = os.path.join(ROOT, "rtl", "eerie", "run")


@unittest.skipUnless(os.path.exists(os.path.join(RUN, "Vtb")), "rtl/eerie/run/Vtb not built (make -C rtl/eerie)")
class EerieRtl(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = tempfile.mkdtemp(prefix="eerie-test-", dir=os.environ.get("TMPDIR"))
        cls.p, sock, _ = run_backend.start(RUN, cls.out)
        cls.dev = cp.ClientV2(sock, vid_did=0x13974D32)

    @classmethod
    def tearDownClass(cls):
        cls.dev.close()
        cls.p.wait(120)
        with open(os.path.join(cls.out, "rtl_sim.log"), errors="replace") as f:
            cls.log = f.read()
        if os.environ.get("KEEP_OUT") is None:
            shutil.rmtree(cls.out, ignore_errors=True)

    def test_1_hello_from_the_rtl(self):
        d = self.dev
        self.assertEqual(d.id, 0x13974D32)                  # VID 1397 DID 4D32 (ULX5M-M2), from the RTL
        self.assertEqual(d.bar_size[0], 4096)
        self.assertEqual(d.bar_size[2], 0)                  # no BAR2
        self.assertEqual(d.msi_cap, 0)                      # MSI_CAP_ON("FALSE"), as the board

    def test_2_bar0_application(self):
        d = self.dev
        self.assertEqual(d.rd(0, 0x20), 0x4C440E1E)         # ID_WORD at 0x20 (ADDR_XOR = 8)
        for off in bt.PROFILES["eerie"]["rw"]:
            d.wr(0, off, 0xA5000000 | off)
        for off in bt.PROFILES["eerie"]["rw"]:
            self.assertEqual(d.rd(0, off), 0xA5000000 | off, hex(off))
            self.assertEqual(d.rd(0, off + 0x40), 0xA5000000 | off, f"mirror of {off:#x}")
        d.wr(0, 0x20, 0)                                    # read-only: the ID stays
        self.assertEqual(d.rd(0, 0x20), 0x4C440E1E)

    def test_3_finding_cap_list(self):
        """PM (0x40) points to 0x48, which is empty with MSI off: the PCIe capability (0x60) is unreachable."""
        self.assertEqual(run_backend.cap_chain(self.dev), ["01@40", "00@48"])
        self.assertEqual(self.dev.cfg_rd(0x60, 1), 0x10)    # it is there, just not linked

    def test_4_finding_2dw_read(self):
        """A 2-DW MRd gets no Completion: the RC's Completion Timeout answers all ones."""
        self.dev.wr(0, 0x00, 0x11223344)
        self.dev.wr(0, 0x04, 0x55667788)
        self.assertEqual(self.dev.rd(0, 0x00, 8), 0xFFFFFFFFFFFFFFFF)
        self.assertEqual(self.dev.rd(0, 0x00), 0x11223344)  # the link is still fine afterwards

    def test_9_checker_names_the_findings(self):
        self.dev.close()                                    # ends the run: the checker prints its table
        self.p.wait(120)
        with open(os.path.join(self.out, "rtl_sim.log"), errors="replace") as f:
            log = f.read()
        failed = set(re.findall(r"^===>   ([A-Z][A-Z0-9.-]+) +\S+ +\d+ +[1-9]\d* ", log, re.M))
        self.assertIn("TL.CPL-ALL", failed)
        self.assertIn("CFG.CAP-LIST", failed)
        self.assertIn("tb: eerie end: LTSSM 0x16 lnk_up 1; rx_err in L0 0", log)


if __name__ == "__main__":
    unittest.main()
