#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""The RTL backend (ADR-EMU-0002 step 1): the generated card_io.sv under Verilator must give the same log as
card_desc.Model for the same scripted session, on every level.  python3 -m unittest -v tests.test_rtl_backend

Skipped when Verilator is not installed (rtl/card_io/Makefile finds it in PATH or in OSS=<oss-cad-suite bin>).
The mutation check (tools/mutate_card_io.py, `make mutation`) proves that the comparison catches wrong RTL."""
import hashlib, io, json, os, shutil, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import card_desc as cd  # noqa: E402
import gen_card_io  # noqa: E402
import log_diff  # noqa: E402
import rtl_backend as rb  # noqa: E402
import run_session  # noqa: E402

SESSION = os.path.join(ROOT, "tests", "sessions", "s1.jsonl")
P1X = os.path.join(ROOT, "profiles/ulx5-pcie-1x/profile.json")
RTL_DIR = os.path.join(ROOT, "rtl", "card_io")


def text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def jsonl(path):
    return [json.loads(x) for x in text(path).splitlines() if x.strip()]


# Inherited Make flags such as --trace add diagnostics around the probe's answer.
probe = subprocess.check_output(["make", "-s", "-C", RTL_DIR, "has-verilator"], text=True)
answers = [line for line in probe.splitlines() if line in ("yes", "no")]
if len(answers) != 1:
    raise rb.RtlError("Unexpected Verilator probe output")
HAVE_RTL = answers == ["yes"]
if HAVE_RTL and not rb.build():
    raise rb.RtlError("missing RTL simulator after build")


class VerilatorProbe(unittest.TestCase):
    def test_quoted_executable_path_with_spaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = os.path.join(tmp, "tool dir", "verilator")
            os.mkdir(os.path.dirname(tool))
            os.symlink(sys.executable, tool)
            output = subprocess.check_output(
                ["make", "-s", "-C", RTL_DIR, f'VERILATOR="{tool}"', "has-verilator"], text=True)
            self.assertIn("yes", output.splitlines())


class Generator(unittest.TestCase):
    def test_deterministic_and_committed_file_is_current(self):
        with open(gen_card_io.DEFAULT_MAP, encoding="utf-8") as f:
            m = json.load(f)
        a = gen_card_io.generate(m, "maps/card_io_v1.json")
        b = gen_card_io.generate(json.loads(json.dumps(m)), "maps/card_io_v1.json")
        self.assertEqual(hashlib.sha256(a.encode()).hexdigest(), hashlib.sha256(b.encode()).hexdigest())
        with open(gen_card_io.DEFAULT_OUT, encoding="utf-8") as f:
            self.assertEqual(f.read(), a, "rtl/card_io/card_io.sv is stale: python3 tools/gen_card_io.py")

    def test_every_register_and_level_is_in_the_sv(self):
        with open(gen_card_io.DEFAULT_MAP, encoding="utf-8") as f:
            m = json.load(f)
        sv = gen_card_io.generate(m, "x")
        for r in m["registers"]:
            self.assertIn(f"localparam bit A_{r['name']} =", sv)
        self.assertEqual(gen_card_io.level_table(m), list(rb.LEVEL_INDEX))

    def test_map_change_changes_the_sv(self):
        """The SV comes from the map: a different reset value of IO_ID must appear in the generated file."""
        with open(gen_card_io.DEFAULT_MAP, encoding="utf-8") as f:
            m = json.load(f)
        next(r for r in m["registers"] if r["name"] == "IO_ID")["reset"] = "0x494F0002"
        self.assertIn("32'h494F0002", gen_card_io.generate(m, "x"))


class LogDiffCollapsePoll(unittest.TestCase):
    """--collapse-poll (QA TASK-6367 N3): a guest polling a register while it waits (for a click) reads it a
    timing-dependent number of times; runs of the same read with the same value count once."""

    def write(self, d, name, recs):
        p = os.path.join(d, name)
        with open(p, "w") as f:
            f.writelines(json.dumps(dict(r, t=i)) + "\n" for i, r in enumerate(recs))
        return p

    def poll(self, n, v="0x0"):
        return [{"op": "rd", "bar": 0, "off": "0x10c", "size": 4, "v": v}] * n

    def test_poll_runs_differ_only_without_the_option(self):
        wr = [{"op": "wr", "bar": 0, "off": "0x100", "size": 4, "v": "0x1"}]
        with tempfile.TemporaryDirectory() as d:
            a = self.write(d, "a.jsonl", wr + self.poll(3) + self.poll(1, "0x4") + wr)
            b = self.write(d, "b.jsonl", wr + self.poll(9) + self.poll(2, "0x4") + wr)
            self.assertNotEqual(log_diff.diff(a, b), [])
            self.assertEqual(log_diff.diff(a, b, collapse_poll=True), [])
            self.assertEqual(log_diff.main([a, b]), 1)
            self.assertEqual(log_diff.main(["--collapse-poll", a, b]), 0)

    def test_a_changed_value_or_an_interleaved_access_still_counts(self):
        wr = [{"op": "wr", "bar": 0, "off": "0x100", "size": 4, "v": "0x1"}]
        with tempfile.TemporaryDirectory() as d:
            a = self.write(d, "a.jsonl", self.poll(2) + self.poll(2, "0x4"))
            b = self.write(d, "b.jsonl", self.poll(4))
            self.assertNotEqual(log_diff.diff(a, b, collapse_poll=True), [])
            c = self.write(d, "c.jsonl", self.poll(1) + wr + self.poll(1))
            e = self.write(d, "e.jsonl", self.poll(2) + wr)
            self.assertNotEqual(log_diff.diff(c, e, collapse_poll=True), [])
            w2 = self.write(d, "w2.jsonl", wr * 2)
            w1 = self.write(d, "w1.jsonl", wr)
            self.assertNotEqual(log_diff.diff(w2, w1, collapse_poll=True), [], "writes are never collapsed")


@unittest.skipUnless(HAVE_RTL, "Verilator not available: RTL backend not built")
class RtlLint(unittest.TestCase):
    def test_verilator_lint_wall_clean(self):
        r = subprocess.run(["make", "-s", "-C", RTL_DIR, "lint"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("%Warning", r.stdout + r.stderr)


@unittest.skipUnless(HAVE_RTL, "Verilator not available: RTL backend not built")
class SessionLogEqual(unittest.TestCase):
    """ADR-EMU-0002 S1.3/S1.6: the same session through card.py on both backends -> the same log."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="rtl-test-", dir=os.environ.get("TMPDIR"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_both(self, level, profile="pcie"):
        a = run_session.run("model", profile, level, SESSION, os.path.join(self.tmp, f"model-{profile}-{level}"))
        b = run_session.run("rtl", profile, level, SESSION, os.path.join(self.tmp, f"rtl-{profile}-{level}"))
        return a, b

    def check_level(self, level, profile="pcie"):
        a, b = self.run_both(level, profile)
        d = log_diff.diff(a, b)
        self.assertEqual(d, [], "\n".join(d[:60]))
        self.assertGreater(len(log_diff.canon(a)), 200)
        irq = [text(os.path.join(os.path.dirname(x), "irq.jsonl")) for x in (a, b)]
        self.assertEqual(irq[0], irq[1], "IRQ frames to card_vfu differ")
        return a, b

    def test_target(self):
        a, b = self.check_level("target")
        irq = jsonl(os.path.join(os.path.dirname(b), "irq.jsonl"))
        self.assertTrue(any(x["adr"] == 0 for x in irq) and any(x["adr"] == 1 for x in irq),
                        "the session must produce both MSI and INTx")

    def test_led_only(self):
        self.check_level("led_only")

    def test_led_blink(self):
        self.check_level("led_blink")

    def test_m2_profile(self):
        self.check_level("target", "m2")

    def test_rtl_is_deterministic_and_witness_agrees(self):
        b1 = run_session.run("rtl", "pcie", "target", SESSION, os.path.join(self.tmp, "det1"))
        b2 = run_session.run("rtl", "pcie", "target", SESSION, os.path.join(self.tmp, "det2"))
        self.assertEqual(log_diff.diff(b1, b2), [])
        # rtl_sim's own record of the bus: every 4-byte read card.py logged was answered with this value by the RTL
        card = jsonl(b1)
        wit = jsonl(os.path.join(os.path.dirname(b1), "rtl.jsonl"))
        want = [(int(z["off"], 16), z["v"]) for z in card if z.get("op") == "rd" and z.get("size") == 4
                and int(z["off"], 16) & 3 == 0 and int(z["off"], 16) != log_diff.CLOCK_OFF]
        seen = [(int(z["off"], 16), z["v"]) for z in wit if z["op"] == "rd"]
        it = iter(seen)
        missing = [w for w in want if not any(s == w for s in it)]
        self.assertEqual(missing, [], "reads in card.py's log that the RTL witness does not show in order")
        self.assertEqual(sum(1 for z in wit if z["op"] == "intx") + sum(1 for z in wit if z["op"] == "msi"),
                         sum(1 for z in card if z.get("op") in ("intx", "msi")))


