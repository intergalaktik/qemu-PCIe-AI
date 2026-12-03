#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Hardening tests (SECURITY.md): guest network isolation, bounded log, HTTP/WebSocket limits, --gui 0.0.0.0,
pinned guest image, guest password check, no absolute paths in the API.
  python3 -m unittest -v tests.test_hardening"""
import json, os, re, socket, subprocess, sys, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
import card  # noqa: E402
import cmproto  # noqa: E402
from test_card import Running, WsClient  # noqa: E402

LED = 0x100


def emu_net_args(env_net):
    """The QEMU network arguments emu.sh would use for EMU_NET=env_net (net_args() from emu.sh, run on its own)."""
    script = ('eval "$(sed -n \'/^net_args() {/,/^}/p\' "$1/emu.sh")"; net_args 2>&1')
    env = {k: v for k, v in os.environ.items() if k != "EMU_NET"}
    if env_net is not None:
        env["EMU_NET"] = env_net
    return subprocess.run(["bash", "-c", script, "-", ROOT], env=env, capture_output=True, text=True, timeout=10)


class TestGuestNetwork(unittest.TestCase):
    """M1: by default the guest must not reach the host's loopback services through QEMU user networking."""

    def test_default_is_restricted(self):
        r = emu_net_args(None)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("restrict=on", r.stdout)

    def test_none_has_no_nic(self):
        r = emu_net_args("none")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("-nic none", r.stdout)
        self.assertNotIn("-netdev", r.stdout)

    def test_user_is_explicit_and_warns(self):
        r = emu_net_args("user")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("-netdev user,id=n0 ", r.stdout + " ")
        self.assertNotIn("restrict=on", r.stdout)
        self.assertIn("WARNING", r.stdout)
        self.assertIn("10.0.2.2", r.stdout)

    def test_unknown_value_is_refused(self):
        self.assertNotEqual(emu_net_args("bridge").returncode, 0)

    def test_guest_needs_no_network_to_provision(self):
        """cloud-init must not install anything (pciutils is in the Debian generic image)."""
        with open(os.path.join(ROOT, "emu.sh")) as f:
            s = f.read()
        self.assertNotRegex(s, r"(?m)^packages:")
        self.assertNotRegex(s, r"(?m)^package_update: *true")


class TestGuestPassword(unittest.TestCase):
    """I1: EMU_GUEST_PASSWORD goes into YAML; characters that could break it are refused."""

    def test_quote_in_password_is_refused(self):
        for bad in ('a"b', "a\nb", "a b", "x'y", "a\\b"):
            with self.subTest(bad=bad):
                r = subprocess.run([os.path.join(ROOT, "emu.sh"), "--no-qemu"], capture_output=True, text=True,
                                   env=dict(os.environ, EMU_GUEST_PASSWORD=bad), timeout=10)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("EMU_GUEST_PASSWORD", r.stderr)


class TestLogLimit(unittest.TestCase):
    """L1: the JSONL log is bounded: rotated once at --log-max-mb, so the disk use is at most 2x the limit."""

    def test_log_rotates_at_limit(self):
        k = Running("--log-max-mb", "0.02")                 # 20 kB
        try:
            c = cmproto.Client(k.cmp_sock, 0xCC00CC00)
            for i in range(2000):                            # ~200 kB of log records
                c.write(LED, i & 0xFF)
            c.read(LED)
            c.close()
            files = sorted(os.listdir(k.log))
            self.assertEqual(len(files), 2, files)
            self.assertTrue(any(f.endswith(".jsonl.1") for f in files), files)
            limit = 0.02 * 1024 * 1024
            for f in files:
                self.assertLessEqual(os.path.getsize(os.path.join(k.log, f)), limit + 512, f)
            cur = next(f for f in files if f.endswith(".jsonl"))
            with open(os.path.join(k.log, cur)) as fh:
                first = json.loads(fh.readline())
            self.assertEqual(first["op"], "log_rotated")
        finally:
            k.close()

    def test_default_limit_is_set(self):
        self.assertGreater(card.parse_args([]).log_max_mb, 0)


class TestHttpLimits(unittest.TestCase):
    """L2: a slow or idle client is dropped after --http-timeout; at most --max-conn connections at once."""

    def test_half_open_request_is_closed(self):
        k = Running("--http-timeout", "1")
        try:
            s = socket.create_connection(("127.0.0.1", k.port), timeout=5)
            s.sendall(b"GET / HTTP/1.1\r\n")               # never finishes the header
            t = time.time()
            self.assertEqual(s.recv(100), b"")
            self.assertLess(time.time() - t, 4)
            s.close()
        finally:
            k.close()

    def test_connection_limit(self):
        k = Running("--max-conn", "4", "--http-timeout", "30")
        try:
            held = [socket.create_connection(("127.0.0.1", k.port), timeout=5) for _ in range(4)]
            for s in held:
                s.sendall(b"GET / HTTP/1.1\r\n")
            time.sleep(0.3)
            extra = socket.create_connection(("127.0.0.1", k.port), timeout=5)
            extra.sendall(f"GET /api/state HTTP/1.1\r\nHost: 127.0.0.1:{k.port}\r\n\r\n".encode())
            self.assertIn(extra.recv(100).split(b"\r\n")[0], (b"", b"HTTP/1.1 503 Service Unavailable"))
            extra.close()
            for s in held:
                s.close()
            time.sleep(0.3)
            self.assertEqual(k.state()["profile"], "pcie")   # the slots are free again
        finally:
            k.close()


