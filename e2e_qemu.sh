#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-3-Clause
# e2e_qemu.sh — the whole chain on a real QEMU guest:
#   guest: lspci sees the card -> the guest cannot reach the host's 127.0.0.1 (10.0.2.2) -> blink.py + LED chaser over all 8 LEDs -> GUI/log see the LEDs -> click
#   (WebSocket, like the GUI) -> the guest gets INTx (uio_pci_generic) -> second click -> the guest sees the
#   event through the status register.
#   ./e2e_qemu.sh OUT_DIR [--profile pcie|m2] [--variant eerie]      (3–10 min under TCG)
#   ./e2e_qemu.sh OUT_DIR --backend chili   the openCologne-PCIE core's RTL: lspci, the lab's ep-link-test (BAR2 and
#                                           BAR0), chili_test.py (PIO, Burst PIO), LitePCIe's litepcie.ko + dma_test
#                                           (DMA + MSI), doorbell MSI, BME,
#                                           the RTL witness log and the spec checker (15–40 min under TCG)
#   ./e2e_qemu.sh OUT_DIR --backend eerie   the pci_eerie W8 core's RTL (ULX5M-M2 bitstream options) behind the same RC:
#                                           lspci, ep-link-test -b 0 (BAR2: N/A, the core has none), backend_test.py,
#                                           interrupt and DMA N/A (the core has neither), witness log, spec checker
#   --backend model|card_io (alias rtl)|chili|eerie; every backend also runs guest/backend_test.py (the same BAR
#   tests), so tools/compare_backends.py can put OUT_DIRs side by side. Unknown backend: exit 2 before anything runs.
#   Result lines: PASS / FAIL / N/A (a test the card cannot run: no BAR2, no interrupt, no DMA; never counted as FAIL).
# Exit code 0 = every check PASS. Markers are matched only at the start of a console line, so the text of a
# failing command echoed by the shell can never count as a pass.
# Console replay tests replace emu.sh and gui_click.py with E2E_EMU and E2E_CLICK.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${1:?usage: e2e_qemu.sh OUT_DIR [emu.sh options]}; shift
BACKEND=model
PROFILE=pcie LEVEL='' VARIANT=''
A=("$@")
for ((i = 0; i < ${#A[@]}; i++)); do
    case ${A[i]} in
        --backend) BACKEND=${A[i+1]:-} ;;
        --profile) PROFILE=${A[i+1]:-} ;;
        --level) LEVEL=${A[i+1]:-} ;;
        --variant) VARIANT=${A[i+1]:-} ;;
    esac
done
case $BACKEND in
    model|card_io|chili|eerie) ;;
    rtl) BACKEND=card_io ;;
    *) echo "e2e_qemu.sh: unknown backend '$BACKEND': --backend must be model, card_io, chili or eerie" >&2; exit 2 ;;
esac
mkdir -p "$OUT" || exit 1
OUT=$(cd "$OUT" && pwd) || exit 1
# the sockets live in $OUT/run (card.sock, cmp.sock, rtl.sock): card.py refuses a path over 100 bytes (sun_path
# is 108), and then only console.txt would say why while the guest times out (QA TASK-6367 N2)
if [ "$(printf '%s' "$OUT/run/card.sock" | wc -c)" -gt 100 ]; then
    echo "e2e_qemu.sh: $OUT/run/card.sock is too long for a unix socket path (keep OUT_DIR under ~90 characters)" >&2
    exit 2
