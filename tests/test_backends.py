#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Backend selection (emu.sh / e2e_qemu.sh --backend model|card_io|chili|eerie) and tools/compare_backends.py.

  python3 -m unittest -v tests.test_backends          (about 1 s; nothing is simulated)"""
import json, os, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "guest"))
import backend_test as bt  # noqa: E402

BACKENDS = ("model", "card_io", "chili", "eerie")


def sh(*args, env=None):
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=30,
                          env=dict(os.environ, **(env or {})))


class Selection(unittest.TestCase):
    def test_unknown_backend_is_a_clear_error(self):
        for prog in (["./emu.sh", "--no-qemu"], ["./e2e_qemu.sh", tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))]):
            p = sh(*prog, "--backend", "verilog")
            self.assertEqual(p.returncode, 2, prog)
            self.assertIn("unknown backend 'verilog'", p.stderr)
            self.assertIn("model, card_io, chili or eerie", p.stderr)

    def test_e2e_rejects_before_it_starts_anything(self):
        out = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        sh("./e2e_qemu.sh", out, "--backend", "nope")
        self.assertEqual(os.listdir(out), [])               # no console, no run directory, no guest

    def test_every_known_backend_passes_validation(self):
        # an invalid --rtl-time is checked right after the backend: reaching that message means the backend was accepted
        for b in BACKENDS + ("rtl",):
            p = sh("./emu.sh", "--no-qemu", "--backend", b, "--rtl-time", "never")
            self.assertEqual(p.returncode, 2, b)
            self.assertIn("--rtl-time must be real or step", p.stderr, b)

    def test_default_stays_model(self):
        src = open(os.path.join(ROOT, "emu.sh")).read()
        self.assertIn(" BACKEND=model ", src)               # "option of the build, default unchanged"
        self.assertIn("BACKEND=model\n", open(os.path.join(ROOT, "e2e_qemu.sh")).read())

    def test_every_demo_runs_the_common_tests(self):
        for demo in ("guest_demo.sh", "chili_demo.sh", "eerie_demo.sh"):
            self.assertIn("backend_test.py --backend", open(os.path.join(ROOT, "guest", demo)).read(), demo)
        self.assertEqual(set(bt.PROFILES), set(BACKENDS))

    def test_eerie_profile_writes_only_read_write_registers(self):
        # eerie_bar0_app with ADDR_XOR = 8 and EERIE_DBGCNT: 0x20-0x3C read-only (ID, clock, status, counters)
        self.assertTrue(all(o < 0x20 for o in bt.PROFILES["eerie"]["rw"]))
        self.assertTrue(all(o < 0x20 for o in bt.PROFILES["eerie"]["burst"][1]))


class Compare(unittest.TestCase):
    def e2e_dir(self, base, backend, lines, console=""):
        d = os.path.join(base, backend)
        os.makedirs(os.path.join(d, "log"))
        open(os.path.join(d, "backend"), "w").write(backend + "\n")
        open(os.path.join(d, "e2e_result.txt"), "w").write("\n".join(lines) + "\n")
        open(os.path.join(d, "console.txt"), "w").write(console)
        return d

    def test_table(self):
        base = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        m = self.e2e_dir(base, "model", ["PASS guest booted and lspci finished (80 s)",
                                         "PASS backend_test pio: 100 write/read pairs, 0 mismatches",
                                         "N/A backend_test rd64: the card has no two adjacent read/write registers",
                                         "PASS click BTN2 -> INTx in the guest"])
        e = self.e2e_dir(base, "eerie", ["PASS guest booted and lspci finished (200 s)",
                                         "N/A ep-link-test -b 2: the core has no BAR2",
                                         "FAIL ep-link-test -b 0 (12 bursts; 12192 mismatches)",
                                         "PASS backend_test pio: 200 write/read pairs, 0 mismatches",
                                         "FAIL backend_test rd64: 8-byte read at 0x0: 0xffffffffffffffff",
                                         "FAIL spec checker: Checker: 64 rules, 3 violations"])
        rb = os.path.join(base, "rb")
        os.makedirs(rb)
        json.dump({"backend": "eerie", "msi_build": True,
                   "cfg": {"id": "1397:4d32", "bar0": 4096, "bar2": 0, "status": "PASS", "detail": "chain 01@40,05@48"},
                   "pio": {"status": "PASS", "sim_us_per_pair": 2.05},
                   "burst": {"status": "PASS", "bar": 0, "writes": 2000, "sim_write_mb_s": 31.0, "sim_read_mb_s": 2.1},
                   "rdlat": {"status": "PASS", "sim_ns_min": 1600, "sim_ns_med": 1616, "sim_ns_max": 4608},
                   "rd64": {"status": "FAIL", "detail": "all ones"}, "msi": {"status": "PASS", "detail": "1 MSI"},
                   "checker": {"status": "FAIL", "rules": 64, "violations": 1, "failed_rules": ["TL.CPL-ALL"]}},
                  open(os.path.join(rb, "result.json"), "w"))
        md, js = os.path.join(base, "t.md"), os.path.join(base, "t.json")
        p = sh(sys.executable, "tools/compare_backends.py", "--e2e", m, e, "--rb", rb, "--md", md, "--json", js)
        self.assertEqual(p.returncode, 0, p.stderr)
        t = json.load(open(js))
        self.assertEqual(t["columns"], ["model", "eerie", "eerie+MSI(sim)"])
        c = t["cells"]
        self.assertEqual(c["model"]["bt_pio"]["status"], "PASS")
        self.assertEqual(c["model"]["bt_rd64"]["status"], "N/A")
        self.assertEqual(c["model"]["eplt_b2"]["status"], "N/A")          # not run: no BAR2 (NOT_RUN)
        self.assertEqual(c["eerie"]["eplt_b2"]["status"], "N/A")
        self.assertEqual(c["eerie"]["eplt_b0"]["status"], "FAIL")
        self.assertEqual(c["eerie"]["e2e"]["detail"], "2 PASS / 3 FAIL / 1 N/A")
        self.assertEqual(c["eerie+MSI(sim)"]["rb_msi"]["status"], "PASS")
        self.assertIn("31.0 MB/s", c["eerie+MSI(sim)"]["sim_wr"]["detail"])
        text = open(md).read()
        self.assertIn("| test | model | eerie | eerie+MSI(sim) |", text)
        self.assertIn("**FAIL** 8-byte read at 0x0", text)
        # repeatable: the same inputs give the same table
        p2 = sh(sys.executable, "tools/compare_backends.py", "--e2e", m, e, "--rb", rb)
        self.assertEqual(p2.stdout.split("Sources:")[0], text.split("Sources:")[0])


if __name__ == "__main__":
    unittest.main()
