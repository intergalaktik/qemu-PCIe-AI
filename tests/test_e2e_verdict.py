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


def log(led_values=BLINK + CHASER, intx=True, dt=0.1):
    z = [{"t": round(i * dt, 6), "src": "guest", "op": "wr", "bar": 0, "off": "0x100", "size": 4, "v": hex(v),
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
    def run_e2e(self, console, card_log):
        with tempfile.TemporaryDirectory() as tmp, short_tmp() as out_base:
            stub_dir = os.path.join(tmp, "stub")
            os.makedirs(stub_dir)
            with open(os.path.join(stub_dir, "console.txt"), "w") as f:
                f.write(console)
            with open(os.path.join(stub_dir, "card.jsonl"), "w") as f:
                f.write(card_log)
            stub = os.path.join(stub_dir, "emu_stub.py")
            with open(stub, "w") as f:
                f.write(STUB)
            os.chmod(stub, 0o700)
            env = dict(os.environ, E2E_EMU=stub, E2E_STUB_DIR=stub_dir, EMU_PORT="9")   # port 9: clicks fail fast
            env.pop("EMU_NET", None)
            p = subprocess.run([os.path.join(ROOT, "e2e_qemu.sh"), os.path.join(out_base, "out")], env=env,
                               capture_output=True, text=True, timeout=120)
            with open(os.path.join(out_base, "out", "e2e_result.txt")) as f:
                return p.returncode, f.read(), p.stdout

    def assertFails(self, console, card_log=None, why=""):
        rc, res, out = self.run_e2e(console, card_log if card_log is not None else log())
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

    def test_bus_error_echo_is_not_a_pass(self):
        res = self.assertFails(BUS_ERROR_CONSOLE, log(led_values=(), intx=False), "QA G4 console")
        for step in ("FAIL LED chaser", "FAIL blink.py", "FAIL the INTx event did not arrive",
                     "FAIL lspci output in the guest shows the card"):
            self.assertIn(step, res)
        self.assertNotIn("PASS LED chaser", res)
        self.assertNotIn("PASS click BTN2", res)

    def test_any_missing_step_fails(self):
        for line in ("EMU: LSPCI_END", "EMU: HOST_LOOPBACK_BLOCKED", "EMU: LED_CHASER_OK", "EMU: BLINK_OK", "EMU: BUTTON_IRQ_OK",
                     "EMU: BUTTON_POLL_OK", "01:00.0 Unassigned class", "EVENT BTN2 pressed", "EVENT BTN3 pressed"):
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
        rc, res, _ = self.run_e2e(console, log())
        self.assertEqual(rc, 0, res)
        self.assertIn("PASS lspci output in the guest shows the card", res)
        self.assertFails(GOOD_CONSOLE.replace("01:00.0 Unassigned", "+ echo 01:00.0 Unassigned"), why="echoed lspci line")

    def test_indented_marker_is_not_a_pass(self):
        self.assertFails(GOOD_CONSOLE.replace("EMU: BLINK_OK", "  echo EMU: BLINK_OK"), why="marker not at line start")

    def test_log_checks_fail(self):
        self.assertFails(GOOD_CONSOLE, log(led_values=(1, 0) * 6), "no 0xFF pattern in the log")
        self.assertFails(GOOD_CONSOLE, log(intx=False), "no INTx in the log")
        self.assertFails(GOOD_CONSOLE, "", "empty log")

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
