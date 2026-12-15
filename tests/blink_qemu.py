#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Run the selected Blink CLI in a disposable Debian guest. Linux, after make deps."""
import hashlib, json, os, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Profile -> model level, LED vector while on, LED vector while off.
# M.2 LED0 shows link_up while LED1 blinks. The PCIe card blinks LED0.
PROFILES = {"m2": ("led_only", 0b11, 0b01), "pcie": ("target", 0b01, 0b00)}


def card_trace(log_dir):
    [path] = [os.path.join(log_dir, f) for f in os.listdir(log_dir) if f.startswith("card-") and f.endswith(".jsonl")]
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def check_blink_trace(test, log_dir, profile):
    """Check the card's own trace, including the resolved LED pins sampled at each read."""
    level, on, off = PROFILES[profile]
    records = card_trace(log_dir)
    starts = [(r["backend"], r["v"], r["reg"]) for r in records if r["src"] == "card" and r["op"] == "start"]
    test.assertEqual(starts, [("model", profile, level)])
    accesses = [r for r in records if r["src"] == "guest"]
    test.assertEqual(
        [(r["op"], r["bar"], int(r["off"], 16), r["size"], int(r["v"], 16)) for r in accesses],
        [(op, 0, 0x100, 4, value) for value in [1, 0] * 5 + [0] for op in ("wr", "rd")],
    )
    test.assertEqual([r["led"] for r in accesses if r["op"] == "rd"], [on, off] * 5 + [off],
                     "LED output does not match the Blink sequence")
    return accesses[-2]["t"] - accesses[0]["t"]


def check_blink_markers(test, markers, digest, helper):
    source = f"EMU: BLINK_SOURCE {digest} {helper}".encode()
    test.assertTrue(markers[:1] == [source], "missing or mismatched script/helper SHA-256")
    test.assertTrue(markers[1:] == [b"EMU: BLINK_OK"], "expected exactly one successful Blink run")


class BlinkGuest(unittest.TestCase):
    def test_blink_in_qemu(self):
        profile = os.environ.get("EMU_BLINK_PROFILE", "m2")
        self.assertIn(profile, PROFILES, "PROFILE must be m2 or pcie")
        level, on, off = PROFILES[profile]
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(os.environ.get("EMU_BLINK_SCRIPT", ROOT / "guest/blink.py"))
            self.assertTrue(script.is_file(), f"Blink script is not a regular file: {script}")
            data = script.read_bytes()
            self.assertTrue(data.strip(), f"Empty Blink script: {script}")
            # Freeze the selected bytes for this boot. The host never imports the candidate.
            candidate = Path(tmp) / "blink.py"
            candidate.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            helper = hashlib.sha256((ROOT / "guest/bar.py").read_bytes()).hexdigest()
            print(f"{profile}/{level} Blink SHA-256 {digest}", flush=True)
            log = os.path.join(tmp, "log")
            env = dict(os.environ, EMU_RUN=os.path.join(tmp, "run"), EMU_LOG=log, EMU_NET="none",
                       EMU_BLINK_SCRIPT=str(candidate))
            # GNU timeout signals the process group, including QEMU, on a stalled boot.
            command = ["timeout", "-k", "10", "900", "./emu.sh", "--blink-only",
                       "--profile", profile, "--level", level, "--gui", "127.0.0.1:0"]
            with subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE) as guest:
                # Stream the serial console without retaining boot output or unbounded lines.
                markers = []
                start = True
                for chunk in iter(lambda: guest.stdout.readline(4096), b""):
                    # Keep one extra marker to detect duplicate results.
                    if start and chunk.startswith(b"EMU: BLINK_") and len(markers) < 3:
                        markers.append(chunk.rstrip(b"\r\n"))
                    start = chunk.endswith(b"\n")
                self.assertEqual(guest.wait(), 0, "emulator failed or timed out")
            check_blink_markers(self, markers, digest, helper)
            span = check_blink_trace(self, log, profile)
            self.assertTrue(0.9 <= span <= 3.0, f"unexpected first-to-last write span: {span:.3f} s")
            print(f"{profile}/{level}: five cycles ({on:#04x} to {off:#04x}), 11 verified writes in {span:.3f} s")


if __name__ == "__main__":
    unittest.main(verbosity=2)
