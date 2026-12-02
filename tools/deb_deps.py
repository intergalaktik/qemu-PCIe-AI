#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Resolve the Debian packages that must be unpacked (without root) for a set of root packages.

Walks Depends/Pre-Depends through the given Packages indexes and prints, one per line,
"<index> <package>" for every package that is NOT already installed on this system.
The first index that has a package wins, except that packages named in --prefer come from
the first index (backports). Alternatives "a | b": the first one that is installed or available.

  deb_deps.py --index bpo=Packages.bpo --index main=Packages.main --prefer qemu- ROOT...
"""
import argparse, re, subprocess, sys

SKIP = {"debconf", "dpkg", "init-system-helpers", "adduser", "libc6", "libgcc-s1"}


def parse(path):
    pk = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for block in f.read().split("\n\n"):
            d, key = {}, None
            for line in block.splitlines():
                if line.startswith((" ", "\t")) and key:
                    d[key] += " " + line.strip()
                elif ":" in line:
                    key, _, v = line.partition(":")
                    d[key] = v.strip()
            if "Package" in d:
                pk.setdefault(d["Package"], d)
                for p in d.get("Provides", "").split(","):
                    name = p.strip().split(" ")[0]
                    if name:
                        pk.setdefault("virtual:" + name, d)
    return pk


def installed():
    try:
        out = subprocess.run(["dpkg-query", "-W", "-f=${Package}\t${Status}\t${Provides}\n"],
                             capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return set()
    have = set()
    for line in out.splitlines():
        name, status, prov = (line.split("\t") + ["", ""])[:3]
        if status.endswith("installed") and "not-installed" not in status and "config-files" not in status:
            have.add(name.split(":")[0])
            have.update(p.strip().split(" ")[0] for p in prov.split(",") if p.strip())
    return have


def main(argv=None):
    a = argparse.ArgumentParser()
    a.add_argument("--index", action="append", required=True, help="NAME=Packages file, in priority order")
    a.add_argument("--prefer", action="append", default=[], help="name prefix taken from the first index")
    a.add_argument("--ignore-installed", action="store_true", help="resolve as if nothing were installed")
    a.add_argument("roots", nargs="+")
    x = a.parse_args(argv)
    idx = [(n, parse(p)) for n, p in (s.split("=", 1) for s in x.index)]
    have = set() if x.ignore_installed else installed()

    def find(name):
        order = idx if any(name.startswith(p) for p in x.prefer) else idx[1:] + idx[:1]
        for n, pk in order:
            if name in pk:
                return n, pk[name]
        for n, pk in order:
            if "virtual:" + name in pk:
                return n, pk["virtual:" + name]
        return None, None

    out, seen, todo = [], set(), list(x.roots)
    while todo:
        name = todo.pop()
        if name in seen or name in SKIP:
            continue
        seen.add(name)
        if name in have and name not in x.roots:
            continue
        n, d = find(name)
        if d is None:
            print(f"deb_deps: package {name} not found in any index", file=sys.stderr)
            return 1
        if d["Package"] != name and d["Package"] in seen:
            continue
        seen.add(d["Package"])
        out.append((n, d["Package"]))
        for field in ("Pre-Depends", "Depends"):
            for dep in filter(None, (s.strip() for s in d.get(field, "").split(","))):
                alts = [re.split(r"[\s(:]", alt.strip(), maxsplit=1)[0] for alt in dep.split("|")]
                if any(alt in have for alt in alts):
                    continue
                pick = next((alt for alt in alts if find(alt)[1] is not None), alts[0])
                todo.append(pick)
    for n, p in sorted(out):
        print(n, p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
