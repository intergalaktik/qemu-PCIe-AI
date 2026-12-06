#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""chili_test.py — tests of the chili openCologne-PCIE core (1397:CC00) from Linux user space (ADR-EMU-0002 step 2).

In the emulator's guest the card is the core's own RTL under Verilator; the same script runs against a board.

  python3 chili_test.py [--bdf 0000:01:00.0] [all | id pio burst litepcie doorbell bme ...] [--json OUT]

Tests (each prints one line "TEST <name>: PASS|FAIL ..." and its numbers):
  id        Vendor/Device ID, BAR sizes, the MSI capability
  pio       random 4-byte writes and read-backs in BAR0's PIO window (firmware, 4 KB) and BAR2 (Burst PIO,
            hardware), then 1-, 2- and 8-byte accesses; 0 mismatches
  burst     BAR2: a block of posted 4-byte writes, then the block read back; MB/s both ways, 0 mismatches
  litepcie  what LitePCIe's driver and `litepcie_util dma_test` do (port of openPCIE_BFM's LitePcie() stage):
            probe (identifier, scratch, PHY registers), DMA loopback in Prog mode (Writer MSI after its data)
            and in Loop mode (both MSIs, interrupt handler), every RX buffer equal to its TX buffer
  doorbell  the firmware's MSI doorbell (BAR0 0F80h): one MSI per ring
  bme       Bus Master Enable off: the DMA moves nothing, no MSI

