#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Backend selection (emu.sh / e2e_qemu.sh --backend model|card_io|chili|eerie) and tools/compare_backends.py.

  python3 -m unittest -v tests.test_backends          (about 1 s; nothing is simulated)"""
import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "guest"))
import backend_test as bt  # noqa: E402

BACKENDS = ("model", "card_io", "chili", "eerie")


def sh(*args, env=None):
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=30,
                          env=dict(os.environ, **(env or {})))


class Selection(unittest.TestCase):
    def test_blink_reports_card_shutdown_failure(self):
        # Exercise the launcher with a card that fails on SIGTERM and a QEMU stand-in.
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp)
            (root / "emu.sh").symlink_to(Path(ROOT) / "emu.sh")
            (root / "guest").symlink_to(Path(ROOT) / "guest")
            (root / "vfu").mkdir()
            (root / "card.py").write_text("""
import os, signal, socket, sys
signal.signal(signal.SIGTERM, lambda *_: sys.exit(42))
sock = socket.socket(socket.AF_UNIX)
sock.bind(os.path.join(os.environ["EMU_RUN"], "card.sock"))
signal.pause()
""")
            qemu = root / "qemu"
            qemu.write_text('#!/bin/sh\necho "vfio-user-pci options"\n')
            qemu.chmod(0o700)
            (root / "vfu/card_vfu").symlink_to(qemu)
            p = sh(str(root / "emu.sh"), "--blink-only", "--arch", "x86_64",
                   "--gui-host", "localhost", "--image", str(qemu),
                   env={"QEMU": str(qemu), "EMU_RUN": tmp, "EMU_NET": "none"})
            self.assertEqual(p.returncode, 42, p.stderr)

    def test_blink_rejects_bad_inputs_before_boot(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "missing blink.py")
            for arg, reason in (("SCRIPT=" + missing, "not a regular file"),
                                ("SCRIPT=", "not a regular file"),
                                ("PROFILE=unknown", "PROFILE must be m2 or pcie")):
                with self.subTest(arg=arg):
                    p = sh("make", "blink", arg, env={"QEMU": os.path.join(tmp, "no-qemu")})
                    self.assertNotEqual(p.returncode, 0)
                    self.assertIn(reason, p.stderr)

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

    def test_card_io_uses_scratch_in_bar0(self):
        for backend in ("model", "card_io"):
            with self.subTest(backend=backend):
                self.assertEqual(bt.PROFILES[backend]["rw"], [0x130])
                self.assertEqual(bt.PROFILES[backend]["burst"], (0, [0x130]))

    def test_eerie_profile_writes_only_read_write_registers(self):
        # eerie_bar0_app with ADDR_XOR = 8 and EERIE_DBGCNT: 0x20-0x3C read-only (ID, clock, status, counters)
        self.assertTrue(all(o < 0x20 for o in bt.PROFILES["eerie"]["rw"]))
        self.assertTrue(all(o < 0x20 for o in bt.PROFILES["eerie"]["burst"][1]))


class Compare(unittest.TestCase):
    def test_compare_cannot_reuse_a_pass_if_the_next_run_stops_before_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Use the real target without picking up optional RTL builds from the checkout.
            for name in ("Makefile", "e2e_qemu.sh", "tools"):
                os.symlink(os.path.join(ROOT, name), os.path.join(tmp, name))
            out = os.path.join(tmp, "x" * 100)  # too long for card.sock, even as root
            self.e2e_dir(os.path.join(out, "cmp"), "model", ["PASS previous run", "e2e: PASS"])
            p = subprocess.run(["make", "compare", "BACKENDS=model", "OUT=" + os.path.basename(out), "PYTHON=python3"],
                               cwd=tmp, capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, 0, p.stderr)
            with open(os.path.join(out, "cmp", "model.out")) as f:
                self.assertIn("too long", f.read())
            with open(os.path.join(out, "backends.json")) as f:
                table = json.load(f)
            self.assertEqual(table["columns"], ["model"])
            self.assertEqual(table["cells"]["model"]["e2e"]["status"], "FAIL")

    def e2e_dir(self, base, backend, lines, console=""):
        d = os.path.join(base, backend)
        os.makedirs(os.path.join(d, "log"))
        open(os.path.join(d, "backend"), "w").write(backend + "\n")
        open(os.path.join(d, "e2e_result.txt"), "w").write("\n".join(lines) + "\n")
        open(os.path.join(d, "console.txt"), "w").write(console)
        return d

    def test_failed_rule_overrides_passing_report(self):
        self.assertFailedRule(["PASS spec checker: Checker: 5 rules, 0 violations", "e2e: PASS"])

    def test_failed_rule_without_checker_summary_still_produces_a_table(self):
        self.assertFailedRule(["FAIL witness", "e2e: FAIL"])

    def assertFailedRule(self, report):
        with tempfile.TemporaryDirectory() as base:
            d = self.e2e_dir(base, "eerie", report)
            with open(os.path.join(d, "log", "eerie-test.rtl_sim.log"), "w") as f:
                f.write("===>   TL.CPL-ALL CHECK 10 1 no completion\n")
            md, js = os.path.join(base, "t.md"), os.path.join(base, "t.json")
            p = sh(sys.executable, "tools/compare_backends.py", "--e2e", d, "--md", md, "--json", js)
            self.assertEqual(p.returncode, 0, p.stderr)
            with open(js) as f:
                cells = json.load(f)["cells"]["eerie"]
            self.assertEqual(cells["e2e"]["status"], "FAIL")
            self.assertEqual(cells["checker"]["status"], "FAIL")
            with open(md) as f:
                self.assertIn("TL.CPL-ALL 1", f.read())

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
                   # A failed rule overrides a contradictory summary from the standalone run.
                   "checker": {"status": "PASS", "rules": 64, "violations": 0, "failed_rules": ["TL.CPL-ALL"]}},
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
        self.assertTrue(c["eerie"]["e2e"]["detail"].startswith("2 PASS / 3 FAIL / 1 N/A"))
        self.assertEqual(c["eerie"]["e2e"]["status"], "FAIL")
        self.assertEqual(c["eerie+MSI(sim)"]["rb_msi"]["status"], "PASS")
        self.assertEqual(c["eerie+MSI(sim)"]["rb_checker"]["status"], "FAIL")
        self.assertIn("31.0 MB/s", c["eerie+MSI(sim)"]["sim_wr"]["detail"])
        text = open(md).read()
        self.assertIn("| test | model | eerie | eerie+MSI(sim) |", text)
        self.assertIn("**FAIL** 8-byte read at 0x0", text)
        self.assertIn("**FAIL** 64 rules, 0 violations (TL.CPL-ALL)", text)
        # repeatable: the same inputs give the same table
        p2 = sh(sys.executable, "tools/compare_backends.py", "--e2e", m, e, "--rb", rb)
        self.assertEqual(p2.stdout.split("Sources:")[0], text.split("Sources:")[0])


class CompareVerdict(unittest.TestCase):
    """QA TASK-6379 N3/N4: the e2e status comes from the script's verdict, a row takes its worst line."""

    def cells(self, lines, verdict=None, backend="model"):
        base = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        d = Compare.e2e_dir(None, base, backend, lines + ([f"e2e: {verdict} — x"] if verdict else []))
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import compare_backends as cb
        return cb.e2e_cells(d)[1]

    def test_empty_result_is_fail(self):
        c = self.cells([])
        self.assertEqual(c["e2e"]["status"], "FAIL")

    def test_no_verdict_is_fail_even_with_pass_lines(self):
        c = self.cells(["PASS guest booted and lspci finished (80 s)"])
        self.assertEqual(c["e2e"]["status"], "FAIL")
        self.assertIn("no script verdict", c["e2e"]["detail"])

    def test_script_verdict_wins(self):
        self.assertEqual(self.cells(["PASS guest booted and lspci finished (80 s)"], "FAIL")["e2e"]["status"], "FAIL")
        self.assertEqual(self.cells(["PASS guest booted and lspci finished (80 s)"], "PASS")["e2e"]["status"], "PASS")

    def test_verdict_requires_one_complete_status(self):
        lines = ["PASS guest booted"]
        self.assertEqual(self.cells(lines + ["e2e: PASS"])["e2e"]["status"], "PASS")
        for result in ("PASS_INVALID", "PASS extra", "FAIL\ne2e: PASS", "PASS\ne2e: PASS_INVALID"):
            with self.subTest(result=result):
                self.assertEqual(self.cells(lines, result)["e2e"]["status"], "FAIL")

    def test_only_a_newer_out_can_supply_a_missing_verdict(self):
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import compare_backends as cb
        with tempfile.TemporaryDirectory() as base:
            d = Compare.e2e_dir(None, base, "model", ["PASS guest booted and lspci finished (80 s)"])
            with open(d + ".out", "w") as f:
                f.write("e2e: PASS — x\n")
            os.utime(d + ".out", (100, 100))
            for report_time, expected in ((90, "PASS"), (100, "FAIL"), (110, "FAIL")):
                with self.subTest(report_time=report_time):
                    os.utime(os.path.join(d, "e2e_result.txt"), (report_time, report_time))
                    self.assertEqual(cb.e2e_cells(d)[1]["e2e"]["status"], expected)

    def test_row_takes_the_worst_line(self):
        for failure in ("blink.py", "blink.py in the guest: no blink", "log: blink.py sequence 1,0 x5 + 0 at 5 Hz",
                        "log: blink (>= 10 LED writes) and the 0xFF pattern", "log: expected 32-bit LED writes at BAR0 + 0x100"):
            with self.subTest(failure=failure):
                c = self.cells(["PASS LED chaser over all 8 LEDs in the guest", "FAIL " + failure], "FAIL")
                self.assertEqual(c["led"]["status"], "FAIL")
                self.assertEqual(c["led"]["detail"], failure)
        c = self.cells(["N/A MSI capability visible: none", "PASS click BTN2 -> INTx in the guest"], "PASS")
        self.assertEqual(c["irq"]["status"], "PASS")

    def test_missing_rb_result_is_a_fail_cell_not_a_crash(self):
        base = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        m = Compare.e2e_dir(None, base, "model", ["PASS guest booted and lspci finished (80 s)"], "")
        rb = os.path.join(base, "rb_chili")
        os.makedirs(rb)
        js = os.path.join(base, "t.json")
        p = sh(sys.executable, "tools/compare_backends.py", "--e2e", m, "--rb", rb, "--json", js)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.load(open(js))["cells"]["chili"]["rb_cfg"]["status"], "FAIL")


