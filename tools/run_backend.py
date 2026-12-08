#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""run_backend.py — an RTL backend (chili or eerie) without QEMU: start its rtl_sim (rtl/<top>/run/Vtb), connect as
card_vfu would (cmproto.ClientV2) and run guest/backend_test.py's tests over CMP v2, timed in SIMULATED time.

  python3 tools/run_backend.py --backend chili|eerie [--msi] [--out DIR] [--n 200] [--burst 2000] [--reads 100]

Here the requests reach the RC model back to back (no guest in between), so the numbers are the core's and the
link's, not QEMU's: burst MB/s = bytes / simulated time of the burst, read latency = the RTL witness log's
lat_sim_ns (MRd to CplD). The config space read here is the RTL's own (in QEMU the guest sees card_vfu's).
--msi: eerie's simulation-only build rtl/eerie/run-msi (MSI capability on + the bench's doorbell, BAR0 0x3C);
chili: its firmware's MSI doorbell (BAR0 0xF80). Writes DIR/rtl_sim.log, DIR/rtl.jsonl, DIR/result.json."""
import argparse, json, os, random, re, statistics, subprocess, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "guest"))
import backend_test as bt  # noqa: E402
import cmproto as cp  # noqa: E402

VID_DID = {"chili": 0x1397CC00, "eerie": 0x13974D32}
SIM_NS = 8                                         # ClientV2.stats index of simulated time (run_chili.py's order)
EERIE_DOORBELL = (0x3C, 0x4D534921)                # rtl/eerie/tb_eerie.sv (MSI=1 build only)
CHILI_DOORBELL = 0x0F80


