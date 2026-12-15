"""Coverage runner for all committed Vortex recording-shim manifests.

Exercises every entry in ``vortex_manifests/index.json`` through
:func:`Utils.games.vortex_adapter.definition_for_game` and validates the
resulting custom-game definition through the headless ``games.custom.validate``
RPC code path (``AmethystService.call("games.custom.validate", ...)``
in-process, since ``cli.py headless --stdio`` requires the compiled
``amethyst_filegraph`` native extension which is absent on bare source VMs).

Run from the source tree with::

    PYTHONPATH=src python3 -m Utils.games._vortex_coverage --markdown
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

from Utils.games.vortex_adapter import (
    _BESPOKE_HANDLERS,
    VortexAdapterError,
    definition_for_game,
    load_index,
    load_manifest,
)

# Bespoke kinds handled by each entry in vortex_adapter._BESPOKE_HANDLERS.
_BESPOKE_HANDLED_KINDS: dict[str, frozenset[str]] = {
    "vampirebloodlines": frozenset({"mod_type_test"}),
    "deusex": frozenset({"installer", "mod_type_test"}),
}

VALIDATION_PATH_NOTE = (
    "in-process `AmethystService.call('games.custom.validate', ...)` "
    "(`cli.py headless --stdio` requires the compiled `amethyst_filegraph` "
    "native extension, which is not built on this VM)"
)


@contextmanager
def _isolated_xdg():
    """Keep AmethystService initialization out of the user's real config dir."""
    keys = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME")
    saved = {k: os.environ.get(k) for k in keys}
    with tempfile.TemporaryDirectory(prefix="amethyst-vortex-cov-") as tmp:
        for k in keys:
            os.environ[k] = tmp
        try:
            yield Path(tmp)
        finally:
            for k, old in saved.items():
                if old is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old


def _manifest_failure_detail(manifest: dict, reason: str) -> str:
    bespoke = manifest.get("bespoke") or []
    if reason == "query_mod_path_bespoke":
        for item in bespoke:
            if item.get("kind") == "query_mod_path" and item.get("detail"):
                return str(item["detail"])
    if reason == "stub_only_no_executable":
        for item in bespoke:
            if item.get("kind") == "executable" and item.get("detail"):
                return str(item["detail"])
    return ""


