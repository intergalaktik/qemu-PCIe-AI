#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""tools/deb_deps.py: every library QEMU needs and the system lacks is unpacked by deps.sh.
Regression: on a minimal arm64 Debian libslirp0 was missing, so QEMU had no user networking and deps.sh failed.
  python3 -m unittest -v tests.test_deb_deps"""
import contextlib, io, os, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import deb_deps  # noqa: E402

BPO = """\
Package: qemu-system-arm
Version: 1:11.1.3+ds-2~bpo13+1
Depends: qemu-system-common (= 1:11.1.3+ds-2~bpo13+1), libc6 (>= 2.38), libslirp0 (>= 4.7.0), libpixman-1-0 (>= 0.30), libfdt1 (>= 1.7) | libfdt-alt
Filename: pool/main/q/qemu/qemu-system-arm_11.1.3_arm64.deb

Package: qemu-system-common
Version: 1:11.1.3+ds-2~bpo13+1
Depends: libc6
"""
MAIN = """\
Package: libslirp0
Version: 4.8.0-1
Depends: libc6 (>= 2.34), libglib2.0-0t64 (>= 2.75.3)

Package: libglib2.0-0t64
Version: 2.84.4-3
Depends: libc6

Package: libpixman-1-0
Version: 0.44.0-3
Depends: libc6

Package: libfdt1
Version: 1.7.2-2
Depends: libc6

Package: qemu-system-arm
Version: 1:10.0.6+ds-0+deb13u2
Depends: libc6
"""


class TestDebDeps(unittest.TestCase):
    def resolve(self, have):
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("bpo", BPO), ("main", MAIN)):
                with open(os.path.join(d, name), "w") as f:
                    f.write(text)
            out = io.StringIO()
            with mock.patch.object(deb_deps, "installed", return_value=set(have)), contextlib.redirect_stdout(out):
                rc = deb_deps.main(["--index", f"bpo={d}/bpo", "--index", f"main={d}/main", "--prefer", "qemu-",
                                    "qemu-system-arm"])
            self.assertEqual(rc, 0)
            return set(tuple(l.split()) for l in out.getvalue().splitlines())

    def test_minimal_system_gets_libslirp0_and_its_deps(self):
        got = self.resolve(have=())
        self.assertIn(("main", "libslirp0"), got)
        self.assertIn(("main", "libglib2.0-0t64"), got)
        self.assertIn(("bpo", "qemu-system-arm"), got, "qemu-* comes from backports")
        self.assertNotIn(("main", "qemu-system-arm"), got)

    def test_installed_libraries_are_not_unpacked(self):
        got = self.resolve(have=("libslirp0", "libglib2.0-0t64", "libpixman-1-0", "libfdt1"))
        self.assertEqual(got, {("bpo", "qemu-system-arm"), ("bpo", "qemu-system-common")})

    def test_unknown_package_fails(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x")
            with open(p, "w") as f:
                f.write("Package: a\nDepends: does-not-exist\n")
            with mock.patch.object(deb_deps, "installed", return_value=set()), \
                    contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(deb_deps.main(["--index", f"m={p}", "a"]), 1)


if __name__ == "__main__":
    unittest.main()