class RunBackend(unittest.TestCase):
    """QA TASK-6379 N2/N5: run_backend.py with a relative --out; the rd64 detail."""

    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import run_backend
        self.rb = run_backend

    def test_relative_out_reaches_the_simulator(self):
        base = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        run = os.path.join(base, "rtl", "x", "run")
        os.makedirs(run)
        vtb = os.path.join(run, "Vtb")    # stands in for rtl_sim: writes EMU_LOG (cwd = run), then "listens"
        open(vtb, "w").write('#!/bin/sh\necho "{}" > "$EMU_LOG" || exit 3\ntouch "$EMU_CMP"\nsleep 30\n')
        os.chmod(vtb, 0o755)
        cwd = os.getcwd()
        os.chdir(base)
        try:
            p, sock, _ = self.rb.start(run, "out/rb")
        finally:
            os.chdir(cwd)
        try:
            for _ in range(100):
                if os.path.exists(os.path.join(base, "out", "rb", "rtl.jsonl")):
                    break
                import time; time.sleep(0.05)
            self.assertTrue(os.path.exists(os.path.join(base, "out", "rb", "rtl.jsonl")))
            self.assertFalse(os.path.exists(os.path.join(run, "out")))
        finally:
            p.kill(); p.wait()

    def test_rd64_detail(self):
        r = self.rb.rd64_result(0x5566778811223344, 0x5566778811223344, 1500)
        self.assertEqual(r["status"], "PASS")
        r = self.rb.rd64_result(0xFFFFFFFFFFFFFFFF, 0x5566778811223344, 1500)
        self.assertEqual(r["status"], "FAIL")
        self.assertIn("all ones", r["detail"])
        r = self.rb.rd64_result(0x0000000011223344, 0x5566778811223344, 1500)
        self.assertEqual(r["status"], "FAIL")
        self.assertNotIn("all ones", r["detail"])
        self.assertIn("expected 0x5566778811223344", r["detail"])


if __name__ == "__main__":
    unittest.main()