def collect_coverage() -> dict[str, Any]:
    """Run ``definition_for_game`` + ``games.custom.validate`` across all manifests."""
    from amethyst_backend.jobs import JobError
    from amethyst_backend.service import AmethystService, ServiceError

    index = load_index()
    entries = index.get("games", [])
    rows: list[dict[str, Any]] = []

    with _isolated_xdg():
        svc = AmethystService(games={})
        try:
            for entry in entries:
                game_id = entry["game_id"]
                name = entry.get("name") or game_id
                steam_ids = [str(s) for s in (entry.get("steam_app_ids") or [])]
                bespoke_kinds = list(entry.get("bespoke_kinds") or [])
                handled = _BESPOKE_HANDLED_KINDS.get(game_id, frozenset())
                unhandled = [k for k in bespoke_kinds if k not in handled]

                manifest = load_manifest(game_id)
                result = "fail"
                failure_reason = ""
                failure_detail = ""
                definition = None

                try:
                    adapted = definition_for_game(game_id)
                    definition = adapted["definition"]
                    validated = svc.call(
                        "games.custom.validate",
                        {"definition": definition},
                    )
                    if validated.get("definition") != definition:
                        raise ValueError(
                            "games.custom.validate returned a non-matching definition"
                        )
                    result = (
                        "pass-with-bespoke-handler"
                        if game_id in _BESPOKE_HANDLERS
                        else "pass"
                    )
                except VortexAdapterError as exc:
                    failure_reason = exc.reason
                    failure_detail = (
                        _manifest_failure_detail(manifest, exc.reason)
                        or exc.detail
                        or str(exc)
                    )
                except (JobError, ServiceError) as exc:
                    failure_reason = getattr(exc, "name", None) or type(exc).__name__
                    failure_detail = str(exc)
                except Exception as exc:
                    failure_reason = type(exc).__name__
                    failure_detail = str(exc)

                rows.append({
                    "game_id": game_id,
                    "name": name,
                    "steam_app_ids": steam_ids,
                    "result": result,
                    "failure_reason": failure_reason,
                    "failure_detail": failure_detail,
                    "bespoke_kinds": bespoke_kinds,
                    "bespoke_kinds_handled": sorted(handled & set(bespoke_kinds)),
                    "bespoke_kinds_unhandled": unhandled,
                    "deploy_type": (definition or {}).get("deploy_type", ""),
                    "mod_data_path": (definition or {}).get("mod_data_path", ""),
                })
        finally:
            svc.close()

    result_counts = Counter(r["result"] for r in rows)
    fail_reason_counts = Counter(
        r["failure_reason"] for r in rows if r["result"] == "fail"
    )
    return {
        "total": len(rows),
        "validation_path": VALIDATION_PATH_NOTE,
        "counts": {
            "pass": result_counts.get("pass", 0),
            "pass_with_bespoke_handler": result_counts.get("pass-with-bespoke-handler", 0),
            "passing_total": result_counts.get("pass", 0)
            + result_counts.get("pass-with-bespoke-handler", 0),
            "fail": result_counts.get("fail", 0),
            "fail_by_reason": dict(sorted(fail_reason_counts.items())),
        },
        "rows": rows,
    }


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def format_markdown(report: dict[str, Any]) -> str:
    """Format a coverage report dictionary as GitHub-flavored Markdown."""
    counts = report["counts"]
    lines: list[str] = []
    lines.append(
        f"**Validation path:** {report['validation_path']}"
    )
    lines.append("")
    lines.append(
        f"**Totals ({report['total']} manifests):** "
        f"**{counts['passing_total']} passing** "
        f"({counts['pass']} `pass`, "
        f"{counts['pass_with_bespoke_handler']} `pass-with-bespoke-handler`), "
        f"**{counts['fail']} failing**"
    )
    if counts["fail_by_reason"]:
        reasons = ", ".join(
            f"`{reason}`: {count}"
            for reason, count in counts["fail_by_reason"].items()
        )
        lines.append(f"- Failures by reason: {reasons}")
    lines.append("")

    lines.append("### All manifests (86)")
    lines.append("")
    lines.append(
        "| Game ID | Name | Steam App IDs | Result | Failure Reason | Bespoke Kinds Unhandled |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for row in report["rows"]:
        steam = ", ".join(row["steam_app_ids"]) if row["steam_app_ids"] else "—"
        reason = f"`{row['failure_reason']}`" if row["failure_reason"] else "—"
        unhandled = (
            ", ".join(f"`{k}`" for k in row["bespoke_kinds_unhandled"])
            if row["bespoke_kinds_unhandled"]
            else "—"
        )
        lines.append(
            f"| `{_md_escape(row['game_id'])}` "
            f"| {_md_escape(row['name'])} "
            f"| {_md_escape(steam)} "
            f"| `{row['result']}` "
            f"| {reason} "
            f"| {unhandled} |"
        )
    lines.append("")

    docs_rows = [
        r for r in report["rows"] if r["failure_reason"] == "query_mod_path_bespoke"
    ]
    lines.append(
        f"### Bespoke Documents / non-game-folder group (`query_mod_path_bespoke`: {len(docs_rows)})"
    )
    lines.append("")
    lines.append(
        "Games whose `queryModPath()` targets a Documents, AppData, LocalAppData, "
        "or home directory outside the game install folder (cannot be expressed "
        "as a game-relative `standard`/`root` custom definition):"
    )
    lines.append("")
    lines.append("| Game ID | Name | Steam App IDs | Recorded Detail | Bespoke Kinds Unhandled |")
    lines.append("| --- | --- | --- | --- | --- |")
    for row in docs_rows:
        steam = ", ".join(row["steam_app_ids"]) if row["steam_app_ids"] else "—"
        unhandled = (
            ", ".join(f"`{k}`" for k in row["bespoke_kinds_unhandled"])
            if row["bespoke_kinds_unhandled"]
            else "—"
        )
        lines.append(
            f"| `{_md_escape(row['game_id'])}` "
            f"| {_md_escape(row['name'])} "
            f"| {_md_escape(steam)} "
            f"| {_md_escape(row['failure_detail'])} "
            f"| {unhandled} |"
        )
    lines.append("")

    stub_rows = [
        r for r in report["rows"] if r["failure_reason"] == "stub_only_no_executable"
    ]
    if stub_rows:
        lines.append(
            f"### Stub-only placeholders (`stub_only_no_executable`: {len(stub_rows)})"
        )
        lines.append("")
        lines.append(
            "Upstream `registerGameStub` extensions with no executable recorded:"
        )
        lines.append("")
        lines.append("| Game ID | Name | Steam App IDs | Detail |")
        lines.append("| --- | --- | --- | --- |")
        for row in stub_rows:
            steam = ", ".join(row["steam_app_ids"]) if row["steam_app_ids"] else "—"
            lines.append(
                f"| `{_md_escape(row['game_id'])}` "
                f"| {_md_escape(row['name'])} "
                f"| {_md_escape(steam)} "
                f"| {_md_escape(row['failure_detail'])} |"
            )
        lines.append("")

    return "\n".join(lines)


def format_text(report: dict[str, Any]) -> str:
    """Format a coverage report dictionary as plain text."""
    counts = report["counts"]
    lines = [
        f"Validation path: {report['validation_path']}",
        (
            f"Totals ({report['total']}): "
            f"pass={counts['pass']}, "
            f"pass-with-bespoke-handler={counts['pass_with_bespoke_handler']}, "
            f"fail={counts['fail']} ({counts['fail_by_reason']})"
        ),
        "",
    ]
    for row in report["rows"]:
        steam = ",".join(row["steam_app_ids"]) or "-"
        reason = row["failure_reason"] or "-"
        unhandled = ",".join(row["bespoke_kinds_unhandled"]) or "-"
        lines.append(
            f"{row['game_id']:30s} | {row['name']:36s} | {steam:10s} | "
            f"{row['result']:25s} | {reason:24s} | {unhandled}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Vortex adapter + games.custom.validate coverage over all manifests.",
    )
    fmt = parser.add_mutually_exclusive_group()
    fmt.add_argument("--markdown", action="store_true", help="Emit Markdown tables.")
    fmt.add_argument("--json", action="store_true", help="Emit JSON report.")
    args = parser.parse_args(argv)

    report = collect_coverage()
    if args.json:
        print(json.dumps(report, indent=2))
    elif args.markdown:
        print(format_markdown(report))
    else:
        print(format_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