fi
PORT=${EMU_PORT:-$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')}
K=$OUT/console.txt
RES=$OUT/e2e_result.txt
: >"$RES" || exit 1
mkdir -p "$OUT/run" && chmod 700 "$OUT/run" || exit 1
# Keep log/ exclusive to this run, including when make e2e reuses OUT_DIR.
if [ -d "$OUT/log" ]; then
    previous=$(mktemp -d "$OUT/previous.XXXXXXXX") || exit 1
    mv "$OUT/log" "$previous/" || exit 1
fi
mkdir "$OUT/log" || exit 1
echo "$BACKEND" >"$OUT/backend" || exit 1
EMU_RUN=$OUT/run EMU_LOG=$OUT/log EMU_TIMEOUT=${EMU_TIMEOUT:-600} \
    "${E2E_EMU:-$HERE/emu.sh}" --demo --gui 127.0.0.1:"$PORT" "$@" </dev/null >"$K" 2>&1 &
EPID=$!
# Drain the console so an early match cannot give tr SIGPIPE under pipefail.
has() { tr -d '\r' <"$K" | grep -aE "^$1" >/dev/null; }
wait_for() {  # wait_for REGEX SECONDS
    local end=$((SECONDS + $2))
    while [ $SECONDS -lt $end ]; do
        has "$1" && return 0
        kill -0 $EPID 2>/dev/null || return 1
        sleep 2
    done
    return 1
}
FAIL=0
report() { printf '%s\n' "$*" >>"$RES" || FAIL=1; printf '%s\n' "$*"; }
ok() { report "PASS $*"; }
bad() { FAIL=1; report "FAIL $*"; }
na() { report "N/A $*"; }
verdict() {
    # Include checks written directly by the trace reader. An unreadable report also fails.
    awk -v min="$1" '/^PASS / {n++} /^FAIL / {bad=1} END {exit (bad || n < min)}' "$RES" || FAIL=1
    local result=FAIL
    [ "$FAIL" = 0 ] && result=PASS
    echo "e2e: $result — $RES" >>"$RES" || exit 1
    echo "e2e: $result — $RES"
    exit "$FAIL"
}
single_log() { [ "$#" -eq 1 ] && [ -s "$1" ] && printf '%s\n' "$1"; }
finish_demo() {
    wait_for 'EMU: DEMO_END$' "$1" || bad "missing DEMO_END"
    for _ in $(seq "$2"); do kill -0 "$EPID" 2>/dev/null || break; sleep 2; done
    if kill "$EPID" 2>/dev/null; then bad "emulator shutdown timed out"; fi
    wait "$EPID" || bad "emulator exited with status $?"
    bt_results
}
# backend_test.py's lines (EMU: BT <test> PASS|FAIL|N/A <detail>), the same for every backend
bt_results() {
    local t st det
    while read -r _ _ t st det; do
        case "$st:$t:$BACKEND" in
            PASS:*) ok "backend_test $t: $det" ;;
            N/A:rd64:model|N/A:rd64:card_io) na "backend_test $t: $det" ;;
            N/A:*) bad "backend_test $t: unexpected N/A ($det)" ;;
            *) bad "backend_test $t: $det" ;;
        esac
    done < <(tr -d '\r' <"$K" | grep -aE '^EMU: BT [a-z0-9]+ (PASS|FAIL|N/A) ')
    for t in cfg pio burst rdlat rd64; do
        grep -qE "^(PASS|FAIL|N/A) backend_test $t:" "$RES" || bad "backend_test $t: missing result"
    done
    if has 'EMU: BT_FAIL( |$)' || ! has 'EMU: BT_OK$'; then bad "backend_test.py did not finish successfully"; fi
}
rtl_results() {
    local W
    for _ in $(seq 60); do pgrep -f "$OUT/log/$BACKEND-.*jsonl" >/dev/null || break; sleep 1; done
    W=$(single_log "$OUT"/log/"$BACKEND"-*.jsonl) || bad "expected one $BACKEND witness log"
    python3 - "${W:-/dev/null}" "${W%.jsonl}.rtl_sim.log" "$K" "$BACKEND" >>"$RES" <<'PYEOF' || bad "could not validate $BACKEND log"
import json, re, sys
z = [json.loads(r) for r in open(sys.argv[1], encoding="utf-8") if r.strip()]
top = sys.argv[4]
# The witness uses the PCI configuration DWORD (device ID above vendor ID).
device, pci_id = {"chili": ("0xcc001397", "1397:cc00"), "eerie": ("0x4d321397", "1397:4d32")}[top]
bounds = [(i, r.get("src"), r.get("op")) for i, r in enumerate(z) if r.get("op") in ("start", "end")]
if bounds != [(0, "rtl", "start"), (len(z) - 1, "rtl", "end")] or z[0].get("id") != device:
    print(f"FAIL witness: expected a single {top} run with matching ID")
    sys.exit(1)
if z[-1].get("errors") != 0:
    # Keep the failing verdict and report the checker's diagnostics below.
    print(f"FAIL witness: expected zero {top} errors, got {z[-1].get('errors')}")
try:
    log = open(sys.argv[2], encoding="utf-8", errors="replace").read()
except OSError:
    log = ""
k = open(sys.argv[3], encoding="utf-8", errors="replace").read().replace("\r", "")
# Each RTL command runs once. Check the finished console for a second result
# that the live waits could have missed, including a failure after a PASS.
commands = {"EPLT_B0": "ep-link-test -b 0", "EPLT_B2": "ep-link-test -b 2",
            "LP_SCRATCH": "litepcie_util scratch_test", "LP_DMA_TEST": "litepcie_util dma_test"}
for cmd, label in commands.items():
    if len(re.findall(rf"^EMU: {cmd}(?: |$)", k, re.M)) > 1:
        print(f"FAIL {label}: multiple results")
for test in ("id", "pio", "burst", "doorbell", "bme"):
    if len(re.findall(rf"^TEST {test}:", k, re.M)) > 1:
        print(f"FAIL chili_test.py {test}: multiple results")
n = lambda op: sum(1 for x in z if x.get("op") == op)
print(f"INFO witness {sys.argv[1]}: {len(z)} records; rd {n('rd')}, wr {n('wr')}, cfg_rd {n('cfg_rd')}, cfg_wr {n('cfg_wr')}, "
      f"dma_rd {n('dma_rd')}, dma_wr {n('dma_wr')}, msi {n('msi')}, doorbell markers {n('msi_marker')}")
lspci = re.findall(r"^(?:\S+ login: )?[0-9a-f]{2}:[0-9a-f]{2}\.[0-7] .*\[" + pci_id + r"\].*$", k, re.M)
print("INFO lspci: " + (lspci[0].strip() if lspci else "—"))
if re.findall(r"^EMU: BT cfg PASS (\S+)", k, re.M) != [pci_id]:
    print(f"FAIL backend_test cfg: expected one device ID {pci_id}")
print(("PASS" if lspci else "FAIL") + f" lspci in the guest shows {pci_id} (IDs from the RTL)")
if top == "chili":
    # Both ep-link-test and Burst PIO require the same nonempty BAR2.
    bar2 = z[0].get("bar2")
    guest_bar2 = re.search(r"^EMU: BT cfg PASS .* BAR2 ([0-9]+)(?: |$)", k, re.M)
    if not guest_bar2 or not bar2 or int(guest_bar2.group(1)) != bar2:
        print(f"FAIL backend_test cfg: expected matching nonzero BAR2 sizes (RTL {bar2})")
    # The RC logs an Unsupported Request as dma_rd with ur=1.
    read_ok = any(x.get("op") == "dma_rd" and x.get("ur", 0) == 0 for x in z)
    print(("PASS" if read_ok and n("dma_wr") else "FAIL") + " witness: the RTL's DMA: successful guest RAM read and write")
    km = re.findall(r"^EMU: MSI_GUEST (\d+)$", k, re.M)
    print(("PASS" if n("msi") and km and int(km[-1]) > 0 else "FAIL")
          + f" MSI: {n('msi')} MSI MWr of the RTL intercepted by the RC model, guest kernel counted {km[-1] if km else '—'} (litepcie)")
m = re.search(r"Checker: (\d+) rules, (\d+) violations", log)
failed_rules = re.findall(r"^===>   ([A-Z][A-Z0-9.-]+) +\S+ +\d+ +([1-9]\d*) +(.*)$", log, re.M)
checker_ok = m and m.group(2) == "0" and not failed_rules
print(("PASS" if checker_ok else "FAIL") + f" spec checker: {m.group(0) if m else 'no table (rtl_sim did not end cleanly)'}")
for r in failed_rules:
    print(f"INFO checker rule {r[0]}: {r[1]} fail(s) — {r[2][:110]}")
for r in re.findall(r"^\*\*\*\* CHECK (.*)$", log, re.M)[:6]:
    print("INFO checker: " + r.strip()[:200])
results = re.findall(rf"^(?:===> )?rtl_sim {top}: ((?:PASS|FAIL).*)$", log, re.M)
print(("PASS" if results == ["PASS, 0 errors"] else "FAIL") + f" rtl_sim {top} ended with 0 errors")
for line in re.findall(rf"^===> rtl_sim {top}: .*(?:MMIO|ms/s).*$", log, re.M):
    print("INFO " + line.strip())
PYEOF
}
T0=$SECONDS
CHILI=0; [ "$BACKEND" = chili ] && CHILI=1
if [ "$BACKEND" = eerie ]; then
    if wait_for 'EMU: LSPCI_END$' 1500; then ok "guest booted and lspci finished ($((SECONDS - T0)) s)"; else bad "guest did not reach lspci"; fi
    if wait_for "EMU: EPLT_B2 " 900; then
        if has 'EMU: EPLT_B2 NA( \(the core has no BAR2\))?$'; then na "ep-link-test -b 2: the core has no BAR2 (Burst PIO is chili's)"
        elif has 'EMU: EPLT_B2 rc=0$'; then ok "ep-link-test -b 2 rc=0"; else bad "ep-link-test -b 2"; fi
    else bad "ep-link-test -b 2 did not end"; fi
    wait_for "EMU: EPLT_B0 rc=" 1800 && { has 'EMU: EPLT_B0 rc=0$' && ok "ep-link-test -b 0 (BAR0 PIO, the lab's options) rc=0" \
        || bad "ep-link-test -b 0 ($(tr -d '\r' <"$K" | grep -aE '^ *[0-9]+ bursts:' | tail -1 | sed 's/^ *//'))"; } || bad "ep-link-test -b 0 did not end"
    wait_for "EMU: (BT_OK|BT_FAIL)" 1200 || true
    if wait_for "EMU: EERIE_IRQ " 120; then
        L=$(tr -d '\r' <"$K" | grep -a "^EMU: EERIE_IRQ " | tail -1)
        if [ "${EMU_EERIE_MSI:-0}" = 1 ]; then
            [[ $L == "EMU: EERIE_IRQ interrupt_pin="*" msi_caps=1" ]] && ok "MSI capability visible in the guest (simulation-only build, MSI=1): $L" || bad "MSI=1 build without an MSI capability: $L"
            na "MSI delivery in the guest: no guest driver owns this card's MSI (tools/run_backend.py counts the core's MSI over CMP)"
        else
            [[ $L == "EMU: EERIE_IRQ interrupt_pin=00 msi_caps=0" ]] && na "interrupt: the core has no MSI and no INTx, as on the board ($L)" || bad "interrupt: unexpected ($L)"
        fi
    else bad "interrupt probe did not run"; fi
    na "DMA: the gatemate-w8 core has no bus-master DMA (EERIE_DMA is the ULX4M-LD build)"
    finish_demo 120 90
    rtl_results
    verdict 1
