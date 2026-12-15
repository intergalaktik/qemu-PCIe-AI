#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""e2e_qemu.sh must report FAIL (exit 1) whenever any step fails, and PASS only when all of them pass.

No QEMU: E2E_EMU points e2e_qemu.sh at a stub that prints a recorded serial console and writes a card log,
so the verdict logic is tested against consoles from real failures (e.g. a guest script that died with
"Bus error" while bash echoed its source, which contains the success marker).
  python3 -m unittest -v tests.test_e2e_verdict"""
import json, os, subprocess, sys, tempfile, textwrap, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STUB = textwrap.dedent("""\
    #!/usr/bin/env python3
    import os, shutil, sys
    d = os.environ["E2E_STUB_DIR"]
    os.makedirs(os.environ["EMU_LOG"], exist_ok=True)
    if os.path.exists(os.path.join(d, "card.jsonl")):
        shutil.copy(os.path.join(d, "card.jsonl"), os.path.join(os.environ["EMU_LOG"], "card-stub.jsonl"))
    sys.stdout.write(open(os.path.join(d, "console.txt")).read())
    """)

GOOD_CONSOLE = """\
EMU: GUEST Linux 6.12.0 x86_64 (getty: wait_woken)
EMU: LSPCI_BEGIN
01:00.0 Unassigned class [ff00]: Device [cc00:cc00] (rev 01)
EMU: LSPCI_END
EMU: HOST_LOOPBACK_BLOCKED 10.0.2.2:9 (curl exit 7)
EMU: BT cfg PASS cc00:cc00 class ff0000 BAR0 4096 BAR2 0 caps 01@40,05@48,10@60
EMU: BT pio PASS 100 write/read pairs, 0 mismatches, 2166.1 pairs/s
EMU: BT burst PASS BAR0: 500 writes over 1 offsets, 0 mismatches; 0.083 MB/s write, 0.0089 MB/s read (guest wall clock)
EMU: BT rdlat PASS 50 reads, 0 mismatches, latency 127.5/138.6/292.9 us
EMU: BT rd64 N/A the card has no two adjacent read/write registers
EMU: BT_OK
EMU: LED_CHASER_OK IO_ID=0x494f0001
EMU: BLINK_OK
EMU: WAIT_BUTTON_IRQ
card 0000:01:00.0: waiting for a button (INTx /dev/uio0)
EVENT BTN2 pressed   (INTx #1, t=1.331 s, BTN_STATE=0x2)
EVENT BTN2 released  (INTx #2, t=2.645 s, BTN_STATE=0x0)
EMU: BUTTON_IRQ_OK
EMU: WAIT_BUTTON_POLL
card 0000:01:00.0: waiting for a button (poll BTN_EVENT)
EVENT BTN3 pressed   (status register, t=1.540 s, BTN_STATE=0x4)
EVENT BTN3 released  (status register, t=2.050 s, BTN_STATE=0x0)
EMU: BUTTON_POLL_OK
EMU: DEMO_END
"""

RTL_STUB = STUB + """\
top = sys.argv[sys.argv.index("--backend") + 1]
base = os.path.join(os.environ["EMU_LOG"], top + "-stub")
os.rename(os.path.join(os.environ["EMU_LOG"], "card-stub.jsonl"), base + ".jsonl")
with open(base + ".rtl_sim.log", "w") as f:
    f.write(f"Checker: 5 rules, 0 violations\\n===> rtl_sim {top}: PASS, 0 errors\\n")
"""

RTL_CONSOLE = """\
01:00.0 Unassigned class [ff00]: Device [1397:{device}]
EMU: LSPCI_END
EMU: EPLT_B0 rc=0
EMU: BT cfg PASS 1397:{device} class ff0000 BAR0 4096 BAR2 {bar2} caps
EMU: BT pio PASS 0 mismatches
EMU: BT burst PASS 0 mismatches
EMU: BT rdlat PASS 0 mismatches
EMU: BT rd64 PASS 8-byte read
EMU: BT_OK
"""
EERIE = RTL_CONSOLE.format(device="4d32", bar2=0) + """\
EMU: EPLT_B2 NA
EMU: EERIE_IRQ interrupt_pin=00 msi_caps=0
EMU: DEMO_END
"""
CHILI = RTL_CONSOLE.format(device="cc00", bar2=4096) + """\
EMU: EPLT_B2 rc=0
EMU: EPLT_C rc=0
TEST id: PASS
TEST pio: PASS
TEST burst: PASS
EMU: CHILI_PIO_OK
EMU: LITEPCIE_BOUND litepcie
EMU: LP_INFO rc=0
EMU: LP_SCRATCH rc=0
EMU: LP_DMA_TEST rc=0 rx_buffers=1024 checked_rows=2 errors=0 msi=1
TEST doorbell: PASS
TEST bme: PASS
EMU: CHILI_MSI_OK
EMU: MSI_GUEST 3
EMU: DEMO_END
"""


def witness(device, errors=0, bar2=4096):
    rows = [{"op": "start", "id": device}, {"op": "rd"}, {"op": "wr"}]
    if device == "0xcc001397":
        rows[0]["bar2"] = bar2
        rows.extend({"op": op} for op in ("dma_rd", "dma_wr", "msi"))
    rows.append({"op": "end", "errors": errors})
    return "".join(json.dumps(dict(src="rtl", **row)) + "\n" for row in rows)


# what the CM5 KVM run printed (QA): every BAR0 store died with SIGBUS, bash echoed the failing lines,
# and the kernel's enumeration message contains the ID without any lspci output
BUS_ERROR_CONSOLE = """\
EMU: GUEST Linux 6.12.0 aarch64
EMU: LSPCI_BEGIN
[    1.234567] pci 0000:01:00.0: [cc00:cc00] type 00 class 0xff0000 PCIe Endpoint
EMU: LSPCI_END
/opt/emu/guest_demo.sh: line 14:   812 Bus error   python3 led_chaser.py --final 0xA5 && echo "EMU: LED_CHASER_OK"
/opt/emu/guest_demo.sh: line 13:   811 Bus error   python3 blink.py --hz 5 --count 5 && echo "EMU: BLINK_OK"
EMU: WAIT_BUTTON_IRQ
+ echo "EMU: BUTTON_IRQ_OK"
EMU: DEMO_END
"""


BLINK = (1, 0) * 5 + (0,)                  # guest_demo.sh: blink.py --hz 5 --count 5
CHASER = (0x01, 0x03, 0x07, 0x0F, 0x1F, 0x3F, 0x7F, 0xFF, 0xA5, 0x5A, 0x00, 0xA5)


def log(led_values=BLINK + CHASER, intx=True, dt=0.1, backend="model"):
    z = [{"t": 0, "src": "card", "op": "start", "v": "pcie", "reg": "target", "backend": backend}]
    z += [{"t": round(i * dt, 6), "src": "guest", "op": "wr", "bar": 0, "off": "0x100", "size": 4, "v": hex(v),
          "reg": "LED"} for i, v in enumerate(led_values)]
    z += [{"t": 50, "src": "gui", "op": "btn", "i": 1, "btn": "BTN2", "v": 1}]
    if intx:
        z += [{"t": 51, "src": "card", "op": "intx", "v": 1}, {"t": 52, "src": "card", "op": "intx", "v": 0}]
    return "".join(json.dumps(x) + "\n" for x in z)


def short_tmp():
    """A temporary directory for OUT_DIR whose run/card.sock stays under e2e_qemu.sh's socket limit (100 bytes)
    even when $TMPDIR is long: otherwise e2e stops at that check (exit 2) before the verdict these tests are about.
    Only sockets and logs go there (/tmp may be noexec); the stub stays in $TMPDIR."""
    base = tempfile.gettempdir()
    if len(base) + len("/tmpXXXXXXXX/out/run/card.sock") > 100 and os.path.isdir("/tmp"):
        base = "/tmp"
    return tempfile.TemporaryDirectory(dir=base)


class TestE2eVerdict(unittest.TestCase):
    def run_e2e(self, console, card_log, *, stub_source=STUB, previous_log=None, args=(), failed_button=None):
        with tempfile.TemporaryDirectory() as tmp, short_tmp() as out_base:
            stub_dir = os.path.join(tmp, "stub")
            os.makedirs(stub_dir)
            with open(os.path.join(stub_dir, "console.txt"), "w") as f:
                f.write(console)
            if card_log is not None:
                with open(os.path.join(stub_dir, "card.jsonl"), "w") as f:
                    f.write(card_log)
            if previous_log is not None:
                old = os.path.join(out_base, "out", "log")
                os.makedirs(old)
                with open(os.path.join(old, "card-old.jsonl"), "w") as f:
                    f.write(previous_log)
            stub = os.path.join(stub_dir, "emu_stub.py")
            with open(stub, "w") as f:
                f.write(stub_source)
            os.chmod(stub, 0o700)
            click = os.path.join(stub_dir, "click.py")
            with open(click, "w") as f:
                f.write("import sys\nif '--btn' in sys.argv:\n"
                        "    btn = int(sys.argv[sys.argv.index('--btn') + 1])\n"
                        f"    sys.exit(btn == {failed_button!r})\n")
            env = dict(os.environ, E2E_EMU=stub, E2E_STUB_DIR=stub_dir, E2E_CLICK=click, EMU_PORT="9")
            env.pop("EMU_NET", None)
            p = subprocess.run([os.path.join(ROOT, "e2e_qemu.sh"), os.path.join(out_base, "out"), *args], env=env,
                               capture_output=True, text=True, timeout=120)
            with open(os.path.join(out_base, "out", "e2e_result.txt")) as f:
                return p.returncode, f.read(), p.stdout

    def assertFails(self, console, card_log=None, why="", **kwargs):
        rc, res, out = self.run_e2e(console, card_log if card_log is not None else log(), **kwargs)
        self.assertEqual(rc, 1, f"{why}: e2e must fail\n{res}")
        self.assertIn("e2e: FAIL", out)
        self.assertRegex(res, r"(?m)^FAIL ", why)
        return res

    def test_too_long_out_dir_stops_before_the_emulator(self):
        """A socket path over the unix limit must stop e2e at once with the reason (QA TASK-6367 N2), not after
        the guest times out with five unrelated FAILs."""
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "x" * 100, "out")
            stub = os.path.join(tmp, "emu_stub.sh")
            with open(stub, "w") as f:
                f.write("#!/bin/sh\ntouch \"$EMU_RUN/../STARTED\"\n")
            os.chmod(stub, 0o700)
            env = dict(os.environ, E2E_EMU=stub, EMU_PORT="9")
            p = subprocess.run([os.path.join(ROOT, "e2e_qemu.sh"), out], env=env, capture_output=True, text=True,
                               timeout=30)
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertIn("too long for a unix socket", p.stderr)
            self.assertFalse(os.path.exists(os.path.join(out, "STARTED")), "the emulator must not start")

    def test_all_steps_pass(self):
        rc, res, out = self.run_e2e(GOOD_CONSOLE, log())
        self.assertEqual(rc, 0, res)
        self.assertNotRegex(res, r"(?m)^FAIL ")
        self.assertIn("e2e: PASS", out)

    def assertStopsBeforeLaunch(self, out):
        env = dict(os.environ, E2E_EMU="/usr/bin/false", EMU_PORT="9")
        p = subprocess.run([os.path.join(ROOT, "e2e_qemu.sh"), out], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertNotIn("e2e: PASS", p.stdout)
        self.assertFalse(os.path.exists(os.path.join(out, "console.txt")))

    def test_unwritable_backend_stops_before_launch(self):
        with short_tmp() as out:
            os.mkdir(os.path.join(out, "backend"))  # unwritable even as root
            self.assertStopsBeforeLaunch(out)

    def test_unwritable_report_cannot_reuse_a_pass(self):
        with short_tmp() as out:
            report = os.path.join(out, "e2e_result.txt")
            with open(report, "w") as f:
                f.write("PASS previous run\n" * 16 + "e2e: PASS\n")
            os.chmod(report, 0o400)
            if os.access(report, os.W_OK):  # root can overwrite a read-only file
                os.rename(report, report + ".old")
                os.mkdir(report)
            self.assertStopsBeforeLaunch(out)

    def test_emulator_failure_after_successful_demo(self):
        res = self.assertFails(GOOD_CONSOLE, stub_source=STUB + "sys.exit(42)\n")
        self.assertIn("FAIL emulator exited with status 42", res)

    def test_backend_failure_overrides_passing_checks(self):
        res = self.assertFails(GOOD_CONSOLE.replace("EMU: BT_OK", "EMU: BT_FAIL rc=1"))
        self.assertIn("FAIL backend_test.py", res)

    def test_pio_cannot_be_skipped(self):
        res = self.assertFails(GOOD_CONSOLE.replace("BT pio PASS", "BT pio N/A"))
        self.assertIn("FAIL backend_test pio", res)

    def test_rtl_witness_identity_and_completion(self):
        for top, console, device in (("chili", CHILI, "0xcc001397"), ("eerie", EERIE, "0x4d321397")):
            kw = dict(args=("--backend", top), stub_source=RTL_STUB)
            trace = witness(device)
            rc, res, _ = self.run_e2e(console, trace, **kw)
            self.assertEqual(rc, 0, res)
            for why, broken in (("wrong ID", trace.replace(device, "0xdeadbeef")),
                                ("truncated", trace.rsplit("\n", 2)[0]),
                                ("RTL errors", witness(device, errors=1))):
                with self.subTest(top=top, why=why):
                    self.assertIn("FAIL witness", self.assertFails(console, broken, why, **kw))

    def test_eerie_bar2_na_must_be_unambiguous(self):
        for suffix, expected in ((" (the core has no BAR2)", 0), (" rc=1", 1)):
            with self.subTest(suffix=suffix):
                console = EERIE.replace("EPLT_B2 NA", "EPLT_B2 NA" + suffix)
                rc, res, _ = self.run_e2e(console, witness("0x4d321397"), args=("--backend", "eerie"),
                                          stub_source=RTL_STUB)
                self.assertEqual(rc, expected, res)

    def test_partial_rtl_success_markers_fail(self):
        for top, console, device, marker in (
            ("eerie", EERIE, "0x4d321397", "EPLT_B0 rc=0"),
            ("chili", CHILI, "0xcc001397", "LP_SCRATCH rc=0"),
            ("chili", CHILI, "0xcc001397", "TEST doorbell: PASS"),
        ):
            with self.subTest(marker=marker):
                self.assertFails(console.replace(marker, marker + "_INVALID"), witness(device),
                                 args=("--backend", top), stub_source=RTL_STUB)

    def test_conflicting_rtl_results_fail(self):
        for top, console, device, failure in (
            ("eerie", EERIE, "0x4d321397", "EMU: EPLT_B2 rc=1"),
            ("chili", CHILI, "0xcc001397", "EMU: EPLT_B0 rc=1"),
            ("chili", CHILI, "0xcc001397", "EMU: LP_SCRATCH rc=1"),
            ("chili", CHILI, "0xcc001397", "EMU: LP_DMA_TEST rc=124"),
            ("chili", CHILI, "0xcc001397", "TEST doorbell: FAIL"),
        ):
            with self.subTest(failure=failure):
                self.assertFails(failure + "\n" + console, witness(device), args=("--backend", top), stub_source=RTL_STUB)

    def test_rtl_requires_one_complete_result(self):
        for result in ("PASS, 0 errors_INVALID", "FAIL, 1 errors\\n===> rtl_sim {top}: PASS, 0 errors"):
            with self.subTest(result=result):
                stub = RTL_STUB.replace("PASS, 0 errors", result)
                res = self.assertFails(EERIE, witness("0x4d321397"), args=("--backend", "eerie"), stub_source=stub)
                self.assertIn("FAIL rtl_sim eerie", res)

    def test_failed_rule_overrides_clean_checker_summary(self):
        stub = RTL_STUB.replace("Checker:", "===>   TL.CPL-ALL CHECK 10 1 no completion\\nChecker:")
        res = self.assertFails(EERIE, witness("0x4d321397"), args=("--backend", "eerie"), stub_source=stub)
        self.assertIn("FAIL spec checker:", res)
        self.assertIn("TL.CPL-ALL", res)

    def test_rtl_errors_preserve_checker_diagnostics(self):
        stub = RTL_STUB.replace("0 violations", "1 violations").replace("PASS, 0 errors", "FAIL, 1 errors")
        res = self.assertFails(EERIE, witness("0x4d321397", errors=1), args=("--backend", "eerie"), stub_source=stub)
        self.assertIn("FAIL witness", res)
        self.assertIn("FAIL spec checker: Checker: 5 rules, 1 violations", res)

    def test_eerie_must_match_the_launched_core_even_if_guest_agrees(self):
        res = self.assertFails(EERIE.replace("4d32", "4753"), witness("0x47531397"),
                               args=("--backend", "eerie"), stub_source=RTL_STUB)
        self.assertIn("FAIL witness", res)

    def test_chili_demo_requires_bar2_even_if_other_checks_pass(self):
        absent = CHILI.replace("BAR2 4096", "BAR2 0")
        for console in (absent, absent.replace("burst PASS 0 mismatches", "burst N/A no BAR2")):
            with self.subTest(skipped="burst N/A" in console):
                res = self.assertFails(console, witness("0xcc001397"), args=("--backend", "chili"), stub_source=RTL_STUB)
                self.assertIn("FAIL backend_test cfg", res)

    def test_chili_bar2_size_must_match_the_rtl(self):
        for size in (0, 8192):
            with self.subTest(bar2=size):
                res = self.assertFails(CHILI, witness("0xcc001397", bar2=size),
                                       args=("--backend", "chili"), stub_source=RTL_STUB)
                self.assertIn("FAIL backend_test cfg", res)

    def test_chili_requires_command_results(self):
        for command in ("EPLT_C", "LP_INFO"):
            marker = f"EMU: {command} rc=0"
            failure = f"EMU: {command} rc=1"
            for result in ("", failure, marker + "_INVALID", marker + "\n" + failure):
                with self.subTest(command=command, result=result):
                    res = self.assertFails(CHILI.replace(marker, result), witness("0xcc001397"),
                                           args=("--backend", "chili"), stub_source=RTL_STUB)
                    self.assertIn(f"FAIL {command}", res)

    def test_rejected_dma_read_is_not_a_transfer(self):
        trace = witness("0xcc001397").replace('"op": "dma_rd"', '"op": "dma_rd", "ur": 1')
        res = self.assertFails(CHILI, trace, args=("--backend", "chili"), stub_source=RTL_STUB)
        self.assertIn("FAIL witness: the RTL's DMA", res)

    def test_chili_dma_timeout_overrides_clean_rows(self):
        console = CHILI.replace("LP_DMA_TEST rc=0", "LP_DMA_TEST rc=124")
        res = self.assertFails(console, witness("0xcc001397"), args=("--backend", "chili"), stub_source=RTL_STUB)
        self.assertIn("FAIL litepcie_util dma_test", res)

    def test_chili_dma_rejects_conflicting_fields(self):
        for field in ("rc=124", "errors=5", "checked_rows=0", "msi=0"):
            with self.subTest(field=field):
                console = CHILI.replace("LP_DMA_TEST rc=0", f"LP_DMA_TEST {field} rc=0")
                self.assertFails(console, witness("0xcc001397"), args=("--backend", "chili"), stub_source=RTL_STUB)

    def test_chili_stages_require_successful_completion(self):
        for stage in ("PIO", "MSI"):
            marker = f"EMU: CHILI_{stage}_OK"
            fail = f"EMU: CHILI_{stage}_FAIL rc=1"
            for replacement in ("", fail, marker + "\n" + fail):
                with self.subTest(stage=stage, result=replacement):
                    res = self.assertFails(CHILI.replace(marker, replacement), witness("0xcc001397"),
                                           args=("--backend", "chili"), stub_source=RTL_STUB)
                    self.assertIn(f"FAIL CHILI_{stage}", res)

    def test_bus_error_echo_is_not_a_pass(self):
        res = self.assertFails(BUS_ERROR_CONSOLE, log(led_values=(), intx=False), "QA G4 console")
        for step in ("FAIL LED chaser", "FAIL blink.py", "FAIL click BTN2 -> INTx: guest not ready",
                     "FAIL lspci output in the guest shows the card"):
            self.assertIn(step, res)
        self.assertNotIn("PASS LED chaser", res)
        self.assertNotIn("PASS click BTN2", res)

    def test_guest_events_cannot_replace_gui_clicks(self):
        for button, mode in ((2, "INTx"), (3, "poll")):
            with self.subTest(button=button, failure="send"):
                res = self.assertFails(GOOD_CONSOLE, failed_button=button)
                self.assertIn(f"FAIL click BTN{button} -> {mode}: GUI send failed", res)
                self.assertNotIn(f"PASS click BTN{button}", res)
            with self.subTest(button=button, failure="not ready"):
                self.assertFails(GOOD_CONSOLE.replace(f"waiting for a button ({mode}", "not ready"))

    def test_partial_button_mode_is_not_ready(self):
        for button, mode in ((2, "INTx"), (3, "poll")):
            with self.subTest(mode=mode):
                ready = f"waiting for a button ({mode}"
                console = GOOD_CONSOLE.replace(ready, ready + "_INVALID")
                res = self.assertFails(console)
                self.assertIn(f"FAIL click BTN{button} -> {mode}: guest not ready", res)

    def test_any_missing_step_fails(self):
        for line in ("EMU: LSPCI_END", "EMU: HOST_LOOPBACK_BLOCKED", "EMU: LED_CHASER_OK", "EMU: BLINK_OK", "EMU: BUTTON_IRQ_OK",
                     "EMU: BUTTON_POLL_OK", "EMU: BT_OK", "EMU: BT pio ", "EMU: DEMO_END",
                     "01:00.0 Unassigned class", "EVENT BTN2 pressed", "EVENT BTN3 pressed"):
            with self.subTest(missing=line):
                console = "".join(l + "\n" for l in GOOD_CONSOLE.splitlines() if not l.startswith(line))
                self.assertFails(console, why=f"without '{line}'")

    def test_guest_reaching_the_host_fails(self):
        """M1: a guest that can open the host's 127.0.0.1 through 10.0.2.2 is a FAIL by default."""
        res = self.assertFails(GOOD_CONSOLE.replace("EMU: HOST_LOOPBACK_BLOCKED 10.0.2.2:9 (curl exit 7)",
                                                    "EMU: HOST_LOOPBACK_OPEN 10.0.2.2:9"), why="open host loopback")
        self.assertIn("FAIL the guest reached the host's 127.0.0.1", res)

    def test_getty_prompt_in_front_of_lspci_is_a_pass(self):
        """A slow guest's getty prints "emu-guest login: " in the middle of the demo output (seen under TCG)."""
        console = GOOD_CONSOLE.replace("01:00.0 Unassigned", "\nDebian GNU/Linux 13 emu-guest ttyS0\n\nemu-guest login: 01:00.0 Unassigned")
        # A long serial tail exposes a reader that closes the pipe after the first match.
        rc, res, _ = self.run_e2e(console + "kernel output\n" * 20000, log())
        self.assertEqual(rc, 0, res)
        self.assertIn("PASS lspci output in the guest shows the card", res)
        self.assertFails(GOOD_CONSOLE.replace("01:00.0 Unassigned", "+ echo 01:00.0 Unassigned"), why="echoed lspci line")

    def test_indented_marker_is_not_a_pass(self):
        self.assertFails(GOOD_CONSOLE.replace("EMU: BLINK_OK", "  echo EMU: BLINK_OK"), why="marker not at line start")

    def test_partial_marker_is_not_a_pass(self):
        self.assertFails(GOOD_CONSOLE.replace("BLINK_OK", "BLINK_OK_INVALID"))

    def test_log_checks_fail(self):
        self.assertFails(GOOD_CONSOLE, log(led_values=(1, 0) * 6), "no 0xFF pattern in the log")
        self.assertFails(GOOD_CONSOLE, log(intx=False), "no INTx in the log")
        self.assertFails(GOOD_CONSOLE, "", "empty log")

    def test_led_label_at_scratch_is_not_a_blink(self):
        self.assertFails(GOOD_CONSOLE, log().replace('"0x100"', '"0x130"'), "SCRATCH writes")

    def test_previous_run_cannot_supply_a_missing_log(self):
        rc, res, _ = self.run_e2e(GOOD_CONSOLE, None, previous_log=log())
        self.assertEqual(rc, 1, res)
        self.assertIn("e2e: FAIL", res)

    def test_ambiguous_card_logs_fail(self):
        extra = 'shutil.copy(os.path.join(d, "card.jsonl"), os.path.join(os.environ["EMU_LOG"], "card-two.jsonl"))\n'
        self.assertFails(GOOD_CONSOLE, stub_source=STUB + extra)

    def test_log_must_match_the_selected_backend(self):
        rtl = log(backend="rtl")  # emu.sh passes card_io to card.py as rtl
        self.assertFails(GOOD_CONSOLE, rtl, "model requested")
        rc, res, _ = self.run_e2e(GOOD_CONSOLE, rtl, args=("--backend", "card_io"))
        self.assertEqual(rc, 0, res)

    def test_cfg_must_identify_the_selected_device(self):
        for backend, console, device, trace, stub in (
            ("model", GOOD_CONSOLE, "cc00:cc00", log(), STUB),
            ("chili", CHILI, "1397:cc00", witness("0xcc001397"), RTL_STUB),
        ):
            with self.subTest(backend=backend):
                wrong = console.replace(f"BT cfg PASS {device}", "BT cfg PASS 1397:4d32")
                res = self.assertFails(wrong, trace, args=("--backend", backend), stub_source=stub)
                self.assertIn("FAIL backend_test cfg", res)

    def test_log_must_match_the_selected_board_and_level(self):
        self.assertFails(GOOD_CONSOLE, args=("--profile", "m2"), why="PCIe trace for M.2")
        self.assertFails(GOOD_CONSOLE, args=("--level", "led_only"), why="wrong level")
        m2 = log().replace('"v": "pcie"', '"v": "m2"')
        args = ("--profile", "m2", "--variant", "eerie")
        self.assertFails(GOOD_CONSOLE, m2, "wrong variant ID", args=args)
        rc, res, _ = self.run_e2e(GOOD_CONSOLE.replace("cc00:cc00", "1397:4d32"), m2, args=args)
        self.assertEqual(rc, 0, res)

    def test_blink_sequence_in_the_log(self):
        """The log must hold blink.py's exact writes (1,0 x5, then 0) 0.1 s apart — not just 'some LED writes'."""
        for why, values, dt in (("on/off swapped", (0, 1) * 5 + (0,) + CHASER, 0.1),
                                ("one blink short", (1, 0) * 4 + (0,) + CHASER, 0.1),
                                ("no final off", (1, 0) * 5 + CHASER[:-1], 0.1),
                                ("too fast (5 ms edges)", BLINK + CHASER, 0.005),
                                ("too slow (1 s edges)", BLINK + CHASER, 1.0)):
            with self.subTest(why):
                res = self.assertFails(GOOD_CONSOLE, log(led_values=values, dt=dt), why)
                self.assertRegex(res, r"(?m)^FAIL log: blink.py sequence")
        rc, res, _ = self.run_e2e(GOOD_CONSOLE, log())
        self.assertRegex(res, r"(?m)^PASS log: blink.py sequence 1,0 x5 \+ 0 at 5 Hz \(1.000 s")


if __name__ == "__main__":
    unittest.main()
