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


NATIVE_RESULT = "covered-by-native-handler"
NOT_COVERED_RESULT = "fail"


def native_handler_index(games_list: dict[str, Any]) -> list[dict[str, Any]]:
    """Reduce a ``games.list`` payload to the native handlers it describes.

    Saved independent instances are dropped (they are copies of a handler, not
    handlers); what is left is the registry the app builds from ``src/Games``.
    """
    return [
        {
            "handler_id": str(g.get("handler_id") or g.get("id") or ""),
            "name": str(g.get("name") or ""),
            "steam_app_ids": [str(s) for s in (g.get("steam_app_ids") or [])],
            "nexus_domains": [str(d) for d in (g.get("nexus_domains") or [])],
        }
        for g in games_list.get("games", [])
        if not g.get("is_instance")
    ]


def match_native_handler(
    steam_app_ids: list[str],
    name: str,
    handlers: list[dict[str, Any]],
    game_id: str = "",
    nexus_page_id: str = "",
) -> dict[str, Any]:
    """Find the native handler(s) for one manifest game.

    Rules, in order; the first that hits decides and is reported as ``match``:

    1. ``steam_app_id``: any manifest Steam app id equals a handler's ``steam_id``
       or one of its ``alt_steam_ids``.
    2. ``nexus_domain``: a handler's Nexus game domain equals the manifest game id
       (a Vortex game id is the game's Nexus domain) or the manifest's recorded
       ``details.nexusPageId`` when that is a string. Exact, case-insensitive.
    3. ``name``: exact, case-insensitive name, only when the manifest records no
       Steam app id.

    There is no fuzzy matching; a remaster never matches its original by name.
    """
    wanted = {s for s in steam_app_ids if s}
    if wanted:
        hits = [h for h in handlers if wanted & set(h["steam_app_ids"])]
        if hits:
            return {"match": "steam_app_id", "handlers": hits}
    keys = {k.casefold() for k in (game_id, nexus_page_id) if isinstance(k, str) and k}
    if keys:
        hits = [
            h for h in handlers
            if keys & {d.casefold() for d in h.get("nexus_domains", [])}
        ]
        if hits:
            return {"match": "nexus_domain", "handlers": hits}
    if not wanted:
        folded = name.casefold()
        hits = [h for h in handlers if h["name"].casefold() == folded]
        if hits:
            return {"match": "name", "handlers": hits}
    return {"match": "none", "handlers": []}


def _native_label(native: dict[str, Any]) -> str:
    if not native["handlers"]:
        return "—"
    names = ", ".join(f"{h['name']} (`{h['handler_id']}`)" for h in native["handlers"])
    return f"{names} [{native['match'].replace('_', ' ')}]"