fi
if [ "$CHILI" = 1 ]; then
    if wait_for 'EMU: LSPCI_END$' 2400; then ok "guest booted and lspci finished ($((SECONDS - T0)) s)"; else bad "guest did not reach lspci"; fi
    wait_for "EMU: EPLT_B2 rc=" 900 && { has 'EMU: EPLT_B2 rc=0$' && ok "ep-link-test -b 2 (Burst PIO, the lab's b2 profile) rc=0" || bad "ep-link-test -b 2"; } || bad "ep-link-test -b 2 did not end"
    wait_for "EMU: EPLT_B0 rc=" 900 && { has 'EMU: EPLT_B0 rc=0$' && ok "ep-link-test -b 0 (firmware PIO) rc=0" || bad "ep-link-test -b 0"; } || bad "ep-link-test -b 0 did not end"
    wait_for "EMU: (CHILI_PIO_OK|CHILI_PIO_FAIL)" 1800 || true
    for t in id pio burst; do has "TEST $t: PASS( |$)" && ok "chili_test.py $t (sysfs, no driver)" || bad "chili_test.py $t"; done
    wait_for "EMU: (BT_OK|BT_FAIL)" 1800 || true
    wait_for "EMU: (LITEPCIE_BOUND|LITEPCIE_NO_DEV|LITEPCIE_MISSING)" 300 && has 'EMU: LITEPCIE_BOUND litepcie$' \
        && ok "LitePCIe's litepcie.ko bound to 1397:cc00, /dev/litepcie0" || bad "litepcie.ko did not bind"
    wait_for "EMU: LP_SCRATCH rc=" 600 && has 'EMU: LP_SCRATCH rc=0$' && ok "litepcie_util scratch_test rc=0" || bad "litepcie_util scratch_test"
    # dma_test: rows checked after the warm-up loops, 0 errors, MSIs counted by the guest kernel during it
    if wait_for "EMU: LP_DMA_TEST " $(( ${LP_T:-300} + 600 )); then
        L=$(tr -d '\r' <"$K" | grep -a "^EMU: LP_DMA_TEST " | tail -1)
        echo "INFO $L" >>"$RES" || FAIL=1
        # A repeated field can hide an earlier failure on the same line.
        dma_field() {
            awk -v key="$1" '{
                for (i = 3; i <= NF; i++)
                    if (index($i, key "=") == 1) { count++; value = substr($i, length(key) + 2) }
                if (count == 1 && value ~ /^-?[0-9]+$/) print value
            }' <<<"$L"
        }
        checked=$(dma_field checked_rows)
        msi=$(dma_field msi)
        [ "$(dma_field rc)" = 0 ] && [ "${checked:-0}" -gt 0 ] && [ "$(dma_field errors)" = 0 ] \
            && ok "litepcie_util dma_test: $(dma_field rx_buffers) RX buffers, $checked rows checked, 0 errors" \
            || bad "litepcie_util dma_test ($L)"
        [ "${msi:-0}" -gt 0 ] && ok "MSI in the guest during dma_test: $msi (litepcie IRQ handler, /proc/interrupts)" || bad "no MSI during dma_test"
    else bad "litepcie_util dma_test did not end"; fi
    wait_for "EMU: (CHILI_MSI_OK|CHILI_MSI_FAIL)" 900 || true
    for t in doorbell bme; do has "TEST $t: PASS( |$)" && ok "chili_test.py $t (MSI counted by the kernel)" || bad "chili_test.py $t"; done
    finish_demo 120 90
    # Read the complete console so a late failure overrides earlier PASS lines.
    for cmd in EPLT_C LP_INFO; do
        if [[ $(tr -d '\r' <"$K" | grep -aE "^EMU: $cmd( |$)") == "EMU: $cmd rc=0" ]]; then
            ok "$cmd rc=0"
        else
            bad "$cmd expected exactly one rc=0"
        fi
    done
    for stage in CHILI_PIO CHILI_MSI; do
        if has "EMU: ${stage}_FAIL( |$)" || ! has "EMU: ${stage}_OK$"; then
            bad "$stage did not finish successfully"
        fi
    done
    rtl_results
    verdict 15
