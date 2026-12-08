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
# E2E_EMU=<program> replaces emu.sh (tests/test_e2e_verdict.py uses a stub that replays recorded consoles).
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${1:?usage: e2e_qemu.sh OUT_DIR [emu.sh options]}; shift
BACKEND=model
A=("$@")
for ((i = 0; i < ${#A[@]}; i++)); do [ "${A[$i]}" = --backend ] && BACKEND=${A[$((i + 1))]:-}; done
case $BACKEND in
    model|card_io|chili|eerie) ;;
    rtl) BACKEND=card_io ;;
    *) echo "e2e_qemu.sh: unknown backend '$BACKEND': --backend must be model, card_io, chili or eerie" >&2; exit 2 ;;
esac
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
# the sockets live in $OUT/run (card.sock, cmp.sock, rtl.sock): card.py refuses a path over 100 bytes (sun_path
# is 108), and then only console.txt would say why while the guest times out (QA TASK-6367 N2)
if [ "$(printf '%s' "$OUT/run/card.sock" | wc -c)" -gt 100 ]; then
    echo "e2e_qemu.sh: $OUT/run/card.sock is too long for a unix socket path (keep OUT_DIR under ~90 characters)" >&2
    exit 2
fi
PORT=${EMU_PORT:-$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')}
K=$OUT/console.txt
mkdir -p "$OUT/run" && chmod 700 "$OUT/run"
echo "$BACKEND" >"$OUT/backend"
EMU_RUN=$OUT/run EMU_LOG=$OUT/log EMU_TIMEOUT=${EMU_TIMEOUT:-600} \
    "${E2E_EMU:-$HERE/emu.sh}" --demo --gui 127.0.0.1:"$PORT" "$@" </dev/null >"$K" 2>&1 &
EPID=$!
has() { tr -d '\r' <"$K" | grep -aqE "^$1"; }
wait_for() {  # wait_for REGEX SECONDS
    local end=$((SECONDS + $2))
    while [ $SECONDS -lt $end ]; do
        has "$1" && return 0
        kill -0 $EPID 2>/dev/null || return 1
        sleep 2
    done
    return 1
}
RES=$OUT/e2e_result.txt
: >"$RES"
ok() { echo "PASS $*" | tee -a "$RES"; }
bad() { echo "FAIL $*" | tee -a "$RES"; }
na() { echo "N/A $*" | tee -a "$RES"; }
# backend_test.py's lines (EMU: BT <test> PASS|FAIL|N/A <detail>), the same for every backend
bt_results() {
    tr -d '\r' <"$K" | grep -aE '^EMU: BT [a-z0-9]+ (PASS|FAIL|N/A) ' | while read -r _ _ t st det; do
        case $st in PASS) ok "backend_test $t: $det" ;; N/A) na "backend_test $t: $det" ;; *) bad "backend_test $t: $det" ;; esac
    done
    has "EMU: BT cfg " || bad "backend_test.py did not run"
}
T0=$SECONDS
CHILI=0; [ "$BACKEND" = chili ] && CHILI=1
if [ "$BACKEND" = eerie ]; then
    if wait_for "EMU: LSPCI_END" 1500; then ok "guest booted and lspci finished ($((SECONDS - T0)) s)"; else bad "guest did not reach lspci"; fi
    if wait_for "EMU: EPLT_B2 " 900; then
        if has "EMU: EPLT_B2 NA"; then na "ep-link-test -b 2: the core has no BAR2 (Burst PIO is chili's)"
        elif has "EMU: EPLT_B2 rc=0"; then ok "ep-link-test -b 2 rc=0"; else bad "ep-link-test -b 2"; fi
    else bad "ep-link-test -b 2 did not end"; fi
    wait_for "EMU: EPLT_B0 rc=" 1800 && { has "EMU: EPLT_B0 rc=0" && ok "ep-link-test -b 0 (BAR0 PIO, the lab's options) rc=0" \
        || bad "ep-link-test -b 0 ($(tr -d '\r' <"$K" | grep -aE '^ *[0-9]+ bursts:' | tail -1 | sed 's/^ *//'))"; } || bad "ep-link-test -b 0 did not end"
    wait_for "EMU: (BT_OK|BT_FAIL)" 1200 || true
    bt_results
    if wait_for "EMU: EERIE_IRQ " 120; then
        L=$(tr -d '\r' <"$K" | grep -a "^EMU: EERIE_IRQ " | tail -1)
        if [ "${EMU_EERIE_MSI:-0}" = 1 ]; then
            [[ $L == *msi_caps=1* ]] && ok "MSI capability visible in the guest (simulation-only build, MSI=1): $L" || bad "MSI=1 build without an MSI capability: $L"
            na "MSI delivery in the guest: no guest driver owns this card's MSI (tools/run_backend.py counts the core's MSI over CMP)"
        else
            [[ $L == *interrupt_pin=00*msi_caps=0* ]] && na "interrupt: the core has no MSI and no INTx, as on the board ($L)" || bad "interrupt: unexpected ($L)"
        fi
    else bad "interrupt probe did not run"; fi
    na "DMA: the gatemate-w8 core has no bus-master DMA (EERIE_DMA is the ULX4M-LD build)"
    wait_for "EMU: DEMO_END" 120 || true
    for _ in $(seq 90); do kill -0 $EPID 2>/dev/null || break; sleep 2; done
    kill $EPID 2>/dev/null; wait $EPID 2>/dev/null
    for _ in $(seq 60); do pgrep -f "$OUT/log/eerie-.*jsonl" >/dev/null || break; sleep 1; done
    W=$(ls -t "$OUT"/log/eerie-*.jsonl 2>/dev/null | head -1)
    python3 - "${W:-/dev/null}" "${W%.jsonl}.rtl_sim.log" "$K" >>"$RES" <<'PYEOF'
