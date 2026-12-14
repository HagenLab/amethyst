"""Validate committed Vortex manifests against tools/vortex-shim/schema.json.

Full checking needs the ``jsonschema`` package (CI installs it); without it
this falls back to the structural essentials so the check is never silently
skipped in a bare checkout. SPDX-License-Identifier: GPL-3.0-only
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFESTS = ROOT / "src" / "Utils" / "games" / "vortex_manifests"
SCHEMA = Path(__file__).with_name("schema.json")


def main() -> int:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    files = sorted(MANIFESTS.glob("*.json"))
    manifests = [f for f in files if f.name != "index.json"]
    if not manifests:
        print("validate_schema: no manifests found", file=sys.stderr)
        return 1
    try:
        import jsonschema
    except ImportError:
        jsonschema = None
        print("validate_schema: jsonschema not installed, structural check only")
    failures = 0
    for path in manifests:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if jsonschema is not None:
            errors = sorted(jsonschema.Draft202012Validator(schema).iter_errors(manifest),
                            key=lambda e: e.path)
            for err in errors:
                failures += 1
                print(f"{path.name}: {err.message}")
        else:
            for key in ("schema_version", "source", "attribution", "status", "game", "bespoke"):
                if key not in manifest:
                    failures += 1
                    print(f"{path.name}: missing {key}")
            if (manifest.get("attribution") or {}).get("license", "").find("GPL-3") != 0:
                failures += 1
                print(f"{path.name}: attribution.license must name GPL-3")
    print(f"validate_schema: {len(manifests)} manifests, {failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
