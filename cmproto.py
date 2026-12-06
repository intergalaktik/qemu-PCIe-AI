# SPDX-License-Identifier: BSD-3-Clause
"""CMP — Card-Model Protocol between card_vfu (vfio-user server) and card.py (the model).

Every frame is 24 bytes, little-endian:
   type(1) bar(1) size(1) flags(1) seq(4) addr(8) data(8)
See docs/ARCHITECTURE.md for the message flow."""
import struct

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
