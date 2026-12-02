#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Click a button on the emulated board without a browser — the same WebSocket path the GUI uses.
  python3 gui_click.py --port 8765 --btn 2            # BTN2: press, hold 0.2 s, release
  python3 gui_click.py --port 8765 --btn 1 --hold 1.5
  python3 gui_click.py --port 8765 --state            # print the card state (LEDs, buttons, counters)"""
import argparse, base64, json, os, socket, struct, time


class Ws:
    def __init__(self, host, port):
        self.s = socket.create_connection((host, port), timeout=5)
        k = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /ws HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {k}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        z = b""
        while b"\r\n\r\n" not in z:
            d = self.s.recv(1)
            if not d:
                break
            z += d
        if b" 101 " not in z.split(b"\r\n")[0]:
            raise SystemExit(f"WebSocket refused: {z[:80]!r}")
        self.buf = b""

    def _n(self, n):
        while len(self.buf) < n:
            d = self.s.recv(65536)
            if not d:
                raise EOFError
            self.buf += d
        b, self.buf = self.buf[:n], self.buf[n:]
        return b

    def recv(self):
        _b0, b1 = self._n(2)
        n = b1 & 0x7F
        n = struct.unpack("!H", self._n(2))[0] if n == 126 else struct.unpack("!Q", self._n(8))[0] if n == 127 else n
        return json.loads(self._n(n))

    def send(self, o):
        d = json.dumps(o).encode()
        m = os.urandom(4)
        z = struct.pack("!BB", 0x81, 0x80 | len(d)) if len(d) < 126 else struct.pack("!BBH", 0x81, 0xFE, len(d))
        self.s.sendall(z + m + bytes(b ^ m[i & 3] for i, b in enumerate(d)))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--btn", type=int, help="1..3 (label on the board)")
    p.add_argument("--hold", type=float, default=0.2)
    p.add_argument("--state", action="store_true")
    a = p.parse_args()
    ws = Ws(a.host, a.port)
    st = None
    while st is None:
        m = ws.recv()
        st = m if m["t"] == "state" else None
    if a.btn:
        i = a.btn - 1
        ws.send({"t": "btn", "i": i, "v": 1})
        time.sleep(a.hold)
        ws.send({"t": "btn", "i": i, "v": 0})
        time.sleep(0.1)
        print(f"click BTN{a.btn} ({a.hold:.2f} s) sent to card {st['id']} ({st['profile']})")
    if a.state:
        print(json.dumps(st, ensure_ascii=False))
    ws.s.close()


if __name__ == "__main__":
    main()
