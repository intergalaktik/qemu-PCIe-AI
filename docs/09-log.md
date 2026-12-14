# 9. The log

Everything that happens on the card is written as one JSON object per line to
`logs/card-<profile>-<date>-<time>.jsonl` (directory: `EMU_LOG` or `card.py --log`), and shown live at the
bottom of the GUI. A browser that connects later first receives the last 200 records.

The guest decides how many accesses there are, so the file is bounded: when it reaches `--log-max-mb`
(default 100 MB) it is renamed to `….jsonl.1` (replacing an older `.1`) and a new file starts with a
`log_rotated` record. The log never uses more than twice the limit; `--log-max-mb 0` turns the limit off.

![the live log in the GUI](images/gui_pcie_log.png)

The same log panel with the M.2 module:

![the live log in the GUI, M.2 module](images/gui_m2_log.png)

![the JSONL log file](images/term_host_log_jsonl.png)

| Field | Meaning |
|---|---|
| `t` | seconds since the card started |
| `src` | `guest` (BAR access), `gui` (click, profile change), `card` (interrupt, start/stop, refused request), `vfu` (QEMU connected/disconnected, config space changes) |
| `op` | `rd`, `wr`, `btn`, `intx`, `msi`, `cfg`, `reset`, `connected`, `disconnected`, `profile`, `rejected`, `start`, `stop`, `log_rotated` |
| `bar`, `off`, `size` | BAR number, offset and access size in bytes |
| `reg` | register name from the map (if the offset is a register) |
| `v` | value read/written, INTx level, IRQ mode … |
| `led` | LED output bit mask sampled by the model on the 32-bit `LED` register reads used by Blink. On M.2 `led_only`, a read of `v = "0x0"` gives `led = 1` while the link is up because LED0 indicates the link. |
| `i`, `btn` | button index (0-based) and its label on the board (`BTN1`…`BTN3`) |

Example — BTN2 pressed and released with INTx, the guest reading and clearing the event:

```json
{"t": 52.481, "src": "gui", "op": "btn", "i": 1, "btn": "BTN2", "v": 1}
{"t": 52.481, "src": "card", "op": "intx", "v": 1}
{"t": 52.497, "src": "guest", "op": "rd", "bar": 0, "off": "0x10c", "size": 4, "v": "0x2", "reg": "BTN_EVENT"}
{"t": 52.498, "src": "guest", "op": "wr", "bar": 0, "off": "0x10c", "size": 4, "v": "0x2", "reg": "BTN_EVENT"}
{"t": 52.498, "src": "card", "op": "intx", "v": 0}
```

The log is plain JSON lines, so `jq` works:

```sh
jq -c 'select(.reg == "LED" and .op == "wr") | .v' logs/card-pcie-*.jsonl
```

Requests refused by the GUI's security checks are logged too (`"op": "rejected"`), see [SECURITY.md](../SECURITY.md).

Next: [adding a new card](10-new-card.md).
