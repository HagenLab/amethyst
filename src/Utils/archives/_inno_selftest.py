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
    if "--silent" in args:
        print(r"app\Unofficial_Patch\bin\engine.dll")
        print(r"app\Unofficial_Patch\shaders\psh\water.vcs")
        print(r"app\Vampire.exe")
        print(r"app\Version.inf")
        if "--collisions=rename-all" in args:
            print(r"app\Unofficial_Patch\bin\variants.dat$0")
            print(r"app\Unofficial_Patch\bin\variants.dat#plus")
            print(r"app\Unofficial_Patch\bin\combined.dat")
            print(r"app\Unofficial_Patch\bin\combined.dat#plus$0")
            print(r"app\Unofficial_Patch\bin\icon@1x.png#basic")
            print(r"app\Unofficial_Patch\bin\icon@1x.png#plus")
        else:
            # Plain `--silent --list` on innoextract 1.9 prints a colliding
            # destination only once without `- overwritten`.
            print(r"app\Unofficial_Patch\bin\variants.dat")
            print(r"app\Unofficial_Patch\bin\combined.dat")
            print(r"app\Unofficial_Patch\bin\icon@1x.png")
        print(r"app\Unofficial_Patch\bin\config.ini")
        print(r"app\Unofficial_Patch\bin\config.ini#basic")
        print(r"app\Unofficial_Patch\bin\config.ini#plus")
        print(r"app\2 Extras.txt")
    else:
        # Non-silent `--list` prints original destination paths and marks
        # colliding entries with `- overwritten`, while literal shipped files
        # with `#` suffixes appear once without `- overwritten`.
        print(f'Listing "{target.name}" - created by Inno Setup 5.5.7')
        print(r' - "app\Unofficial_Patch\bin\engine.dll" (1.23 MiB)')
        print(r' - "app\Unofficial_Patch\shaders\psh\water.vcs" (4.00 KiB)')
        print(r' - "app\Vampire.exe" (2.50 MiB)')
        print(r' - "app\Version.inf" (128 B)')
        print(r' - "app\Unofficial_Patch\bin\variants.dat" (265 B) - overwritten')
        print(r' - "app\Unofficial_Patch\bin\variants.dat" (265 B)')
        print(r' - "app\Unofficial_Patch\bin\combined.dat" (265 B) - overwritten')
        print(r' - "app\Unofficial_Patch\bin\combined.dat" (265 B)')
        print(r' - "app\Unofficial_Patch\bin\icon@1x.png" (512 B) - overwritten')
        print(r' - "app\Unofficial_Patch\bin\icon@1x.png" (640 B)')
        print(r' - "app\Unofficial_Patch\bin\config.ini" (100 B)')
        print(r' - "app\Unofficial_Patch\bin\config.ini#basic" (110 B)')
        print(r' - "app\Unofficial_Patch\bin\config.ini#plus" (120 B)')
        print(r' - "app\2 Extras.txt" (42 B)')
        # Destinations sharing one data location share a line; a literal
        # shipped `variants.dat#notes` beside genuine variants.dat collisions.
        print(r' - "app\0-readme.txt" [en], "app\Unofficial_Patch\bin\variants.dat#notes" (12 B)')
        print("Done.")
    sys.exit(0)