fi
if wait_for 'EMU: LSPCI_END$' 1500; then ok "guest booted and lspci finished ($((SECONDS - T0)) s)"; else bad "guest did not reach lspci"; fi
# EMU_NET=user opens the guest's path to the host on purpose: then the probe must get through (proves it works)
if [ "${EMU_NET:-restrict}" = user ]; then
    wait_for 'EMU: HOST_LOOPBACK_OPEN( |$)' 30 && ok "EMU_NET=user: the guest reaches the host GUI through 10.0.2.2 (expected)" \
        || bad "EMU_NET=user: the guest did not reach 10.0.2.2"
else
    wait_for 'EMU: HOST_LOOPBACK_BLOCKED( |$)' 30 && ok "the guest cannot reach the host's 127.0.0.1 (curl to 10.0.2.2 fails)" \
        || bad "the guest reached the host's 127.0.0.1 through 10.0.2.2 (or did not test it)"
fi
wait_for 'EMU: LED_CHASER_OK( |$)' 300 && ok "LED chaser over all 8 LEDs in the guest" || bad "LED chaser"
has 'EMU: BLINK_OK$' && ok "blink.py in the guest" || bad "blink.py"
GUI_CLICK=${E2E_CLICK:-$HERE/gui_click.py}
click_button() {
    local btn=$1 mode=$2 click
    if ! wait_for "card [0-9a-f:.]+: waiting for a button \($mode " "$3"; then
        bad "click BTN$btn -> $mode: guest not ready"
        return 1
    fi
    sleep 1
    if ! click=$(python3 "$GUI_CLICK" --port "$PORT" --btn "$btn" --hold 0.4); then
        bad "click BTN$btn -> $mode: GUI send failed"
        return 1
    fi
    report "$click"
}
if click_button 2 INTx 180; then
    wait_for 'EMU: BUTTON_IRQ_OK$' 120 && ok "click BTN2 -> INTx in the guest" || bad "the INTx event did not arrive"
