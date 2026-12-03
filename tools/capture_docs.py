#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Take the documentation screenshots from a running emulator (QEMU guest + GUI), so that every image in
docs/images/ is reproducible.

It starts ./emu.sh, logs in on the guest serial console, types the commands from the docs (lspci, blink.py,
led_chaser.py, button_event.py), presses the board buttons with the mouse in Chromium and screenshots the GUI.
Terminal images are the real byte stream of the serial console (or of a host command) replayed through the
pyte VT100 emulator and drawn as a terminal window.

  pip install playwright pyte && python3 -m playwright install chromium
  python3 tools/capture_docs.py --out docs/images [--profiles pcie,m2] [--host-log 'TITLE=FILE' ...]
  python3 tools/capture_docs.py --profiles '' --host-log 'host terminal — make test=test.log'   # no QEMU guest
Needs ./deps.sh to have run (QEMU, card_vfu, guest image). Takes 5–15 minutes under TCG."""
import argparse, html, json, os, re, secrets, socket, subprocess, sys, tempfile, threading, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
from playwright.sync_api import expect, sync_playwright  # noqa: E402
import pyte  # noqa: E402

COLS, ROWS = 110, 34
PALETTE = {"black": "#1b1d21", "red": "#e06c6c", "green": "#8fcf7f", "brown": "#e8c37a", "yellow": "#e8c37a",
           "blue": "#6cb6ff", "magenta": "#c792ea", "cyan": "#7fd1d1", "white": "#d9d6cf", "default": "#d9d6cf"}


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Console:
    """emu.sh with the guest serial console on a pipe; everything QEMU prints is kept in self.raw."""

    def __init__(self, args, env, path):
        self.raw = bytearray()
        self.f = open(path, "wb")
        self.p = subprocess.Popen(args, cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT)
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        while True:
            b = self.p.stdout.read1(65536)
            if not b:
                break
            self.raw += b
            self.f.write(b)
            self.f.flush()

    def text(self, start=0):
        t = self.raw[start:].decode("utf-8", "replace").replace("\r", "")
        return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", t)       # bash on a tty wraps prompts in escape sequences

    def wait(self, regex, timeout, start=0):
        end = time.time() + timeout
        while time.time() < end:
            if re.search(regex, self.text(start), re.M):
                return True
            if self.p.poll() is not None:
                raise RuntimeError("emu.sh exited:\n" + self.text()[-3000:])
            time.sleep(0.5)
        raise TimeoutError(f"'{regex}' did not appear in {timeout} s:\n" + self.text(start)[-2000:])

    def type(self, s, delay=0.03):
        for ch in s:                                 # one character at a time, like a person (serial console)
            self.p.stdin.write(ch.encode())
            self.p.stdin.flush()
            time.sleep(delay)

    def run(self, cmd, timeout=120):
        """Type a command, wait for the next prompt; returns the offset where the command started."""
        start = len(self.raw)
        self.type(cmd + "\n")
        self.wait(r"root@emu-guest:[^\n]*# $", timeout, start + len(cmd) + 1)
        return self.prompt_before(start)

    def prompt_before(self, pos):
        """Offset of the shell prompt line that precedes pos, so a terminal image starts with the prompt."""
        i = self.raw.rfind(b"root@emu-guest:", 0, pos)
        j = self.raw.rfind(b"\n", 0, i) if i >= 0 else -1
        return j + 1 if i >= 0 else pos

    def stop(self):
        if self.p.poll() is None:
            self.p.stdin.write(b"\x01x")             # Ctrl-a x quits QEMU
            self.p.stdin.flush()
            try:
                self.p.wait(30)
            except subprocess.TimeoutExpired:
                self.p.terminate()
                self.p.wait(30)
        self.f.close()


def term_html(data, title, cols=COLS, rows=ROWS, trim=True):
    """Replay bytes through a VT100 emulator and return an HTML terminal window."""
    screen = pyte.HistoryScreen(cols, rows, history=2000)
    stream = pyte.ByteStream(screen)
    stream.feed(data.replace(b"\n", b"\r\n") if b"\r\n" not in data else data)
    lines = [screen.buffer[y] for y in range(rows)]
    if trim:
        while lines and not "".join(lines[-1][x].data for x in range(cols)).strip():
            lines.pop()
    out = []
    for line in lines:
        row, cur, buf = [], None, ""
        for x in range(cols):
            c = line[x]
            style = (PALETTE.get(c.fg, c.fg if re.fullmatch(r"[0-9a-f]{6}", c.fg) else PALETTE["default"]), c.bold)
            if style != cur and buf:
                row.append((cur, buf))
                buf = ""
            cur = style
            buf += c.data
        row.append((cur, buf))
        out.append("".join(f'<span style="color:{fg if fg.startswith("#") else "#" + fg};'
                           f'{"font-weight:700;" if b else ""}">{html.escape(t)}</span>' for (fg, b), t in row).rstrip())
    body = "\n".join(out)
    return f"""<!doctype html><meta charset="utf-8"><style>
