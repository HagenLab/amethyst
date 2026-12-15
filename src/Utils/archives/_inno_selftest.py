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
    if "--collisions=rename-all" in args:
        # innoextract 1.9 shape (#9): a colliding destination is printed once
        # per variant, suffixed; there are NO plain duplicate lines.
        print(r"app\Unofficial_Patch\bin\variants.dat$0")
        print(r"app\Unofficial_Patch\bin\variants.dat#plus")
        print(r"app\Unofficial_Patch\bin\combined.dat")
        print(r"app\Unofficial_Patch\bin\combined.dat#plus$0")
    else:
        # Pre-rename-all listing shape: plain duplicates.
        print(r"app\Unofficial_Patch\bin\variants.dat")
        print(r"app\Unofficial_Patch\bin\variants.dat")
        print(r"app\Unofficial_Patch\bin\combined.dat")
        print(r"app\Unofficial_Patch\bin\combined.dat")
    print(r"app\2 Extras.txt")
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
# Colliding component variants of one destination, as innoextract writes
# them under --collisions=rename-all: the unfiltered base entry gets "$0"
# and the Components:plus override gets "#plus". combined.dat covers the
# unsuffixed-base shape with a combined "#plus$0" suffix on the override.
bindir = out / "app" / "Unofficial_Patch" / "bin"
if rename_all:
    (bindir / "variants.dat$0").write_text("basic")
    (bindir / "variants.dat#plus").write_text("plus")
    (bindir / "combined.dat").write_text("basic")
    (bindir / "combined.dat#plus$0").write_text("plus")
else:
    (bindir / "variants.dat").write_text("basic")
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
        # --silent --list prints names only: a leading digit is filename, not a size.
        self.assertIn("2 Extras.txt", paths)
        self.assertTrue(all(e.size is None for e in entries))
        self.assertFalse(any(p.startswith("app/") for p in paths))
        colliding = inno.colliding_paths(entries)
        self.assertEqual(colliding, {
            "Unofficial_Patch/bin/variants.dat", "Unofficial_Patch/bin/combined.dat"})

    def test_colliding_paths_covers_both_listing_shapes(self):
        # Plain-duplicate shape (older innoextract --list).
        plain_dupes = [inno.InnoEntry("a/variants.dat"), inno.InnoEntry("a/variants.dat"),
                       inno.InnoEntry("a/only.dat")]
        self.assertEqual(inno.colliding_paths(plain_dupes), {"a/variants.dat"})
        # Rename-all shape (innoextract 1.9, #9): suffixed once per variant,
        # no plain duplicates; suffixed entries mark their plain path.
        renamed = [inno.InnoEntry("a/user.cfg#basic"), inno.InnoEntry("a/user.cfg#plus"),
                   inno.InnoEntry("a/variants.dat$0"), inno.InnoEntry("a/combined.dat"),
                   inno.InnoEntry("a/combined.dat#plus$0"), inno.InnoEntry("a/only.dat")]
        self.assertEqual(inno.colliding_paths(renamed),
                         {"a/user.cfg", "a/variants.dat", "a/combined.dat"})
        # A shipped @-mid-name asset is not a variant suffix.
        shipped = [inno.InnoEntry("a/icon@1x.png"), inno.InnoEntry("a/icon@2x.png")]
        self.assertEqual(inno.colliding_paths(shipped), set())

    def test_non_pe_exe_is_not_inno(self):
        plain = Path(self.tmp.name) / "plain.exe"
        plain.write_bytes(b"NOT-A-PE" + b"\0" * 64)
        self.assertFalse(inno.is_inno_setup(plain))

    def test_extract_strips_app_and_detects_variants(self):
        self.assertTrue(inno.extract_inno(self.exe, self.dest))
        self.assertFalse((self.dest / "app").exists())
        self.assertTrue((self.dest / "Unofficial_Patch/bin/engine.dll").is_file())
        self.assertTrue((self.dest / "Vampire.exe").is_file())
        colliding = inno.colliding_paths(inno.list_entries(self.exe))
        info = inno.detect_variants(self.dest, colliding)
        self.assertTrue(info.has_variants)
        self.assertEqual(info.components, ["basic", "plus"])
        self.assertEqual(info.default_component(), "basic")
        plains = {g.plain_path: g.variants for g in info.groups}
        # "$0"-only base member is labeled "basic" beside "#plus".
        self.assertEqual(plains["Unofficial_Patch/bin/variants.dat"],
                         {"basic": "Unofficial_Patch/bin/variants.dat$0",
                          "plus": "Unofficial_Patch/bin/variants.dat#plus"})
        # Unsuffixed base also counts as "basic"; combined suffix "#plus$0"
        # still parses as component "plus".
        self.assertEqual(plains["Unofficial_Patch/bin/combined.dat"]["basic"],
                         "Unofficial_Patch/bin/combined.dat")
        self.assertEqual(plains["Unofficial_Patch/bin/combined.dat"]["plus"],
                         "Unofficial_Patch/bin/combined.dat#plus$0")

    def test_shipped_at_suffix_names_are_not_variants(self):
        # Assets like icon@1x.png are not innoextract collisions (--list has
        # no duplicate destination for them) and must survive untouched.
        inno.extract_inno(self.exe, self.dest)
        bindir = self.dest / "Unofficial_Patch/bin"
        (bindir / "icon@1x.png").write_text("1x")
        (bindir / "icon@2x.png").write_text("2x")
        colliding = inno.colliding_paths(inno.list_entries(self.exe))
        info = inno.detect_variants(self.dest, colliding)
        self.assertNotIn("Unofficial_Patch/bin/icon", {g.plain_path for g in info.groups})
        inno.apply_selection(self.dest, info, None)
        self.assertEqual((bindir / "icon@1x.png").read_text(), "1x")
        self.assertEqual((bindir / "icon@2x.png").read_text(), "2x")

    def test_apply_selection_default_and_explicit(self):
        colliding = inno.colliding_paths(inno.list_entries(self.exe))
        inno.extract_inno(self.exe, self.dest)
        info = inno.detect_variants(self.dest, colliding)
        plain = self.dest / "Unofficial_Patch/bin/variants.dat"
        applied = inno.apply_selection(self.dest, info, None)
        self.assertEqual(applied, "basic")
        self.assertEqual(plain.read_text(), "basic")
        self.assertFalse((self.dest / "Unofficial_Patch/bin/variants.dat#plus").exists())
        self.assertFalse((self.dest / "Unofficial_Patch/bin/combined.dat#plus$0").exists())
        self.assertEqual((self.dest / "Unofficial_Patch/bin/combined.dat").read_text(), "basic")

        # Re-extract and choose plus explicitly.
        inno.extract_inno(self.exe, self.dest)
        info = inno.detect_variants(self.dest, colliding)
        applied = inno.apply_selection(self.dest, info, ["plus"])
        self.assertEqual(applied, "plus")
        self.assertEqual(plain.read_text(), "plus")
        self.assertFalse((self.dest / "Unofficial_Patch/bin/variants.dat#basic").exists())


if __name__ == "__main__":
    unittest.main()