fi
if click_button 3 poll 120; then
    wait_for 'EMU: BUTTON_POLL_OK$' 120 && ok "click BTN3 -> status register in the guest" || bad "poll event"
fi
python3 "$GUI_CLICK" --port "$PORT" --state >"$OUT/state_end.json" 2>/dev/null || true
finish_demo 60 60
LOG=$(single_log "$OUT"/log/card-*.jsonl) || bad "expected one card log"
python3 - "${LOG:-/dev/null}" "$K" "$BACKEND" "$HERE" "$PROFILE" "$LEVEL" "$VARIANT" >>"$RES" <<'EOF' || bad "could not validate card log"
import json, os, re, sys
root, profile, level, variant = sys.argv[4:]
sys.path.insert(0, root)
import card, card_desc
p = card_desc.load(os.path.join(root, card.PROFILES[profile]), variant)["profile"]
pci = p["pcie"]
pci_id = f"{card_desc.num(pci['vendor_id']):04x}:{card_desc.num(pci['device_id']):04x}"
z = [json.loads(r) for r in open(sys.argv[1], encoding="utf-8")]
expected = ("rtl" if sys.argv[3] == "card_io" else "model", profile, level or p.get("default_level", "target"))
starts = [(x.get("backend"), x.get("v"), x.get("reg")) for x in z if x.get("src") == "card" and x.get("op") == "start"]
if starts != [expected]:
    print(f"FAIL log: expected one card start for backend, profile and level {expected}, got {starts}")
