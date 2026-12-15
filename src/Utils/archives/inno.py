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
    overwritten: bool = False


def strip_app_prefix(entry: str) -> str:
    entry = entry.replace("\\", "/").strip("/")
    if entry[:4].lower() == "app/":
        return entry[4:]
    return entry


_LIST_ENTRY_RE = re.compile(r'^\s*-\s+"')
# innoextract 1.9 prints every destination sharing one data location on a
# single line (` - "a" [en], "b" (12 B)`); Windows paths cannot contain `"`.
_LIST_PATH_RE = re.compile(r'"([^"]+)"')
_OVERWRITTEN_RE = re.compile(r"(?:^|\s)-\s+overwritten(?:\s|$)")


def _run_list(path: Path, tool: str, cancel=None) -> list[InnoEntry]:
    if cancel is not None and cancel.is_set():
        raise InterruptedError("Inno Setup inspection cancelled")
    # Use non-silent `--list` (default `--collisions=overwrite`): innoextract
    # 1.9's `--silent --list` prints a colliding destination only once (omitting
    # `(size) - overwritten`), while `--silent --list --collisions=rename-all`
    # makes collision-generated suffixes indistinguishable from literal shipped
    # names like `config.ini#basic`. Non-silent `--list` prints each entry's
    # original destination path and marks overwritten collisions.
    try:
        result = subprocess.run(
            [tool, "--list", "--", str(path)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors="replace", timeout=300, check=False,
        )
    except OSError as exc:
        raise InnoSetupError(f"innoextract failed to list {path.name}: {exc}") from exc
    if cancel is not None and cancel.is_set():
        raise InterruptedError("Inno Setup inspection cancelled")
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-500:]
        raise InnoSetupError(f"innoextract could not list {path.name}: {detail}")
    entries: list[InnoEntry] = []
    for line in result.stdout.splitlines():
        if not _LIST_ENTRY_RE.match(line):
            continue
        raw_paths = _LIST_PATH_RE.findall(line)
        # `- overwritten` is only printed on single-destination collision
        # lines, after the closing quote.
        tail = line[line.rfind('"') + 1:]
        overwritten = bool(_OVERWRITTEN_RE.search(tail))
        for raw_path in raw_paths:
            if raw_path.endswith(("/", "\\")):
                continue
            cleaned = strip_app_prefix(raw_path)
            if not cleaned:
                continue
            entries.append(InnoEntry(cleaned, overwritten=overwritten))
    return entries


def list_entries(path, cancel=None) -> list[InnoEntry]:
    """List installer entries with original destinations and overwrite markers."""
    tool = find_innoextract()
    path = Path(path)
    return _run_list(path, tool, cancel=cancel)


_SUFFIX_TAIL_RE = re.compile(r"(?:#([^#@$]+)|@([^#@$]+)|\$(\d+))$")


def _parse_variant_segment(segment: str):
    """Split a filename into (plain, key-or-None, index-or-None).

    Handles innoextract rename-all suffix chains appended to a filename:
    ``#<component>``, ``@<lang|arch>`` and ``$<index>`` in any combination
    (e.g. ``foo.dat#plus$0``, ``foo.dat#basic@en``). Tokens are collected
    separately (the loop reads right-to-left, so a trailing ``@lang`` must
    not shadow the ``#component``); the key is the ``#`` token plus the
    ``@`` token when present, else the ``@`` token, else ``$<index>``."""
    plain = segment
    component = None
    language = None
    index = None
    saw_suffix = False
    while plain:
        match = _SUFFIX_TAIL_RE.search(plain)
        if not match:
            break
        if "." in match.group(0):
            # The "suffix" crosses into the filename's own extension
            # (``icon@1x.png`` parses as ``@1x.png``): we reached the literal
            # filename boundary (component/language tokens never contain a
            # dot). Stop here so any rename-all suffixes already parsed after
            # it (e.g. ``icon@1x.png#basic``) are preserved, while an
            # unsuffixed ``icon@1x.png`` stays unsuffixed.
            break
        saw_suffix = True
        if match.group(1) is not None and component is None:
            component = match.group(1)
        elif match.group(2) is not None and language is None:
            language = match.group(2)
        elif match.group(3) is not None and index is None:
            index = match.group(3)
        plain = plain[:match.start()]
    if not saw_suffix:
        return segment, None, None
    if component is not None and language is not None:
        key = f"{component}@{language}"
    elif component is not None:
        key = component
    elif language is not None:
        key = language
    elif index is not None:
        key = f"${index}"
    else:
        key = "variant"
    return plain, key, index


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


