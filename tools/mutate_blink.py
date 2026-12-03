#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Mutation check for tests/test_blink.py: break guest/blink.py on purpose, one way at a time, and show that
the tests catch every break (a test suite that still passes on a broken blinker proves nothing).

Each mutant is a copy of blink.py with one textual change, tested through BLINK_PY=<copy>. Exit code 0 only
if the original passes and every mutant fails ("killed").
  python3 tools/mutate_blink.py [-v]          (also part of `make test`)"""
import os, shutil, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLINK = os.path.join(ROOT, "guest", "blink.py")

# (what breaks, text in blink.py, replacement)
MUTANTS = [
    ("order: off before on", "for v in (LED_ON, LED_OFF):", "for v in (LED_OFF, LED_ON):"),
    ("spacing: full period instead of half", "half = 0.5 / hz", "half = 1.0 / hz"),
    ("spacing: relative sleep (slow writes drift)", "delay = t0 + edge * half - clock()", "delay = half"),
    ("spacing: no sleep at all", "                    sleep(delay)\n", "                    pass\n"),
    ("count: one blink too many", "while count == 0 or n < count:", "while count == 0 or n <= count:"),
    ("count: 0 means none instead of forever", "while count == 0 or n < count:", "while n < count:"),
    ("exit: LED not turned off at the end",
     "    finally:\n        bar.write32(LED_REG, LED_OFF)", "    finally:\n        pass"),
    ("register: wrong offset", "LED_REG = 0x100", "LED_REG = 0x104"),
    ("value: LED on writes 0xFF", "LED_ON, LED_OFF = 1, 0", "LED_ON, LED_OFF = 0xFF, 0"),
    ("read-back: mismatch ignored", "if got & 1 != v:", "if False:"),
    ("read-back: never reads", "    if verify:\n        got", "    if False:\n        got"),
    ("args: hz = 0 accepted", "not (MIN_HZ <= hz <= MAX_HZ)", "not (0 <= hz <= MAX_HZ)"),
    ("args: negative count accepted", "or count < 0:", "or count < -1:"),
    ("cli: Ctrl+C exit code", "return 130", "return 0"),
]


def run_tests(blink_py, verbose):
    env = dict(os.environ, BLINK_PY=blink_py, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, "-m", "unittest", "-q", "tests.test_blink"], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=300)
    if verbose:
        sys.stdout.write(p.stderr[-1500:])
    return p.returncode == 0, p.stderr.strip().splitlines()[-1] if p.stderr.strip() else ""


def main(argv):
    verbose = "-v" in argv
    src = open(BLINK, encoding="utf-8").read()
    ok, last = run_tests(BLINK, verbose)
    print(f"original blink.py: {'PASS' if ok else 'FAIL'} ({last})", flush=True)
    if not ok:
        return 1
    survived = 0
    with tempfile.TemporaryDirectory() as d:
        shutil.copy(os.path.join(ROOT, "guest", "bar.py"), d)
        for i, (what, old, new) in enumerate(MUTANTS, 1):
            if src.count(old) != 1:
                print(f"mutant {i:2}: {what}: text not found once in blink.py — update MUTANTS")
                return 1
            path = os.path.join(d, f"blink_m{i}.py")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src.replace(old, new))
            passed, last = run_tests(path, verbose)
            survived += passed
            print(f"mutant {i:2}: {'SURVIVED' if passed else 'killed  '}  {what:45} ({last})", flush=True)
    print(f"mutation: {len(MUTANTS) - survived}/{len(MUTANTS)} killed" + ("" if not survived else " — FAIL"))
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
