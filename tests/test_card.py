#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Tests of the card.py process: CMP (as card_vfu would speak it), HTTP API, WebSocket GUI, log, profiles, security.
No QEMU and no libvfio-user: the card runs with --no-vfu and a test CMP client plays card_vfu.
  python3 -m unittest -v tests.test_card"""
import base64, json, os, socket, struct, subprocess, sys, tempfile, time, unittest, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import cmproto  # noqa: E402
import card  # noqa: E402

LED, BLINK, BTN_ST, BTN_EV, IRQ_MASK, IRQ_STATUS = 0x100, 0x104, 0x108, 0x10C, 0x110, 0x114
CNT_WRITE, CNT_PRESS, SCRATCH, IO_ID = 0x118, 0x124, 0x130, 0x13C


class Running:
    """card.py as a separate process (as in production), with a temporary run/log directory."""

    def __init__(self, *arg):
        self.tmp = tempfile.TemporaryDirectory()
        self.run, self.log = os.path.join(self.tmp.name, "run"), os.path.join(self.tmp.name, "log")
        self.p = subprocess.Popen([sys.executable, os.path.join(ROOT, "card.py"), "--no-vfu", "--gui", "127.0.0.1:0",
                                   "--run", self.run, "--log", self.log, *arg],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.time() + 10
        while not os.path.exists(os.path.join(self.run, "gui.port")):
            if time.time() > deadline or self.p.poll() is not None:
                raise RuntimeError("the card did not start: " + (self.p.stdout.read() if self.p.poll() is not None else ""))
            time.sleep(0.05)
        time.sleep(0.05)
        with open(os.path.join(self.run, "gui.port")) as f:
            self.port = int(f.read())
        self.cmp_sock = os.path.join(self.run, "cmp.sock")

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path):
        with urllib.request.urlopen(self.url(path), timeout=5) as r:
            return r.status, r.read()

    def post(self, path, o, raw=None):
        rq = urllib.request.Request(self.url(path), data=raw if raw is not None else json.dumps(o).encode(),
                                    method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(rq, timeout=5) as r:
            return json.loads(r.read())

    def state(self):
        return json.loads(self.get("/api/state")[1])

    def close(self):
        if self.p.poll() is None:
            self.p.terminate()
            self.p.wait(5)
        self.p.stdout.close()
        self.tmp.cleanup()


class WsClient:
    """Minimal WebSocket client (RFC 6455) to test the GUI channel."""

    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        z = b""
        while b"\r\n\r\n" not in z:
            z += self.s.recv(1)
        assert b" 101 " in z.split(b"\r\n")[0], z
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
        b0, b1 = self._n(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack("!H", self._n(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", self._n(8))[0]
        return json.loads(self._n(n))

    def wait(self, cond, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            m = self.recv()
            if cond(m):
                return m
        raise AssertionError("message did not arrive")

    def send(self, o):
        d = json.dumps(o).encode()
        mask = os.urandom(4)
        self.s.sendall(struct.pack("!BB", 0x81, 0x80 | len(d)) + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(d)))

    def close(self):
        self.s.close()


def raw_http(port, request):
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(request)
    out = b""
    while True:
        d = s.recv(65536)
        if not d:
            break
        out += d
    s.close()
    return out


class TestCmpFrame(unittest.TestCase):
    def test_frame_is_24_bytes_and_roundtrips(self):
        b = cmproto.frame(cmproto.RD, 0x13C, 0, 4, 7)
        self.assertEqual(len(b), 24)
        self.assertEqual(cmproto.parse(b), {"type": cmproto.RD, "bar": 0, "size": 4, "flags": 0, "seq": 7, "addr": 0x13C, "data": 0})


class TestCardPcie(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.k = Running("--profile", "pcie")
        cls.c = cmproto.Client(cls.k.cmp_sock, 0xCC00CC00)

    @classmethod
    def tearDownClass(cls):
        cls.c.close()
        cls.k.close()

    def setUp(self):
        self.c.irq_mode("none")
        self.c.write(IRQ_MASK, 0)
        self.c.write(BTN_EV, 0x707)
        self.c.write(LED, 0)
        self.c.read(SCRATCH)                     # sync: every write above has been handled
        self.c.irq.clear()

    def test_block_id_and_scratch(self):
        self.assertEqual(self.c.read(IO_ID), 0x494F0001)
        self.c.write(SCRATCH, 0xDEADBEEF)
        self.assertEqual(self.c.read(SCRATCH), 0xDEADBEEF)

    def test_led_write_seen_by_gui_and_api(self):
        ws = WsClient(self.k.port)
        try:
            ws.wait(lambda m: m["t"] == "profile")
            self.c.write(LED, 0xA5)
            m = ws.wait(lambda m: m["t"] == "led" and m["v"] == 0xA5)
            self.assertEqual(m["v"], 0xA5)
        finally:
            ws.close()
        self.assertEqual(self.k.state()["led"], 0xA5)
        self.assertEqual(self.c.read(LED), 0xA5)

    def test_byte_write_led(self):
        self.c.write(LED, 0x3C, size=1)
        self.assertEqual(self.c.read(LED, size=1), 0x3C)
        self.assertEqual(self.k.state()["led"], 0x3C)

    def test_button_click_over_ws_becomes_event(self):
        ws = WsClient(self.k.port)
        try:
            ws.wait(lambda m: m["t"] == "profile")
            ws.send({"t": "btn", "i": 1, "v": 1})
            ws.wait(lambda m: m["t"] == "btn" and m["v"] == 2)
            self.assertEqual(self.c.read(BTN_ST), 0x2)
            ws.send({"t": "btn", "i": 1, "v": 0})
            ws.wait(lambda m: m["t"] == "btn" and m["v"] == 0)
        finally:
            ws.close()
        self.assertEqual(self.c.read(BTN_ST), 0)
        self.assertEqual(self.c.read(BTN_EV), 0x202)          # latched press of BTN2 + release of BTN2
        self.c.write(BTN_EV, 0x202)                           # W1C
        self.assertEqual(self.c.read(BTN_EV), 0)

    def test_intx_level_up_then_down_on_w1c(self):
        self.c.irq_mode("intx")
        self.c.write(IRQ_MASK, 0x1)
        self.k.post("/api/btn", {"i": 0, "v": 1})
        k = self.c.wait_irq()
        self.assertEqual((k["type"], k["addr"]), (cmproto.IRQ, cmproto.IRQ_INTX_ASSERT))
        self.assertEqual(self.c.read(IRQ_STATUS), 0x1)
        self.c.write(BTN_EV, 0x1)
        k = self.c.wait_irq()
        self.assertEqual((k["type"], k["addr"]), (cmproto.IRQ, cmproto.IRQ_INTX_DEASSERT))
        self.k.post("/api/btn", {"i": 0, "v": 0})

    def test_msi_one_per_new_event(self):
        self.c.irq_mode("msi")
        self.c.write(IRQ_MASK, 0x4)
        for _ in range(2):
            self.k.post("/api/btn", {"i": 2, "v": 1})
            k = self.c.wait_irq()
            self.assertEqual((k["type"], k["addr"]), (cmproto.IRQ, cmproto.IRQ_MSI))
            self.k.post("/api/btn", {"i": 2, "v": 0})
            self.c.write(BTN_EV, 0x404)
            self.c.read(SCRATCH)
        self.assertIsNone(self.c.wait_irq(0.3))            # release is masked (mask 0x4) -> no MSI

    def test_no_interrupt_without_mask(self):
        self.c.irq_mode("intx")
        self.k.post("/api/btn", {"i": 0, "v": 1})
        self.k.post("/api/btn", {"i": 0, "v": 0})
        self.assertIsNone(self.c.wait_irq(0.3))
        self.assertEqual(self.c.read(BTN_EV), 0x101)

    def test_log_is_jsonl_with_led_write(self):
        self.c.write(LED, 0x81)
        self.c.read(LED)
        path = os.path.join(self.k.log, self.k.state()["log"])
        with open(path, encoding="utf-8") as f:
            records = [json.loads(r) for r in f]
        self.assertTrue(any(z.get("op") == "wr" and z.get("reg") == "LED" and z.get("v") == "0x81" for z in records))
        self.assertTrue(any(z.get("op") == "connected" and z.get("src") == "vfu" for z in records))

    def test_gui_page_and_profile_images(self):
        s, html = self.k.get("/")
        self.assertEqual(s, 200)
        self.assertIn(b"/app.js", html)
        s, js = self.k.get("/app.js")
        self.assertIn(b"/ws", js)
        p = json.loads(self.k.get("/profile.json")[1])
        s, png = self.k.get("/p/" + p["image"]["file"])
        self.assertTrue(png.startswith(b"\x89PNG"))
        s, png = self.k.get("/p/" + p["pins"]["led"][0]["sprite"]["on"])
        self.assertTrue(png.startswith(b"\x89PNG"))

    def test_security_headers(self):
        with urllib.request.urlopen(self.k.url("/"), timeout=5) as r:
            self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
            self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
            self.assertEqual(r.headers["X-Frame-Options"], "DENY")

    def test_path_outside_profile_is_404(self):
        for path in ("/p/../../card.py", "/p/%2e%2e/%2e%2e/card.py", "/p//etc/passwd", "/p/overlay/../../../card.py"):
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.k.get(path)
            self.assertEqual(e.exception.code, 404, path)

    def _http(self, headers, path="/api/state"):
        z = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        return raw_http(self.k.port, f"GET {path} HTTP/1.1\r\n{z}Connection: close\r\n\r\n".encode()).split(b"\r\n")[0]

    def test_foreign_origin_and_host_are_refused(self):
        port = self.k.port
        self.assertIn(b" 200 ", self._http({"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}"}))
        self.assertIn(b" 200 ", self._http({"Host": f"localhost:{port}"}))
        self.assertIn(b" 403 ", self._http({"Host": f"127.0.0.1:{port}", "Origin": "http://evil.example"}))
        self.assertIn(b" 403 ", self._http({"Host": f"evil.example:{port}"}))          # DNS rebinding
        self.assertIn(b" 403 ", self._http({"Host": f"127.0.0.1:{port}", "Origin": "http://evil.example",
                                            "Upgrade": "websocket", "Connection": "Upgrade",
                                            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="}, "/ws"))

    def test_bad_button_input_is_400_and_card_survives(self):
        for body in (b'{"i": 9, "v": 1}', b"{}", b"not json", b"[1, 2]", b'{"i": "0", "v": 1}', b'{"i": 0, "v": 7}'):
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.k.post("/api/btn", None, raw=body)
            self.assertEqual(e.exception.code, 400, body)
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.k.post("/api/profile", {"profile": "../../etc"})
        self.assertEqual(e.exception.code, 400)
        self.assertEqual(self.c.read(IO_ID), 0x494F0001)

    def test_bad_ws_message_does_not_kill_card(self):
        ws = WsClient(self.k.port)
        try:
            ws.wait(lambda m: m["t"] == "profile")
            ws.send({"t": "btn", "i": 42, "v": 1})
            self.assertIn("button index", ws.wait(lambda m: m["t"] == "error")["error"])
        finally:
            ws.close()
        self.assertEqual(self.k.state()["btn"], 0)

    def test_oversized_body_is_refused(self):
        r = raw_http(self.k.port, f"POST /api/btn HTTP/1.1\r\nHost: 127.0.0.1:{self.k.port}\r\n"
                                  f"Content-Length: {10**9}\r\n\r\n".encode())
        self.assertIn(b" 413 ", r.split(b"\r\n")[0])

    def test_get_on_post_endpoint_is_405(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.k.get("/api/btn")
        self.assertEqual(e.exception.code, 405)

    def test_state_has_id_and_guest(self):
        st = self.k.state()
        self.assertEqual(st["id"], "cc00:cc00")
        self.assertTrue(st["guest"])
        self.assertEqual(st["level"], "target")


class TestBlink(unittest.TestCase):
    def test_blink_changes_led_without_guest_access(self):
        k = Running("--profile", "pcie")
        c = cmproto.Client(k.cmp_sock, 0xCC00CC00)
        try:
            per = int(31.25e6 / 8) & ~0xFF                    # 8 Hz
            c.write(BLINK, per | 0x01)
            c.read(SCRATCH)
            seen, end = set(), time.time() + 1.5
            while time.time() < end and len(seen) < 2:
                seen.add(k.state()["led"] & 1)
                time.sleep(0.02)
            self.assertEqual(seen, {0, 1})
        finally:
            c.close()
            k.close()


class TestProfiles(unittest.TestCase):
    def test_m2_eerie_id_and_wrong_hello(self):
        k = Running("--profile", "m2", "--variant", "eerie")
        try:
            with self.assertRaises((RuntimeError, EOFError, ConnectionResetError)):
                cmproto.Client(k.cmp_sock, 0xCC00CC00).close()
            c = cmproto.Client(k.cmp_sock, 0x13974D32)
            self.assertEqual(c.read(IO_ID), 0x494F0001)
            self.assertEqual(k.state()["id"], "1397:4d32")
            c.close()
        finally:
            k.close()

    def test_led_only_has_no_interrupt_and_led1(self):
        k = Running("--profile", "m2", "--level", "led_only")
        try:
            self.assertEqual(k.state()["led"], 0, "no guest -> no link -> LED0 off")
            c = cmproto.Client(k.cmp_sock, 0xCC00CC00)
            c.irq_mode("intx")
            c.write(IRQ_MASK, 0x7)
            c.write(LED, 1)                                  # blink.py: bit 0 -> physical LED1, LED0 = link_up
            c.read(SCRATCH)
            self.assertEqual(k.state()["led"], 0b11)
            self.assertEqual(k.state()["irq_mode"], "none")
            k.post("/api/btn", {"i": 0, "v": 1})
            self.assertIsNone(c.wait_irq(0.3))
            c.close()
        finally:
            k.close()

    def test_profile_change_exits_with_code_3(self):
        k = Running("--profile", "pcie")
        try:
            self.assertEqual(k.post("/api/profile", {"profile": "m2"})["profile"], "m2")
            self.assertEqual(k.p.wait(5), card.EXIT_PROFILE_CHANGE)
            with open(os.path.join(k.run, "profile.request")) as f:
                self.assertEqual(f.read().strip(), "m2")
        finally:
            k.close()

    def test_profile_file_reports_its_own_id(self):
        import shutil
        with tempfile.TemporaryDirectory() as t:
            dst = os.path.join(t, "mycard")
            shutil.copytree(os.path.join(ROOT, "profiles/ulx5m-m2"), dst)
            path = os.path.join(dst, "profile.json")
            with open(path) as f:
                p = json.load(f)
            p["id"] = "mycard"
            with open(path, "w") as f:
                json.dump(p, f)
            k = Running("--profile-file", path)
            try:
                self.assertEqual(k.state()["profile"], "mycard")
                self.assertEqual(json.loads(k.get("/api/profiles")[1])["active"], "mycard")
            finally:
                k.close()

    def test_default_run_is_private_mkdtemp(self):
        tmp = tempfile.mkdtemp()
        if len(tmp) > 60:                                    # unix socket paths are limited to ~107 bytes
            os.rmdir(tmp)
            tmp = tempfile.mkdtemp(dir="/tmp")
        try:
            env = dict(os.environ, XDG_RUNTIME_DIR=tmp)
            p = subprocess.Popen([sys.executable, os.path.join(ROOT, "card.py"), "--no-vfu", "--gui", "127.0.0.1:0",
                                  "--log", ""], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            deadline = time.time() + 10
            while time.time() < deadline and not any(d.startswith("pcie-emu-") for d in os.listdir(tmp)):
                time.sleep(0.05)
            d = os.path.join(tmp, next(d for d in os.listdir(tmp) if d.startswith("pcie-emu-")))
            self.assertEqual(os.stat(d).st_mode & 0o777, 0o700)
            deadline = time.time() + 10
            while time.time() < deadline and not os.path.exists(os.path.join(d, "cmp.sock")):
                time.sleep(0.05)
            self.assertEqual(os.stat(os.path.join(d, "cmp.sock")).st_mode & 0o077, 0)
            p.terminate()
            p.wait(5)
            p.stdout.close()
        finally:
            subprocess.run(["rm", "-rf", tmp])

    def test_foreign_run_directory_is_refused(self):
        for mode in (0o777, 0o755):
            with tempfile.TemporaryDirectory() as tmp:
                os.chmod(tmp, mode)
                r = subprocess.run([sys.executable, os.path.join(ROOT, "card.py"), "--no-vfu", "--gui", "127.0.0.1:0",
                                    "--log", "", "--run", tmp], capture_output=True, text=True, timeout=10)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("mode 0700", r.stdout + r.stderr)

    def test_vfu_args_from_profile(self):
        a = card.parse_args(["--profile", "m2", "--variant", "eerie", "--log", ""])
        arg = card.Card(a).vfu_args("/r/k.sock", "/r/cmp.sock")
        s = " ".join(arg)
        for part in ("--vid 0x1397", "--did 0x4d32", "--rev 0x01", "--ssvid 0x1397", "--bar0 0x1000", "--intx", "--msi"):
            self.assertIn(part, s)
        a = card.parse_args(["--profile", "pcie", "--level", "led_only", "--log", ""])
        arg = card.Card(a).vfu_args("/r/k.sock", "/r/cmp.sock")
        self.assertNotIn("--intx", arg)                      # the led_only core has neither INTx nor MSI
        self.assertNotIn("--msi", arg)


if __name__ == "__main__":
    unittest.main()
