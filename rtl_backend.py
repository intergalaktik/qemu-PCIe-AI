#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""RTL backend of the emulator (ADR-EMU-0002 step 1): the card's generated card_io.sv runs under Verilator
(rtl/card_io/rtl_sim) and card.py talks to it over CMP instead of computing the answers in card_desc.Model.

RtlBackend has the interface of card_desc.Model (read, write, set_button, set_irq_mode, set_link, reset, refresh,
led, cnt, btn, irq_mode) and inherits Model.read/write, so both backends write the *same* JSONL log lines; every
value in them (read data, MSI bits, INTx edges) comes from the RTL. Registers, counters, debouncing, interrupt
generation and the BAR0 RAM live in the RTL only — there is no Python copy of the card's state here.

  RtlBackend(desc, level, time_mode="step"|"real", on_event=..., log=...)

Python standard library only. The rtl_sim binaries are built by `make -C rtl/card_io` (Verilator); if they are
missing, RtlBackend builds them once (RTL_SIM_BUILD=0 turns that off). RTL_SIM_DIR=<dir> takes the binaries from
another build directory (tools/mutate_card_io.py uses it for mutants of card_io.sv)."""
import os, socket, subprocess, tempfile, time

import card_desc as cd
import cmproto as cp

HERE = os.path.dirname(os.path.abspath(__file__))
RTL_DIR = os.path.join(HERE, "rtl", "card_io")
LEVEL_INDEX = {"target": 0, "led_only": 1, "led_blink": 2}     # = tools/gen_card_io.py level_table()


class RtlError(RuntimeError):
    pass


def rtl_sim_path(level, rtl_dir=RTL_DIR):
    return os.path.join(rtl_dir, f"obj_{level}", "rtl_sim")


def build(rtl_dir=RTL_DIR, quiet=True):
    """make -C rtl/card_io (Verilator). Returns True when every level's binary exists afterwards."""
    r = subprocess.run(["make", "-C", rtl_dir], capture_output=quiet, text=True)
    if r.returncode:
        raise RtlError("building the RTL backend failed (make -C rtl/card_io):\n" + (r.stdout or "") + (r.stderr or ""))
    return all(os.path.exists(rtl_sim_path(x, rtl_dir)) for x in LEVEL_INDEX)


