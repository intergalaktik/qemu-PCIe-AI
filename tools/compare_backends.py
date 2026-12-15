#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""compare_backends.py — one table, backend x test, from e2e_qemu.sh output directories and tools/run_backend.py
result directories. Repeatable: the same inputs give the same MD and JSON.

  python3 tools/compare_backends.py --e2e OUT_model OUT_card_io OUT_chili OUT_eerie \\
          [--rb RB_chili RB_eerie RB_eerie_msi] [--md table.md] [--json table.json]

Inputs it reads (nothing is re-run):
  e2e OUT_DIR    backend (the name e2e_qemu.sh wrote), e2e_result.txt (PASS / FAIL / N/A lines), console.txt,
                 log/<top>-*.rtl_sim.log (the RC model's counters and the spec checker's table), log/card-*.jsonl
  run_backend    result.json (simulated-time numbers: no guest between the requests)
Cells: PASS / FAIL / N/A (the card does not have the feature) / "—" (not run for that backend), with the number
that matters. Rows that are the same test for every backend come from guest/backend_test.py."""
import argparse, glob, json, os, re, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ORDER = ["model", "card_io", "chili", "eerie", "eerie+MSI(sim)"]

# row key -> (title, regex over e2e_result.txt lines; a row takes the worst of its lines: FAIL > PASS > N/A)
E2E_ROWS = [
    ("boot", "guest boots, lspci finished", r"guest (?:booted and lspci finished|did not reach lspci)"),
    ("lspci", "lspci shows the card (IDs from the backend)", r"lspci (?:in the guest shows|output in the guest shows)"),
    ("bt_cfg", "cfg: IDs, BARs, capability chain (guest view)", r"backend_test cfg"),
    ("eplt_b0", "ep-link-test -b 0 (BAR0, lab options)", r"ep-link-test -b 0"),
    ("eplt_b2", "ep-link-test -b 2 (BAR2 Burst PIO)", r"ep-link-test -b 2"),
    ("bt_pio", "PIO: 4-byte write + read back", r"backend_test pio"),
    ("bt_burst", "burst: posted writes, then read back", r"backend_test burst"),
    ("bt_rdlat", "read latency (single 4-byte reads)", r"backend_test rdlat"),
    ("bt_rd64", "8-byte read (2-DW MRd)", r"backend_test rd64"),
    ("led", "LED / blink block", r"blink\.py\b|LED chaser|LED writes"),
    ("irq", "interrupt in the guest", r"(?:click BTN2 -> INTx|MSI in the guest during dma_test|interrupt:|MSI capability visible|the INTx event)"),
    ("dma", "DMA (bus master) in the guest", r"(?:litepcie_util dma_test|DMA:)"),
    ("checker", "BFM spec checker (rules / violations)", r"spec checker:"),
]
NOT_RUN = {
    ("model", "eplt_b0"): "N/A the lab's ep-link-test writes every DWORD of BAR0; the card_io map has control registers there",
    ("card_io", "eplt_b0"): "N/A same as model",
    ("model", "eplt_b2"): "N/A no BAR2", ("card_io", "eplt_b2"): "N/A no BAR2",
    ("model", "dma"): "N/A no bus master", ("card_io", "dma"): "N/A no bus master",
    ("model", "checker"): "N/A no PCIe link simulated", ("card_io", "checker"): "N/A no PCIe link simulated",
    ("chili", "led"): "N/A no LED register in the core's BARs", ("eerie", "led"): "N/A no LED register in the core's BARs",
}


RANK = {"": 0, "N/A": 1, "PASS": 2, "FAIL": 3}


def read(p, default=""):
    try:
        return open(p, encoding="utf-8", errors="replace").read()
    except OSError:
        return default


def e2e_cells(out):
    report = os.path.join(out, "e2e_result.txt")
    res = read(report).splitlines()
    be = read(os.path.join(out, "backend")).strip()
    if not be:
        # make compare names each directory before the runner can write its label.
        name = os.path.basename(os.path.normpath(out))
        return name if name in ORDER else "?", {"e2e": {"status": "FAIL", "detail": "missing backend label"}}
    cells = {}
    for key, _, rx in E2E_ROWS:
        for line in res:
            m = re.match(r"^(PASS|FAIL|N/A) (.*)$", line)
            if m and re.search(rx, m.group(2)) and RANK[m.group(1)] > RANK[cells.get(key, {}).get("status", "")]:
                cells[key] = {"status": m.group(1), "detail": re.sub(r"^backend_test [a-z0-9]+: ", "", m.group(2))}
        if key not in cells and (be, key) in NOT_RUN:
            st, det = NOT_RUN[(be, key)].split(" ", 1)
            cells[key] = {"status": st, "detail": det}
    # the verdict is e2e_qemu.sh's own (its last line, in e2e_result.txt or in the OUT.out next to the dir); without
    # it the run did not finish, so FAIL — never PASS from a short list of lines (QA TASK-6379 N3)
    found = [line for line in res if line.startswith("e2e:")]
    if not found:
        # A manual rerun rewrites the report but can leave a previous .out behind.
        capture = os.path.normpath(out) + ".out"
        try:
            if os.stat(capture).st_mtime_ns > os.stat(report).st_mtime_ns:
                found = re.findall(r"^e2e:.*$", read(capture), re.M)
        except OSError:
            pass  # No evidence that the capture is newer.
    verdict = None
    if len(found) == 1:
        match = re.fullmatch(r"e2e: (PASS|FAIL)(?: — .+)?", found[0])
        verdict = match.group(1) if match else None
    n = {s: sum(1 for x in res if x.startswith(s + " ")) for s in ("PASS", "FAIL", "N/A")}
    status = "FAIL" if (verdict != "PASS" or n["FAIL"] or not n["PASS"]) else "PASS"
    cells["e2e"] = {"status": status, "detail": f"{n['PASS']} PASS / {n['FAIL']} FAIL / {n['N/A']} N/A"
                                                + (f" (script verdict {verdict})" if verdict
                                                   else " (no script verdict: the run did not finish)")}
    # simulation speed in QEMU: the RC program's last counters (chili, eerie)
    top = be if be in ("chili", "eerie") else None
    if top:
        logs = sorted(glob.glob(os.path.join(out, "log", f"{top}-*.rtl_sim.log")))
        log = read(logs[-1]) if logs else ""
        m = re.search(r"([\d.]+) s wall, ([\d.]+) ms simulated \(([\d.]+) ms/s\), (\d+) MMIO/s", log)
        if m:
            cells["speed_e2e"] = {"status": "", "detail": f"{float(m.group(3)):.3f} ms simulated per s, {m.group(4)} MMIO/s "
                                                          f"({float(m.group(2)):.1f} ms in {float(m.group(1)):.0f} s)"}
        rules = re.findall(r"^===>   ([A-Z][A-Z0-9.-]+) +\S+ +\d+ +([1-9]\d*) ", log, re.M)
        if rules:
            if cells["e2e"]["status"] == "PASS":
                cells["e2e"] = {"status": "FAIL", "detail": "failed RTL rule contradicts script verdict"}
            # A damaged witness can leave the E2E report without a checker summary.
            checker = cells.setdefault("checker", {"detail": "missing checker summary"})
            checker["status"] = "FAIL"
            checker["detail"] += " — " + ", ".join(f"{r} {n}" for r, n in rules)
    bt = re.findall(r"^EMU: BT_JSON (.*)$", read(os.path.join(out, "console.txt")).replace("\r", ""), re.M)
    if bt:
        try:
            j = json.loads(bt[-1])
            cells["wall"] = {"status": "", "detail": f"PIO {j['pio'].get('pairs_per_s', '—')} pairs/s, read "
                                                     f"{j['rdlat'].get('lat_us_med', '—')} us median (guest wall clock, TCG)"}
        except (ValueError, KeyError):
            pass
    return be, cells


def rb_cells(d):
    try:
        r = json.load(open(os.path.join(d, "result.json")))
    except (OSError, ValueError) as e:      # run_backend.py did not finish: a FAIL cell, not a crash (QA TASK-6379 N2)
        name = os.path.basename(os.path.normpath(d)).removeprefix("rb_")
        name = "eerie+MSI(sim)" if name == "eerie_msi" else name
        return name, {"rb_cfg": {"status": "FAIL", "detail": f"run_backend.py left no result.json in {d} ({e.__class__.__name__})"}}
    name = r["backend"] + ("+MSI(sim)" if r.get("msi_build") else "")
    c = {}
    c["rb_cfg"] = {"status": r["cfg"]["status"], "detail": f"{r['cfg']['id']} BAR0 {r['cfg']['bar0']} BAR2 "
                                                            f"{r['cfg']['bar2']}; {r['cfg']['detail']}"}
    b = r["burst"]
    c["sim_wr"] = {"status": b["status"], "detail": f"{b['sim_write_mb_s']} MB/s (BAR{b['bar']}, {b['writes']} x 4 B posted)"}
    c["sim_rd"] = {"status": b["status"], "detail": f"{b['sim_read_mb_s']} MB/s (single 4-byte reads, back to back)"}
    lt = r["rdlat"]
    c["sim_lat"] = {"status": lt["status"], "detail": f"{lt.get('sim_ns_min')} / {lt.get('sim_ns_med')} / {lt.get('sim_ns_max')} ns"}
    c["sim_pio"] = {"status": r["pio"]["status"], "detail": f"{r['pio']['sim_us_per_pair']} us per write+read pair"}
    c["rb_rd64"] = {"status": r["rd64"]["status"], "detail": r["rd64"].get("detail", "")}
    c["rb_msi"] = {"status": r["msi"]["status"], "detail": r["msi"].get("detail", "")}
    ch = r["checker"]
    c["rb_checker"] = {"status": "FAIL" if ch["failed_rules"] else ch["status"],
                       "detail": f"{ch['rules']} rules, {ch['violations']} violations"
                                 + (f" ({', '.join(ch['failed_rules'])})" if ch["failed_rules"] else "")}
    if r.get("speed"):
        s = r["speed"]
        c["rb_speed"] = {"status": "", "detail": f"{s['sim_ms_per_s']} ms simulated per s, {s['mmio_per_s']} MMIO/s"}
    return name, c


RB_ROWS = [
    ("rb_cfg", "RTL config space (read by the RC, not card_vfu)"),
    ("sim_pio", "PIO write+read pair, simulated time"),
    ("sim_wr", "posted 4-byte writes, MB/s simulated"),
    ("sim_rd", "4-byte reads, MB/s simulated"),
    ("sim_lat", "MRd -> CplD, ns simulated (min / median / max)"),
    ("rb_rd64", "8-byte read over CMP"),
    ("rb_msi", "MSI from the core (doorbell)"),
    ("rb_checker", "spec checker, back-to-back run"),
    ("rb_speed", "simulated time per wall second (no guest)"),
]


def log_diff(a, b):
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "log_diff.py"), "--collapse-poll", a, b],
                       capture_output=True, text=True)
    return p.stdout.strip().splitlines()[-1] if p.stdout.strip() else f"log_diff exit {p.returncode}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--e2e", nargs="*", default=[])
    ap.add_argument("--rb", nargs="*", default=[])
    ap.add_argument("--md")
    ap.add_argument("--json")
    a = ap.parse_args()
    table, src = {}, {}
    for d in a.e2e:
        be, c = e2e_cells(os.path.abspath(d))
        table.setdefault(be, {}).update(c)
        src.setdefault(be, []).append(os.path.abspath(d))
    for d in a.rb:
        be, c = rb_cells(os.path.abspath(d))
        table.setdefault(be, {}).update(c)
        src.setdefault(be, []).append(os.path.abspath(d))
    cols = [b for b in ORDER if b in table] + sorted(b for b in table if b not in ORDER)
    rows = [(k, t) for k, t, _ in E2E_ROWS] + [("e2e", "e2e verdict (QEMU, TCG)"), ("wall", "guest wall clock"),
                                               ("speed_e2e", "simulated time per wall second (in QEMU)")] + RB_ROWS
    # model <-> card_io: the same register map, so the guest's access logs must be the same
    diffs = {}
    logs = {b: sorted(glob.glob(os.path.join(s, "log", "card-*.jsonl"))) for b in ("model", "card_io")
            for s in src.get(b, [])[:1]}
    if logs.get("model") and logs.get("card_io"):
        diffs["model <-> card_io (e2e, card.py logs, --collapse-poll)"] = log_diff(logs["model"][-1], logs["card_io"][-1])
    out = {"columns": cols, "rows": [{"key": k, "title": t} for k, t in rows], "cells": table, "sources": src,
           "log_diff": diffs}
    md = ["| test | " + " | ".join(cols) + " |", "|---|" + "---|" * len(cols)]
    for k, t in rows:
        if not any(k in table[c] for c in cols):
            continue
        cells = []
        for c in cols:
            x = table[c].get(k)
            cells.append("—" if x is None else (f"**{x['status']}** " if x["status"] else "") + x["detail"].replace("|", "/"))
        md.append(f"| {t} | " + " | ".join(cells) + " |")
    if diffs:
        md += ["", "log_diff:"] + [f"- {k}: {v}" for k, v in diffs.items()]
    md += ["", "Sources:"] + [f"- {b}: {', '.join(s)}" for b, s in src.items()]
    text = "\n".join(md) + "\n"
    if a.md:
        open(a.md, "w").write(text)
    if a.json:
        json.dump(out, open(a.json, "w"), indent=1, sort_keys=True)
    print(text)


if __name__ == "__main__":
    main()