def colliding_paths(entries) -> set[str]:
    """Plain destination paths shipped more than once by an installer.

    Uses the original destination paths and ``- overwritten`` markers from
    non-silent ``innoextract --list``, so literal shipped filenames ending in
    ``#component``, ``@lang``, or ``$n`` are never mistaken for collisions."""
    counts: dict[str, int] = {}
    overwritten: set[str] = set()
    for entry in entries:
        if isinstance(entry, InnoEntry):
            name = entry.path
            if entry.overwritten:
                overwritten.add(name)
        else:
            name = str(entry)
        counts[name] = counts.get(name, 0) + 1
    return {name for name, count in counts.items() if count > 1} | overwritten


def detect_variants(
    extract_dir: Path,
    colliding: set[str] | None = None,
    shipped: set[str] | None = None,
) -> InnoInfo:
    """Group rename-all variant files in *extract_dir* by their plain path.

    Only the final path segment is parsed for innoextract suffixes, and
    only plain paths in *colliding* (duplicate destinations from the
    installer's own ``--list`` output) are grouped — a shipped asset such
    as ``icon@1x.png`` or ``config.ini#basic`` is never mistaken for a
    variant. Any literal path in *shipped* is also left untouched even if
    its plain prefix had a separate collision. Under
    ``--collisions=rename-all`` an unfiltered base entry may extract
    unsuffixed, as ``foo.dat$0``, or with a ``#basic`` suffix beside a
    ``foo.dat#plus`` override; the unsuffixed/``$N``-only member is labeled
    ``"basic"`` (``"base"`` when a ``#basic`` variant already exists)."""
    extract_dir = Path(extract_dir)
    by_plain: dict[str, dict[str, str]] = {}
    unsuffixed: set[str] = set()
    for path in sorted(p for p in extract_dir.rglob("*") if p.is_file()):
        rel = path.relative_to(extract_dir).as_posix()
        if shipped is not None and rel in shipped:
            continue  # literal non-colliding shipped path
        plain_name, key, index = _parse_variant_segment(path.name)
        parent = rel[: len(rel) - len(path.name)]
        plain_rel = parent + plain_name
        if key is None:
            unsuffixed.add(rel)
            continue
        if colliding is not None and plain_rel not in colliding:
            continue  # shipped name, not a collision-generated suffix
        if not plain_rel or ".." in plain_rel.split("/") or "" in plain_rel.split("/"):
            continue
        variants = by_plain.setdefault(plain_rel, {})
        if key in variants:
            # Disambiguate (#plus$0 vs #plus$1): fold the $ index into the key.
            key = f"{key}${index}" if index is not None else key
            counter = 0
            while key in variants:
                counter += 1
                key = f"{key}${counter}"
        variants[key] = rel
    groups: list[InnoVariantGroup] = []
    for plain, variants in sorted(by_plain.items()):
        if plain in unsuffixed:
            label = "base" if "basic" in variants else "basic"
            variants = {label: plain, **variants}
        elif (any(k.startswith("$") for k in variants)
              and any(not k.startswith("$") for k in variants)):
            # rename-all may suffix the unfiltered base entry with "$N" only.
            base_key = next(k for k in variants if k.startswith("$"))
            label = "base" if "basic" in variants else "basic"
            variants = {label: variants[base_key],
                        **{k: v for k, v in variants.items() if k != base_key}}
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
        try:
            plain.resolve(strict=False).relative_to(extract_dir.resolve(strict=False))
        except ValueError as exc:
            raise InnoSetupError(
                f"Inno Setup path escapes the extract directory: {group.plain_path!r}") from exc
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
    # Rename the app tree aside first: a child also named "app" must not
    # target its own source directory while merging.
    staging = dest_dir / ".mm_inno_app"
    counter = 0
    while staging.exists():
        counter += 1
        staging = dest_dir / f".mm_inno_app{counter}"
    app.rename(staging)
    for child in list(staging.iterdir()):
        target = dest_dir / child.name
        if target.exists() or target.is_symlink():
            if target.is_dir() and not target.is_symlink() and child.is_dir() and not child.is_symlink():
                shutil.copytree(child, target, dirs_exist_ok=True)
                shutil.rmtree(child)
                continue
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink()
        shutil.move(str(child), str(target))
    staging.rmdir()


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
    cmd = [tool, "--extract", "--test", "--exclude-temp", "--collisions=rename-all",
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