Access (SysfsDev, --access sysfs, the fallback): BARs and config space through sysfs, no driver, no MSI (id, pio,
burst). Access (LitepcieDev, --access litepcie): LitePCIe's litepcie.ko bound (new_id): BAR0 through its register
ioctl, config space through sysfs, MSIs counted by the kernel from /proc/interrupts (doorbell, bme). The `litepcie`
test drives the DMA's IRQs from user space and needs VfioDev; with the driver, the DMA test is LitePCIe's own
`litepcie_util dma_test`.
Access (VfioDev): vfio-pci in no-IOMMU mode (`modprobe vfio enable_unsafe_noiommu_mode=1`): BARs and config space
through the VFIO device, MSI through an eventfd, DMA buffers in a 2 MB huge page whose physical address comes
from /proc/self/pagemap — what a user-space driver (DPDK) does without an IOMMU. Root only.
The test logic takes any object with the VfioDev methods (tests/test_chili_rtl.py drives it over CMP)."""
import argparse, ctypes, glob, json, mmap, os, random, select, struct, subprocess, sys, time

VID, DID = 0x1397, 0xCC00
LP = 0x8000                                      # LitePCIe's registers in BAR0 (chili 2.rtl/8.dma, LITEPCIE_CSR)
LP_CTRL_RESET, LP_CTRL_SCRATCH = 0x0000, 0x0004
LP_PHY_LINK_STATUS, LP_PHY_MSI_ENABLE, LP_PHY_BUS_MASTER = 0x1000, 0x1004, 0x100C
LP_PHY_MAX_REQUEST, LP_PHY_MAX_PAYLOAD = 0x1010, 0x1014
LP_MSI_ENABLE, LP_MSI_CLEAR, LP_MSI_VECTOR = 0x1800, 0x1804, 0x1808
LP_IDENTIFIER, LP_DMA0 = 0x3800, 0x4000
LP_DMA_WRITER, LP_DMA_READER = 0x00, 0x20
LP_DMA_ENABLE, LP_DMA_TABLE_VALUE_HI, LP_DMA_TABLE_VALUE_LO, LP_DMA_TABLE_WE = 0x00, 0x04, 0x08, 0x0C
LP_DMA_LOOP_PROG_N, LP_DMA_LOOP_STATUS, LP_DMA_LEVEL, LP_DMA_FLUSH, LP_DMA_LOOPBACK = 0x10, 0x14, 0x18, 0x1C, 0x40
LP_DMA_IRQ_DISABLE, LP_DMA_LAST_DISABLE = 1 << 24, 1 << 25
LP_READER_IRQ, LP_WRITER_IRQ = 0, 1
LP_SCRATCH_RESET = 0x12345678
DOORBELL = 0x0F80
PIO_WIN = 4096                                   # BAR0: the firmware's PIO memory (aliased over 32 KB)


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail(what)


# ---------------------------------------------------------------------------------------------- VFIO (guest)
VFIO_GET_API_VERSION, VFIO_SET_IOMMU = 0x3B64, 0x3B66
VFIO_GROUP_GET_STATUS, VFIO_GROUP_SET_CONTAINER, VFIO_GROUP_GET_DEVICE_FD = 0x3B67, 0x3B68, 0x3B6A
VFIO_DEVICE_GET_REGION_INFO, VFIO_DEVICE_SET_IRQS = 0x3B6C, 0x3B6E
VFIO_NOIOMMU_IOMMU = 8
VFIO_PCI_CONFIG_REGION_INDEX, VFIO_PCI_MSI_IRQ_INDEX = 7, 1
VFIO_IRQ_SET_DATA_NONE, VFIO_IRQ_SET_DATA_EVENTFD, VFIO_IRQ_SET_ACTION_TRIGGER = 1 << 0, 1 << 2, 1 << 5
MAP_HUGETLB, MAP_POPULATE, MAP_LOCKED = 0x40000, 0x8000, 0x2000
HUGE = 2 << 20


def find_bdf():
    for d in sorted(glob.glob("/sys/bus/pci/devices/*")):
        with open(d + "/vendor") as f, open(d + "/device") as g:
            if int(f.read(), 16) == VID and int(g.read(), 16) == DID:
                return os.path.basename(d)
    raise SystemExit("chili card 1397:cc00 not found (lspci -d 1397:)")


class DmaBuf:
    """A physically contiguous DMA buffer: a 2 MB huge page, locked; bus address = physical address."""

    def __init__(self, size=HUGE):
        self.mm = mmap.mmap(-1, size, flags=mmap.MAP_SHARED | mmap.MAP_ANONYMOUS | MAP_HUGETLB | MAP_POPULATE | MAP_LOCKED)
        self.mm[0:1] = b"\0"
        va = ctypes.addressof(ctypes.c_char.from_buffer(self.mm))
        with open("/proc/self/pagemap", "rb") as f:
            f.seek((va // 4096) * 8)
            e = struct.unpack("<Q", f.read(8))[0]
        check(e >> 63 and e & ((1 << 55) - 1), "pagemap gives no physical address (not root?)")
        self.bus = (e & ((1 << 55) - 1)) * 4096
        self.size = size

    def write(self, off, data):
        self.mm[off:off + len(data)] = data

    def read(self, off, n):
        return bytes(self.mm[off:off + n])


class VfioDev:
    def __init__(self, bdf=None):
        self.bdf = bdf or find_bdf()
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.libc.ioctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p]
        for m in (["vfio", "enable_unsafe_noiommu_mode=1"], ["vfio-pci"]):
            subprocess.run(["modprobe", *m], stderr=subprocess.DEVNULL, check=False)
        p = "/sys/module/vfio/parameters/enable_unsafe_noiommu_mode"
        if os.path.exists(p) and open(p).read().strip() != "Y":
            open(p, "w").write("1")
        dev = "/sys/bus/pci/devices/" + self.bdf
        drv = os.path.realpath(dev + "/driver") if os.path.exists(dev + "/driver") else ""
        if not drv.endswith("/vfio-pci"):
            if drv:
                open(dev + "/driver/unbind", "w").write(self.bdf)
            open(dev + "/driver_override", "w").write("vfio-pci")
            open("/sys/bus/pci/drivers_probe", "w").write(self.bdf)
        grp = os.path.basename(os.path.realpath(dev + "/iommu_group"))
        self.container = os.open("/dev/vfio/vfio", os.O_RDWR)
        self.group = os.open(f"/dev/vfio/noiommu-{grp}", os.O_RDWR)
        self._ioctl(self.group, VFIO_GROUP_SET_CONTAINER, ctypes.byref(ctypes.c_int(self.container)))
        self._ioctl(self.container, VFIO_SET_IOMMU, VFIO_NOIOMMU_IOMMU)
        name = ctypes.create_string_buffer(self.bdf.encode())
        self.fd = self._ioctl(self.group, VFIO_GROUP_GET_DEVICE_FD, name)
        self.region = {i: self._region(i) for i in (0, 2, VFIO_PCI_CONFIG_REGION_INDEX)}
        self.mm, self.regs = {}, {}
        for b in (0, 2):
            size, off = self.region[b]
            self.mm[b] = mmap.mmap(self.fd, size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=off)
            self.regs[b] = (ctypes.c_uint32 * (size // 4)).from_buffer(self.mm[b])
        self.bar_size = {b: self.region[b][0] for b in (0, 2)}
        self.efd = None
        self.irqs = 0
        self.bufs = []

    def _ioctl(self, fd, req, arg):
        r = self.libc.ioctl(fd, req, arg if not isinstance(arg, int) else ctypes.c_void_p(arg))
        if r < 0:
            e = ctypes.get_errno()
            raise OSError(e, f"ioctl {req:#x}: {os.strerror(e)}")
        return r

    def _region(self, index):
        b = ctypes.create_string_buffer(struct.pack("<IIIIQQ", 32, 0, index, 0, 0, 0), 32)
        self._ioctl(self.fd, VFIO_DEVICE_GET_REGION_INFO, b)
        _, _, _, _, size, off = struct.unpack("<IIIIQQ", b.raw)
        return size, off

    # registers: one aligned load/store of the access size (ctypes; see bar.py)
    def rd(self, bar, off, size=4):
        if size == 4:
            return self.regs[bar][off >> 2]
        t = {1: ctypes.c_uint8, 2: ctypes.c_uint16, 8: ctypes.c_uint64}[size]
        return t.from_buffer(self.mm[bar], off).value

    def wr(self, bar, off, v, size=4):
        if size == 4:
            self.regs[bar][off >> 2] = v & 0xFFFFFFFF
            return
        t = {1: ctypes.c_uint8, 2: ctypes.c_uint16, 8: ctypes.c_uint64}[size]
        t.from_buffer(self.mm[bar], off).value = v

    def cfg_rd(self, off, size=4):
        b = os.pread(self.fd, size, self.region[VFIO_PCI_CONFIG_REGION_INDEX][1] + off)
        return int.from_bytes(b, "little")

    def cfg_wr(self, off, v, size=4):
        os.pwrite(self.fd, v.to_bytes(size, "little"), self.region[VFIO_PCI_CONFIG_REGION_INDEX][1] + off)

    def bus_master(self, on):
        c = self.cfg_rd(4, 2)
        self.cfg_wr(4, (c | 0x6) if on else ((c | 0x2) & ~0x4), 2)

    def msi(self, on):
        if on and self.efd is None:
            self.efd = os.eventfd(0, os.EFD_NONBLOCK)
            irq = struct.pack("<IIIIIi", 24, VFIO_IRQ_SET_DATA_EVENTFD | VFIO_IRQ_SET_ACTION_TRIGGER,
                              VFIO_PCI_MSI_IRQ_INDEX, 0, 1, self.efd)
            self._ioctl(self.fd, VFIO_DEVICE_SET_IRQS, ctypes.create_string_buffer(irq, 24))
        elif not on and self.efd is not None:
            irq = struct.pack("<IIIII", 20, VFIO_IRQ_SET_DATA_NONE | VFIO_IRQ_SET_ACTION_TRIGGER,
                              VFIO_PCI_MSI_IRQ_INDEX, 0, 0)
            self._ioctl(self.fd, VFIO_DEVICE_SET_IRQS, ctypes.create_string_buffer(irq, 20))
            os.close(self.efd)
            self.efd = None

    def irq_count(self):
        if self.efd is not None:
            try:
                self.irqs += os.eventfd_read(self.efd)
            except BlockingIOError:
                pass
        return self.irqs

    def wait_irq(self, seen, timeout):
        """Wait until more than `seen` MSIs arrived; returns the count (unchanged after the timeout)."""
        end = time.monotonic() + timeout
        while self.irq_count() <= seen and self.efd is not None:
            left = end - time.monotonic()
            if left <= 0:
                break
            select.select([self.efd], [], [], min(left, 0.5))
        return self.irq_count()

    def dma_alloc(self, n):
        b = DmaBuf()
        check(n <= b.size, "DMA buffer larger than a huge page")
        self.bufs.append(b)
        return b

    def kernel_msi(self):
        """The guest kernel's count of this device's MSIs (/proc/interrupts, vfio-msi line)."""
        for line in open("/proc/interrupts"):
            if "vfio-msi" in line and self.bdf in line:
                return sum(int(x) for x in line.split()[1:] if x.isdigit())
        return None

    def close(self):
        self.msi(False)
        for b in (0, 2):
            del self.regs[b]
            self.mm[b].close()
        os.close(self.fd)
        os.close(self.group)
        os.close(self.container)


class SysfsDev(VfioDev):
    """No VFIO (a kernel without CONFIG_VFIO_NOIOMMU, as Debian's): BARs through /sys/bus/pci/devices/BDF/resourceN
    (mmap), config space through .../config, DMA buffers as VfioDev (huge page + pagemap; without an IOMMU the bus
    address is the physical one). MSI cannot reach user space this way: msi(True) needs a kernel driver that owns
    the device's MSI (litepcie.ko, bound with new_id), and the count is the kernel's, from /proc/interrupts."""

    def __init__(self, bdf=None, irq_name="litepcie", map_bars=True):
        self.bdf = bdf or find_bdf()
        self.sys = "/sys/bus/pci/devices/" + self.bdf
        self.irq_name = irq_name
        self.mm, self.regs, self.bar_size, self.fds = {}, {}, {}, []
        for b in ((0, 2) if map_bars else ()):
            fd = os.open(f"{self.sys}/resource{b}", os.O_RDWR | os.O_SYNC)
            self.fds.append(fd)
            size = os.fstat(fd).st_size
            self.mm[b] = mmap.mmap(fd, size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
            self.regs[b] = (ctypes.c_uint32 * (size // 4)).from_buffer(self.mm[b])
            self.bar_size[b] = size
        self.cfg = os.open(f"{self.sys}/config", os.O_RDWR)
        self.bufs = []
        self.irq0 = None

    def cfg_rd(self, off, size=4):
        return int.from_bytes(os.pread(self.cfg, size, off), "little")

    def cfg_wr(self, off, v, size=4):
        os.pwrite(self.cfg, v.to_bytes(size, "little"), off)

    def driver(self):
        p = self.sys + "/driver"
        return os.path.basename(os.path.realpath(p)) if os.path.exists(p) else None

    def kernel_msi(self):
        """The kernel's count of the device's MSIs: the /proc/interrupts line of its driver (`irq_name`)."""
        for line in open("/proc/interrupts"):
            f = line.split()
            if f and f[-1] == self.irq_name and "MSI" in line:
                return sum(int(x) for x in f[1:] if x.isdigit())
        return None

    def msi(self, on):
        if on:
            check(self.kernel_msi() is not None, f"MSI needs a kernel driver owning it (driver {self.driver()}, "
                                                 f"no '{self.irq_name}' MSI line in /proc/interrupts)")
            check(self.cfg_rd(find_msi_cap(self) + 2, 2) & 1, "MSI Enable is off")

    def irq_count(self):
        return self.kernel_msi() or 0

    def wait_irq(self, seen, timeout):
        end = time.monotonic() + timeout
        while self.irq_count() <= seen and time.monotonic() < end:
            time.sleep(0.1)
        return self.irq_count()

    def close(self):
        for b in list(self.regs):
            del self.regs[b]
            self.mm[b].close()
        for fd in self.fds + [self.cfg]:
            os.close(fd)


LITEPCIE_IOCTL_REG = (3 << 30) | (12 << 16) | (ord("S") << 8) | 0     # _IOWR('S', 0, struct litepcie_ioctl_reg)


class LitepcieDev(SysfsDev):
    """litepcie.ko bound: the kernel owns BAR0 (with CONFIG_IO_STRICT_DEVMEM sysfs resourceN can no longer be
    mapped), so BAR0 goes through the driver's register ioctl (/dev/litepcieN, LITEPCIE_IOCTL_REG, 4-byte,
    bounds-checked by the driver); config space through sysfs, MSIs counted by the kernel. No BAR2 (the driver does
    not map it) — tests that need it run before the driver is loaded."""

    def __init__(self, bdf=None, dev="/dev/litepcie0"):
        super().__init__(bdf, map_bars=False)
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.libc.ioctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p]
        self.dev = os.open(dev, os.O_RDWR)
        self.fds.append(self.dev)
        start, end, _ = (int(x, 16) for x in open(f"{self.sys}/resource").readline().split())   # BAR0's line
        self.bar_size = {0: end - start + 1}

    def _reg(self, off, v=None):
        m = ctypes.create_string_buffer(struct.pack("<IIB3x", off, v or 0, v is not None), 12)
        self._ioctl(self.dev, LITEPCIE_IOCTL_REG, m)
        return struct.unpack("<IIB3x", m.raw)[1]

    def rd(self, bar, off, size=4):
        check(bar == 0 and size == 4, f"litepcie.ko gives BAR0 4-byte access only (bar {bar}, size {size})")
        return self._reg(off)

    def wr(self, bar, off, v, size=4):
        check(bar == 0 and size == 4, f"litepcie.ko gives BAR0 4-byte access only (bar {bar}, size {size})")
        self._reg(off, v & 0xFFFFFFFF)


def find_msi_cap(dev):
    ptr = dev.cfg_rd(0x34, 1) & 0xFC
    while ptr >= 0x40:
        h = dev.cfg_rd(ptr, 2)
        if h & 0xFF == 0x05:
            return ptr
        ptr = (h >> 8) & 0xFC
    raise Fail("no MSI capability")



# ---------------------------------------------------------------------------------------------- tests
def t_id(dev, r):
    v = dev.cfg_rd(0, 4)
    r["id"] = f"{v & 0xFFFF:04x}:{v >> 16:04x}"
    r["bar0"], r["bar2"] = dev.bar_size[0], dev.bar_size[2]
    ptr, caps = dev.cfg_rd(0x34, 1) & 0xFC, []
    while ptr >= 0x40 and len(caps) < 16:
        h = dev.cfg_rd(ptr, 2)
        caps.append(f"{h & 0xFF:02x}@{ptr:02x}")
        ptr = (h >> 8) & 0xFC
    r["caps"] = caps
    check(v == (DID << 16) | VID, f"ID {v:#010x}")
    check(r["bar0"] == 65536 and r["bar2"] == 65536, "BAR sizes")
    check(any(c.startswith("05@") for c in caps), "no MSI capability")


def t_pio(dev, r, n=200, seed=1):
    rng = random.Random(seed)
    bad = 0
    t0 = time.monotonic()
    for bar in (0, 2):
        for _ in range(n):
            off = rng.randrange(0, PIO_WIN, 4) if bar == 0 else rng.randrange(0, dev.bar_size[2], 4)
            if bar == 0 and off >= DOORBELL:
                off -= 0x100                          # keep clear of the MSI doorbell
            v = rng.getrandbits(32)
            dev.wr(bar, off, v)
            bad += dev.rd(bar, off) != v
        base = 0x200
        for size in (1, 2, 8):
            for k in range(4):
                off = base + size * k * 3 // size * size
                v = rng.getrandbits(8 * size)
                dev.wr(bar, off, v, size)
                got = dev.rd(bar, off, size)
                bad += got != v
                if got != v:
                    r.setdefault("sub_dw_bad", []).append(f"bar{bar} {off:#x}/{size}: {got:#x} != {v:#x}")
    dt = time.monotonic() - t0
    r["accesses"] = 2 * (2 * n + 2 * 12)
    r["mismatches"] = bad
    r["mmio_per_s"] = round(r["accesses"] / dt, 1)
    check(bad == 0, f"{bad} mismatches")


def t_burst(dev, r, words=1024, rounds=2):
    """As ep-link-test -b 2: posted writes into BAR2's first 4 KB, then read back."""
    words = min(words, PIO_WIN // 4)
    bad, wt, rt = 0, 0.0, 0.0
    for k in range(rounds):
        vals = [(0xB2000000 | (k << 16) | i) for i in range(words)]
        t0 = time.monotonic()
        for i, v in enumerate(vals):
            dev.wr(2, 4 * i, v)
        t1 = time.monotonic()
        got = [dev.rd(2, 4 * i) for i in range(words)]
        t2 = time.monotonic()
        bad += sum(a != b for a, b in zip(got, vals))
        wt += t1 - t0
        rt += t2 - t1
    nbytes = 4 * words * rounds
    r.update(words=words, rounds=rounds, mismatches=bad, write_mb_s=round(nbytes / wt / 1e6, 4),
             read_mb_s=round(nbytes / rt / 1e6, 4), write_per_s=round(words * rounds / wt, 1),
             read_per_s=round(words * rounds / rt, 1), read_us=round(rt / (words * rounds) * 1e6, 1))
    check(bad == 0, f"{bad} mismatches")


def lp_rd(dev, off):
    return dev.rd(0, LP + off)


def lp_wr(dev, off, v):
    dev.wr(0, LP + off, v)


def lp_start(dev, eng, base, bufs, buf_bytes, per_irq, loop, irqs):
    b = LP_DMA0 + eng
    lp_wr(dev, b + LP_DMA_ENABLE, 0)
    lp_wr(dev, b + LP_DMA_FLUSH, 1)
    lp_wr(dev, b + LP_DMA_LOOP_PROG_N, 0)
    for i in range(bufs):
        irq = irqs and (i % per_irq) == per_irq - 1
        lp_wr(dev, b + LP_DMA_TABLE_VALUE_HI, LP_DMA_LAST_DISABLE | (0 if irq else LP_DMA_IRQ_DISABLE) | buf_bytes)
        lp_wr(dev, b + LP_DMA_TABLE_VALUE_LO, (base + i * buf_bytes) & 0xFFFFFFFF)
        lp_wr(dev, b + LP_DMA_TABLE_WE, (base + i * buf_bytes) >> 32)
    lp_wr(dev, b + LP_DMA_LOOP_PROG_N, 1 if loop else 0)
    lp_wr(dev, b + LP_DMA_ENABLE, 1)


def lp_stop(dev, eng):
    b = LP_DMA0 + eng
    lp_wr(dev, b + LP_DMA_LOOP_PROG_N, 0)
    lp_wr(dev, b + LP_DMA_FLUSH, 1)
    lp_rd(dev, b + LP_DMA_LOOP_STATUS)   # a pause (the driver's udelay); not ENABLE: read back != written (TL.ORDER)
    lp_wr(dev, b + LP_DMA_ENABLE, 0)
    lp_wr(dev, b + LP_DMA_FLUSH, 1)


def pattern(phase, bufs, buf_bytes):
    return b"".join(struct.pack("<I", 0xA0000000 | (phase << 24) | (b << 16) | w)
                    for b in range(bufs) for w in range(buf_bytes // 4))


def rx_done(rx, tx_data, buf_bytes, bufs):
    for b in range(bufs):
        if rx.read(b * buf_bytes, buf_bytes) != tx_data[b * buf_bytes:(b + 1) * buf_bytes]:
            return b
    return bufs


def t_litepcie(dev, r, bufs=8, buf_bytes=512, per_irq=2, loops=3, timeout=120):
    lp_wr(dev, LP_CTRL_RESET, 1)
    ident = bytearray()
    for n in range(256):
        c = lp_rd(dev, LP_IDENTIFIER + 4 * n) & 0xFF
        if c == 0:
            break
        ident.append(c)
    r["identifier"] = ident.decode(errors="replace")
    check(ident, "empty identifier")
    check(lp_rd(dev, LP_CTRL_SCRATCH) == LP_SCRATCH_RESET, "scratch after reset")
    lp_wr(dev, LP_CTRL_SCRATCH, 0x5A5AA5A5)
    check(lp_rd(dev, LP_CTRL_SCRATCH) == 0x5A5AA5A5, "scratch written")
    dev.msi(True)
    dev.bus_master(True)
    r["phy"] = {"link": lp_rd(dev, LP_PHY_LINK_STATUS) & 1, "msi": lp_rd(dev, LP_PHY_MSI_ENABLE) & 1,
                "bme": lp_rd(dev, LP_PHY_BUS_MASTER) & 1, "mps": lp_rd(dev, LP_PHY_MAX_PAYLOAD),
                "mrrs": lp_rd(dev, LP_PHY_MAX_REQUEST)}
    check(r["phy"]["link"] == 1 and r["phy"]["msi"] == 1 and r["phy"]["bme"] == 1, f"PHY registers {r['phy']}")
    lp_wr(dev, LP_DMA0 + LP_DMA_LOOPBACK, 1)
    tx, rx = dev.dma_alloc(bufs * buf_bytes), dev.dma_alloc(bufs * buf_bytes)
    r["tx_bus"], r["rx_bus"] = f"{tx.bus:#x}", f"{rx.bus:#x}"
    poison = b"\xef\xbe\xad\xde" * (bufs * buf_bytes // 4)
    t_start = time.monotonic()

    # ---- Prog mode: the Writer's MSI after its data
    data = pattern(1, bufs, buf_bytes)
    tx.write(0, data)
    rx.write(0, poison)
    lp_wr(dev, LP_MSI_ENABLE, 1 << LP_WRITER_IRQ)
    seen0 = dev.irq_count()
    lp_start(dev, LP_DMA_WRITER, rx.bus, bufs, buf_bytes, per_irq, False, True)
    lp_start(dev, LP_DMA_READER, tx.bus, bufs, buf_bytes, per_irq, False, False)
    w_cnt, msis, order_bad = 0, 0, 0
    end = time.monotonic() + timeout
    while w_cnt < bufs and time.monotonic() < end:
        n = dev.wait_irq(seen0 + msis, 1.0)
        if n == seen0 + msis:
            continue
        msis = n - seen0
        done = rx_done(rx, data, buf_bytes, bufs)
        order_bad += done < min(msis * per_irq, bufs)
        v = lp_rd(dev, LP_MSI_VECTOR)
        if v & (1 << LP_WRITER_IRQ):
            ls = lp_rd(dev, LP_DMA0 + LP_DMA_WRITER + LP_DMA_LOOP_STATUS)
            w_cnt = (ls >> 16) * 0x10000 + (ls & 0xFFFF)
            order_bad += rx_done(rx, data, buf_bytes, bufs) < w_cnt
        lp_wr(dev, LP_MSI_CLEAR, v)
    prog_rx = rx_done(rx, data, buf_bytes, bufs)
    ls = lp_rd(dev, LP_DMA0 + LP_DMA_READER + LP_DMA_LOOP_STATUS)
    r["prog"] = {"rx_buffers": prog_rx, "reader": (ls >> 16) * 0x10000 + (ls & 0xFFFF), "msi": msis,
                 "msi_before_data": order_bad, "s": round(time.monotonic() - t_start, 1)}
    lp_stop(dev, LP_DMA_WRITER)
    lp_stop(dev, LP_DMA_READER)
    check(prog_rx == bufs and r["prog"]["reader"] == bufs, f"Prog mode {r['prog']}")
    check(1 <= msis <= bufs // per_irq and order_bad == 0, f"Prog mode MSIs {r['prog']}")

    # ---- Loop mode, as dma_test: both engines loop, the interrupt handler counts
    t1 = time.monotonic()
    data = pattern(2, bufs, buf_bytes)
    tx.write(0, data)
    rx.write(0, poison)
    lp_start(dev, LP_DMA_WRITER, rx.bus, bufs, buf_bytes, per_irq, True, True)
    lp_wr(dev, LP_MSI_ENABLE, lp_rd(dev, LP_MSI_ENABLE) | (1 << LP_WRITER_IRQ))
    lp_start(dev, LP_DMA_READER, tx.bus, bufs, buf_bytes, per_irq, True, True)
    lp_wr(dev, LP_MSI_ENABLE, lp_rd(dev, LP_MSI_ENABLE) | (1 << LP_READER_IRQ))
    r_hw = w_hw = r_msi = w_msi = back = 0
    seen0, msis = dev.irq_count(), 0
    end = time.monotonic() + timeout
    while (r_hw < loops * bufs or w_hw < loops * bufs) and time.monotonic() < end:
        n = dev.wait_irq(seen0 + msis, 1.0)
        if n == seen0 + msis:
            continue
        msis = n - seen0
        v = lp_rd(dev, LP_MSI_VECTOR) & lp_rd(dev, LP_MSI_ENABLE)
        if v & (1 << LP_READER_IRQ):
            ls = lp_rd(dev, LP_DMA0 + LP_DMA_READER + LP_DMA_LOOP_STATUS)
            c = (ls >> 16) * bufs + (ls & 0xFFFF) + 1
            back += c < r_hw
            r_hw, r_msi = c, r_msi + 1
        if v & (1 << LP_WRITER_IRQ):
            ls = lp_rd(dev, LP_DMA0 + LP_DMA_WRITER + LP_DMA_LOOP_STATUS)
            c = (ls >> 16) * bufs + (ls & 0xFFFF) + 1
            back += c < w_hw
            w_hw, w_msi = c, w_msi + 1
        lp_wr(dev, LP_MSI_CLEAR, v)
    lp_wr(dev, LP_MSI_ENABLE, 0)
    lp_stop(dev, LP_DMA_WRITER)
    lp_stop(dev, LP_DMA_READER)
    loop_rx = rx_done(rx, data, buf_bytes, bufs)
    lp_wr(dev, LP_DMA0 + LP_DMA_LOOPBACK, 0)
    dt = time.monotonic() - t1
    r["loop"] = {"reader": r_hw, "writer": w_hw, "msi": msis, "reader_msi": r_msi, "writer_msi": w_msi,
                 "count_back": back, "rx_buffers": loop_rx, "s": round(dt, 1),
                 "dma_mb_s": round(w_hw * buf_bytes / dt / 1e6, 4)}
    check(r_hw >= loops * bufs and w_hw >= loops * bufs and r_msi and w_msi and back == 0 and loop_rx == bufs,
          f"Loop mode {r['loop']}")


def t_doorbell(dev, r, rings=4, timeout=60):
    dev.msi(True)
    dev.bus_master(True)
    seen = dev.irq_count()
    for i in range(rings):
        dev.wr(0, DOORBELL + 4 * i, 0x4D530000 | i)
        dev.wait_irq(seen + i, timeout)
    got = dev.wait_irq(seen + rings - 1, timeout) - seen
    r.update(rings=rings, msi=got)
    check(got == rings, f"{got} MSIs for {rings} rings")


def t_bme(dev, r, buf_bytes=512, wait_s=3):
    rx = dev.dma_alloc(buf_bytes)
    rx.write(0, b"\x5a" * buf_bytes)
    dev.msi(True)
    dev.bus_master(False)
    seen = dev.irq_count()
    lp_wr(dev, LP_DMA0 + LP_DMA_LOOPBACK, 0)
    lp_wr(dev, LP_MSI_ENABLE, 1 << LP_WRITER_IRQ)
    lp_start(dev, LP_DMA_WRITER, rx.bus, 1, buf_bytes, 1, False, True)
    t0 = time.monotonic()
    while time.monotonic() < t0 + wait_s:
        lp_rd(dev, LP_DMA0 + LP_DMA_WRITER + LP_DMA_LOOP_STATUS)   # keeps the simulation running
    touched = rx.read(0, buf_bytes) != b"\x5a" * buf_bytes
    msi = dev.irq_count() - seen
    lp_wr(dev, LP_MSI_ENABLE, 0)
    lp_stop(dev, LP_DMA_WRITER)
    dev.bus_master(True)
    r.update(touched=touched, msi=msi)
    check(not touched and msi == 0, "DMA or MSI without Bus Master Enable")


TESTS = {"id": t_id, "pio": t_pio, "burst": t_burst, "litepcie": t_litepcie, "doorbell": t_doorbell, "bme": t_bme}


def run(dev, names, out=print):
    res, ok = {}, True
    for name in names:
        r = {}
        t0 = time.monotonic()
        try:
            TESTS[name](dev, r)
            r["pass"] = True
        except Fail as e:
            r["pass"], r["error"] = False, str(e)
            ok = False
        r["s"] = round(time.monotonic() - t0, 1)
        res[name] = r
        out(f"TEST {name}: {'PASS' if r['pass'] else 'FAIL'} {json.dumps(r, sort_keys=True)}")
    out(f"CHILI_TEST: {'PASS' if ok else 'FAIL'} ({sum(r['pass'] for r in res.values())}/{len(res)})")
    return ok, res


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("tests", nargs="*", default=["all"])
    ap.add_argument("--bdf")
    ap.add_argument("--json")
    ap.add_argument("--access", choices=["auto", "vfio", "sysfs", "litepcie"], default="auto",
                    help="auto: vfio-pci no-IOMMU if the kernel has it, else sysfs; litepcie: litepcie.ko bound "
                         "(BAR0 through its ioctl, MSIs counted by the kernel: doorbell, bme)")
    a = ap.parse_args()
    names = list(TESTS) if a.tests in (["all"], []) else a.tests
    if a.access == "sysfs":
        dev = SysfsDev(a.bdf)
    elif a.access == "litepcie":
        dev = LitepcieDev(a.bdf)
    else:
        try:
            dev = VfioDev(a.bdf)
        except OSError as e:
            if a.access == "vfio":
                raise
            print(f"ACCESS sysfs (vfio no-IOMMU not available: {e})", flush=True)
            dev = SysfsDev(a.bdf)
    print(f"ACCESS {type(dev).__name__} driver={getattr(dev, 'driver', lambda: 'vfio-pci')()}", flush=True)
    try:
        ok, res = run(dev, names, out=lambda s: print(s, flush=True))
        print(f"KERNEL_MSI {dev.kernel_msi()} (eventfd count {dev.irq_count()})", flush=True)
    finally:
        dev.close()
    if a.json:
        with open(a.json, "w") as f:
            json.dump(res, f, indent=1, sort_keys=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
