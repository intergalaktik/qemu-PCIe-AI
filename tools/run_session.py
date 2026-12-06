#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Play a scripted session (tests/sessions/*.jsonl) against card.py, the way card_vfu and the GUI would, and keep
the card's log — so the same session can be run on --backend model and --backend rtl and the logs compared with
tests/log_diff.py (ADR-EMU-0002 S1.3). No QEMU: CMP is spoken by cmproto.Client, buttons go through /api/btn.

  python3 tools/run_session.py --backend model|rtl [--profile pcie] [--level target] \\
          [--session tests/sessions/s1.jsonl] --out DIR

Session ops: {"op":"rd","off":"0x100","size":4} {"op":"wr","off":..,"v":..,"size":..} {"op":"btn","i":0,"v":1}
             {"op":"irq_mode","v":"msi|intx|none"} {"op":"reset"}
CMP writes and IRQ_MODE are posted; a button goes over HTTP, a different connection. So that the card handles
them in session order, every btn op is preceded by a CMP read of IO_ID (0x13C) — it is in both logs alike.
Writes DIR/card.jsonl (the card's log), DIR/irq.jsonl (the IRQ frames card_vfu would have received), and for
the RTL backend DIR/rtl.jsonl (rtl_sim's own record of the bus)."""
import argparse, json, os, shutil, subprocess, sys, tempfile, time, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import cmproto  # noqa: E402
import card  # noqa: E402
import card_desc as cd  # noqa: E402

SYNC_OFF = 0x13C


def run(backend, profile, level, session, out, rtl_time="step"):
    os.makedirs(out, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="sess-", dir=os.environ.get("XDG_RUNTIME_DIR"))
    os.chmod(tmp, 0o700)
    rund, logd = os.path.join(tmp, "run"), os.path.join(tmp, "log")
    p = subprocess.Popen([sys.executable, os.path.join(ROOT, "card.py"), "--no-vfu", "--gui", "127.0.0.1:0",
                          "--profile", profile, "--level", level, "--backend", backend, "--rtl-time", rtl_time,
                          "--run", rund, "--log", logd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.time() + 60
        while not os.path.exists(os.path.join(rund, "gui.port")):
            if p.poll() is not None or time.time() > deadline:
                raise RuntimeError("card.py did not start: " + (p.stdout.read() if p.poll() is not None else "timeout"))
            time.sleep(0.05)
        time.sleep(0.05)
        with open(os.path.join(rund, "gui.port")) as f:
            port = int(f.read())
        pc = cd.load(os.path.join(ROOT, card.PROFILES[profile]))["profile"]["pcie"]
        c = cmproto.Client(os.path.join(rund, "cmp.sock"), cd.num(pc["vendor_id"]) << 16 | cd.num(pc["device_id"]))
        irq = []
        with open(session, encoding="utf-8") as f:
            ops = [json.loads(x) for x in f if x.strip()]
        for o in ops:
            k = o["op"]
            if k == "rd":
                c.read(int(o["off"], 0), o.get("size", 4))
            elif k == "wr":
                c.write(int(o["off"], 0), int(o["v"], 0), o.get("size", 4))
            elif k == "irq_mode":
                c.irq_mode(o["v"])
            elif k == "reset":
                c.s.sendall(cmproto.frame(cmproto.RESET, 1))
            elif k == "btn":
                c.read(SYNC_OFF)
                rq = urllib.request.Request(f"http://127.0.0.1:{port}/api/btn", method="POST",
                                            data=json.dumps({"i": o["i"], "v": o["v"]}).encode(),
                                            headers={"Content-Type": "application/json"})
                urllib.request.urlopen(rq, timeout=10).read()
            else:
                raise ValueError(f"unknown session op {k}")
            irq += [{"op": "irq", "adr": z["addr"], "v": z["data"]} for z in c.irq]
            c.irq.clear()
        c.read(SYNC_OFF)                                # everything above is handled
        irq += [{"op": "irq", "adr": z["addr"], "v": z["data"]} for z in c.irq]
        c.close()
        time.sleep(0.2)
    finally:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
        p.stdout.close()
    for name in os.listdir(logd):
        dst = "rtl.jsonl" if name.startswith("rtl-") else "card.jsonl" if name.startswith("card-") else name
        shutil.copy(os.path.join(logd, name), os.path.join(out, dst))
    with open(os.path.join(out, "irq.jsonl"), "w") as f:
        f.write("".join(json.dumps(x) + "\n" for x in irq))
    shutil.rmtree(tmp, ignore_errors=True)
    return os.path.join(out, "card.jsonl")


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("--backend", choices=["model", "rtl"], required=True)
    a.add_argument("--profile", choices=list(card.PROFILES), default="pcie")
    a.add_argument("--level", default="target")
    a.add_argument("--session", default=os.path.join(ROOT, "tests", "sessions", "s1.jsonl"))
    a.add_argument("--rtl-time", choices=["step", "real"], default="step")
    a.add_argument("--out", required=True)
    x = a.parse_args(argv)
    print(run(x.backend, x.profile, x.level, x.session, x.out, x.rtl_time))
    return 0


if __name__ == "__main__":
    sys.exit(main())
