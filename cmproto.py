# SPDX-License-Identifier: BSD-3-Clause
"""CMP — Card-Model Protocol between card_vfu (vfio-user server) and card.py (the model), or rtl_sim --top chili (v2).

Every frame is 24 bytes, little-endian:
   type(1) bar(1) size(1) flags(1) seq(4) addr(8) data(8)
See docs/ARCHITECTURE.md for the message flow."""
import struct, time

RD, WR, RD_RESP, IRQ, IRQ_MODE, RESET, HELLO = 0x01, 0x02, 0x81, 0x10, 0x11, 0x20, 0x30
# card.py <-> rtl_sim only (RTL backend, ADR-EMU-0002 §3/§4.0): synchronise, board pins, side-channel reads
SYNC, SYNC_RESP, PINS, PEEK, PEEK_RESP = 0x31, 0xB1, 0x60, 0x61, 0xE1
PIN_BTN, PIN_LINK = 0, 1                                    # addr of a PINS frame
PEEK_CNT_WRITE, PEEK_CNT_READ, PEEK_CNT_IRQ, PEEK_CNT_PRESS, PEEK_LED, PEEK_LEVEL, PEEK_INTX, PEEK_CYCLES = range(8)
VERSION = 1
FRAME = struct.Struct("<BBBBIQQ")
assert FRAME.size == 24

IRQ_MSI, IRQ_INTX_ASSERT, IRQ_INTX_DEASSERT = 0, 1, 2      # addr of an IRQ frame
MODES = {0: "none", 1: "intx", 2: "msi"}                    # data of an IRQ_MODE frame


def frame(type_, addr=0, data=0, size=0, seq=0, bar=0, flags=0):
    return FRAME.pack(type_, bar, size, flags, seq & 0xFFFFFFFF, addr & (2**64 - 1), data & (2**64 - 1))


def parse(b):
    type_, bar, size, flags, seq, addr, data = FRAME.unpack(b)
    return {"type": type_, "bar": bar, "size": size, "flags": flags, "seq": seq, "addr": addr, "data": data}


class Client:
    """Synchronous CMP client that behaves like card_vfu (tests, and a guest stand-in without QEMU)."""

    def __init__(self, path, vid_did):
        import socket
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.seq = 0
        self.irq = []                    # IRQ frames received while waiting for a read response
        try:
            self.s.connect(path)
            self.s.sendall(frame(HELLO, VERSION, vid_did))
            k = self._recv()
            if k["type"] != HELLO or k["data"] != vid_did:
                raise RuntimeError(f"CMP hello does not match: {k}")
        except BaseException:
            self.s.close()
            raise

    def _recv(self):
        b = b""
        while len(b) < 24:
            d = self.s.recv(24 - len(b))
            if not d:
                raise EOFError("the model closed the CMP socket")
            b += d
        return parse(b)

    def write(self, off, v, size=4):
        self.seq += 1
        self.s.sendall(frame(WR, off, v, size, self.seq))

    def read(self, off, size=4):
        self.seq += 1
        self.s.sendall(frame(RD, off, 0, size, self.seq))
        while True:
            k = self._recv()
            if k["type"] == RD_RESP and k["seq"] == self.seq:
                return k["data"]
            self.irq.append(k)

    def irq_mode(self, mode):
        self.s.sendall(frame(IRQ_MODE, 0, {"none": 0, "intx": 1, "msi": 2}[mode]))

    def wait_irq(self, timeout=2.0):
        """Return the next IRQ frame (or None after the timeout)."""
        if self.irq:
            return self.irq.pop(0)
        self.s.settimeout(timeout)
        try:
            return self._recv()
        except (TimeoutError, OSError):
            return None
        finally:
            self.s.settimeout(None)

    def close(self):
        self.s.close()


# ---------------------------------------------------------------------------------------------- CMP v2
# card_vfu <-> rtl_sim --top chili (ADR-EMU-0002 §4.0, rtl/chili/a7rc_emu/VUserMain2.cpp)
VERSION2 = 2
CFG_RD, CFG_WR, CFG_RD_RESP = 0x40, 0x41, 0xC0
DMA_RD, DMA_WR, DMA_RD_RESP = 0x50, 0x51, 0xD0
STATS, STATS_RESP = 0x62, 0xE2
STAT_RD, STAT_WR, STAT_DMA_RD, STAT_DMA_WR, STAT_MSI, STAT_UR, STAT_DMA_RD_B, STAT_DMA_WR_B, STAT_SIM_NS, \
    STAT_MARKER, STAT_TIMEOUT, STAT_ERRORS = range(12)


class DmaRam:
    """A window of 'guest RAM' at bus address `bus` (what a DMA buffer is to the card)."""

    def __init__(self, ram, base, bus):
        self.ram, self.base, self.bus = ram, base, bus

    def write(self, off, data):
        self.ram[self.base + off:self.base + off + len(data)] = data

    def read(self, off, n):
        return bytes(self.ram[self.base + off:self.base + off + n])


