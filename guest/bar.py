# SPDX-License-Identifier: BSD-3-Clause
"""BAR0 access from Linux user space through sysfs (shared by the guest examples).

Every register access is a single aligned 32-bit load/store done through ctypes. struct.pack_into()
on the mmap may compile to an instruction that KVM on arm64 cannot emulate for MMIO (the guest then
gets SIGBUS); a plain 32-bit store through ctypes works under KVM and TCG on x86_64 and arm64."""
import ctypes, glob, mmap, os, sys

VENDORS = ("0xcc00", "0x1397")


def find_bdf(vendors=VENDORS):
    """First PCI device whose vendor ID is one of `vendors`."""
    for d in sorted(glob.glob("/sys/bus/pci/devices/*")):
        with open(d + "/vendor") as f:
            if f.read().strip() in vendors:
                return os.path.basename(d)
    sys.exit("card not found (lspci -d cc00: / lspci -d 1397:)")


class Bar:
    def __init__(self, bdf, size=4096):
        self.dev = "/sys/bus/pci/devices/" + bdf
        self.fd = os.open(self.dev + "/resource0", os.O_RDWR | os.O_SYNC)
        self.mm = mmap.mmap(self.fd, size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
        self.regs = (ctypes.c_uint32 * (size // 4)).from_buffer(self.mm)

    def rd(self, off):
        return self.regs[off >> 2]

    def wr(self, off, v):
        self.regs[off >> 2] = v & 0xFFFFFFFF

    read32, write32 = rd, wr        # the interface blink.py's logic is written against (tests use a fake)

    def close(self):
        del self.regs
        self.mm.close()
        os.close(self.fd)