def start(run, out):
    out = os.path.abspath(out)        # Vtb runs with cwd=run: a relative EMU_LOG would land there (QA TASK-6379 N2)
    os.makedirs(out, exist_ok=True)
    sock = os.path.join(tempfile.mkdtemp(prefix="rtl-", dir=os.environ.get("XDG_RUNTIME_DIR")), "rtl.sock")
    env = dict(os.environ, EMU_CMP=sock, EMU_LOG=os.path.join(out, "rtl.jsonl"))
    t0 = time.monotonic()
    with open(os.path.join(out, "rtl_sim.log"), "w") as log:
        p = subprocess.Popen([os.path.join(run, "Vtb"), "+verilator+rand+reset+2", "+verilator+seed+1"], cwd=run,
                             env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    while not os.path.exists(sock):
        if p.poll() is not None:
            raise SystemExit(f"rtl_sim ended ({p.returncode}) before it listened; see {out}/rtl_sim.log")
        time.sleep(0.05)
    return p, sock, t0


def rd64_result(got, want, dt_ns):
    ok = got == want
    if ok:
        note = ""
    elif got == (1 << 64) - 1:
        note = " (all ones: no Completion, the RC's Completion timeout)"
    else:
        note = f" (expected {want:#018x})"
    return {"got": f"{got:#018x}", "sim_us": round(dt_ns / 1e3, 1), "status": "PASS" if ok else "FAIL",
            "detail": f"8-byte read {got:#018x} after {dt_ns / 1e3:.1f} us simulated" + note}


def cap_chain(d):
    ptr, caps = d.cfg_rd(0x34, 1) & 0xFC, []
    while ptr >= 0x40 and len(caps) < 16:
        h = d.cfg_rd(ptr, 2)
        caps.append(f"{h & 0xFF:02x}@{ptr:02x}")
        ptr = (h >> 8) & 0xFC
    return caps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", required=True, choices=sorted(VID_DID))
    ap.add_argument("--msi", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--burst", type=int, default=2000)
    ap.add_argument("--reads", type=int, default=100)
    a = ap.parse_args()
    top = a.backend
    run = os.path.join(ROOT, "rtl", top, "run-msi" if (a.msi and top == "eerie") else "run")
    out = os.path.abspath(a.out or tempfile.mkdtemp(prefix=f"run_{top}-"))
    os.makedirs(out, exist_ok=True)
    prof = bt.PROFILES[top]
    p, sock, t0 = start(run, out)
    ready = time.monotonic() - t0
    d = cp.ClientV2(sock, vid_did=VID_DID[top])
    sim = lambda: d.stats(SIM_NS)
    res = {"backend": top, "msi_build": bool(a.msi and top == "eerie"), "ready_s": round(ready, 2)}

    # cfg: the RTL's own config space
    caps = cap_chain(d)
    has_pcie = any(c.startswith("10@") for c in caps)
    res["cfg"] = {"id": f"{d.id >> 16:04x}:{d.id & 0xFFFF:04x}", "bar0": d.bar_size[0], "bar2": d.bar_size[2],
                  "msi_cap": f"{d.msi_cap:#x}", "caps": caps,
                  "status": "PASS" if has_pcie else "FAIL",
                  "detail": f"capability chain {','.join(caps) or '-'}" + ("" if has_pcie else
                            " — the PCI Express capability is not reachable from the chain")}

    # pio: write + read back pairs
    rng, bad = random.Random(1), 0
    s0, w0 = sim(), time.monotonic()
    for _ in range(a.n):
        off, v = rng.choice(prof["rw"]), rng.getrandbits(32)
        d.wr(0, off, v)
        bad += d.rd(0, off) != v
    s1, w1 = sim(), time.monotonic()
    res["pio"] = {"pairs": a.n, "mismatches": bad, "sim_us_per_pair": round((s1 - s0) / a.n / 1e3, 3),
                  "pairs_per_s_wall": round(a.n / (w1 - w0), 1), "status": "PASS" if bad == 0 else "FAIL",
                  "detail": f"{a.n} pairs, {bad} mismatches, {(s1 - s0) / a.n / 1e3:.3f} us simulated per pair"}

    # burst: posted writes back to back, then the read that flushes them; read-back of every offset
    bar, offs = prof["burst"]
    last = {}
    s0, w0 = sim(), time.monotonic()
    for i in range(a.burst):
        off, v = offs[i % len(offs)], (0x9E3779B9 * (i + 1)) & 0xFFFFFFFF
        d.wr(bar, off, v)
        last[off] = v
    d.rd(bar, offs[0])
    s1, w1 = sim(), time.monotonic()
    bad = sum(d.rd(bar, o) != v for o, v in last.items())
    s2 = sim()
    wr_mbs = 4 * a.burst * 1e3 / max(s1 - s0, 1)
    rd_mbs = 4 * len(last) * 1e3 / max(s2 - s1, 1)
    res["burst"] = {"bar": bar, "writes": a.burst, "mismatches": bad, "sim_write_mb_s": round(wr_mbs, 2),
                    "sim_read_mb_s": round(rd_mbs, 2), "wall_writes_per_s": round(a.burst / (w1 - w0), 1),
                    "status": "PASS" if bad == 0 else "FAIL",
                    "detail": f"BAR{bar}: {a.burst} posted writes {wr_mbs:.2f} MB/s, read-back {rd_mbs:.2f} MB/s "
                              f"(simulated time), {bad} mismatches"}

    # rdlat: single reads; latency from the witness log afterwards
    d.wr(0, prof["rw"][0], 0x5A5A0001)
    bad = sum(d.rd(0, prof["rw"][0]) != 0x5A5A0001 for _ in range(a.reads))
    res["rdlat"] = {"reads": a.reads, "mismatches": bad, "status": "PASS" if bad == 0 else "FAIL"}

    # rd64: one 2-DW memory read
    if prof["pair"] is None:
        res["rd64"] = {"status": "N/A", "detail": "no two adjacent read/write registers"}
    else:
        lo, hi = 0x11223344, 0x55667788
        d.wr(0, prof["pair"], lo)
        d.wr(0, prof["pair"] + 4, hi)
        s0 = sim()
        got = d.rd(0, prof["pair"], 8)
        dt = sim() - s0
        res["rd64"] = rd64_result(got, (hi << 32) | lo, dt)

    # msi
    if top == "chili" or res["msi_build"]:
        d.msi(True)
        d.bus_master(True)                          # an MSI is a memory write: Bus Master Enable, as a driver sets
        seen = d.irq_count()
        if top == "chili":
            d.wr(0, CHILI_DOORBELL, 0x4D530000)
            poll_off = 0x8000 + 0x1808
        else:
            d.wr(0, *EERIE_DOORBELL)
            poll_off = 0x20
        end = time.monotonic() + 60
        while d.irqs <= seen and time.monotonic() < end:
            d.rd(0, poll_off)
            d.poll(0.01)
        got = d.irqs - seen
        res["msi"] = {"msi": got, "status": "PASS" if got == 1 else "FAIL",
                      "detail": f"{got} MSI for 1 doorbell" + (" (simulation-only MSI=1 build)" if top == "eerie" else "")}
    else:
        res["msi"] = {"status": "N/A", "detail": "the core has no MSI capability (MSI_CAP_ON FALSE), as on the board"}

    res["stats"] = {n: d.stats(i) for i, n in enumerate(["rd", "wr", "dma_rd", "dma_wr", "msi", "ur", "dma_rd_bytes",
                                                         "dma_wr_bytes", "sim_ns", "doorbell_markers", "timeouts",
                                                         "errors"])}
    d.close()
    p.wait(120)
    log = open(os.path.join(out, "rtl_sim.log"), errors="replace").read()
    z = [json.loads(r) for r in open(os.path.join(out, "rtl.jsonl")) if r.strip()]
    lat = [x["lat_sim_ns"] for x in z if x.get("op") == "rd" and x.get("size") == 4 and x.get("st") == 0]
    if lat:
        res["rdlat"].update(sim_ns_min=min(lat), sim_ns_med=statistics.median(lat), sim_ns_max=max(lat))
    res["rdlat"]["detail"] = (f"{a.reads} reads, {res['rdlat']['mismatches']} mismatches, MRd->CplD "
                              f"{res['rdlat'].get('sim_ns_min')}/{res['rdlat'].get('sim_ns_med')}/"
                              f"{res['rdlat'].get('sim_ns_max')} ns simulated")
    m = re.search(r"Checker: (\d+) rules, (\d+) violations", log)
    res["checker"] = {"rules": int(m.group(1)) if m else None, "violations": int(m.group(2)) if m else None,
                      "failed_rules": re.findall(r"^===>   ([A-Z][A-Z0-9.-]+) +\S+ +\d+ +[1-9]\d* ", log, re.M),
                      "status": "PASS" if m and m.group(2) == "0" else "FAIL"}
    m = re.search(r"([\d.]+) s wall, ([\d.]+) ms simulated \(([\d.]+) ms/s\), (\d+) MMIO/s", log)
    if m:
        res["speed"] = {"wall_s": float(m.group(1)), "sim_ms": float(m.group(2)), "sim_ms_per_s": float(m.group(3)),
                        "mmio_per_s": int(m.group(4))}
    json.dump(res, open(os.path.join(out, "result.json"), "w"), indent=1, sort_keys=True)
    for t in ("cfg", "pio", "burst", "rdlat", "rd64", "msi", "checker"):
        print(f"RB {t} {res[t]['status']} {res[t].get('detail', '')}{res[t].get('failed_rules', '')}")
    print(f"RB speed {res.get('speed')}")
    ok = all(res[t]["status"] != "FAIL" for t in ("cfg", "pio", "burst", "rdlat", "rd64", "msi", "checker"))
    print(f"RUN_BACKEND {top}{' msi' if res['msi_build'] else ''}: {'PASS' if ok else 'FAIL'} (out {out})")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
