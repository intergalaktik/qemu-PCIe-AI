#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""backend_test.py — the same BAR tests for every emulator backend (model, card_io, chili, eerie), from Linux user
space through sysfs (no driver), so that e2e_qemu.sh and tools/compare_backends.py can put the backends side by side.

  python3 backend_test.py --backend model|card_io|chili|eerie [--bdf 0000:01:00.0] [--n 200] [--json OUT]

Each test prints one line "EMU: BT <test> PASS|FAIL|N/A <detail>" (e2e_qemu.sh matches it at the start of a line).
What a test may touch differs per card, so each backend has a profile: the registers that are plain read/write
storage (RW_OFFS) and the burst window. The access pattern is the same for all of them:
  cfg     Vendor/Device ID, class, BAR0/BAR2 sizes and the capability chain, as the guest sees them (config space
          comes from card_vfu / libvfio-user, with the IDs, class and BAR sizes of the backend; see docs)
  pio     random 4-byte writes, each read back (non-posted read after posted write), 0 mismatches
  burst   N posted 4-byte writes over the window, then the last value of every offset read back; MB/s both ways
  rdlat   M single 4-byte reads of one register, wall-clock latency (min/median/max, us)
  rd64    one 8-byte read over two registers written before: a 2-DW memory read (a 64-bit load)