k = open(sys.argv[2], encoding="utf-8", errors="replace").read().replace("\r", "")
writes = [x for x in z if x.get("src") == "guest" and x.get("op") == "wr" and x.get("reg") == "LED"]
if any((x.get("bar"), x.get("off"), x.get("size")) != (0, "0x100", 4) for x in writes):
    print("FAIL log: expected 32-bit LED writes at BAR0 + 0x100")
led = [int(x["v"], 16) for x in writes]
intx = [x for x in z if x.get("op") == "intx"]
btn = [x for x in z if x.get("op") == "btn"]
# a slow guest's getty may print its "NAME login: " prompt in front of the line (getty output, not an echo)
lspci = re.findall(r"^(?:\S+ login: )?[0-9a-f]{2}:[0-9a-f]{2}\.[0-7] Unassigned class \[ff00\]: .*\[" + pci_id + r"\].*$", k, re.M)
print(f"INFO log {sys.argv[1]}: {len(z)} records; guest LED writes {len(led)}; values {sorted(set(led))[:12]}")
print(f"INFO INTx records {len(intx)} (asserted {sum(1 for x in intx if x['v'] == 1)}), clicks {len(btn)}")
print("INFO lspci: " + (lspci[0].strip() if lspci else "—"))
if re.findall(r"^EMU: BT cfg PASS (\S+)", k, re.M) != [pci_id]:
    print(f"FAIL backend_test cfg: expected one device ID {pci_id}")
print(("PASS" if len(led) >= 10 and 0xFF in led else "FAIL") + " log: blink (>= 10 LED writes) and the 0xFF pattern")
# guest_demo.sh: blink.py --hz 5 --count 5 -> exactly 1,0 x5 then the final 0, edges 0.1 s apart (1.0 s in total)
BLINK = [1, 0] * 5 + [0]
lt = [x["t"] for x in writes]
at = next((i for i in range(len(led) - len(BLINK) + 1) if led[i:i + len(BLINK)] == BLINK), None)
span = lt[at + len(BLINK) - 1] - lt[at] if at is not None else 0
print(("PASS" if at is not None and 0.9 <= span <= 3.0 else "FAIL")
      + f" log: blink.py sequence 1,0 x5 + 0 at 5 Hz ({'not found' if at is None else f'{span:.3f} s'}, 0.9..3.0 s)")
print(("PASS" if any(x["v"] == 1 for x in intx) else "FAIL") + " log: INTx asserted on click")
print(("PASS" if lspci else "FAIL") + " lspci output in the guest shows the card")
ev = re.findall(r"^EVENT BTN\d \S+ +\([^)]*\)", k, re.M)
for m in ev:
    print("INFO guest: " + m)
def both(btn, how):  # press and release, both reported through the expected path
    return all(any(m.startswith(f"EVENT {btn} {e}") and how in m for m in ev) for e in ("pressed", "released"))
print(("PASS" if both("BTN2", "INTx") else "FAIL") + " guest: BTN2 press + release arrived by interrupt (INTx)")
print(("PASS" if both("BTN3", "status register") else "FAIL") + " guest: BTN3 press + release through the status register")
EOF
verdict 12
