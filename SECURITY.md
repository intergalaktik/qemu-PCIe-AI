# Security

The emulator is a development tool that runs on your own machine as your own user. It needs **no root**
on the host. This page describes what it exposes, what it trusts, and how it is hardened.

## Reporting a vulnerability

Please use GitHub's **private vulnerability reporting** on this repository
(*Security → Report a vulnerability*). Do not open a public issue for security problems.

## What runs, and as whom

| Process | Runs as | Purpose |
|---|---|---|
| `emu.sh` | you | starts everything below and cleans up on exit (also on Ctrl-C / SIGTERM) |
| `card.py` | you | register model, GUI server, JSONL log |
| `vfu/card_vfu` | you | vfio-user server (libvfio-user), started by `card.py` |
| `qemu-system-*` | you | the guest VM; the guest disk uses `snapshot=on`, so nothing the guest writes is kept |
| `python3 -m http.server` | you | serves the cloud-init seed to the guest during the run |

Root is only used **inside the guest** (the examples in `/opt/emu` map BAR0 through sysfs).

## Exposed surfaces

### 1. GUI: HTTP + WebSocket, `127.0.0.1:8765` by default

The GUI has **no password**. By default it listens on the loopback interface only, so only programs on
your machine can reach it. Protections:

- **Host check (DNS rebinding):** requests whose `Host` header is not an address the server listens on
  (`127.0.0.1`, `localhost`, `::1`, or names added with `--gui-host`) are refused with `403`.
- **Origin check (cross-site requests):** if a browser sends an `Origin` header it must equal `Host`;
  otherwise `403`. A web page you visit cannot click buttons or switch profiles through your browser.
- **Content-Security-Policy** `default-src 'self'` (no inline script, no eval, no third-party
  resources), `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`.
- **Input validation:** malformed JSON, unknown profiles and out-of-range button numbers get `400`
  (HTTP) or an `error` message (WebSocket); request bodies and WebSocket messages are limited to 64 KiB.
- **Static files:** only the GUI files and the files of the active profile directory are served; the
  path is resolved with `realpath` and must stay inside the profile directory (no path traversal).
- The GUI renders log lines and profile names with `textContent`, never as HTML.

**Listening on the network** (`--gui 0.0.0.0:8765`) makes the GUI reachable by anyone on that
network, without a password. `card.py` prints a warning when you do that. Only do it on a network you
trust; `--gui-host NAME` restricts the accepted `Host` names. Through the GUI a remote user can press
the emulated buttons, switch profiles (restarts QEMU) and read the log; they cannot run commands.

### 2. Unix sockets: CMP (`cmp.sock`) and vfio-user (`card.sock`)

Both sockets live in a **private run directory** created with `mktemp -d` (mode `0700`) under
`$XDG_RUNTIME_DIR` (or `/tmp`). `card.py` refuses a `--run` directory that is not owned by you or that
other users can access, and creates its socket with umask `077`. Other local users cannot connect.

### 3. cloud-init seed server

While the emulator runs, `python3 -m http.server` serves the guest examples and the cloud-init
`user-data` on `127.0.0.1:<random port>`; the guest reaches it through QEMU user networking as
`10.0.2.2`. `user-data` contains the guest root password. Other local users on the same machine could
read it while the emulator runs. The password is **random for every run** (override with
`EMU_GUEST_PASSWORD`) and only gives access to the throw-away guest; SSH password login is disabled (`ssh_pwauth: false`)
and no port is forwarded from the host to the guest.

### 4. The guest

The guest is untrusted. Everything it can do to the host goes through the emulated device:

- `card_vfu` rejects BAR accesses outside the BAR size and splits accesses into aligned pieces of at
  most 8 bytes; the model only keeps a value per 32-bit word of the 4 KiB BAR (bounded memory).
- The device does **no DMA** (the DMA callbacks are empty), so the guest cannot make the emulator read
  or write guest memory on its behalf.
- QEMU user-mode networking gives the guest outbound access (needed by cloud-init for `apt` and the
  seed). If you do not want that, run with your own `--image` that is already provisioned and remove
  `-netdev` from `emu.sh`.

Vulnerabilities in QEMU itself are out of scope here; keep QEMU updated (`./deps.sh` always takes the
current Debian trixie-backports package).

### 5. Downloads (`deps.sh`)

- Everything is fetched over **https**.
- Debian `InRelease` is verified with **gpgv** against the Debian archive keyring
  (`/usr/share/keyrings/debian-archive-keyring.gpg`); only the signed content is parsed.
- `Packages.xz` is fetched **by hash** and checked against the SHA256 from the signed `InRelease`; every
  `.deb` is checked against the SHA256 from `Packages` before it is unpacked (`dpkg-deb -x`, no
  maintainer scripts run).
- libvfio-user is built from a **pinned git commit**; meson and ninja are pinned versions in a private venv.
- The guest image must match the `SHA512SUMS` published next to it, otherwise `deps.sh` stops and
  deletes the file.

## Logs

`logs/*.jsonl` records every register access, button click and interrupt. Logs contain no secrets
(the guest password is never logged) and are written with your umask.

## Hardening checklist (what the tests verify)

`make test` checks, among other things: foreign `Origin` and `Host` → `403`, path traversal → `404`,
malformed input → `400`, oversized body → `413`, security headers present, private run directory and
socket permissions, refusal of a shared `--run` directory, and that the GUI works under the CSP
(no console errors in Chromium).
