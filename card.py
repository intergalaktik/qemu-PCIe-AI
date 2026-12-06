#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""card — PCIe card emulator for ulx5-PCIe-1x / ULX5M-M2.

One process (Python standard library only, Python >= 3.11):
  * the Model from card_desc.py (profile + register map) answers like the real card — or, with --backend rtl,
    the card's own RTL (generated card_io.sv under Verilator, rtl_backend.py, ADR-EMU-0002);
  * a CMP server (unix socket) for card_vfu (vfio-user -> QEMU) or a test client;
  * an HTTP + WebSocket GUI: board image, 8 LEDs follow the register, button click -> event;
  * a JSONL log of every access and event.

  python3 card.py --profile pcie|m2 [--variant eerie] [--level target|led_only|led_blink]
                  [--backend model|rtl] [--rtl-time step|real]
                  [--run DIR] [--gui 127.0.0.1:8765] [--gui-host NAME] [--log logs/] [--log-max-mb 100]
                  [--http-timeout 10] [--max-conn 32] [--no-vfu]

Exit code 3 = the GUI asked for another profile (written to DIR/profile.request); emu.sh then
restarts the card and QEMU with the new profile (the PCI ID is fixed while the guest runs).
"""
import argparse, asyncio, base64, collections, hashlib, json, os, signal, stat, struct, sys, tempfile, time
from urllib.parse import urlsplit, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import card_desc as cd  # noqa: E402
import cmproto  # noqa: E402

PROFILES = {"pcie": "profiles/ulx5-pcie-1x/profile.json", "m2": "profiles/ulx5m-m2/profile.json"}
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".json": "application/json",
        ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
GUI_FILES = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/style.css": "style.css"}
EXIT_PROFILE_CHANGE = 3
MAX_BODY = 64 * 1024          # HTTP request body and WebSocket message limit
WS_MAX_BUFFER = 1024 * 1024   # a GUI client with more than this waiting to be sent is too slow: it is closed
WILDCARD = ("0.0.0.0", "::")
SECURITY_HEADERS = ("X-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\nReferrer-Policy: no-referrer\r\n"
                    "Content-Security-Policy: default-src 'self'; img-src 'self'; connect-src 'self'; "
                    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'\r\n")
STATUS_TEXT = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
               413: "Payload Too Large", 500: "Internal Server Error", 503: "Service Unavailable"}


class BadRequest(ValueError):
    pass


class Log:
    """JSONL file + forwarding of every line to the GUI. The guest decides how much is logged, so the file is
    bounded: at max_bytes it is renamed to NAME.1 (replacing an older NAME.1) and a new file is started —
    the log never takes more than 2 x max_bytes of disk (0 = no limit)."""

    def __init__(self, path, on_line, max_bytes=0):
        self.f = open(path, "a", encoding="utf-8") if path else None
        self.path, self.on_line, self.max_bytes = path, on_line, max_bytes
        self.size = self.f.tell() if self.f else 0

    def write(self, s):
        if self.f:
            b = len(s.encode("utf-8"))
            if self.max_bytes and self.size + b > self.max_bytes and self.size:
                self.f.close()
                os.replace(self.path, self.path + ".1")
                self.f = open(self.path, "w", encoding="utf-8")
                note = json.dumps({"t": json.loads(s.splitlines()[0]).get("t"), "src": "card", "op": "log_rotated",
                                   "v": os.path.basename(self.path) + ".1"}) + "\n"
                self.f.write(note)
                self.size = len(note)
            self.f.write(s)
            self.f.flush()
            self.size += b
        for line in s.splitlines():
            if line.strip():
                self.on_line(json.loads(line))

    def add(self, t0, **kv):
        self.write(json.dumps({"t": round(time.monotonic() - t0, 6), **kv}, ensure_ascii=False) + "\n")


class Card:
    def __init__(self, a):
        self.a = a
        path = a.profile_file or os.path.join(HERE, PROFILES[a.profile])
        self.desc = cd.load(path, a.variant)
        self.p = self.desc["profile"]
        self.profile_id = self.p["id"] if a.profile_file else a.profile
        self.dir = self.desc["dir"]
        pc = self.p["pcie"]
        self.vid, self.did = cd.num(pc["vendor_id"]), cd.num(pc["device_id"])
        self.ws = set()                         # open GUI clients (asyncio.StreamWriter)
        self.conns = 0                          # open HTTP + WebSocket connections (--max-conn)
        self.recent = collections.deque(maxlen=200)     # last log records, replayed to a GUI that connects later
        self.cmp_w = None                       # CMP connection to card_vfu
        self.guest_connected = False
        self.t0 = time.monotonic()
        if a.log:
            os.makedirs(a.log, exist_ok=True)
        name = f"card-{self.profile_id}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        self.log = Log(os.path.join(a.log, name) if a.log else None, self._log_gui, int(a.log_max_mb * 1024 * 1024))
        if a.backend == "rtl":
            import rtl_backend
            witness = os.path.join(a.log, "rtl-" + name[len("card-"):]) if a.log else None   # what the RTL saw
            self.model = rtl_backend.RtlBackend(self.desc, level=a.level, on_event=self._event, log=self.log,
                                                time_mode=a.rtl_time, witness_log=witness)
        else:
            self.model = cd.Model(self.desc, level=a.level, on_event=self._event, log=self.log)
        self.model.set_link(False)
        self.level = self.model.level
        lvl = self.desc["maps"][0].get("levels", {}).get(self.level, {})
        self.has_irq = lvl.get("interrupts", True)
        self.last_irq = None
        self.vfu = None
        self.exit_code = 0

    # ---------------------------------------------------------------- model -> outside
    def _event(self, d):
        if d["kind"] == "led":
            self._gui({"t": "led", "v": d["led"]})
        elif d["kind"] == "irq":
            if d["mode"] == "msi":
                self._cmp(cmproto.frame(cmproto.IRQ, cmproto.IRQ_MSI, d.get("vector", 0)))
                self.last_irq = {"t": "irq", "mode": "msi", "vector": 0}
            else:
                self._cmp(cmproto.frame(cmproto.IRQ, cmproto.IRQ_INTX_ASSERT if d["level"] else cmproto.IRQ_INTX_DEASSERT))
                self.last_irq = {"t": "irq", "mode": "intx", "level": d["level"]}
            self._gui(self.last_irq)

    def _cmp(self, b):
        if self.cmp_w is not None:
            self.cmp_w.write(b)

    def _log_gui(self, z):
        self.recent.append(z)
        self._gui({"t": "log", "e": z})

    def _gui(self, msg):
        if not self.ws:
            return
        fr = ws_frame(json.dumps(msg, ensure_ascii=False).encode())
        for w in list(self.ws):
            try:
                if w.transport.get_write_buffer_size() > WS_MAX_BUFFER:   # the client does not read: drop it
                    raise BufferError
                w.write(fr)
            except Exception:
                self.ws.discard(w)
                w.close()

    def state(self):
        m = self.model
        return {"t": "state", "profile": self.profile_id, "name": self.p["name"], "level": self.level,
                "led": m.led(), "btn": m.btn, "irq_mode": m.irq_mode, "guest": self.guest_connected,
                "link": self.guest_connected, "counters": dict(m.cnt), "id": f"{self.vid:04x}:{self.did:04x}",
                "log": os.path.basename(self.log.path) if self.log.path else None}

    def _set_guest(self, up):
        self.guest_connected = up
        self.model.set_link(up)

    # ---------------------------------------------------------------- CMP server
    async def cmp_conn(self, r, w):
        try:
            k = cmproto.parse(await r.readexactly(24))
            if k["type"] != cmproto.HELLO or k["addr"] != cmproto.VERSION or k["data"] != (self.vid << 16 | self.did):
                self.log.add(self.t0, src="card", op="cmp_rejected", v=str(k))
                w.close()
                return
            w.write(cmproto.frame(cmproto.HELLO, cmproto.VERSION, self.vid << 16 | self.did))
            if self.cmp_w is not None:
                self.cmp_w.close()
            self.cmp_w = w
            self._set_guest(True)
            self.log.add(self.t0, src="vfu", op="connected", v=f"{self.vid:04x}:{self.did:04x}")
            self._gui(self.state())
            while True:
                k = cmproto.parse(await r.readexactly(24))
                t = k["type"]
                if t == cmproto.RD:
                    v = self.model.read(k["bar"], k["addr"], k["size"])
                    w.write(cmproto.frame(cmproto.RD_RESP, k["addr"], v, k["size"], k["seq"]))
                elif t == cmproto.WR:
                    self.model.write(k["bar"], k["addr"], k["data"], k["size"])
                elif t == cmproto.IRQ_MODE:
                    n = cmproto.MODES.get(k["data"], "none")
                    if not self.has_irq:
                        n = "none"
                    self.log.add(self.t0, src="vfu", op="cfg", reg="irq_mode", v=n)
                    self.model.set_irq_mode(n)
                    self._gui(self.state())
                elif t == cmproto.RESET:
                    self.log.add(self.t0, src="vfu", op="reset", v=k["addr"])
                    self.model.reset()
                    self.model.set_irq_mode("none")
                    self._gui(self.state())
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            if self.cmp_w is w:
                self.cmp_w = None
                self._set_guest(False)
                self.log.add(self.t0, src="vfu", op="disconnected")
                self._gui(self.state())
            w.close()

    # ---------------------------------------------------------------- HTTP + WebSocket
    async def http_conn(self, r, w):
        if self.conns >= self.a.max_conn:
            return await self._reply(w, 503, "text/plain; charset=utf-8", b"too many connections")
        self.conns += 1
        try:
            await self._http_conn(r, w)
        finally:
            self.conns -= 1

    async def _http_conn(self, r, w):
        timeout = self.a.http_timeout          # a client that does not finish its request in time is dropped
        try:
            req = (await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout)).decode("latin-1")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionResetError, TimeoutError):
            w.close()
            return
        first, *hdr = req.split("\r\n")
        try:
            method, path, _ = first.split(" ", 2)
        except ValueError:
            w.close()
            return
        h = {}
        for line in hdr:
            if ":" in line:
                k, v = line.split(":", 1)
                h[k.strip().lower()] = v.strip()
        u = urlsplit(path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            length = int(h.get("content-length", "0") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            return await self._reply(w, 413 if length > MAX_BODY else 400, "text/plain; charset=utf-8", b"bad body length")
        try:
            body = await asyncio.wait_for(r.readexactly(length), timeout) if length else b""
        except (asyncio.IncompleteReadError, ConnectionResetError, TimeoutError):
            w.close()
            return
        refused = self.refused(h)
        if refused:
            self.log.add(self.t0, src="card", op="rejected", v=refused, reg=u.path)
            return await self._reply(w, 403, "text/plain; charset=utf-8", refused.encode())
        if u.path == "/ws" and "websocket" in h.get("upgrade", "").lower() and "sec-websocket-key" in h:
            return await self.ws_conn(r, w, h)
        try:
            status, ctype, content = self.http_response(method, u.path, q, body)
        except BadRequest as e:
            status, ctype, content = 400, "application/json", json.dumps({"error": str(e)}).encode()
        except Exception as e:  # pragma: no cover - keep the server alive
            status, ctype, content = 500, "text/plain; charset=utf-8", f"error: {type(e).__name__}".encode()
        await self._reply(w, status, ctype, content)

    async def _reply(self, w, status, ctype, content):
        w.write(f"HTTP/1.1 {status} {STATUS_TEXT.get(status, 'X')}\r\nContent-Type: {ctype}\r\n"
                f"Content-Length: {len(content)}\r\nCache-Control: no-store\r\n{SECURITY_HEADERS}"
                f"Connection: close\r\n\r\n".encode() + content)
        try:
            await w.drain()
        except (ConnectionResetError, BrokenPipeError):
            pass
        finally:
            w.close()

    def refused(self, h):
        """The GUI has no password, so a browser must not become a bridge for someone else's web page: Host must
        be an address we listen on (DNS rebinding protection) and Origin, if the browser sends one, must equal
        Host (cross-site WebSocket/POST protection). Clients without Origin (gui_click.py, tests, curl) pass."""
        host = h.get("host", "")
        name = urlsplit("//" + host).hostname or ""
        if name not in self.allowed_hosts:
            return f"Host {host} is not allowed (see --gui-host)"
        origin = h.get("origin")
        if origin and urlsplit(origin).netloc != host:
            return f"Origin {origin} does not match Host {host}"
        return ""

    def http_response(self, method, path, q, body):
        j = lambda o, s=200: (s, "application/json", json.dumps(o, ensure_ascii=False).encode())  # noqa: E731
        if path in GUI_FILES and method == "GET":
            f = GUI_FILES[path]
            with open(os.path.join(HERE, "gui", f), "rb") as fh:
                return 200, MIME[os.path.splitext(f)[1]], fh.read()
        if path == "/profile.json":
            return j(self.p)
        if path == "/api/state":
            return j(self.state())
        if path == "/api/profiles":
            return j({"active": self.profile_id, "profiles": list(PROFILES)})
        if path == "/api/btn":
            if method != "POST":
                return j({"error": "use POST"}, 405)
            d = json_object(body)
            self.button(d.get("i"), d.get("v"))
            return j(self.state())
        if path == "/api/profile":
            if method != "POST":
                return j({"error": "use POST"}, 405)
            new = json_object(body).get("profile")
            if new not in PROFILES:
                return j({"error": f"unknown profile {new!r}"}, 400)
            self.change_profile(new)
            return j({"ok": True, "profile": new})
        if path.startswith("/p/"):                                 # profile files (image, overlays)
            full = os.path.realpath(os.path.join(self.dir, path[3:].lstrip("/")))
            if os.path.commonpath([full, os.path.realpath(self.dir)]) != os.path.realpath(self.dir) \
                    or not os.path.isfile(full):
                return 404, "text/plain", b"not found"
            with open(full, "rb") as fh:
                return 200, MIME.get(os.path.splitext(full)[1].lower(), "application/octet-stream"), fh.read()
        return 404, "text/plain", b"not found"

    async def ws_conn(self, r, w, h):
        key = base64.b64encode(hashlib.sha1((h["sec-websocket-key"] + WS_GUID).encode()).digest()).decode()
        w.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                 f"Sec-WebSocket-Accept: {key}\r\n\r\n").encode())
        self.ws.add(w)
        w.write(ws_frame(json.dumps({"t": "profile", "profile": self.p, "id": self.profile_id,
                                     "image": "/p/" + self.p["image"]["file"], "level": self.level,
                                     "profiles": list(PROFILES)}, ensure_ascii=False).encode()))
        w.write(ws_frame(json.dumps(self.state()).encode()))
        w.write(ws_frame(json.dumps({"t": "led", "v": self.model.led()}).encode()))
        for z in list(self.recent):
            w.write(ws_frame(json.dumps({"t": "log", "e": z}, ensure_ascii=False).encode()))
        try:
            while True:
                op, data = await ws_read(r)
                if op == 8:
                    break
                if op == 9:
                    w.write(ws_frame(data, 0xA))
                    continue
                if op != 1:
                    continue
                try:
                    d = json_object(data)
                    if d.get("t") == "btn":
                        self.button(d.get("i"), d.get("v"))
                    elif d.get("t") == "profile" and d.get("profile") in PROFILES:
                        self.change_profile(d["profile"])
                except BadRequest as e:
                    w.write(ws_frame(json.dumps({"t": "error", "error": str(e)}).encode()))
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError, BadRequest):
            pass
        finally:
            self.ws.discard(w)
            w.close()

    # ---------------------------------------------------------------- actions
    def button(self, i, v):
        n = len(self.p["pins"]["btn"])
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < n:
            raise BadRequest(f"button index must be an integer 0..{n - 1}")
        if v not in (0, 1, True, False):
            raise BadRequest("button value must be 0 or 1")
        self.model.set_button(i, bool(v))
        self._gui({"t": "btn", "v": self.model.btn})
        self._gui(self.state())

    def change_profile(self, new):
        if self.a.run:
            with open(os.path.join(self.a.run, "profile.request"), "w") as f:
                f.write(new + "\n")
        self.log.add(self.t0, src="gui", op="profile", v=new)
        self._gui({"t": "restart", "profile": new})
        self.exit_code = EXIT_PROFILE_CHANGE
        asyncio.get_running_loop().call_later(0.3, self.stop.set)

    async def tick(self):
        """Blinking (BLINK) and GUI refresh: the model is refreshed up to 60 times per second."""
        n, last = 0, None
        while True:
            await asyncio.sleep(1 / 60)
            self.model.refresh()
            n += 1
            if n % 15 == 0 and self.ws:                 # counters in the GUI: <= 4 messages/s, only on change
                st = self.state()
                if st != last:
                    last = st
                    self._gui(st)

    # ---------------------------------------------------------------- startup
    def vfu_args(self, vfu_sock, cmp_sock):
        pc = self.p["pcie"]
        bar0 = next(b for b in pc["bar"] if b["index"] == 0)
        arg = [self.a.vfu_bin, "--vfu", vfu_sock, "--cmp", cmp_sock,
               "--vid", hex(self.vid), "--did", hex(self.did), "--rev", pc.get("revision", "0"),
               "--class", pc.get("class_code", "0xFF0000"), "--ssvid", pc.get("subsys_vendor_id", "0"),
               "--ssid", pc.get("subsys_id", "0"), "--bar0", bar0["size"],
               "--speed", "2" if pc.get("link", {}).get("speed_gts", 2.5) >= 5 else "1",
               "--width", str(pc.get("link", {}).get("width", 1))]
        irq = pc.get("interrupts", {})
        if self.has_irq and irq.get("intx"):
            arg.append("--intx")
        if self.has_irq and irq.get("msi_vectors", 0):
            arg.append("--msi")
        if self.a.verbose:
            arg.append("--verbose")
        return arg

    async def run(self):
        run = self.a.run
        if run is None:                          # private (0700) socket directory, not a predictable path in /tmp
            run = self.a.run = tempfile.mkdtemp(prefix="pcie-emu-", dir=os.environ.get("XDG_RUNTIME_DIR"))
        os.makedirs(run, mode=0o700, exist_ok=True)
        st = os.lstat(run)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise SystemExit(f"card: --run {run} must be a directory owned by me with mode 0700 (no access for others)")
        cmp_sock, vfu_sock = os.path.join(run, "cmp.sock"), os.path.join(run, "card.sock")
        if len(cmp_sock.encode()) > 100:
            raise SystemExit(f"card: --run {run} is too long for a unix socket path (keep it under ~90 characters)")
        for s in (cmp_sock, vfu_sock):
            if os.path.exists(s):
                os.unlink(s)
        self.stop = asyncio.Event()
        old = os.umask(0o077)
        try:
            cmp_srv = await asyncio.start_unix_server(self.cmp_conn, cmp_sock)
        finally:
            os.umask(old)
        host, port = gui_addr(self.a.gui)
        self.allowed_hosts = {"127.0.0.1", "localhost", "::1", host} | set(self.a.gui_host or [])
        http_srv = await asyncio.start_server(self.http_conn, host, port)
        port = http_srv.sockets[0].getsockname()[1]
        with open(os.path.join(run, "gui.port"), "w") as f:
            f.write(f"{port}\n")
        self.log.add(self.t0, src="card", op="start", v=self.profile_id, reg=self.level, backend=self.a.backend)
        print(f"card: {self.p['name']} ({self.profile_id}, {self.vid:04x}:{self.did:04x}, level {self.level}, "
              f"backend {self.a.backend}{' ' + self.a.rtl_time if self.a.backend == 'rtl' else ''})", flush=True)
        print(f"card: GUI http://{host}:{port}/   CMP {cmp_sock}", flush=True)
        print(f"card: log {self.log.path}", flush=True)
        if host in WILDCARD:
            print("card: WARNING: the GUI has no password and now listens on every network interface; allowed Host "
                  f"names: {', '.join(sorted(self.allowed_hosts))}", flush=True)
        if not self.a.no_vfu:
            arg = self.vfu_args(vfu_sock, cmp_sock)
            self.vfu = await asyncio.create_subprocess_exec(*arg)
            print(f"card: card_vfu pid {self.vfu.pid}, QEMU socket {vfu_sock}", flush=True)
        tick = asyncio.create_task(self.tick())
        loop = asyncio.get_running_loop()
        for s in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(s, self.stop.set)
        await self.stop.wait()
        tick.cancel()
        if self.vfu and self.vfu.returncode is None:
            self.vfu.terminate()
            await self.vfu.wait()
        cmp_srv.close()
        http_srv.close()
        self.log.add(self.t0, src="card", op="stop", v=self.exit_code)
        if hasattr(self.model, "close"):
            self.model.close()
        return self.exit_code


def gui_addr(gui):
    """'HOST:PORT' or '[V6]:PORT' -> (host, port); an empty host means 127.0.0.1."""
    host, _, port = gui.rpartition(":")
    return host.strip("[]") or "127.0.0.1", int(port)


def json_object(data):
    try:
        d = json.loads(data or b"{}")
    except (ValueError, UnicodeDecodeError):
        raise BadRequest("body is not valid JSON") from None
    if not isinstance(d, dict):
        raise BadRequest("body must be a JSON object")
    return d


# -------------------------------------------------------------------- WebSocket frames (RFC 6455)
def ws_frame(data, op=1):
    n = len(data)
    if n < 126:
        z = struct.pack("!BB", 0x80 | op, n)
    elif n < 65536:
        z = struct.pack("!BBH", 0x80 | op, 126, n)
    else:
        z = struct.pack("!BBQ", 0x80 | op, 127, n)
    return z + data


async def ws_read(r):
    b0, b1 = await r.readexactly(2)
    op, n = b0 & 0x0F, b1 & 0x7F
    if n == 126:
        n = struct.unpack("!H", await r.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", await r.readexactly(8))[0]
    if n > MAX_BODY:
        raise BadRequest("WebSocket message too large")
    mask = await r.readexactly(4) if b1 & 0x80 else b"\0\0\0\0"
    d = bytearray(await r.readexactly(n))
    for i in range(n):
        d[i] ^= mask[i & 3]
    return op, bytes(d)


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--profile", choices=list(PROFILES), default="pcie")
    p.add_argument("--profile-file", help="path to your own profile.json (a new card); replaces --profile")
    p.add_argument("--variant")
    p.add_argument("--level", choices=["target", "led_only", "led_blink"])
    p.add_argument("--backend", "--pozadina", choices=["model", "rtl"], default="model",
                   help="model = card_desc.Model (Python); rtl = the generated card_io.sv under Verilator (rtl/card_io)")
    p.add_argument("--rtl-time", choices=["step", "real"], default="real",
                   help="RTL clock: real = runs with wall time (BLINK blinks); step = only while a request is handled "
                        "(deterministic, for log comparisons)")
    p.add_argument("--run", help="socket directory (default: a new private mkdtemp)")
    p.add_argument("--gui", default="127.0.0.1:8765", help="HOST:PORT (port 0 = any free port)")
    p.add_argument("--gui-host", action="append",
                   help="extra allowed name in the Host header; required with --gui 0.0.0.0:PORT (e.g. the machine name)")
    p.add_argument("--log", default=os.path.join(HERE, "logs"), help="log directory ('' = no log file)")
    p.add_argument("--log-max-mb", type=float, default=100,
                   help="the log file is rotated at this size, one old file is kept (default 100; 0 = no limit)")
    p.add_argument("--http-timeout", type=float, default=10, help="seconds a client has to send its request (default 10)")
    p.add_argument("--max-conn", type=int, default=32, help="open HTTP + WebSocket connections at most (default 32)")
    p.add_argument("--vfu-bin", default=os.path.join(HERE, "vfu", "card_vfu"))
    p.add_argument("--no-vfu", action="store_true", help="no vfio-user server (test CMP client instead)")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv=None):
    a = parse_args(argv)
    try:
        host, _ = gui_addr(a.gui)
    except ValueError:
        print(f"card: --gui {a.gui} is not HOST:PORT", file=sys.stderr)
        return 2
    if host in WILDCARD and not a.gui_host:
        print(f"card: --gui {a.gui} listens on every network interface and the GUI has no password; name the address "
              "you will open in the browser with --gui-host (e.g. --gui-host $(hostname)), or keep the default "
              "--gui 127.0.0.1:8765", file=sys.stderr)
        return 2
    try:
        k = Card(a)
    except (cd.DescError, OSError, ValueError, KeyError) as e:
        print(f"card: invalid profile:\n{e}", file=sys.stderr)
        return 2
    except RuntimeError as e:                    # rtl_backend.RtlError: no Verilator build, wrong profile for RTL
        print(f"card: RTL backend: {e}", file=sys.stderr)
        return 2
    return asyncio.run(k.run())


if __name__ == "__main__":
    sys.exit(main())