All times here are guest wall clock under QEMU; simulated time comes from the RTL witness log (compare_backends.py)."""
import argparse, ctypes, glob, json, mmap, os, random, statistics, sys, time

# per backend: IDs it may have, read/write storage in BAR0 (offsets), the burst window (bar, offsets)
PROFILES = {
    # the Python model and card_io: the card_io register map (maps/card_io_v1.json): only SCRATCH (BAR0 + 0x130) is plain
    # storage; LED/BLINK are outputs; the rest are buttons, counters and interrupt registers
    "model":   {"ids": ("cc00:cc00", "1397:4d32"), "rw": [0x130], "burst": (0, [0x130]), "pair": None},
    "card_io": {"ids": ("cc00:cc00", "1397:4d32"), "rw": [0x130], "burst": (0, [0x130]), "pair": None},
    # chili openCologne-PCIE: BAR0 0x000-0xEFF is the firmware's PIO memory (below the MSI doorbell 0xF80),
    # BAR2 the Burst PIO block RAM (ep-link-test -b 0 / -b 2)
    "chili":   {"ids": ("1397:cc00",), "rw": list(range(0x000, 0xF00, 4)), "burst": (2, list(range(0, 4096, 4))),
                "pair": 0x200},
    # pci_eerie W8 + eerie_bar0_app (ADDR_XOR=8): 16 registers mirrored every 64 B; 0x00-0x1C read/write,
    # 0x20/0x24/0x28 read-only (ID, clock, status), 0x2C-0x3C read-only counters (EERIE_DBGCNT, the M2 bitstream)
    "eerie":   {"ids": ("1397:4d32", "1397:4753"), "rw": [0x00, 0x04, 0x08, 0x0C, 0x10, 0x14, 0x18, 0x1C],
                "burst": (0, [0x00, 0x04, 0x08, 0x0C, 0x10, 0x14, 0x18, 0x1C]), "pair": 0x00},
}


def find_bdf(ids):
    for d in sorted(glob.glob("/sys/bus/pci/devices/*")):
        try:
            vid = open(d + "/vendor").read().strip()[2:]
            did = open(d + "/device").read().strip()[2:]
        except OSError:
            continue
        if f"{vid}:{did}" in ids:
            return os.path.basename(d)
    return None


class Dev:
    def __init__(self, bdf):
        self.sys = "/sys/bus/pci/devices/" + bdf
        self.cfg = os.open(self.sys + "/config", os.O_RDWR)
        self.mm, self.w, self.size = {}, {}, {}
        for b in (0, 2):
            p = f"{self.sys}/resource{b}"
            if not os.path.exists(p):
                continue
            fd = os.open(p, os.O_RDWR | os.O_SYNC)
            n = os.fstat(fd).st_size
            if n == 0:
                os.close(fd)
                continue
            self.mm[b] = mmap.mmap(fd, n, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
            self.w[b] = (ctypes.c_uint32 * (n // 4)).from_buffer(self.mm[b])
            self.size[b] = n

    def cfg_rd(self, off, size=4):
        return int.from_bytes(os.pread(self.cfg, size, off), "little")

    def rd(self, bar, off):
        return self.w[bar][off // 4]

    def wr(self, bar, off, v):
        self.w[bar][off // 4] = v

    def rd64(self, bar, off):
        # one 8-byte load from the BAR (ctypes c_uint64 over the mapping): QEMU forwards it as one 8-byte access
        return ctypes.c_uint64.from_buffer(self.mm[bar], off).value


def t_cfg(d, r, prof):
    v = d.cfg_rd(0)
    r["id"] = f"{v & 0xFFFF:04x}:{v >> 16:04x}"
    r["class"] = f"{d.cfg_rd(8) >> 8:06x}"
    r["bar0"], r["bar2"] = d.size.get(0, 0), d.size.get(2, 0)
    ptr, caps = d.cfg_rd(0x34, 1) & 0xFC, []
    while ptr >= 0x40 and len(caps) < 16:
        h = d.cfg_rd(ptr, 2)
        caps.append(f"{h & 0xFF:02x}@{ptr:02x}")
        ptr = (h >> 8) & 0xFC
    r["caps"] = caps
    return r["id"] in prof["ids"] and r["bar0"] > 0, f"{r['id']} class {r['class']} BAR0 {r['bar0']} BAR2 {r['bar2']} caps {','.join(caps)}"


def t_pio(d, r, prof, n):
    rng = random.Random(1)
    bad = 0
    t0 = time.monotonic()
    for _ in range(n):
        off = rng.choice(prof["rw"])
        v = rng.getrandbits(32)
        d.wr(0, off, v)
        got = d.rd(0, off)
        if got != v:
            bad += 1
            r.setdefault("first_bad", f"{off:#x}: {got:#010x} != {v:#010x}")
    dt = time.monotonic() - t0
    r.update(pairs=n, mismatches=bad, pairs_per_s=round(n / dt, 1))
    return bad == 0, f"{n} write/read pairs, {bad} mismatches, {n / dt:.1f} pairs/s"


def t_burst(d, r, prof, n):
    bar, offs = prof["burst"]
    if bar not in d.w:
        return None, f"no BAR{bar}"
    last = {}
    t0 = time.monotonic()
    for i in range(n):
        off = offs[i % len(offs)]
        v = (0x9E3779B9 * (i + 1)) & 0xFFFFFFFF
        d.wr(bar, off, v)
        last[off] = v
    d.rd(bar, offs[0])                       # a read: the posted writes are out
    t1 = time.monotonic()
    bad = sum(d.rd(bar, o) != v for o, v in last.items())
    t2 = time.monotonic()
    r.update(bar=bar, writes=n, offsets=len(offs), readback=len(last), mismatches=bad,
             write_mb_s=round(4 * n / (t1 - t0) / 1e6, 4), read_mb_s=round(4 * len(last) / (t2 - t1) / 1e6, 4))
    return bad == 0, f"BAR{bar}: {n} writes over {len(offs)} offsets, {bad} mismatches; " \
                     f"{r['write_mb_s']} MB/s write, {r['read_mb_s']} MB/s read (guest wall clock)"


def t_rdlat(d, r, prof, m):
    off = prof["rw"][0]
    d.wr(0, off, 0x5A5A0001)
    lat, bad = [], 0
    for _ in range(m):
        t = time.monotonic()
        v = d.rd(0, off)
        lat.append((time.monotonic() - t) * 1e6)
        bad += v != 0x5A5A0001
    r.update(reads=m, mismatches=bad, lat_us_min=round(min(lat), 1), lat_us_med=round(statistics.median(lat), 1),
             lat_us_max=round(max(lat), 1))
    return bad == 0, f"{m} reads, {bad} mismatches, latency {r['lat_us_min']}/{r['lat_us_med']}/{r['lat_us_max']} us"


def t_rd64(d, r, prof):
    off = prof["pair"]
    if off is None:
        return None, "the card has no two adjacent read/write registers"
    lo, hi = 0x11223344, 0x55667788
    d.wr(0, off, lo)
    d.wr(0, off + 4, hi)
    t = time.monotonic()
    got = d.rd64(0, off)
    r.update(off=f"{off:#x}", got=f"{got:#018x}", want=f"{(hi << 32) | lo:#018x}", us=round((time.monotonic() - t) * 1e6))
    return got == (hi << 32) | lo, f"8-byte read at {off:#x}: {got:#018x} (want {(hi << 32) | lo:#018x}), {r['us']} us"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", required=True, choices=sorted(PROFILES))
    ap.add_argument("--bdf")
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--burst", type=int, default=2000)
    ap.add_argument("--reads", type=int, default=100)
    ap.add_argument("--json")
    ap.add_argument("tests", nargs="*", default=["cfg", "pio", "burst", "rdlat", "rd64"])
    a = ap.parse_args()
    prof = PROFILES[a.backend]
    bdf = a.bdf or find_bdf(prof["ids"])
    if not bdf:
        print(f"\nEMU: BT cfg FAIL no device {'/'.join(prof['ids'])}", flush=True)
        sys.exit(1)
    d = Dev(bdf)
    res, ok = {"backend": a.backend, "bdf": bdf}, True
    for t in a.tests:
        r = {}
        try:
            if t == "cfg":
                st, det = t_cfg(d, r, prof)
            elif t == "pio":
                st, det = t_pio(d, r, prof, a.n)
            elif t == "burst":
                st, det = t_burst(d, r, prof, a.burst)
            elif t == "rdlat":
                st, det = t_rdlat(d, r, prof, a.reads)
            elif t == "rd64":
                st, det = t_rd64(d, r, prof)
            else:
                st, det = False, "unknown test"
        except Exception as e:  # an MMIO that faults, a missing BAR: the test fails, the others still run
            st, det = False, f"{type(e).__name__}: {e}"
        r["status"] = "N/A" if st is None else ("PASS" if st else "FAIL")
        r["detail"] = det
        res[t] = r
        ok &= st is not False
        print(f"\nEMU: BT {t} {r['status']} {det}", flush=True)
    if a.json:
        json.dump(res, open(a.json, "w"), indent=1, sort_keys=True)
    print("\nEMU: BT_JSON " + json.dumps(res, sort_keys=True), flush=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