@unittest.skipUnless(HAVE_RTL, "Verilator not available: RTL backend not built")
class BackendDirect(unittest.TestCase):
    """RtlBackend used like Model (no card.py): the interface card.py relies on."""

    def test_model_interface(self):
        ev, log = [], io.StringIO()
        m = rb.RtlBackend(cd.load(P1X), "target", on_event=ev.append, log=log)
        try:
            self.assertEqual(m.read(0, 0x13C), 0x494F0001)
            m.set_irq_mode("msi")
            m.write(0, 0x110, 0x1)
            m.set_button(0, True)
            self.assertEqual(m.read(0, 0x114), 0x1)
            self.assertEqual([d for d in ev if d["kind"] == "irq"], [{"kind": "irq", "mode": "msi", "vector": 0, "bits": 1}])
            m.write(0, 0x100, 0xA5)
            self.assertEqual(m.led(), 0xA5)
            c = m.cnt
            self.assertEqual((c["write"], c["press"], c["irq"]), (2, 1, 1))
            self.assertGreater(m._cycles(), 0)
            m.reset()
            self.assertEqual((m.read(0, 0x100), m.read(0, 0x110), m.read(0, 0x108)), (0, 0, 1),
                             "reset clears registers, a held button stays held")
        finally:
            m.close()

    def test_refuses_a_profile_it_was_not_built_for(self):
        d = cd.load(P1X)
        d["profile"]["pcie"]["bar"][0]["size"] = "0x2000"
        with self.assertRaises(rb.RtlError):
            rb.RtlBackend(d, "target")


if __name__ == "__main__":
    unittest.main()
