#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""run_chili.py — the chili RTL backend without QEMU: start rtl_sim --top chili (rtl/chili/run/Vtb), connect as
card_vfu would (cmproto.ClientV2, guest RAM in a bytearray) and run guest/chili_test.py's tests over CMP v2.

  python3 tools/run_chili.py [tests ...] [--out DIR] [--keep]

Writes DIR/rtl_sim.log (the simulator's console, with the spec checker's table), DIR/rtl.jsonl (the RTL witness
log) and DIR/result.json. Exit 0 when every test passed and rtl_sim ended with 0 errors."""
import argparse, json, os, subprocess, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "guest"))
import chili_test  # noqa: E402
import cmproto as cp  # noqa: E402

RUN = os.path.join(ROOT, "rtl", "chili", "run")


def start(out, extra_env=None):
    """rtl_sim in its run directory; returns (process, socket path, started at)."""
    sock = os.path.join(tempfile.mkdtemp(prefix="chili-", dir=os.environ.get("XDG_RUNTIME_DIR")), "rtl.sock")
    env = dict(os.environ, EMU_CMP=sock, EMU_LOG=os.path.join(out, "rtl.jsonl"), **(extra_env or {}))
    t0 = time.monotonic()
    with open(os.path.join(out, "rtl_sim.log"), "w") as log:      # the child keeps its own descriptor
        p = subprocess.Popen([os.path.join(RUN, "Vtb"), "+verilator+rand+reset+2", "+verilator+seed+1"], cwd=RUN,
                             env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    while not os.path.exists(sock):
        if p.poll() is not None:
            raise SystemExit(f"rtl_sim ended ({p.returncode}) before it listened; see {out}/rtl_sim.log")
        time.sleep(0.05)
    return p, sock, t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tests", nargs="*", default=["all"])
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    out = a.out or tempfile.mkdtemp(prefix="run_chili-")
    os.makedirs(out, exist_ok=True)
    names = list(chili_test.TESTS) if a.tests in (["all"], []) else a.tests
    p, sock, t0 = start(out)
    ready = time.monotonic() - t0
    dev = cp.ClientV2(sock)
    print(f"rtl_sim ready in {ready:.1f} s; ID {dev.id:#010x}, BAR0 {dev.bar_size[0]}, BAR2 {dev.bar_size[2]}, "
          f"MSI cap {dev.msi_cap:#x}", flush=True)
    ok, res = chili_test.run(dev, names, out=lambda s: print(s, flush=True))
    st = {n: dev.stats(i) for i, n in enumerate(["rd", "wr", "dma_rd", "dma_wr", "msi", "ur", "dma_rd_bytes",
                                                 "dma_wr_bytes", "sim_ns", "doorbell_markers", "timeouts", "errors"])}
    dev.close()
    p.wait(120)
    tail = open(os.path.join(out, "rtl_sim.log"), errors="replace").read()
    rtl_ok = "rtl_sim chili: PASS" in tail
    res["_rtl_sim"] = {"ready_s": round(ready, 1), "stats": st, "exit": p.returncode, "checker_pass": rtl_ok,
                       "unmapped": dev.unmapped}
    json.dump(res, open(os.path.join(out, "result.json"), "w"), indent=1, sort_keys=True)
    print(f"rtl_sim: {json.dumps(res['_rtl_sim'], sort_keys=True)}")
    for line in tail.splitlines():
        if "rtl_sim chili" in line or "Checker:" in line or "violation" in line.lower() and "0      0" not in line:
            print(line)
    print(f"RUN_CHILI: {'PASS' if ok and rtl_ok else 'FAIL'} (out {out})")
    sys.exit(0 if ok and rtl_ok else 1)


if __name__ == "__main__":
    main()
