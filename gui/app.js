// SPDX-License-Identifier: BSD-3-Clause
"use strict";
const NAMES = { pcie: "PCIe card", m2: "M.2 module" };
const HINT = "hold a button with the mouse (pressed while held)";
let P = null, led = 0, btn = 0, ws, profile, drawn = null;
const $ = id => document.getElementById(id);
const pct = (v, u) => (100 * v / u) + "%";
const url = f => "/p/" + encodeURI(f);

function layer(s, src, W, H) {
  const im = new Image(); im.className = "st"; im.src = url(src);
  Object.assign(im.style, { left: pct(s.x, W), top: pct(s.y, H), width: pct(s.w, W), height: pct(s.h, H) });
  return im;
}
function draw() {
  if (!P) return;
  const el = $("board"), W = P.image.width, H = P.image.height;
  if (drawn !== P) {                                        // base image + hot zones only once per profile
    el.replaceChildren(); drawn = P;
    const b = new Image(); b.className = "base"; b.src = url(P.image.file); b.alt = P.name; el.append(b);
    for (const L of P.pins.led) { const im = layer(L.sprite, L.sprite.off, W, H); im.id = "led" + L.i; el.append(im); }
    for (const B of P.pins.btn) {
      const im = layer(B.sprite, B.sprite.released, W, H); im.id = "btn" + B.i; el.append(im);
      const h = document.createElement("div"); h.className = "hot"; h.title = `${B.label} ${B.fpga}`; h.dataset.btn = B.i;
      Object.assign(h.style, { left: pct(B.sprite.x, W), top: pct(B.sprite.y, H), width: pct(B.sprite.w, W), height: pct(B.sprite.h, H) });
      const down = e => { e.preventDefault(); send({ t: "btn", i: B.i, v: 1 }); };
      const up = () => { if (btn >> B.i & 1) send({ t: "btn", i: B.i, v: 0 }); };
      h.onmousedown = down; h.ontouchstart = down; h.onmouseup = h.onmouseleave = h.ontouchend = up;
      el.append(h);
    }
  }
  for (const L of P.pins.led) $("led" + L.i).src = url((led >> L.i & 1) ? L.sprite.on : L.sprite.off);
  for (const B of P.pins.btn) $("btn" + B.i).src = url((btn >> B.i & 1) ? B.sprite.pressed : B.sprite.released);
  $("hex").textContent = "0x" + led.toString(16).padStart(2, "0").toUpperCase();
  $("bits").replaceChildren(...[7, 6, 5, 4, 3, 2, 1, 0].map(i => {
    const d = document.createElement("i"); if (led >> i & 1) d.className = "on"; d.title = "LED" + i; return d;
  }));
  $("btn").textContent = btn ? P.pins.btn.filter(B => btn >> B.i & 1).map(B => B.label).join(" ") : "released";
}
function profiles(list) {
  $("profiles").replaceChildren();
  for (const id of list) {
    const b = document.createElement("button"); b.textContent = NAMES[id] || id; b.setAttribute("aria-pressed", id === profile);
    b.onclick = () => { if (id !== profile) { send({ t: "profile", profile: id }); $("notice").textContent = `switching to ${NAMES[id] || id} — the card and QEMU restart…`; } };
    $("profiles").append(b);
  }
}
function logLine(z) {
  const el = $("log"), d = document.createElement("div"); d.className = z.src || "";
  const reg = z.reg ? ` ${z.reg}` : "", off = z.off ? ` ${z.off}` : "", b = z.btn ? ` ${z.btn}` : "";
  d.textContent = `${String(z.t).padStart(11)}  ${(z.src || "").padEnd(7)} ${(z.op || "").padEnd(6)}${off}${reg}${b} = ${z.v ?? ""}`;
  el.append(d); while (el.childElementCount > 400) el.firstChild.remove();
  el.scrollTop = el.scrollHeight;
}
function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); }
function connect() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.t === "profile") { P = m.profile; profile = m.id; drawn = null; $("name").textContent = P.name; $("level").textContent = m.level; profiles(m.profiles); $("notice").textContent = HINT; draw(); }
    else if (m.t === "led") { led = m.v; draw(); }
    else if (m.t === "btn") { btn = m.v; draw(); }
    else if (m.t === "state") {
      $("pid").textContent = m.id; $("guest").classList.toggle("on", m.guest); $("mode").textContent = m.irq_mode;
      for (const k in m.counters) if ($("c_" + k)) $("c_" + k).textContent = m.counters[k];
      btn = m.btn; led = m.led; draw();
    }
    else if (m.t === "irq") {
      const el = $("irq"); el.textContent = m.mode === "msi" ? "interrupt MSI" : `interrupt INTx ${m.level ? "↑" : "↓"}`;
      if (m.mode === "msi" || m.level) { el.classList.add("flash"); setTimeout(() => el.classList.remove("flash"), 250); }
    }
    else if (m.t === "log") logLine(m.e);
    else if (m.t === "restart") $("notice").textContent = `profile ${NAMES[m.profile] || m.profile}: restarting…`;
    else if (m.t === "error") $("notice").textContent = m.error;
  };
  ws.onclose = () => { $("guest").classList.remove("on"); setTimeout(connect, 1000); };
}
connect();