import json, re, sys
z = [json.loads(r) for r in open(sys.argv[1], encoding="utf-8") if r.strip()]
try:
    log = open(sys.argv[2], encoding="utf-8", errors="replace").read()
except OSError:
    log = ""
k = open(sys.argv[3], encoding="utf-8", errors="replace").read().replace("\r", "")
n = lambda op: sum(1 for x in z if x.get("op") == op)
print(f"INFO witness {sys.argv[1]}: {len(z)} records; rd {n('rd')}, wr {n('wr')}, cfg_rd {n('cfg_rd')}, cfg_wr {n('cfg_wr')}, "
      f"dma_rd {n('dma_rd')}, dma_wr {n('dma_wr')}, msi {n('msi')}")
lspci = re.findall(r"^(?:\S+ login: )?[0-9a-f]{2}:[0-9a-f]{2}\.[0-7] .*\[1397:(?:4d32|4753)\].*$", k, re.M)
print("INFO lspci: " + (lspci[0].strip() if lspci else "—"))
print(("PASS" if lspci else "FAIL") + " lspci in the guest shows 1397:4d32 (IDs from the RTL)")
m = re.search(r"Checker: (\d+) rules, (\d+) violations", log)
print(("PASS" if m and m.group(2) == "0" else "FAIL") + f" spec checker: {m.group(0) if m else 'no table (rtl_sim did not end cleanly)'}")
for r in re.findall(r"^===>   ([A-Z][A-Z0-9.-]+) +\S+ +\d+ +([1-9]\d*) +(.*)$", log, re.M):
    print(f"INFO checker rule {r[0]}: {r[1]} fail(s) — {r[2][:110]}")
for r in re.findall(r"^\*\*\*\* CHECK (.*)$", log, re.M)[:6]:
    print("INFO checker: " + r.strip()[:200])
print(("PASS" if "rtl_sim eerie: PASS" in log else "FAIL") + " rtl_sim eerie ended with 0 errors")
for line in re.findall(r"^===> rtl_sim eerie: .*(?:MMIO|ms/s).*$", log, re.M):
    print("INFO " + line.strip())
PYEOF
    FAIL=0
    grep -q '^FAIL' "$RES" && FAIL=1
    echo "e2e: $([ $FAIL = 0 ] && echo PASS || echo FAIL) — $RES" | tee -a "$RES"
    exit $FAIL
