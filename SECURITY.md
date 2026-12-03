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
- **Resource limits:** a client must send its request header and body within `--http-timeout` seconds
  (default 10) or it is disconnected; at most `--max-conn` HTTP + WebSocket connections are open at once
  (default 32, then `503`); a WebSocket client that does not read is closed as soon as more than **1 MiB**
  waits to be sent to it (the GUI reconnects by itself and gets the current state).
- **No local paths:** `/api/state` names the log file, not its absolute path.
- **Static files:** only the GUI files and the files of the active profile directory are served; the
  path is resolved with `realpath` and must stay inside the profile directory (no path traversal).
- The GUI renders log lines and profile names with `textContent`, never as HTML.

**Listening on the network** (`--gui 0.0.0.0:8765`) makes the GUI reachable by anyone on that
network, without a password. `card.py` refuses to do that unless you also name the address you will open
in the browser with `--gui-host NAME` (e.g. `--gui-host $(hostname)`; `emu.sh` passes it on), so the
`Host` check — the DNS-rebinding protection — stays on; it prints a warning with the accepted names. Only
do it on a network you trust. Through the GUI a remote user can press the emulated buttons, switch profiles
(restarts QEMU) and read the log; they cannot run commands.

### 2. Unix sockets: CMP (`cmp.sock`) and vfio-user (`card.sock`)

Both sockets live in a **private run directory** created with `mktemp -d` (mode `0700`) under
`$XDG_RUNTIME_DIR` (or `/tmp`). `card.py` refuses a `--run` directory that is not owned by you or that
other users can access, and creates its socket with umask `077`. Other local users cannot connect.

### 3. cloud-init seed

The guest is configured by cloud-init from a **read-only FAT disk** labelled `cidata` that QEMU builds
(`vvfat` driver) from `seed/` inside the private run directory. There is **no network service** for it,
so nothing on the host or the network can read or replace the seed. `user-data` holds the guest root
password (mode `0600`). The password is **random for every run** (override with `EMU_GUEST_PASSWORD`, letters, digits and `._-` only, so
it cannot break the YAML)
and only gives access to the throw-away guest; SSH password login is disabled (`ssh_pwauth: false`)
and no port is forwarded from the host to the guest.

### 4. The guest

The guest is untrusted. It can reach the host in two ways: through the emulated device, and through the
network that QEMU gives it.

**Network.** QEMU user networking (SLIRP) maps the guest address `10.0.2.2` to the host's `127.0.0.1`: an
unrestricted guest can connect to **every service listening on your machine's loopback** — the emulator GUI
(it is not a browser, so it can send any `Host` header and no `Origin`), databases, notebooks, local APIs —
and to the internet. Therefore `emu.sh` chooses with `EMU_NET`:

| `EMU_NET` | Guest network | Use |
|---|---|---|
| `restrict` (default) | a NIC with DHCP, `-netdev user,restrict=on`: **no connection to the host or the internet** | everything in this repository |
| `none` | no NIC at all (`-nic none`) | if you want no network device in the guest |
| `user` | full user networking: internet **and your host's `127.0.0.1` as `10.0.2.2`**; `emu.sh` prints a warning | only with a guest you trust, e.g. to `apt install` something |

Nothing in the default setup needs the network: cloud-init reads its seed from a disk and installs
nothing, and `lspci`, `python3` and `curl` are already part of the Debian cloud image. `make e2e` checks it:
the demo in the guest runs `curl http://10.0.2.2:<GUI port>/api/state`, which must fail
(`EMU: HOST_LOOPBACK_BLOCKED`); with `EMU_NET=user` the same request must succeed, which shows that the
check itself works. No port is forwarded from the host to the guest.

**Device.** Everything else the guest can do to the host goes through the emulated device:

- `card_vfu` rejects BAR accesses outside the BAR size and splits accesses into aligned pieces of at
  most 8 bytes; the model only keeps a value per 32-bit word of the 4 KiB BAR (bounded memory).
- The device does **no DMA** (the DMA callbacks are empty), so the guest cannot make the emulator read
  or write guest memory on its behalf.
- Every access is logged, but the log is bounded (see [Logs](#logs)), so a guest cannot fill the disk.

**Console.** The guest's serial console is multiplexed with the QEMU monitor on your terminal
(`-serial mon:stdio`; `Ctrl-a c` switches to the monitor). Only whoever has that terminal — you — can use
it; the guest cannot reach the monitor.

Vulnerabilities in QEMU itself are out of scope here; keep QEMU updated (`./deps.sh` always takes the
current Debian trixie-backports package, see below).

### 5. Downloads (`deps.sh`)

- Everything is fetched over **https**.
- Debian `InRelease` is verified with **gpgv** against the Debian archive keyring
  (`/usr/share/keyrings/debian-archive-keyring.gpg`); only the signed content is parsed.
- `Packages.xz` is fetched **by hash** and checked against the SHA256 from the signed `InRelease`; every
  `.deb` is checked against the SHA256 from `Packages` before it is unpacked (`dpkg-deb -x`, no
  maintainer scripts run).
- **QEMU is deliberately not pinned:** `deps.sh` takes the current `qemu-system-*` from trixie-backports
  (at least 10.1.1), so that QEMU security fixes reach you with the next `./deps.sh`. Its integrity is
  covered by the signed `InRelease` above; the price is that two runs a month apart may get different QEMU
  versions.
- libvfio-user is built from a **pinned git commit**; meson and ninja are installed into a private venv with
  `pip --require-hashes` from [`tools/build-requirements.txt`](tools/build-requirements.txt) (pinned
  versions, SHA256 of every PyPI file).
- The guest image is a **dated Debian release** (`GUEST_IMAGE_RELEASE` in `deps.sh`) and its **SHA512 is kept
  in this repository** (`GUEST_IMAGE_SHA512_amd64`, `_arm64`), not taken from the download server, so the
  image cannot be swapped without a commit here. On a mismatch `deps.sh` stops and deletes the file.
  `EMU_IMAGE_URL=…` lets you choose another release; then the image is only checked against that server's
  `SHA512SUMS` and `deps.sh` says so.
- The GitHub Actions workflow (CI only, read-only token) pins its actions by commit SHA. The test-only Python
  packages it installs (Pillow, Playwright) are pinned by version, not by hash: they run only on GitHub's
  throw-away runner and are never installed by `deps.sh` on your machine.

## Logs

`logs/*.jsonl` records every register access, button click and interrupt. Logs contain no secrets
(the guest password is never logged) and are written with your umask. The guest controls how many accesses
there are, so the file is **bounded**: at `--log-max-mb` (default 100) it is rotated to `….jsonl.1` and a
new file is started — at most twice the limit on disk.

## Hardening checklist (what the tests verify)

`make test` checks, among other things: foreign `Origin` and `Host` → `403`, path traversal → `404`,
malformed input → `400`, oversized body → `413`, security headers present, private run directory and
socket permissions, refusal of a shared `--run` directory, and that the GUI works under the CSP
(no console errors in Chromium). `tests/test_hardening.py` adds: the guest network is `restrict=on` by
default and `EMU_NET=user` warns, cloud-init installs nothing, an unsafe `EMU_GUEST_PASSWORD` is refused,
the log rotates at its limit, a half-sent request is dropped after the timeout, the connection limit holds,
a WebSocket client with more than 1 MiB pending is closed, `--gui 0.0.0.0` without `--gui-host` is refused,
`/api/state` has no absolute path, and the guest image release and SHA512 values are pinned in `deps.sh`.
`make e2e` (real QEMU guest) checks that `curl` from the guest to `10.0.2.2` fails.