body{{margin:0;background:#0b0c0e;padding:18px;display:inline-block}}
.win{{background:#14161a;border:1px solid #2a2d33;border-radius:8px;box-shadow:0 12px 30px #000a;overflow:hidden}}
.bar{{background:#1d2026;color:#7d7a73;font:12px/1 "DejaVu Sans",sans-serif;padding:8px 12px;display:flex;gap:6px;align-items:center}}
.bar i{{width:11px;height:11px;border-radius:50%;background:#3a3d44;display:inline-block}}
.bar span{{margin-left:10px}}
pre{{margin:0;padding:12px 14px;font:13px/1.35 "DejaVu Sans Mono",monospace;color:#d9d6cf;white-space:pre}}
</style><div class="win"><div class="bar"><i></i><i></i><i></i><span>{html.escape(title)}</span></div><pre>{body}</pre></div>"""


REDACT = []          # (bytes, bytes): local paths shown in terminal images are replaced by neutral ones


def shoot_terminal(browser, data, title, path, **kw):
    for old, new in REDACT:
        data = data.replace(old, new)
    page = browser.new_page(device_scale_factor=1)
    page.set_content(term_html(data, title, **kw))
    page.locator(".win").screenshot(path=path)
    page.close()
    print("image", os.path.relpath(path, ROOT), flush=True)


def shoot(page, path, locator=None):
    # never full_page: resizing the viewport would move the board under a held mouse button (mouseleave = release)
    (page.locator(locator) if locator else page).screenshot(path=path)
    print("image", os.path.relpath(path, ROOT), flush=True)


def state(port):
    import urllib.request
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5) as r:
        return json.loads(r.read())


def wait_state(port, cond, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if cond(state(port)):
                return
        except OSError:
            pass
        time.sleep(0.05)
    raise TimeoutError("card state condition not met")


def shoot_leds(page, path, margin=60):
    """Close-up of the LED row (union of the LED sprites)."""
    boxes = [page.locator(f"#led{i}").bounding_box() for i in range(8)]
    x0, y0 = min(b["x"] for b in boxes) - margin, min(b["y"] for b in boxes) - margin
    x1 = max(b["x"] + b["width"] for b in boxes) + margin
    y1 = max(b["y"] + b["height"] for b in boxes) + margin
    page.screenshot(path=path, clip={"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0})
    print("image", os.path.relpath(path, ROOT), flush=True)


def hold_button(page, i, seconds):
    b = page.locator(f'.hot[data-btn="{i}"]').bounding_box()
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
    page.mouse.down()
    time.sleep(seconds)


def login(con, password, start):
    con.wait(r"^EMU: READY", 1800, start)
    time.sleep(2)
    pos = len(con.raw)
    con.type("\n")
    con.wait(r"login: $", 60, pos)
    pos = len(con.raw)
    con.type("root\n")
    con.wait(r"Password: $", 30, pos)
    pos = len(con.raw)
    con.type(password + "\n", delay=0.01)
    con.wait(r"root@emu-guest:[^\n]*# $", 60, pos)
    con.run(f"stty cols {COLS} rows {ROWS}; dmesg -n 1      # terminal size; keep kernel messages off the console")
    con.run("cd /opt/emu")


def session(browser, con, port, out, profile, password, start):
    tag = profile
    page = browser.new_page(viewport={"width": 1500, "height": 1060})
    page.goto(f"http://127.0.0.1:{port}/")
    expect(page.locator("#pid")).to_contain_text(":", timeout=60000)
    time.sleep(1)
    if profile == "pcie":
        shoot(page, f"{out}/gui_{tag}_start.png")
    login(con, password, start)
    s0 = con.run("lspci -nn -d cc00:")
    con.run("lspci -vv -d cc00: | head -24")
    shoot_terminal(browser, bytes(con.raw[s0:]), f"guest serial console — lspci ({tag})", f"{out}/term_{tag}_lspci.png")

    s1 = con.prompt_before(len(con.raw))
    con.type("python3 blink.py --hz 1 --count 3\n")
    wait_state(port, lambda s: s["led"] == 1, 60)
    time.sleep(0.2)
    shoot(page, f"{out}/gui_{tag}_blink_led0_on.png")
    con.wait(r"root@emu-guest:[^\n]*# $", 60, s1 + 10)
    con.type("python3 led_chaser.py --step 0.8 --final 0xA5\n")
    wait_state(port, lambda s: s["led"] == 0x1F, 60)
    time.sleep(0.2)
    shoot(page, f"{out}/gui_{tag}_chaser_0x1f.png")
    shoot_leds(page, f"{out}/gui_{tag}_leds_0x1f_zoom.png")
    wait_state(port, lambda s: s["led"] == 0xA5 and s["counters"]["write"] >= 17, 60)
    con.wait(r"^EMU: LED_CHASER_OK", 60, s1)
    con.wait(r"root@emu-guest:[^\n]*# $", 30, len(con.raw) - 200)
    time.sleep(0.5)
    shoot(page, f"{out}/gui_{tag}_led_a5.png")
    shoot_leds(page, f"{out}/gui_{tag}_leds_0xa5_zoom.png")
    shoot_terminal(browser, bytes(con.raw[s1:]), f"guest serial console — LEDs ({tag})", f"{out}/term_{tag}_leds.png")

    s2 = con.prompt_before(len(con.raw))
    con.type("python3 button_event.py --count 2 --timeout 300\n")
    con.wait(r"waiting for a button \(INTx", 120, s2)
    time.sleep(1)
    hold_button(page, 1, 0.15)
    expect(page.locator("#btn")).to_have_text("BTN2", timeout=5000)
    expect(page.locator("#irq")).to_contain_text("INTx", timeout=5000)
    shoot(page, f"{out}/gui_{tag}_btn2_pressed.png")
    time.sleep(0.6)
    page.mouse.up()
    con.wait(r"^END: 2 events", 60, s2)
    con.wait(r"root@emu-guest:[^\n]*# $", 30, s2 + 60)
    s3 = len(con.raw)
    con.type("python3 button_event.py --mode poll --count 2 --timeout 300\n")
    con.wait(r"waiting for a button \(poll", 120, s3)
    time.sleep(1)
    hold_button(page, 2, 0.5)
    page.mouse.up()
    con.wait(r"^END: 2 events", 60, s3)
    con.wait(r"root@emu-guest:[^\n]*# $", 30, s3 + 60)
    shoot_terminal(browser, bytes(con.raw[s2:]), f"guest serial console — button events ({tag})",
                   f"{out}/term_{tag}_button_events.png")
    time.sleep(0.5)
    shoot(page, f"{out}/gui_{tag}_after_events.png")
    shoot(page, f"{out}/gui_{tag}_log.png", "#log")
    return page


def blink_card_process(browser, out):
    """docs/how-to-unit-test-a-blinker.md, layer 3: blink() drives card.py over its CMP socket (no QEMU)."""
    sys.path[:0] = [ROOT, os.path.join(ROOT, "tests"), os.path.join(ROOT, "guest")]
    import blink, cmproto
    from test_blink import CmpBar
    from test_card import Running
    k = Running("--profile", "pcie")
    try:
        c = cmproto.Client(k.cmp_sock, 0xCC00CC00)
        page = browser.new_page(viewport={"width": 1500, "height": 1060})
        page.goto(k.url("/"))
        time.sleep(1)
        blink.blink(CmpBar(c), hz=5, count=3, verify=True)
        c.write(blink.LED_REG, 1)                       # LED0 lit for the picture
        c.read(blink.LED_REG)
        time.sleep(0.8)
        shoot(page, f"{out}/gui_pcie_blink_unit_layer3.png")
        page.close()
        c.close()
    finally:
        k.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "docs/images"))
    ap.add_argument("--profiles", default="pcie,m2")
    ap.add_argument("--host-log", action="append", default=[],
                    help="TITLE=FILE: also draw a captured host terminal log as images/term_host_<file name>.png")
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    profiles = a.profiles.split(",")
    port, password = free_port(), secrets.token_urlsafe(9)
    work = tempfile.mkdtemp(prefix="emu-docs-")
    run = tempfile.mkdtemp(prefix="emu-", dir=os.environ.get("XDG_RUNTIME_DIR"))
    for old, new in ((run, "/run/user/1000/pcie-emu-r4Nd0m"), (work, "/tmp/emu-docs"), (ROOT, "~/pcie-emulator"),
                     (os.path.expanduser("~"), "~")):
        REDACT.append((old.encode(), new.encode()))
    env = dict(os.environ, EMU_RUN=run, EMU_LOG=os.path.join(work, "log"), EMU_GUEST_PASSWORD=password)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for spec in a.host_log:
            title, path = spec.split("=", 1)
            with open(path, "rb") as f:
                data = f.read()
            name = re.sub(r"[^a-z0-9]+", "_", os.path.splitext(os.path.basename(path))[0].lower()).strip("_")
            rows = sum(max(1, -(-len(l) // COLS)) for l in data.decode("utf-8", "replace").split("\n"))  # wrapped
            shoot_terminal(browser, data, title, f"{out}/term_host_{name}.png", rows=max(8, rows + 1))
        blink_card_process(browser, out)
        if not profiles[0]:
            browser.close()
            return 0
        con = Console(["./emu.sh", "--profile", profiles[0], "--gui", f"127.0.0.1:{port}"], env,
                      os.path.join(work, "console.raw"))
        try:
            con.wait(r"^card: log ", 60)
            host = con.text().split("\n")
            head = "\n".join(["$ ./emu.sh --profile " + profiles[0]] +
                             [l for l in host if l.startswith(("card:", "emu.sh:", "card_vfu:"))][:8])
            shoot_terminal(browser, head.encode(), "host terminal — ./emu.sh", f"{out}/term_host_emu_start.png",
                           rows=head.count("\n") + 2)
            start = 0
            page = None
            for n, profile in enumerate(profiles):
                if n:
                    start = len(con.raw)
                    page.get_by_role("button", name="M.2 module" if profile == "m2" else "PCIe card").click()
                    time.sleep(1)
                    shoot(page, f"{out}/gui_switch_to_{profile}.png")
                    page.close()
                    con.wait(r"^card: .*\(" + profile + ",", 120, start)
                page = session(browser, con, port, out, profile, password, start)
            log = sorted(os.listdir(os.path.join(work, "log")))[-1]
            with open(os.path.join(work, "log", log), "rb") as f:
                lines = f.read().splitlines()
            pick = [l for l in lines if b'"op": "btn"' in l or b'"op": "intx"' in l or b'"reg": "BTN_EVENT"' in l][:14]
            shoot_terminal(browser, b"$ tail logs/" + log.encode() + b"\n" + b"\n".join(pick) + b"\n",
                           "host terminal — JSONL log", f"{out}/term_host_log_jsonl.png", cols=150, rows=len(pick) + 3)
        finally:
            con.stop()
            browser.close()
    print("done:", out, "work dir:", work)


if __name__ == "__main__":
    sys.exit(main())