# extract: honour -d DIR and --collisions=rename-all like the real tool.
out = Path(args[args.index("--output-dir") + 1]) if "--output-dir" in args else Path(".")
rename_all = any(a == "--collisions=rename-all" for a in args)
files = {
    "Unofficial_Patch/bin/engine.dll": "engine",
    "Unofficial_Patch/shaders/psh/water.vcs": "water",
    "Vampire.exe": "exe",
    "Version.inf": "inf",
    "0-readme.txt": "shared",
    "Unofficial_Patch/bin/variants.dat#notes": "shared",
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
    (bindir / "icon@1x.png#basic").write_text("icon-basic")
    (bindir / "icon@1x.png#plus").write_text("icon-plus")
    (bindir / "config.ini").write_text("cfg-plain")
    (bindir / "config.ini#basic").write_text("cfg-basic")
    (bindir / "config.ini#plus").write_text("cfg-plus")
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
        # Leading digit is part of the filename, not a size.
        self.assertIn("2 Extras.txt", paths)
        # Both destinations on a shared-data listing line are parsed, and
        # neither is marked overwritten.
        self.assertIn("0-readme.txt", paths)
        self.assertIn("Unofficial_Patch/bin/variants.dat#notes", paths)
        self.assertFalse(any(e.overwritten for e in entries
                             if e.path in {"0-readme.txt",
                                           "Unofficial_Patch/bin/variants.dat#notes"}))
        self.assertTrue(all(e.size is None for e in entries))
        self.assertFalse(any(p.startswith("app/") for p in paths))
        colliding = inno.colliding_paths(entries)
        self.assertEqual(colliding, {
            "Unofficial_Patch/bin/variants.dat",
            "Unofficial_Patch/bin/combined.dat",
            "Unofficial_Patch/bin/icon@1x.png",
        })

    def test_colliding_paths_distinguishes_collisions_from_shipped_suffixes(self):
        # Plain-duplicate shape (older innoextract --list).
        plain_dupes = [inno.InnoEntry("a/variants.dat"), inno.InnoEntry("a/variants.dat"),
                       inno.InnoEntry("a/only.dat")]
        self.assertEqual(inno.colliding_paths(plain_dupes), {"a/variants.dat"})
        # Overwritten marker from non-silent `--list`.
        marked = [inno.InnoEntry("a/user.cfg", overwritten=True),
                  inno.InnoEntry("a/user.cfg"),
                  inno.InnoEntry("a/only.dat")]
        self.assertEqual(inno.colliding_paths(marked), {"a/user.cfg"})
        # Distinct shipped filenames ending in `#component`, `$n`, or `@scale`
        # must not be flagged as collisions even alongside the plain name.
        shipped = [
            inno.InnoEntry("a/config.ini"),
            inno.InnoEntry("a/config.ini#basic"),
            inno.InnoEntry("a/config.ini#plus"),
            inno.InnoEntry("a/variants.dat$0"),
            inno.InnoEntry("a/icon@1x.png"),
            inno.InnoEntry("a/icon@2x.png"),
        ]
        self.assertEqual(inno.colliding_paths(shipped), set())

    def test_parse_variant_segment_preserves_suffix_before_literal_filename(self):
        self.assertEqual(inno._parse_variant_segment("icon@1x.png"),
                         ("icon@1x.png", None, None))
        self.assertEqual(inno._parse_variant_segment("icon@1x.png#basic"),
                         ("icon@1x.png", "basic", None))
        self.assertEqual(inno._parse_variant_segment("icon@1x.png#plus$0"),
                         ("icon@1x.png", "plus", "0"))

    def test_non_pe_exe_is_not_inno(self):
        plain = Path(self.tmp.name) / "plain.exe"
        plain.write_bytes(b"NOT-A-PE" + b"\0" * 64)
        self.assertFalse(inno.is_inno_setup(plain))

    def test_extract_strips_app_and_detects_variants(self):
        self.assertTrue(inno.extract_inno(self.exe, self.dest))
        self.assertFalse((self.dest / "app").exists())
        self.assertTrue((self.dest / "Unofficial_Patch/bin/engine.dll").is_file())
        self.assertTrue((self.dest / "Vampire.exe").is_file())
        entries = inno.list_entries(self.exe)
        colliding = inno.colliding_paths(entries)
        shipped = {e.path for e in entries} - colliding
        info = inno.detect_variants(self.dest, colliding, shipped=shipped)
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
        # Colliding filename containing `@1x.png` keeps its destination and variants.
        self.assertEqual(plains["Unofficial_Patch/bin/icon@1x.png"],
                         {"basic": "Unofficial_Patch/bin/icon@1x.png#basic",
                          "plus": "Unofficial_Patch/bin/icon@1x.png#plus"})
        # Non-colliding shipped suffixed files are not grouped.
        self.assertNotIn("Unofficial_Patch/bin/config.ini", plains)

    def test_shipped_suffixed_names_survive_apply_selection(self):
        # Distinct shipped files such as `config.ini#basic`, `config.ini#plus`,
        # and `icon@2x.png` have no collision and must survive untouched, while
        # genuine colliding `icon@1x.png` variants still resolve cleanly.
        inno.extract_inno(self.exe, self.dest)
        bindir = self.dest / "Unofficial_Patch/bin"
        (bindir / "icon@2x.png").write_text("2x")
        entries = inno.list_entries(self.exe)
        colliding = inno.colliding_paths(entries)
        # `variants.dat#notes` is the second destination on a shared listing
        # line; the parser must record it as shipped.
        shipped = {e.path for e in entries} - colliding
        self.assertIn("Unofficial_Patch/bin/variants.dat#notes", shipped)
        info = inno.detect_variants(self.dest, colliding, shipped=shipped)
        self.assertNotIn("Unofficial_Patch/bin/icon", {g.plain_path for g in info.groups})
        self.assertNotIn("Unofficial_Patch/bin/config.ini", {g.plain_path for g in info.groups})
        self.assertNotIn("notes", info.components)
        inno.apply_selection(self.dest, info, None)
        self.assertEqual((bindir / "icon@1x.png").read_text(), "icon-basic")
        self.assertFalse((bindir / "icon@1x.png#basic").exists())
        self.assertFalse((bindir / "icon@1x.png#plus").exists())
        self.assertEqual((bindir / "icon@2x.png").read_text(), "2x")
        self.assertEqual((bindir / "config.ini").read_text(), "cfg-plain")
        self.assertEqual((bindir / "config.ini#basic").read_text(), "cfg-basic")
        self.assertEqual((bindir / "config.ini#plus").read_text(), "cfg-plus")
        self.assertEqual((bindir / "variants.dat#notes").read_text(), "shared")

    def test_apply_selection_default_and_explicit(self):
        entries = inno.list_entries(self.exe)
        colliding = inno.colliding_paths(entries)
        shipped = {e.path for e in entries} - colliding
        inno.extract_inno(self.exe, self.dest)
        info = inno.detect_variants(self.dest, colliding, shipped=shipped)
        plain = self.dest / "Unofficial_Patch/bin/variants.dat"
        applied = inno.apply_selection(self.dest, info, None)
        self.assertEqual(applied, "basic")
        self.assertEqual(plain.read_text(), "basic")
        self.assertFalse((self.dest / "Unofficial_Patch/bin/variants.dat#plus").exists())
        self.assertFalse((self.dest / "Unofficial_Patch/bin/combined.dat#plus$0").exists())
        self.assertEqual((self.dest / "Unofficial_Patch/bin/combined.dat").read_text(), "basic")
        self.assertEqual((self.dest / "Unofficial_Patch/bin/icon@1x.png").read_text(), "icon-basic")

        # Re-extract and choose plus explicitly.
        inno.extract_inno(self.exe, self.dest)
        info = inno.detect_variants(self.dest, colliding, shipped=shipped)
        applied = inno.apply_selection(self.dest, info, ["plus"])
        self.assertEqual(applied, "plus")
        self.assertEqual(plain.read_text(), "plus")
        self.assertEqual((self.dest / "Unofficial_Patch/bin/icon@1x.png").read_text(), "icon-plus")
        self.assertFalse((self.dest / "Unofficial_Patch/bin/variants.dat#basic").exists())
        self.assertFalse((self.dest / "Unofficial_Patch/bin/icon@1x.png#basic").exists())


if __name__ == "__main__":
    unittest.main()