fi
if [ "$CHILI" = 1 ]; then
    if wait_for "EMU: LSPCI_END" 2400; then ok "guest booted and lspci finished ($((SECONDS - T0)) s)"; else bad "guest did not reach lspci"; fi
    wait_for "EMU: EPLT_B2 rc=" 900 && { has "EMU: EPLT_B2 rc=0" && ok "ep-link-test -b 2 (Burst PIO, the lab's b2 profile) rc=0" || bad "ep-link-test -b 2"; } || bad "ep-link-test -b 2 did not end"
    wait_for "EMU: EPLT_B0 rc=" 900 && { has "EMU: EPLT_B0 rc=0" && ok "ep-link-test -b 0 (firmware PIO) rc=0" || bad "ep-link-test -b 0"; } || bad "ep-link-test -b 0 did not end"
    wait_for "EMU: (CHILI_PIO_OK|CHILI_PIO_FAIL)" 1800 || true
    for t in id pio burst; do has "TEST $t: PASS" && ok "chili_test.py $t (sysfs, no driver)" || bad "chili_test.py $t"; done
    wait_for "EMU: (BT_OK|BT_FAIL)" 1800 || true
    bt_results
    wait_for "EMU: (LITEPCIE_BOUND|LITEPCIE_NO_DEV|LITEPCIE_MISSING)" 300 && has "EMU: LITEPCIE_BOUND litepcie" \
        && ok "LitePCIe's litepcie.ko bound to 1397:cc00, /dev/litepcie0" || bad "litepcie.ko did not bind"
    wait_for "EMU: LP_SCRATCH rc=" 600 && has "EMU: LP_SCRATCH rc=0" && ok "litepcie_util scratch_test rc=0" || bad "litepcie_util scratch_test"
    # dma_test: rows checked after the warm-up loops, 0 errors, MSIs counted by the guest kernel during it
    if wait_for "EMU: LP_DMA_TEST " $(( ${LP_T:-300} + 600 )); then
        L=$(tr -d '\r' <"$K" | grep -a "^EMU: LP_DMA_TEST " | tail -1)
        echo "INFO $L" >>"$RES"
        v() { sed -n "s/.* $1=\([0-9-]*\).*/\1/p" <<<"$L"; }
        [ "$(v checked_rows)" -gt 0 ] && [ "$(v errors)" = 0 ] && ok "litepcie_util dma_test: $(v rx_buffers) RX buffers, $(v checked_rows) rows checked, 0 errors" \
            || bad "litepcie_util dma_test ($L)"
        [ "$(v msi)" -gt 0 ] && ok "MSI in the guest during dma_test: $(v msi) (litepcie IRQ handler, /proc/interrupts)" || bad "no MSI during dma_test"
    else bad "litepcie_util dma_test did not end"; fi
    wait_for "EMU: (CHILI_MSI_OK|CHILI_MSI_FAIL)" 900 || true
    for t in doorbell bme; do has "TEST $t: PASS" && ok "chili_test.py $t (MSI counted by the kernel)" || bad "chili_test.py $t"; done
    wait_for "EMU: DEMO_END" 120 || true
    for _ in $(seq 90); do kill -0 $EPID 2>/dev/null || break; sleep 2; done
    kill $EPID 2>/dev/null; wait $EPID 2>/dev/null
    for _ in $(seq 60); do pgrep -f "$OUT/log/chili-.*jsonl" >/dev/null || break; sleep 1; done
    W=$(ls -t "$OUT"/log/chili-*.jsonl 2>/dev/null | head -1)
    python3 - "${W:-/dev/null}" "${W%.jsonl}.rtl_sim.log" "$K" >>"$RES" <<'PYEOF'
import json, re, sys
z = [json.loads(r) for r in open(sys.argv[1], encoding="utf-8") if r.strip()]
try:
    log = open(sys.argv[2], encoding="utf-8", errors="replace").read()
except OSError:
    log = ""
k = open(sys.argv[3], encoding="utf-8", errors="replace").read().replace("\r", "")
n = lambda op: sum(1 for x in z if x.get("op") == op)
print(f"INFO witness {sys.argv[1]}: {len(z)} records; rd {n('rd')}, wr {n('wr')}, cfg_rd {n('cfg_rd')}, cfg_wr {n('cfg_wr')}, "
      f"dma_rd {n('dma_rd')}, dma_wr {n('dma_wr')}, msi {n('msi')}, doorbell markers {n('msi_marker')}")
lspci = re.findall(r"^(?:\S+ login: )?[0-9a-f]{2}:[0-9a-f]{2}\.[0-7] .*\[1397:cc00\].*$", k, re.M)
print("INFO lspci: " + (lspci[0].strip() if lspci else "—"))
print(("PASS" if lspci else "FAIL") + " lspci in the guest shows 1397:cc00 (IDs from the RTL)")
print(("PASS" if n("dma_rd") and n("dma_wr") else "FAIL") + " witness: the RTL's DMA reached guest RAM (dma_rd and dma_wr)")
km = re.findall(r"^EMU: MSI_GUEST (\d+)", k, re.M)
print(("PASS" if n("msi") and km and int(km[-1]) > 0 else "FAIL")
      + f" MSI: {n('msi')} MSI MWr of the RTL intercepted by the RC model, guest kernel counted {km[-1] if km else '—'} (litepcie)")
m = re.search(r"Checker: (\d+) rules, (\d+) violations", log)
print(("PASS" if m and m.group(2) == "0" else "FAIL") + f" spec checker: {m.group(0) if m else 'no table (rtl_sim did not end cleanly)'}")
print(("PASS" if "rtl_sim chili: PASS" in log else "FAIL") + " rtl_sim chili ended with 0 errors")
for line in re.findall(r"^===> rtl_sim chili: .*(?:MMIO|ms/s).*$", log, re.M):
    print("INFO " + line.strip())