def collect_coverage() -> dict[str, Any]:
    """Run ``definition_for_game`` + ``games.custom.validate`` across all manifests."""
    from amethyst_backend.jobs import JobError
    from amethyst_backend.service import AmethystService, ServiceError

    from Utils.games.discovery import discover_games

    index = load_index()
    entries = index.get("games", [])
    default_repo = (index.get("source") or {}).get("repo", "")
    rows: list[dict[str, Any]] = []

    with _isolated_xdg():
        # Native registry: the same discover_games() -> games.list path the app
        # and the headless RPC use. The isolated XDG dirs keep user custom games
        # and instances out of it.
        native_svc = AmethystService(games=discover_games())
        try:
            games_list = native_svc.call("games.list", {})
        finally:
            native_svc.close()
        handlers = native_handler_index(games_list)
        native_load_failures = list(games_list.get("load_failures") or [])
        # Validation uses an empty registry so adapter results do not depend on
        # which native handlers exist.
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

                details = (manifest.get("game") or {}).get("details") or {}
                page_id = details.get("nexusPageId")
                native = match_native_handler(
                    steam_ids, name, handlers, game_id,
                    page_id if isinstance(page_id, str) else "",
                )
                if result == "fail" and native["handlers"]:
                    result = NATIVE_RESULT

                rows.append({
                    "game_id": game_id,
                    "name": name,
                    "source_repo": entry.get("source_repo") or default_repo,
                    "steam_app_ids": steam_ids,
                    "result": result,
                    "failure_reason": failure_reason,
                    "failure_detail": failure_detail,
                    "native_match": native["match"],
                    "native_handlers": native["handlers"],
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
        r["failure_reason"] for r in rows if r["result"] in ("fail", NATIVE_RESULT)
    )
    return {
        "total": len(rows),
        "validation_path": VALIDATION_PATH_NOTE,
        "native_handler_count": len(handlers),
        "native_load_failures": native_load_failures,
        "counts": {
            "pass": result_counts.get("pass", 0),
            "pass_with_bespoke_handler": result_counts.get("pass-with-bespoke-handler", 0),
            "passing_total": result_counts.get("pass", 0)
            + result_counts.get("pass-with-bespoke-handler", 0),
            "covered_by_native_handler": result_counts.get(NATIVE_RESULT, 0),
            "not_covered": result_counts.get("fail", 0),
            # Adapter failures (native-covered or not), kept for the old view.
            "fail": result_counts.get("fail", 0) + result_counts.get(NATIVE_RESULT, 0),
            "adapter_passes_also_native": sum(
                1 for r in rows
                if r["result"] in ("pass", "pass-with-bespoke-handler")
                and r["native_handlers"]
            ),
            "fail_by_reason": dict(sorted(fail_reason_counts.items())),
        },
        "rows": rows,
    }


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _native_cell(row: dict[str, Any]) -> str:
    return _md_escape(
        _native_label({"match": row["native_match"], "handlers": row["native_handlers"]})
    )


def _steam_cell(row: dict[str, Any]) -> str:
    return ", ".join(row["steam_app_ids"]) if row["steam_app_ids"] else "—"


def _unhandled_cell(row: dict[str, Any]) -> str:
    return (
        ", ".join(f"`{k}`" for k in row["bespoke_kinds_unhandled"])
        if row["bespoke_kinds_unhandled"]
        else "—"
    )


def format_markdown(report: dict[str, Any]) -> str:
    """Format a coverage report dictionary as GitHub-flavored Markdown."""
    counts = report["counts"]
    total = report["total"]
    lines: list[str] = []
    lines.append(f"**Validation path:** {report['validation_path']}")
    lines.append("")
    lines.append(
        f"**Native handlers:** {report['native_handler_count']} handlers from the "
        "app's game registry (`discover_games()` -> `games.list`), matched by Steam "
        "app id (primary or alternate), then the handler's Nexus game domain equal to "
        "the manifest game id (or recorded `nexusPageId`), then exact case-insensitive "
        "name only when the manifest records no Steam app id. No fuzzy matching."
    )
    if report["native_load_failures"]:
        failed = ", ".join(
            f"`{f.get('handler', '?')}`" for f in report["native_load_failures"]
        )
        lines.append(
            f"- **Warning:** native handlers failed to load ({failed}); "
            "native coverage may be understated."
        )
    lines.append("")
    adapter_passes = counts["passing_total"]
    lines.append(f"**Totals ({total} manifests):**")
    lines.append("")
    lines.append("| Coverage | Games |")
    lines.append("| --- | --- |")
    lines.append(
        f"| Adapter passes (`pass` {counts['pass']}, "
        f"`pass-with-bespoke-handler` {counts['pass_with_bespoke_handler']}) "
        f"| {adapter_passes} |"
    )
    lines.append(
        f"| Covered by a native handler only (`{NATIVE_RESULT}`; adapter fails) "
        f"| {counts['covered_by_native_handler']} |"
    )
    lines.append(
        f"| Not covered (adapter fails, no native handler) | {counts['not_covered']} |"
    )
    lines.append("")
    lines.append(
        f"{counts['adapter_passes_also_native']} of the {adapter_passes} adapter "
        "passes also have a native handler; they are counted once, as adapter passes."
    )
    lines.append("")
    if counts["fail_by_reason"]:
        reasons = ", ".join(
            f"`{reason}`: {count}"
            for reason, count in counts["fail_by_reason"].items()
        )
        lines.append(
            f"- Adapter failures by reason ({counts['fail']}, native-covered or not): {reasons}"
        )
        lines.append("")

    by_source: dict[str, Counter] = {}
    for row in report["rows"]:
        by_source.setdefault(row.get("source_repo") or "—", Counter())[row["result"]] += 1
    if by_source:
        lines.append("| Source (pinned Vortex extensions) | Manifests | Adapter passes "
                     "| Native handler only | Not covered |")
        lines.append("| --- | --- | --- | --- | --- |")
        for source, c in sorted(by_source.items(), key=lambda kv: -sum(kv[1].values())):
            lines.append(
                f"| {_md_escape(source)} | {sum(c.values())} "
                f"| {c['pass'] + c['pass-with-bespoke-handler']} "
                f"| {c[NATIVE_RESULT]} | {c[NOT_COVERED_RESULT]} |"
            )
        lines.append("")

    uncovered = [r for r in report["rows"] if r["result"] == NOT_COVERED_RESULT]
    lines.append(f"### Not covered ({len(uncovered)})")
    lines.append("")
    if uncovered:
        lines.append("| Game ID | Name | Steam App IDs | Failure Reason | Detail |")
        lines.append("| --- | --- | --- | --- | --- |")
        for row in uncovered:
            lines.append(
                f"| `{_md_escape(row['game_id'])}` "
                f"| {_md_escape(row['name'])} "
                f"| {_md_escape(_steam_cell(row))} "
                f"| `{row['failure_reason']}` "
                f"| {_md_escape(row['failure_detail'])} |"
            )
    else:
        lines.append("None.")
    lines.append("")

    lines.append(f"### All manifests ({total})")
    lines.append("")
    lines.append(
        "| Game ID | Name | Source | Steam App IDs | Result | Failure Reason "
        "| Native handler | Bespoke Kinds Unhandled |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in report["rows"]:
        reason = f"`{row['failure_reason']}`" if row["failure_reason"] else "—"
        lines.append(
            f"| `{_md_escape(row['game_id'])}` "
            f"| {_md_escape(row['name'])} "
            f"| {_md_escape(row.get('source_repo') or '—')} "
            f"| {_md_escape(_steam_cell(row))} "
            f"| `{row['result']}` "
            f"| {reason} "
            f"| {_native_cell(row)} "
            f"| {_unhandled_cell(row)} |"
        )
    lines.append("")

    adapter_failed = [
        r for r in report["rows"] if r["result"] in (NOT_COVERED_RESULT, NATIVE_RESULT)
    ]
    docs_reasons = ("query_mod_path_bespoke", "query_mod_path_whole_user_folder")
    docs_rows = [r for r in adapter_failed if r["failure_reason"] in docs_reasons]
    docs_counts = ", ".join(
        f"`{reason}`: {sum(1 for r in docs_rows if r['failure_reason'] == reason)}"
        for reason in docs_reasons
    )
    lines.append(f"### Bespoke Documents / non-game-folder group ({docs_counts})")
    lines.append("")
    lines.append(
        "A `queryModPath()` that is one known Windows user folder (Documents, "
        "AppData, LocalAppData, home) plus a relative path is recorded as "
        "`known_folder` and adapts to `mod_data_base` + `mod_data_path`, "
        "deployed inside the game's Proton/Wine prefix. One that depends only "
        "on the platform is recorded per platform (`platform_known_folder`) "
        "and adapts to its Windows folder and Windows executable (Proton "
        "build; e.g. Factorio). The games below still "
        "fail: `query_mod_path_bespoke` means the path is not one known folder "
        "in every probe scenario of a platform (it depends on which folders "
        "exist, or the probe failed on runtime-only input); "
        "`query_mod_path_whole_user_folder` means the path is a single folder "
        "directly under the user folder (or under Documents/My Games), i.e. "
        "the game's whole user-data folder with its saves and settings, which "
        "deploy/restore must not move aside:"
    )
    lines.append("")
    lines.append(
        "| Game ID | Name | Steam App IDs | Result | Reason | Native handler "
        "| Recorded Detail | Bespoke Kinds Unhandled |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in docs_rows:
        lines.append(
            f"| `{_md_escape(row['game_id'])}` "
            f"| {_md_escape(row['name'])} "
            f"| {_md_escape(_steam_cell(row))} "
            f"| `{row['result']}` "
            f"| `{row['failure_reason']}` "
            f"| {_native_cell(row)} "
            f"| {_md_escape(row['failure_detail'])} "
            f"| {_unhandled_cell(row)} |"
        )
    lines.append("")

    stub_rows = [r for r in adapter_failed if r["failure_reason"] == "stub_only_no_executable"]
    if stub_rows:
        lines.append(
            f"### Stub-only placeholders (`stub_only_no_executable`: {len(stub_rows)})"
        )
        lines.append("")
        lines.append(
            "Upstream `registerGameStub` extensions with no executable recorded:"
        )
        lines.append("")
        lines.append("| Game ID | Name | Steam App IDs | Result | Native handler | Detail |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for row in stub_rows:
            lines.append(
                f"| `{_md_escape(row['game_id'])}` "
                f"| {_md_escape(row['name'])} "
                f"| {_md_escape(_steam_cell(row))} "
                f"| `{row['result']}` "
                f"| {_native_cell(row)} "
                f"| {_md_escape(row['failure_detail'])} |"
            )
        lines.append("")

    return "\n".join(lines)


def format_text(report: dict[str, Any]) -> str:
    """Format a coverage report dictionary as plain text."""
    counts = report["counts"]
    lines = [
        f"Validation path: {report['validation_path']}",
        f"Native handlers in registry: {report['native_handler_count']}",
        (
            f"Totals ({report['total']}): "
            f"adapter passes={counts['passing_total']} "
            f"(pass={counts['pass']}, "
            f"pass-with-bespoke-handler={counts['pass_with_bespoke_handler']}), "
            f"{NATIVE_RESULT}={counts['covered_by_native_handler']}, "
            f"not covered={counts['not_covered']} ({counts['fail_by_reason']})"
        ),
        "",
    ]
    for row in report["rows"]:
        steam = ",".join(row["steam_app_ids"]) or "-"
        reason = row["failure_reason"] or "-"
        unhandled = ",".join(row["bespoke_kinds_unhandled"]) or "-"
        native = (
            ",".join(h["handler_id"] for h in row["native_handlers"])
            + f" [{row['native_match']}]"
            if row["native_handlers"]
            else "-"
        )
        lines.append(
            f"{row['game_id']:30s} | {row['name']:36s} | {steam:10s} | "
            f"{row['result']:25s} | {reason:24s} | {native} | {unhandled}"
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