class ClientV2:
    """card_vfu stand-in for CMP v2 (tests without QEMU): BAR0/BAR2 and config accesses, the card's DMA served
    from `ram` (bus addresses ram_bus .. ram_bus+len), MSI as IRQ frames. Has the interface of
    guest/chili_test.py's VfioDev, so the guest's tests run over it unchanged."""

    def __init__(self, path, vid_did=0x1397CC00, ram_size=4 << 20, ram_bus=0x10000000, timeout=600):
        import socket
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(timeout)
        self.s.connect(path)
        self.seq = 0
        self.ram, self.ram_bus, self.next_buf = bytearray(ram_size), ram_bus, 0
        self.irqs, self.dma_log, self.unmapped = 0, [], 0
        self.s.sendall(frame(HELLO, VERSION2, vid_did))
        h = [self._recv() for _ in range(3)]
        if h[0]["type"] != HELLO or h[0]["addr"] != VERSION2:
            raise RuntimeError(f"CMP v2 hello: {h[0]}")
        self.id = h[0]["data"]
        self.bar_size = {0: h[1]["addr"], 2: h[1]["data"]}
        self.msi_cap = h[1]["flags"]
        self.class_dw, self.subsys = h[2]["addr"] >> 32, h[2]["addr"] & 0xFFFFFFFF
        self.vsc_cap, self.pcie_cap = (h[2]["data"] >> 8) & 0xFF, h[2]["data"] & 0xFF
        self.cmd = 0x2

    def _recvn(self, n):
        b = b""
        while len(b) < n:
            d = self.s.recv(n - len(b))
            if not d:
                raise EOFError("rtl_sim closed the CMP socket")
            b += d
        return b

    def _recv(self):
        k = parse(self._recvn(24))
        if k["type"] == DMA_WR:
            k["payload"] = self._recvn(k["data"])
        return k

    def _serve(self, k):
        """A frame that is not an answer: the card's DMA and interrupts."""
        if k["type"] == DMA_WR:
            o = k["addr"] - self.ram_bus
            if 0 <= o and o + len(k["payload"]) <= len(self.ram):
                self.ram[o:o + len(k["payload"])] = k["payload"]
            else:
                self.unmapped += 1
            self.dma_log.append(("wr", k["addr"], len(k["payload"])))
        elif k["type"] == DMA_RD:
            o, n = k["addr"] - self.ram_bus, k["data"]
            if 0 <= o and o + n <= len(self.ram):
                self.s.sendall(frame(DMA_RD_RESP, k["addr"], n, seq=k["seq"]) + bytes(self.ram[o:o + n]))
            else:
                self.unmapped += 1
                self.s.sendall(frame(DMA_RD_RESP, k["addr"], n, seq=k["seq"], flags=1))
            self.dma_log.append(("rd", k["addr"], n))
        elif k["type"] == IRQ:
            self.irqs += 1
        else:
            raise RuntimeError(f"unexpected frame from rtl_sim: {k}")

    def _ask(self, type_, answer, **kw):
        self.seq += 1
        self.s.sendall(frame(type_, seq=self.seq, **kw))
        while True:
            k = self._recv()
            if k["type"] == answer and k["seq"] == self.seq:
                return k["data"]
            self._serve(k)

    def rd(self, bar, off, size=4):
        return self._ask(RD, RD_RESP, addr=off, size=size, bar=bar)

    def wr(self, bar, off, v, size=4):
        self.seq += 1
        self.s.sendall(frame(WR, off, v, size, self.seq, bar))

    def cfg_rd(self, off, size=4):
        return self._ask(CFG_RD, CFG_RD_RESP, addr=off, size=size)

    def cfg_wr(self, off, v, size=4):
        self.s.sendall(frame(CFG_WR, off, v, size))

    def bus_master(self, on):
        self.cmd = (self.cmd | 0x6) if on else ((self.cmd | 0x2) & ~0x4)
        self.cfg_wr(4, self.cmd, 2)

    def msi(self, on):
        self.s.sendall(frame(IRQ_MODE, 0, 2 if on else 0))

    def poll(self, timeout):
        """Serve the card's frames for up to `timeout` s."""
        import select
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.s], [], [], left)[0]:
                return
            self._serve(self._recv())

    def irq_count(self):
        self.poll(0)
        return self.irqs

    def wait_irq(self, seen, timeout):
        end = time.monotonic() + timeout
        while self.irqs <= seen and time.monotonic() < end:
            self.rd(0, 0x8000 + 0x1808)              # a read keeps the simulation running (MSI_VECTOR, harmless)
            self.poll(0.01)
        return self.irqs

    def dma_alloc(self, n):
        n = (n + 4095) & ~4095
        b = DmaRam(self.ram, self.next_buf, self.ram_bus + self.next_buf)
        self.next_buf += n
        return b

    def stats(self, i):
        return self._ask(STATS, STATS_RESP, addr=i)

    def close(self):
        self.s.close()