PYEOF
    FAIL=0
    grep -q '^FAIL' "$RES" && FAIL=1
    [ "$(grep -c '^PASS' "$RES")" -ge 15 ] || FAIL=1
    echo "e2e: $([ $FAIL = 0 ] && echo PASS || echo FAIL) — $RES" | tee -a "$RES"
    exit $FAIL
fi
if wait_for "EMU: LSPCI_END" 1500; then ok "guest booted and lspci finished ($((SECONDS - T0)) s)"; else bad "guest did not reach lspci"; fi
# EMU_NET=user opens the guest's path to the host on purpose: then the probe must get through (proves it works)
if [ "${EMU_NET:-restrict}" = user ]; then
    wait_for "EMU: HOST_LOOPBACK_OPEN" 30 && ok "EMU_NET=user: the guest reaches the host GUI through 10.0.2.2 (expected)" \
        || bad "EMU_NET=user: the guest did not reach 10.0.2.2"
else
    wait_for "EMU: HOST_LOOPBACK_BLOCKED" 30 && ok "the guest cannot reach the host's 127.0.0.1 (curl to 10.0.2.2 fails)" \
        || bad "the guest reached the host's 127.0.0.1 through 10.0.2.2 (or did not test it)"
fi
wait_for "EMU: LED_CHASER_OK" 300 && ok "LED chaser over all 8 LEDs in the guest" || bad "LED chaser"
has "EMU: BLINK_OK" && ok "blink.py in the guest" || bad "blink.py"
bt_results
if wait_for "card [0-9a-f:.]+: waiting for a button \(INTx" 180; then
    sleep 1
    python3 "$HERE/gui_click.py" --port "$PORT" --btn 2 --hold 0.4 | tee -a "$RES"
fi
wait_for "EMU: BUTTON_IRQ_OK" 120 && ok "click BTN2 -> INTx in the guest" || bad "the INTx event did not arrive"
if wait_for "card [0-9a-f:.]+: waiting for a button \(poll" 120; then
    sleep 1
    python3 "$HERE/gui_click.py" --port "$PORT" --btn 3 --hold 0.4 | tee -a "$RES"
fi
wait_for "EMU: BUTTON_POLL_OK" 120 && ok "click BTN3 -> status register in the guest" || bad "poll event"
python3 "$HERE/gui_click.py" --port "$PORT" --state >"$OUT/state_end.json" 2>/dev/null || true
wait_for "EMU: DEMO_END" 60 || true
for _ in $(seq 60); do kill -0 $EPID 2>/dev/null || break; sleep 2; done
kill $EPID 2>/dev/null; wait $EPID 2>/dev/null
LOG=$(ls -t "$OUT"/log/card-*.jsonl 2>/dev/null | head -1)   # not rtl-*.jsonl (RTL backend witness)
python3 - "${LOG:-/dev/null}" "$K" >>"$RES" <<'EOF'
import json, re, sys
z = [json.loads(r) for r in open(sys.argv[1], encoding="utf-8")]
k = open(sys.argv[2], encoding="utf-8", errors="replace").read().replace("\r", "")
led = [int(x["v"], 16) for x in z if x.get("src") == "guest" and x.get("op") == "wr" and x.get("reg") == "LED"]
intx = [x for x in z if x.get("op") == "intx"]
btn = [x for x in z if x.get("op") == "btn"]
# a slow guest's getty may print its "NAME login: " prompt in front of the line (getty output, not an echo)
lspci = re.findall(r"^(?:\S+ login: )?[0-9a-f]{2}:[0-9a-f]{2}\.[0-7] Unassigned class \[ff00\]: .*\[(?:cc00:cc00|1397:4d32)\].*$", k, re.M)
print(f"INFO log {sys.argv[1]}: {len(z)} records; guest LED writes {len(led)}; values {sorted(set(led))[:12]}")
print(f"INFO INTx records {len(intx)} (asserted {sum(1 for x in intx if x['v'] == 1)}), clicks {len(btn)}")
print("INFO lspci: " + (lspci[0].strip() if lspci else "—"))
print(("PASS" if len(led) >= 10 and 0xFF in led else "FAIL") + " log: blink (>= 10 LED writes) and the 0xFF pattern")
# guest_demo.sh: blink.py --hz 5 --count 5 -> exactly 1,0 x5 then the final 0, edges 0.1 s apart (1.0 s in total)
BLINK = [1, 0] * 5 + [0]
lt = [x["t"] for x in z if x.get("src") == "guest" and x.get("op") == "wr" and x.get("reg") == "LED"]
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
FAIL=0
grep -q '^FAIL' "$RES" && FAIL=1
[ "$(grep -c '^PASS' "$RES")" -ge 12 ] || FAIL=1
echo "e2e: $([ $FAIL = 0 ] && echo PASS || echo FAIL) — $RES" | tee -a "$RES"
exit $FAIL
