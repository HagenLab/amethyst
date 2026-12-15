"""Inno Setup ``.exe`` installer support via ``innoextract``.

Generic (not Bloodlines-specific): any Inno Setup installer can be listed and
extracted without running it. Extracted files land under the installer's
``app/`` folder (the ``{app}`` constant); :func:`extract_inno` strips that
prefix so files sit at the destination root.

Colliding entries (the same destination shipped by several installer
components, e.g. a "basic" and a "plus" variant) are extracted with
``--collisions=rename-all`` so every variant survives on disk with a
``#<component>`` (or ``$<n>``) suffix instead of silently overwriting each
other. :func:`detect_variants` groups them, :func:`apply_selection` keeps the
chosen variant at the plain path and removes the rest.

This module is suitable for upstreaming to ChrisDKN/Amethyst-Mod-Manager:
it has no game-specific knowledge.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

MISSING_MESSAGE = (
    "innoextract not found on PATH: install innoextract "
    "(e.g. `dnf install innoextract` on Bazzite/Fedora, "
    "`apt install innoextract` on Debian/Ubuntu) to inspect or install "
    "Inno Setup .exe installers."
)


class InnoSetupError(ValueError):
    """An Inno Setup installer could not be listed/extracted (or the tool is missing)."""


def find_innoextract() -> str:
    tool = shutil.which("innoextract")
    if not tool:
        raise InnoSetupError(MISSING_MESSAGE)
    return tool


def _looks_like_pe(path: Path) -> bool:
    try:
        with path.open("rb") as source:
            return source.read(2) == b"MZ"
    except OSError:
        return False


@lru_cache(maxsize=128)
def _data_version_cached(path_str: str, size: int, mtime_ns: int) -> str:
    try:
        result = subprocess.run(
            [find_innoextract(), "--data-version", "--", path_str],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode:
        return ""
    return result.stdout.strip()


def data_version(path) -> str:
    """Inno Setup data version (e.g. ``"5.5.7"``) or ``""`` if not an Inno installer."""
    path = Path(path)
    try:
        stat = path.stat()
        return _data_version_cached(str(path), stat.st_size, stat.st_mtime_ns)
    except OSError:
        return ""


def is_inno_setup(path) -> bool:
    path = Path(path)
    return path.suffix.lower() == ".exe" and _looks_like_pe(path) and bool(data_version(path))


@dataclass(frozen=True)
class InnoEntry:
    """One file in an Inno installer; ``path`` is ``/``-separated, ``app/`` stripped."""
    path: str
    size: int | None = None


def strip_app_prefix(entry: str) -> str:
    entry = entry.replace("\\", "/").strip("/")
    if entry[:4].lower() == "app/":
        return entry[4:]
    return entry


def _run_list(path: Path, tool: str, cancel=None) -> list[str]:
    if cancel is not None and cancel.is_set():
        raise InterruptedError("Inno Setup inspection cancelled")
    try:
        result = subprocess.run(
            [tool, "--silent", "--list", "--", str(path)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300,
            check=False,
        )
    except OSError as exc:
        raise InnoSetupError(f"innoextract failed to list {path.name}: {exc}") from exc
    if cancel is not None and cancel.is_set():
        raise InterruptedError("Inno Setup inspection cancelled")
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-500:]
        raise InnoSetupError(f"innoextract could not list {path.name}: {detail}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def list_entries(path, cancel=None) -> list[InnoEntry]:
    """List installer entries (machine-readable ``--silent --list`` output)."""
    tool = find_innoextract()
    path = Path(path)
    rows = []
    for raw in _run_list(path, tool, cancel=cancel):
        # --silent --list prints one name per line; tolerate a leading size.
        match = re.match(r"^(\d+)\s+(.*)$", raw)
        size = int(match.group(1)) if match else None
        name = match.group(2) if match else raw
        rows.append(InnoEntry(strip_app_prefix(name), size))
    return rows


_SUFFIX_TAIL_RE = re.compile(r"(?:#([^#@$]+)|@([^#@$]+)|\$(\d+))$")


def _parse_variant_segment(segment: str):
    """Split one path segment into (plain, component-or-None).

    Handles innoextract rename-all suffix chains appended to a filename:
    ``#<component>``, ``@<lang|arch>`` and ``$<index>`` in any combination
    (e.g. ``foo.dat#plus$0``, ``foo.dat#basic@en``). The component label is
    the ``#`` token when present, else the ``@`` token, else ``$<index>``."""
    plain = segment
    component = None
    index = None
    saw_suffix = False
    while plain:
        match = _SUFFIX_TAIL_RE.search(plain)
        if not match:
            break
        saw_suffix = True
        if match.group(1) is not None and component is None:
            component = match.group(1)
        elif match.group(2) is not None and component is None:
            component = match.group(2)
        elif match.group(3) is not None and index is None:
            index = match.group(3)
        plain = plain[:match.start()]
    if not saw_suffix:
        return segment, None
    if component is None:
        component = f"${index}" if index is not None else "variant"
    return plain, component


def _parse_variant_rel(rel: str):
    """(plain_rel, component-or-None) for a ``/``-separated relative path.

    Every segment is parsed, so a ``#<component>`` suffix on a directory
    segment (component ids containing ``/``) is handled too."""
    plain_parts = []
    component = None
    for segment in rel.split("/"):
        plain, seg_component = _parse_variant_segment(segment)
        plain_parts.append(plain)
        if component is None and seg_component is not None and "#" in segment:
            component = seg_component
        elif component is None and seg_component is not None:
            component = seg_component
    return "/".join(plain_parts), component


@dataclass
class InnoVariantGroup:
    """All on-disk variants of one destination path."""
    plain_path: str                      # destination relative to the extract root
    variants: dict[str, str] = field(default_factory=dict)  # component -> variant rel path


@dataclass
class InnoInfo:
    """Variant manifest for one extracted Inno installer."""
    groups: list[InnoVariantGroup] = field(default_factory=list)

    @property
    def has_variants(self) -> bool:
        return bool(self.groups)

    @property
    def components(self) -> list[str]:
        names: list[str] = []
        for group in self.groups:
            for name in group.variants:
                if name not in names:
                    names.append(name)
        return names

    def component_files(self, component: str) -> list[str]:
        return [g.plain_path for g in self.groups if component in g.variants]

    def default_component(self) -> str:
        """Deterministic safe default: prefer basic/default/main, else first seen."""
        names = self.components
        for preferred in ("basic", "default", "main"):
            for name in names:
                if name.lower() == preferred:
                    return name
        return names[0] if names else ""


def detect_variants(extract_dir: Path) -> InnoInfo:
    """Group rename-all variant files in *extract_dir* by their plain path.

    Per innoextract's rename rules, ``#<component>`` is appended only to
    files specific to a single component: with an unfiltered base entry and
    a ``Components: plus`` override, extraction yields the base file
    **unsuffixed** (``foo.dat``) plus ``foo.dat#plus``. That unsuffixed file
    participates in the group as component ``"basic"`` (or ``"base"`` when a
    ``#basic`` variant already exists)."""
    extract_dir = Path(extract_dir)
    by_plain: dict[str, dict[str, str]] = {}
    unsuffixed: set[str] = set()
    for path in sorted(p for p in extract_dir.rglob("*") if p.is_file()):
        rel = path.relative_to(extract_dir).as_posix()
        plain_rel, component = _parse_variant_rel(rel)
        if component is None:
            unsuffixed.add(rel)
            continue
        by_plain.setdefault(plain_rel, {})[component] = rel
    groups: list[InnoVariantGroup] = []
    for plain, variants in sorted(by_plain.items()):
        if plain in unsuffixed:
            label = "base" if "basic" in variants else "basic"
            variants = {label: plain, **variants}
        if len(variants) > 1:
            groups.append(InnoVariantGroup(plain, variants))
    return InnoInfo(groups)


def apply_selection(extract_dir: Path, info: InnoInfo, selected=None) -> str:
    """Keep one variant per group at the plain path; delete the rest.

    *selected* is a component name, a list of component names (the first one
    present in a group wins), or None for the deterministic default.
    Returns the component applied (``""`` when there are no variants)."""
    if not info.has_variants:
        return ""
    extract_dir = Path(extract_dir)
    if selected is None:
        wanted = [info.default_component()]
    elif isinstance(selected, str):
        wanted = [selected]
    else:
        wanted = list(selected)
    applied = ""
    for group in info.groups:
        chosen_name = next((n for n in wanted if n in group.variants), None)
        if chosen_name is None:
            chosen_name = info.default_component() if info.default_component() in group.variants \
                else next(iter(group.variants))
        chosen_rel = group.variants[chosen_name]
        plain = extract_dir / group.plain_path
        plain.parent.mkdir(parents=True, exist_ok=True)
        if chosen_rel != group.plain_path:
            if plain.exists():
                plain.unlink()
            shutil.move(str(extract_dir / chosen_rel), str(plain))
        for name, rel in group.variants.items():
            # Never unlink the plain destination itself: when the chosen
            # variant was moved there, the "basic" entry's rel IS plain_path.
            if name != chosen_name and rel != group.plain_path:
                (extract_dir / rel).unlink(missing_ok=True)
        applied = chosen_name
        # Honour a multi-component selection set: a later group may belong to a
        # different explicitly chosen component; keep scanning so each group
        # resolves by its own first matching wanted name above.
    return applied


def strip_app_tree(dest_dir: Path) -> None:
    """Move ``dest/app/*`` up to ``dest/`` (the ``{app}`` install root)."""
    dest_dir = Path(dest_dir)
    app = dest_dir / "app"
    if not app.is_dir() or app.is_symlink():
        # Case-insensitive fallback for an ``App``/``APP`` top folder.
        for child in list(dest_dir.iterdir()):
            if child.is_dir() and child.name.lower() == "app" and not child.is_symlink():
                app = child
                break
        else:
            return
    for child in list(app.iterdir()):
        target = dest_dir / child.name
        if target.exists() and target != app:
            if target.is_dir() and not target.is_symlink() and child.is_dir() and not child.is_symlink():
                shutil.copytree(child, target, dirs_exist_ok=True)
                shutil.rmtree(child)
                continue
            target.unlink()
        shutil.move(str(child), str(target))
    app.rmdir()


def extract_inno(path, dest_dir: Path, cancel=None, log_fn=None) -> bool:
    """Extract an Inno installer into *dest_dir* with rename-all collisions.

    Returns True on success. Raises :class:`InnoSetupError` (a ValueError, so
    headless jobs surface the message) when innoextract is missing or fails."""
    tool = find_innoextract()
    path = Path(path)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    if cancel is not None and cancel.is_set():
        return False
    cmd = [tool, "--extract", "--exclude-temp", "--collisions=rename-all",
           "--output-dir", str(dest_dir), "--", str(path)]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except OSError as exc:
        raise InnoSetupError(f"innoextract failed to start: {exc}") from exc
    output = b""
    try:
        while True:
            if cancel is not None and cancel.is_set():
                proc.terminate()
                return False
            chunk = proc.stdout.read1(4096) if proc.stdout else b""
            if not chunk:
                if proc.poll() is not None:
                    break
                continue
            output = (output + chunk)[-8192:]
    finally:
        proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()
    if proc.returncode:
        detail = output.decode("utf-8", "replace").strip()[-500:]
        raise InnoSetupError(f"innoextract could not extract {path.name}: {detail}")
    strip_app_tree(dest_dir)
    if log_fn is not None:
        log_fn(f"Extracted Inno Setup installer {path.name} with innoextract "
               "(app/ prefix stripped, component collisions kept separate).")
    return True
