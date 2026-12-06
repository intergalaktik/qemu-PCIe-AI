#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""What "the log of the RTL backend equals the log of the model" means — defined once (ADR-EMU-0002 §4.3).

  python3 tests/log_diff.py A.jsonl B.jsonl        exit 0 = equal, 1 = different (unified diff printed)

Compared: the ops rd, wr, btn, msi, intx, reset, and of each only op, bar, off, size, i, v.
Not compared: t / sim_ns / src / reg (timing, origin, the name comes from the same map anyway), and the value of
reads of the CLOCK register (0x128): the model counts wall time, the RTL counts cycles. LED events are not in the
log, so the blink phase never enters the comparison."""
import difflib, json, sys

OPS = ("rd", "wr", "btn", "msi", "intx", "reset")
FIELDS = ("op", "bar", "off", "size", "i", "v")
CLOCK_OFF = 0x128


def canon(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            z = json.loads(line)
            if z.get("op") not in OPS:
                continue
            c = {k: z[k] for k in FIELDS if k in z}
            if c["op"] == "rd" and int(str(c.get("off", "0")), 0) & ~3 == CLOCK_OFF:
                c["v"] = "<clock>"
            out.append(json.dumps(c, sort_keys=True))
    return out


def diff(a, b):
    """Unified diff lines of the canonical forms of two logs (empty = equal)."""
    return list(difflib.unified_diff(canon(a), canon(b), a, b, lineterm="", n=2))


def main(argv):
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    d = diff(*argv)
    n = len(canon(argv[0]))
    if d:
        print("\n".join(d[:200]))
        print(f"log_diff: DIFFERENT ({sum(1 for x in d if x[:1] in '+-' and x[:3] not in ('---', '+++'))} lines)")
        return 1
    print(f"log_diff: EQUAL ({n} compared records)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
