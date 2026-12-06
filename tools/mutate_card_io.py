#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Does the log comparison bite? (ADR-EMU-0002 S1.4) Each mutant changes one behaviour of the generated card_io.sv;
the scripted session on that RTL must then give a log that differs from the model's. A mutant whose log is still
equal means the session or log_diff.py misses that behaviour.

  python3 tools/mutate_card_io.py [--session tests/sessions/s1.jsonl] [--keep DIR]
Exit 0 = every mutant killed. Needs Verilator (rtl/card_io/Makefile)."""
import argparse, os, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, HERE)
import log_diff  # noqa: E402
import run_session  # noqa: E402

MUTANTS = [
    ("BTN_EVENT is RW instead of W1C",
     "(wr && s_BTN_EVENT) ? (r_BTN_EVENT & ~(wdata & bem & F_BTN_EVENT)) : r_BTN_EVENT",
     "(wr && s_BTN_EVENT) ? (((r_BTN_EVENT & ~bem) | (wdata & bem)) & F_BTN_EVENT) : r_BTN_EVENT"),
    ("MSI for every pending bit, not only the new ones",
     "wire [31:0] irq_new = irq_status & ~old_irq;",
     "wire [31:0] irq_new = irq_status;"),
    ("CNT_WRITE does not count writes to read-only registers",
     "cnt_write <= cnt_write + {31'h0, wr};",
     "cnt_write <= cnt_write + {31'h0, wr && !(s_BTN_STATE || s_IRQ_STATUS || s_CNT_WRITE)};"),
    ("byte enables ignored (sub-word writes write the whole word)",
     "wire [31:0] bem = {{8{be[3]}}, {8{be[2]}}, {8{be[1]}}, {8{be[0]}}};",
     "wire [31:0] bem = 32'hFFFFFFFF;"),
]


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("--session", default=os.path.join(ROOT, "tests", "sessions", "s1.jsonl"))
    a.add_argument("--keep", help="keep the work directory here")
    x = a.parse_args(argv)
    work = x.keep or tempfile.mkdtemp(prefix="mut-cio-", dir=os.environ.get("TMPDIR"))
    os.makedirs(work, exist_ok=True)
    ref = run_session.run("model", "pcie", "target", x.session, os.path.join(work, "model"))
    killed = 0
    src = os.path.join(ROOT, "rtl", "card_io")
    for i, (name, old, new) in enumerate(MUTANTS, 1):
        d = os.path.join(work, f"m{i}")
        shutil.copytree(src, d, ignore=shutil.ignore_patterns("obj_*"), dirs_exist_ok=True)
        sv = os.path.join(d, "card_io.sv")
        with open(sv, encoding="utf-8") as f:
            text = f.read()
        if text.count(old) != 1:
            print(f"mutant {i}: NOT APPLIED (pattern not found once)  {name}")
            continue
        with open(sv, "w", encoding="utf-8") as f:
            f.write(text.replace(old, new))
        r = subprocess.run(["make", "-C", d, "obj_target/rtl_sim"], capture_output=True, text=True)
        if r.returncode:
            print(f"mutant {i}: BUILD FAILED  {name}\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
            continue
        os.environ["RTL_SIM_DIR"] = d
        try:
            got = run_session.run("rtl", "pcie", "target", x.session, os.path.join(d, "session"))
        finally:
            del os.environ["RTL_SIM_DIR"]
        diff = log_diff.diff(ref, got)
        irq_same = read(os.path.join(work, "model", "irq.jsonl")) == read(os.path.join(d, "session", "irq.jsonl"))
        n = sum(1 for z in diff if z[:1] in "+-" and z[:3] not in ("---", "+++"))
        ok = bool(diff)
        killed += ok
        print(f"mutant {i}: {'killed' if ok else 'SURVIVED'}  {name:58s} ({n} log lines differ, "
              f"IRQ frames {'equal' if irq_same else 'differ'})")
    print(f"mutation (card_io.sv): {killed}/{len(MUTANTS)} killed  (work dir {work})")
    if not x.keep:
        shutil.rmtree(work, ignore_errors=True)
    return 0 if killed == len(MUTANTS) else 1


if __name__ == "__main__":
    sys.exit(main())
