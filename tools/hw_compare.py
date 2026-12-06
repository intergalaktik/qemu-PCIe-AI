#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""hw_compare.py — the chili RTL backend's witness log next to the lab's ep-link-test logs from the board.

  python3 tools/hw_compare.py WITNESS.jsonl [HW_LOG ...] [--md OUT.md]

From the witness (rtl/chili, `chili-*.jsonl`) in SIMULATED time, which is the card's own time:
  - read latency per BAR (MRd sent -> CplD in, at the RC model), p50/p99
  - posted-write throughput per BAR: runs of >= 100 back-to-back 4-byte writes, MB/s over the run's simulated time
  - wall-clock cost: MMIO per second of wall time
From each ep-link-test log of the board (`B1_b2.log` ...): the burst MB/s and the read latency line.
The guest's own ep-link-test numbers are wall-clock under emulation and are NOT comparable; these are."""
import argparse, json, re, statistics, sys


def pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(p / 100 * len(v)))] if v else float("nan")


def witness(path):
    L = [json.loads(x) for x in open(path, encoding="utf-8") if x.strip()]
    out = {}
    for bar in (0, 2):
        rd = [x for x in L if x["op"] == "rd" and x.get("bar") == bar and x.get("size") == 4]
        lat = [x["lat_sim_ns"] / 1000 for x in rd]
        # write runs: consecutive wr records to this BAR, nothing else in between
        runs, cur = [], []
        for x in L:
            if x["op"] == "wr" and x.get("bar") == bar and x.get("size") == 4:
                cur.append(x)
            else:
                if len(cur) >= 100:
                    runs.append(cur)
                cur = []
        if len(cur) >= 100:
            runs.append(cur)
        mbs = [4 * (len(r) - 1) / ((r[-1]["sim_ns"] - r[0]["sim_ns"]) / 1e9) / 1e6 for r in runs
               if r[-1]["sim_ns"] > r[0]["sim_ns"]]
        out[bar] = {"reads": len(rd), "rd_us_p50": statistics.median(lat) if lat else float("nan"),
                    "rd_us_p99": pct(lat, 99), "write_runs": len(runs),
                    "wr_mb_s": statistics.median(mbs) if mbs else float("nan"),
                    "wr_mb_s_min": min(mbs) if mbs else float("nan"), "wr_mb_s_max": max(mbs) if mbs else float("nan")}
    mm = [x for x in L if x["op"] in ("rd", "wr")]
    if len(mm) > 1:
        out["mmio_per_wall_s"] = len(mm) / (mm[-1]["t"] - mm[0]["t"])
        out["sim_ms_per_wall_s"] = (mm[-1]["sim_ns"] - mm[0]["sim_ns"]) / 1e6 / (mm[-1]["t"] - mm[0]["t"])
    out["dma"] = {op: sum(1 for x in L if x["op"] == op) for op in ("dma_rd", "dma_wr", "msi", "msi_marker")}
    # DMA throughput in simulated time: bytes over the span from the first to the last frame of that direction
    for op in ("dma_rd", "dma_wr"):
        d = sorted((x for x in L if x["op"] == op), key=lambda x: x["sim_ns"])
        span = (d[-1]["sim_ns"] - d[0]["sim_ns"]) / 1e9 if len(d) > 1 else 0
        out[op + "_mb_s"] = sum(x["len"] for x in d[:-1]) / span / 1e6 if span else float("nan")
    return out


def hw(path):
    t = open(path, encoding="utf-8", errors="replace").read()
    m = re.search(r"(\d+) bursts: ([\d.]+) / ([\d.]+) / ([\d.]+) MB/s.*?(\d+) reads: ([\d.]+) / ([\d.nan]+) / ([\d.]+) us; "
                  r"(\d+) mismatches", t)
    bar = re.search(r"BAR(\d) word 0", t)
    if not m:
        return None
    return {"file": path, "bar": int(bar.group(1)) if bar else None, "bursts": int(m.group(1)), "mb_s": float(m.group(3)),
            "reads": int(m.group(5)), "rd_us_min": float(m.group(6)), "rd_us_mean": m.group(7), "mismatches": int(m.group(9))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("witness")
    ap.add_argument("hw", nargs="*")
    ap.add_argument("--md")
    a = ap.parse_args()
    w = witness(a.witness)
    lines = ["| source | BAR | write MB/s | read latency µs | note |", "|---|---|---|---|---|"]
    for bar in (0, 2):
        x = w[bar]
        lines.append(f"| emulator (chili RTL, simulated time) | {bar} | {x['wr_mb_s']:.2f} (runs {x['write_runs']}, "
                     f"{x['wr_mb_s_min']:.2f}–{x['wr_mb_s_max']:.2f}) | p50 {x['rd_us_p50']:.2f}, p99 {x['rd_us_p99']:.2f} "
                     f"({x['reads']} reads) | RC model = Artix-7 RC, no host CPU |")
    for p in a.hw:
        h = hw(p)
        if h:
            lines.append(f"| board {p.split('/')[-1]} | {h['bar']} | {h['mb_s']:.2f} ({h['bursts']} bursts) | "
                         f"mean {h['rd_us_mean']}, min {h['rd_us_min']:.2f} ({h['reads']} reads) | CM5 host, wall time, "
                         f"{h['mismatches']} mismatches |")
    lines.append(f"| emulator DMA (LitePCIe engine, simulated time) | — | EP→host {w['dma_wr_mb_s']:.1f}, host→EP "
                 f"{w['dma_rd_mb_s']:.1f} | — | over the whole DMA span (includes the driver's pauses) |")
    lines.append("")
    lines.append(f"Wall-clock cost of the emulator: {w.get('mmio_per_wall_s', float('nan')):.0f} MMIO/s, "
                 f"{w.get('sim_ms_per_wall_s', float('nan')):.3f} ms simulated per s. DMA/MSI in the witness: {w['dma']}")
    txt = "\n".join(lines)
    print(txt)
    if a.md:
        open(a.md, "w").write(txt + "\n")
    json.dump(w, sys.stderr, indent=1, default=float) if "-v" in sys.argv else None


if __name__ == "__main__":
    main()
