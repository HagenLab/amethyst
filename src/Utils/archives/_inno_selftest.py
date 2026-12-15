"""Focused tests for Inno Setup support (Utils.archives.inno).

Uses a stub ``innoextract`` on PATH (no real installer needed) plus, when a
real ``innoextract`` is available, a smoke check that a non-MZ .exe is not
mistaken for an Inno installer.

Run from the source tree with::

    PYTHONPATH=src python3 -m Utils.archives._inno_selftest -v
"""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from Utils.archives import inno

_STUB = r'''
import sys
from pathlib import Path

args = sys.argv[1:]
target = Path(args[args.index("--") + 1]) if "--" in args else None

def is_mz():
    try:
        return target.read_bytes()[:2] == b"MZ"
    except Exception:
        return False

if "--data-version" in args:
    if is_mz():
        print("5.5.7")
        sys.exit(0)
    sys.exit(2)

if "--list" in args:
    print(r"app\Unofficial_Patch\bin\engine.dll")
    print(r"app\Unofficial_Patch\shaders\psh\water.vcs")
    print(r"app\Vampire.exe")
    print(r"app\Version.inf")
    sys.exit(0)

# extract: honour -d DIR and --collisions=rename-all like the real tool.
out = Path(args[args.index("--output-dir") + 1]) if "--output-dir" in args else Path(".")
rename_all = any(a == "--collisions=rename-all" for a in args)
files = {
    "Unofficial_Patch/bin/engine.dll": "engine",
    "Unofficial_Patch/shaders/psh/water.vcs": "water",
    "Vampire.exe": "exe",
    "Version.inf": "inf",
}
for rel, content in files.items():
    dest = out / "app" / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content)
# Colliding component variants of one destination.
coll = out / "app" / "Unofficial_Patch" / "bin" / "variants.dat"
if rename_all:
    (out / "app" / "Unofficial_Patch" / "bin" / "variants.dat#basic").write_text("basic")
    (out / "app" / "Unofficial_Patch" / "bin" / "variants.dat#plus").write_text("plus")
else:
    coll.write_text("basic")
sys.exit(0)
'''


class InnoSelfTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bin = Path(self.tmp.name) / "bin"
        self.bin.mkdir()
        stub = self.bin / "innoextract"
        stub.write_text(f"#!{sys.executable}\n" + _STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
        self._old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = str(self.bin)
        inno._data_version_cached.cache_clear()
        self.exe = Path(self.tmp.name) / "VTMBup120.15-setup.exe"
        self.exe.write_bytes(b"MZ" + b"\0" * 128)
        self.dest = Path(self.tmp.name) / "out"

    def tearDown(self):
        os.environ["PATH"] = self._old_path
        inno._data_version_cached.cache_clear()
        self.tmp.cleanup()

    def test_missing_innoextract_is_a_clear_error(self):
        empty = Path(self.tmp.name) / "empty-bin"
        empty.mkdir()
        os.environ["PATH"] = str(empty)
        inno._data_version_cached.cache_clear()
        with self.assertRaises(inno.InnoSetupError) as ctx:
            inno.find_innoextract()
        self.assertIn("innoextract not found on PATH", str(ctx.exception))
        with self.assertRaises(inno.InnoSetupError):
            inno.extract_inno(self.exe, self.dest)
        with self.assertRaises(inno.InnoSetupError):
            inno.list_entries(self.exe)

    def test_is_inno_setup_and_list_strips_app(self):
        self.assertTrue(inno.is_inno_setup(self.exe))
        entries = inno.list_entries(self.exe)
        paths = [e.path for e in entries]
        self.assertIn("Unofficial_Patch/bin/engine.dll", paths)
        self.assertIn("Vampire.exe", paths)
        self.assertFalse(any(p.startswith("app/") for p in paths))

    def test_non_pe_exe_is_not_inno(self):
        plain = Path(self.tmp.name) / "plain.exe"
        plain.write_bytes(b"NOT-A-PE" + b"\0" * 64)
        self.assertFalse(inno.is_inno_setup(plain))

    def test_extract_strips_app_and_detects_variants(self):
        self.assertTrue(inno.extract_inno(self.exe, self.dest))
        self.assertFalse((self.dest / "app").exists())
        self.assertTrue((self.dest / "Unofficial_Patch/bin/engine.dll").is_file())
        self.assertTrue((self.dest / "Vampire.exe").is_file())
        info = inno.detect_variants(self.dest)
        self.assertTrue(info.has_variants)
        self.assertEqual(info.components, ["basic", "plus"])
        self.assertEqual(info.default_component(), "basic")
        self.assertEqual(info.groups[0].plain_path, "Unofficial_Patch/bin/variants.dat")

    def test_apply_selection_default_and_explicit(self):
        inno.extract_inno(self.exe, self.dest)
        info = inno.detect_variants(self.dest)
        plain = self.dest / "Unofficial_Patch/bin/variants.dat"
        applied = inno.apply_selection(self.dest, info, None)
        self.assertEqual(applied, "basic")
        self.assertEqual(plain.read_text(), "basic")
        self.assertFalse((self.dest / "Unofficial_Patch/bin/variants.dat#plus").exists())

        # Re-extract and choose plus explicitly.
        inno.extract_inno(self.exe, self.dest)
        info = inno.detect_variants(self.dest)
        applied = inno.apply_selection(self.dest, info, ["plus"])
        self.assertEqual(applied, "plus")
        self.assertEqual(plain.read_text(), "plus")
        self.assertFalse((self.dest / "Unofficial_Patch/bin/variants.dat#basic").exists())


if __name__ == "__main__":
    unittest.main()