class RtlBackend(cd.Model):
    def __init__(self, desc, level=None, clock=time.monotonic, on_event=None, log=None, time_mode="step",
                 idle=16, run_dir=None, witness_log=None, binary=None):
        # No Model.__init__: Model keeps the card's state in Python, here it lives in the RTL.
        self.p, self.maps = desc["profile"], desc["maps"]
        self.level = level or self.p.get("default_level", "target")
        self.clock, self.t0 = clock, clock()
        self.on_event = on_event or (lambda d: None)
        self.log = log
        self.link_up = True
        self.bar_size = {b["index"]: cd.num(b["size"]) for b in self.p["pcie"]["bar"]}
        self.btn = 0                        # pins driven into the RTL (what the GUI holds down)
        self.irq_mode = "none"
        self.intx = False
        self.registers = {}
        for m in self.maps:
            for r in m["registers"]:
                self.registers[(m.get("bar", 0), cd.num(m["base"]) + cd.num(r["offset"]))] = (m, r)
        self._check_desc()
        self._old_led = None
        self.seq = 0
        self.pending = []                   # IRQ frames that arrived while waiting for an answer
        self.proc = None
        self.sock = None
        self._tmp = None
        binary = binary or rtl_sim_path(self.level, os.environ.get("RTL_SIM_DIR", RTL_DIR))
        if not os.path.exists(binary):
            if os.environ.get("RTL_SIM_BUILD", "1") == "0" or "RTL_SIM_DIR" in os.environ:
                raise RtlError(f"{binary} does not exist (make -C rtl/card_io)")
            build()
        if run_dir is None:
            self._tmp = tempfile.TemporaryDirectory(prefix="rtl-", dir=os.environ.get("XDG_RUNTIME_DIR"))
            run_dir = self._tmp.name
        path = os.path.join(run_dir, "rtl.sock")
        arg = [binary, "--cmp", path, "--time", time_mode, "--idle", str(idle)]
        if witness_log:
            arg += ["--log", witness_log]
        self.proc = subprocess.Popen(arg, stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + 10
        while True:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(path)
                self.sock = s
                break
            except OSError:
                s.close()
                if self.proc.poll() is not None or time.monotonic() > deadline:
                    self.close()
                    raise RtlError(f"rtl_sim did not open {path}") from None
                time.sleep(0.01)
        self._send(cp.HELLO, cp.VERSION, 0)
        k = self._recv()
        if k["type"] != cp.HELLO or k["bar"] != LEVEL_INDEX[self.level]:
            self.close()
            raise RtlError(f"rtl_sim answered {k}, expected HELLO for level {self.level}")

    def _check_desc(self):
        if self.level not in LEVEL_INDEX:
            raise RtlError(f"level {self.level} has no RTL build")
        names = [m.get("name") for m in self.maps]
        if names != ["card_io"]:
            raise RtlError(f"the RTL backend implements the map card_io only, the profile has {names}")
        if self.bar_size.get(0) != 4096 or self.p.get("bar0_rest", "ram") != "ram":
            raise RtlError("the RTL backend is built for BAR0 = 4 KiB with bar0_rest = ram")

    # ------------------------------------------------------------------ CMP to rtl_sim
    def _send(self, type_, addr=0, data=0, size=0, flags=0):
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        self.sock.sendall(cp.frame(type_, addr, data, size, self.seq, 0, flags))
        return self.seq

    def _recv(self):
        b = b""
        while len(b) < 24:
            d = self.sock.recv(24 - len(b))
            if not d:
                raise RtlError("rtl_sim closed the CMP socket")
            b += d
        return cp.parse(b)

    def _ask(self, type_, answer, addr=0, data=0, size=0):
        seq = self._send(type_, addr, data, size)
        while True:
            k = self._recv()
            if k["type"] == answer and k["seq"] == seq:
                return k["data"]
            if k["type"] == cp.IRQ:
                self.pending.append(k)
            else:
                raise RtlError(f"unexpected frame from rtl_sim: {k}")

    def peek(self, what):
        return self._ask(cp.PEEK, cp.PEEK_RESP, what)

    def close(self):
        if self.sock:
            self.sock.close()
            self.sock = None
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if self._tmp:
            self._tmp.cleanup()
            self._tmp = None

    # ------------------------------------------------------------------ Model interface
    @property
    def cnt(self):
        return {"write": self.peek(cp.PEEK_CNT_WRITE), "read": self.peek(cp.PEEK_CNT_READ),
                "irq": self.peek(cp.PEEK_CNT_IRQ), "press": self.peek(cp.PEEK_CNT_PRESS)}

    def _cycles(self):
        return self.peek(cp.PEEK_CYCLES)

    def led(self):
        return self.peek(cp.PEEK_LED) & 0xFF

    def reset(self):
        self._send(cp.RESET)
        self._old_led = None
        self.refresh()

    def _read_dw(self, bar, off, count=False):
        if bar != 0:
            return 0
        return self._ask(cp.RD, cp.RD_RESP, off, 0, 4) & 0xFFFFFFFF

    def _write_dw(self, bar, off, v, be):
        """be is Model's 32-bit lane mask (0x00FF0000 = byte 2); the bus wants 4 byte enables."""
        be4 = sum(1 << i for i in range(4) if (be >> (8 * i)) & 0xFF)
        if bar != 0 or not be4:
            return
        self._send(cp.WR, off, v & 0xFFFFFFFF, 4, flags=be4)

    def refresh(self):
        """Collect what the RTL did since the last call (SYNC) and report it like Model.refresh()."""
        self._ask(cp.SYNC, cp.SYNC_RESP)
        led = self.led()
        if led != self._old_led:
            self._old_led = led
            self.on_event({"kind": "led", "led": led})
        irq, self.pending = self.pending, []
        for k in irq:
            if k["addr"] == cp.IRQ_MSI:
                self.on_event({"kind": "irq", "mode": "msi", "vector": 0, "bits": k["data"]})
                self._log(src="card", op="msi", v=f"{k['data']:#x}")
            else:
                self.intx = k["addr"] == cp.IRQ_INTX_ASSERT
                self.on_event({"kind": "irq", "mode": "intx", "level": int(self.intx)})
                self._log(src="card", op="intx", v=int(self.intx))

    def set_irq_mode(self, mode):
        assert mode in ("msi", "intx", "none")
        self.irq_mode = mode
        self.intx = False
        self._send(cp.IRQ_MODE, 0, {"none": 0, "intx": 1, "msi": 2}[mode])
        self.refresh()

    def set_link(self, up):
        self.link_up = bool(up)
        self._send(cp.PINS, cp.PIN_LINK, int(self.link_up))
        self.refresh()

    def set_button(self, i, pressed):
        bit = 1 << i
        old = self.btn
        self.btn = (self.btn | bit) if pressed else (self.btn & ~bit)
        self._log(src="gui", op="btn", i=i, btn=self.btn_label(i), v=int(pressed))
        if old == self.btn:
            return
        self._send(cp.PINS, cp.PIN_BTN, self.btn)
        self.refresh()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