class FakeTransport:
    def __init__(self, buffered):
        self.buffered = buffered

    def get_write_buffer_size(self):
        return self.buffered


class FakeWriter:
    def __init__(self, buffered):
        self.transport, self.data, self.closed = FakeTransport(buffered), [], False

    def write(self, b):
        self.data.append(b)

    def close(self):
        self.closed = True


class TestWsBackpressure(unittest.TestCase):
    """L3: a WebSocket client that does not read is closed once more than 1 MiB waits for it."""

    def test_slow_client_is_closed_fast_one_kept(self):
        k = card.Card(card.parse_args(["--log", ""]))
        slow, fast = FakeWriter(card.WS_MAX_BUFFER + 1), FakeWriter(0)
        k.ws |= {slow, fast}
        k._gui({"t": "led", "v": 1})
        self.assertTrue(slow.closed)
        self.assertNotIn(slow, k.ws)
        self.assertIn(fast, k.ws)
        self.assertEqual(len(fast.data), 1)
        self.assertEqual(card.WS_MAX_BUFFER, 1024 * 1024)

    def test_real_client_still_works(self):
        k = Running()
        try:
            ws = WsClient(k.port)
            ws.wait(lambda m: m["t"] == "profile")
            ws.close()
        finally:
            k.close()


class TestGuiOnAllInterfaces(unittest.TestCase):
    """L4: --gui 0.0.0.0 without --gui-host is refused (no Host check would remain)."""

    def run_card(self, *arg):
        return subprocess.run([sys.executable, os.path.join(ROOT, "card.py"), "--no-vfu", "--log", "", *arg],
                              capture_output=True, text=True, timeout=10)

    def test_wildcard_bind_without_gui_host_is_refused(self):
        for addr in ("0.0.0.0:0", "[::]:0"):
            with self.subTest(addr=addr):
                r = self.run_card("--gui", addr)
                self.assertEqual(r.returncode, 2)
                self.assertIn("--gui-host", r.stderr)

    def test_wildcard_bind_with_gui_host_checks_host(self):
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "card.py"), "--no-vfu", "--log", "",
                              "--gui", "0.0.0.0:0", "--gui-host", "emu-box"], stdout=subprocess.PIPE, text=True)
        try:
            line = ""
            while "GUI http" not in line:
                line = p.stdout.readline()
                self.assertTrue(line, "card did not start")
            port = int(re.search(r":(\d+)/", line).group(1))

            def status(host):
                s = socket.create_connection(("127.0.0.1", port), timeout=5)
                s.sendall(f"GET /api/state HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n".encode())
                r = s.recv(100).split(b"\r\n")[0]
                s.close()
                return r
            self.assertIn(b" 200 ", status("emu-box"))
            self.assertIn(b" 403 ", status("evil.example"))
        finally:
            p.terminate()
            p.wait(5)
            p.stdout.close()


class TestNoAbsolutePaths(unittest.TestCase):
    """I2: /api/state names the log file, not its absolute path (it would reveal the user name)."""

    def test_state_log_is_a_file_name(self):
        k = Running()
        try:
            name = k.state()["log"]
            self.assertNotIn("/", name)
            self.assertTrue(os.path.isfile(os.path.join(k.log, name)))
        finally:
            k.close()


class TestPinnedGuestImage(unittest.TestCase):
    """L5: deps.sh downloads a dated Debian cloud image and checks it against SHA512 values kept in this repo."""

    def test_release_and_hashes_are_pinned(self):
        with open(os.path.join(ROOT, "deps.sh")) as f:
            s = f.read()
        rel = re.search(r"^GUEST_IMAGE_RELEASE=(\d{8}-\d+)$", s, re.M)
        self.assertTrue(rel, "GUEST_IMAGE_RELEASE=YYYYMMDD-N")
        for arch in ("amd64", "arm64"):
            self.assertRegex(s, rf"(?m)^GUEST_IMAGE_SHA512_{arch}=[0-9a-f]{{128}}$")
        self.assertNotRegex(s, r"(?m)^U=.*latest")


if __name__ == "__main__":
    unittest.main()
