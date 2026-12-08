#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""The public repository stays clean: licence headers, no guest images, no local paths.

See docs/SECURITY_LICENCE_AUDIT_20261206.md. Runs on the tracked files (git ls-files), so CI checks
exactly what is published.
  python3 -m unittest -v tests.test_repo_hygiene"""
import os, re, subprocess, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Files that are not source code: documentation, data, images, licence texts.
NO_HEADER = re.compile(r"(\.md|\.png|\.json|\.jsonl|(^|/)LICENSE|(^|/)COPYING|(^|/)\.gitignore)$")
# The only GPL files: they build and link the GPL-3.0+ pcieVHost/VProc RC model (THIRD_PARTY_NOTICES.md).
GPL_ALLOWED = {"rtl/chili/Makefile", "rtl/chili/a7rc_emu/VUserMain2.cpp", "rtl/eerie/Makefile", "rtl/eerie/tb_eerie.sv"}
IMAGE_EXT = (".qcow2", ".img", ".iso", ".raw", ".vmdk", ".vdi")


def tracked():
    try:
        out = subprocess.run(["git", "-C", ROOT, "ls-files", "-z"], capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        raise unittest.SkipTest("not a git checkout")
    return [p for p in out.decode().split("\0") if p and os.path.isfile(os.path.join(ROOT, p))]


def head(path, lines=8):
    with open(os.path.join(ROOT, path), "rb") as f:
        return b"".join(f.readline() for _ in range(lines)).decode(errors="replace")


class Licences(unittest.TestCase):
    def test_every_source_file_has_spdx(self):
        missing = [p for p in tracked() if not NO_HEADER.search(p) and "SPDX-License-Identifier:" not in head(p)]
        self.assertEqual(missing, [], "add an SPDX-License-Identifier header")

    def test_gpl_only_where_listed(self):
        gpl = {p for p in tracked() if re.search(r"SPDX-License-Identifier:\s*L?GPL", head(p))}
        self.assertEqual(gpl - GPL_ALLOWED, set(), "a new GPL file must be listed in THIRD_PARTY_NOTICES.md")

    def test_license_files_present(self):
        files = set(tracked())
        for f in ("LICENSE", "THIRD_PARTY_NOTICES.md", "rtl/chili/COPYING"):
            self.assertIn(f, files)
        self.assertIn("BSD 3-Clause License", head("LICENSE", 1))


class NoLeaks(unittest.TestCase):
    def test_no_guest_images(self):
        self.assertEqual([p for p in tracked() if p.lower().endswith(IMAGE_EXT)], [])

    def test_no_large_files(self):
        big = [p for p in tracked() if os.path.getsize(os.path.join(ROOT, p)) > 2_000_000]
        self.assertEqual(big, [], "large binaries do not belong in the repository")

    def test_no_local_paths_or_lab_addresses(self):
        pat = re.compile(rb"/home/[a-z]|/Users/[A-Za-z]|192\.168\.\d+\.\d+|BEGIN [A-Z ]*PRIVATE KEY"
                         rb"|ghp_[A-Za-z0-9]{20}|github_pat_|xox[bp]-|AKIA[0-9A-Z]{16}")
        hits = []
        for p in tracked():
            if p == "tests/test_repo_hygiene.py":
                continue
            with open(os.path.join(ROOT, p), "rb") as f:
                for n, line in enumerate(f, 1):
                    if pat.search(line):
                        hits.append(f"{p}:{n}")
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
