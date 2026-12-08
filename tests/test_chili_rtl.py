#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""The chili RTL backend (ADR-EMU-0002 step 2) without QEMU: rtl_sim --top chili (the openCologne-PCIE core under
Verilator behind the BFM's RC) driven over CMP v2 by cmproto.ClientV2, which serves the card's DMA from a
bytearray. The guest's own tests (guest/chili_test.py) run unchanged over it.

  python3 -m unittest -v tests.test_chili_rtl          (about 1 min; skipped when rtl/chili/run/Vtb is not built)

Build first: make -C rtl/chili CHILI=<openCologne-PCIE checkout after make prepare (PLUS_EDUBOS5/BAR2/DMA = 1)>."""
import json, os, shutil, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "guest"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import chili_test  # noqa: E402
import cmproto as cp  # noqa: E402
import run_chili  # noqa: E402

VTB = os.path.join(ROOT, "rtl", "chili", "run", "Vtb")


@unittest.skipUnless(os.path.exists(VTB), "rtl/chili/run/Vtb not built (make -C rtl/chili)")
class ChiliRtl(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = tempfile.mkdtemp(prefix="chili-test-", dir=os.environ.get("TMPDIR"))
        cls.p, sock, _ = run_chili.start(cls.out)
        cls.dev = cp.ClientV2(sock)

    @classmethod
    def tearDownClass(cls):
        cls.dev.close()
        cls.p.wait(120)
        with open(os.path.join(cls.out, "rtl_sim.log"), errors="replace") as f:
            cls.log = f.read()
        if os.environ.get("KEEP_OUT") is None:
            shutil.rmtree(cls.out, ignore_errors=True)

    def run_one(self, name):
        r = {}
        chili_test.TESTS[name](self.dev, r)
        return r

    def test_1_hello_is_the_rtl(self):
        """VID:DID, BAR sizes and the MSI capability come from the RTL's config space (top_pkg.sv)."""
        self.assertEqual(self.dev.id, 0x1397CC00)
        self.assertEqual(self.dev.bar_size, {0: 65536, 2: 65536})
        self.assertEqual(self.dev.msi_cap, 0x90)
        self.assertEqual(self.dev.cfg_rd(0), 0xCC001397)
        r = self.run_one("id")
        self.assertIn("05@90", r["caps"])

    def test_2_pio(self):
        r = self.run_one("pio")
        self.assertEqual(r["mismatches"], 0)

    def test_3_burst(self):
        r = self.run_one("burst")
        self.assertEqual(r["mismatches"], 0)

    def test_4_litepcie_dma_and_msi(self):
        before = (self.dev.stats(cp.STAT_DMA_RD), self.dev.stats(cp.STAT_DMA_WR), self.dev.stats(cp.STAT_MSI))
        irq0 = self.dev.irq_count()
        r = self.run_one("litepcie")
        self.assertEqual(r["prog"]["rx_buffers"], 8)
        self.assertEqual(r["loop"]["rx_buffers"], 8)
        dma_rd, dma_wr, msi = (self.dev.stats(cp.STAT_DMA_RD) - before[0], self.dev.stats(cp.STAT_DMA_WR) - before[1],
                               self.dev.stats(cp.STAT_MSI) - before[2])
        self.assertGreater(dma_rd, 0)
        self.assertGreater(dma_wr, 0)
        # every MSI the RC model intercepted reached the client as an IRQ frame (some after the test's own loops
        # ended), none went to guest RAM as data
        self.assertEqual(msi, self.dev.irq_count() - irq0)
        self.assertGreaterEqual(msi, r["prog"]["msi"] + r["loop"]["msi"])
        self.assertTrue(all(a >= self.dev.ram_bus for _, a, _ in self.dev.dma_log))
        self.assertEqual(self.dev.unmapped, 0)

    def test_5_doorbell_msi(self):
        r = self.run_one("doorbell")
        self.assertEqual(r["msi"], r["rings"])

    def test_6_no_dma_without_bus_master(self):
        n = len(self.dev.dma_log)
        r = self.run_one("bme")
        self.assertFalse(r["touched"])
        self.assertEqual(len(self.dev.dma_log), n)          # not one DMA frame

    def test_7_unmapped_address_is_ur(self):
        """A descriptor outside guest RAM: the client answers DMA_RD with the error bit, the RC model completes the
        RTL's read with UR, and the emulator keeps running."""
        dev = self.dev
        ur0 = dev.stats(cp.STAT_UR)
        dev.msi(True)
        dev.bus_master(True)
        chili_test.lp_wr(dev, chili_test.LP_DMA0 + chili_test.LP_DMA_LOOPBACK, 1)
        chili_test.lp_start(dev, chili_test.LP_DMA_READER, 0x7000_0000, 1, 512, 1, False, False)
        for _ in range(50):
            chili_test.lp_rd(dev, chili_test.LP_DMA0 + chili_test.LP_DMA_READER + chili_test.LP_DMA_LOOP_STATUS)
        chili_test.lp_stop(dev, chili_test.LP_DMA_READER)
        chili_test.lp_wr(dev, chili_test.LP_DMA0 + chili_test.LP_DMA_LOOPBACK, 0)
        self.assertGreater(dev.stats(cp.STAT_UR) - ur0, 0)
        self.assertGreater(dev.unmapped, 0)
        self.assertEqual(dev.rd(2, 0x10, 4), dev.rd(2, 0x10, 4))   # still answers

    def test_8_witness_log(self):
        """The RTL witness log carries every MMIO access and the DMA frames, with simulated time."""
        self.dev.wr(2, 0x40, 0xC0FFEE11)
        self.assertEqual(self.dev.rd(2, 0x40), 0xC0FFEE11)
        with open(os.path.join(self.out, "rtl.jsonl")) as f:
            lines = [json.loads(x) for x in f]
        ops = {x["op"] for x in lines}
        self.assertTrue({"start", "hello", "rd", "wr"} <= ops)
        last = [x for x in lines if x["op"] == "rd"][-1]
        self.assertEqual((last["bar"], last["off"], last["v"]), (2, "0x0040", "0xc0ffee11"))
        self.assertGreater(last["lat_sim_ns"], 0)


if __name__ == "__main__":
    unittest.main()
