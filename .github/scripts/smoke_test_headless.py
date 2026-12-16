#!/usr/bin/env python3
"""CI smoke test for prebuilt headless Amethyst artifacts (AppImage + abi3 .so).

Verifies:
1. The AppImage filename matches nexus-bridge's ``find_launcher`` discovery globs
   in ``~/Applications`` (``*Amethyst*.AppImage`` / ``*amethyst*.AppImage``).
2. Extracted AppImage contents include ``amethyst_filegraph.abi3.so``,
   ``Utils/games/vortex_manifests/{index,vampirebloodlines}.json``, and bundled
   ``7zzs``, ``bsdtar``, and ``innoextract`` (executing ``innoextract --version``
   with a minimal ``PATH`` so shared-library bundling is proven on non-Arch hosts).
3. ``Utils.games.vortex_adapter`` inside the AppImage adapts the committed
   ``vortex_manifests`` without errors and produces the Bloodlines definition
   (including PR #4 ``vtmb-up-modtype`` and PR #7 Caine/UP routing rules).
4. Live ``headless --stdio`` NDJSON JSON-RPC 2.0 sessions against BOTH:
   - the installed AppImage (``~/Applications/AmethystModManager-x86_64.AppImage``)
   - a PySide6-free Python venv using the standalone ``amethyst_filegraph.abi3.so``
   succeed on ``system.handshake`` (``protocol_version: 1``), ``games.list``
   (zero ``load_failures``, built-in ``oblivion_remastered`` present), and
   defining + listing ``vampirebloodlines`` via ``games.custom.validate`` and
   ``games.custom.save.plan/start``.

Run ``python3 .github/scripts/smoke_test_headless.py --selftest`` for local unit
tests of the JSON-RPC harness and launcher-glob validation.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
from pathlib import Path
import queue
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest import mock
from typing import Any

APPIMAGE_GLOBS = ("*Amethyst*.AppImage", "*amethyst*.AppImage")

SCRUBBED_ENV_KEYS = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "PYTHONPATH",
    "APPDIR",
    "APPIMAGE",
    "APPIMAGE_EXTRACT_AND_RUN",
    "MOD_MANAGER_GAMES",
    "MOD_MANAGER_PROFILES_DIR",
    "AMETHYST_VORTEX_MANIFESTS",
    "AMETHYST_FILEGRAPH_EXTENSION",
)


def matches_nexus_bridge_launcher_glob(filename: str) -> bool:
    """Return True when *filename* is discoverable by nexus-bridge find_launcher."""
    return any(fnmatch.fnmatchcase(filename, pattern) for pattern in APPIMAGE_GLOBS)


def _clean_base_env(home: Path, extra_env: dict[str, str] | None = None) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in ("PATH", "LANG", "LC_ALL", "TERM", "TMPDIR"):
        if key in os.environ:
            env[key] = os.environ[key]
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    for key in SCRUBBED_ENV_KEYS:
        env.pop(key, None)
    env["HOME"] = str(home)
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    env["XDG_DATA_HOME"] = str(home / ".local" / "share")
    env["XDG_CACHE_HOME"] = str(home / ".cache")
    env["AMM_STDERR_TEED"] = "1"
    if extra_env:
        env.update(extra_env)
    return env


class HeadlessRpcSession:
    """Minimal strict NDJSON JSON-RPC 2.0 client over a child process's stdio."""

    def __init__(self, argv: list[str], *, cwd: Path, env: dict[str, str], label: str) -> None:
        self.label = label
        self._proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            cwd=str(cwd),
            env=env,
        )
        self._stdout_queue: queue.Queue[str | None] = queue.Queue()
        self._stderr_lines: list[str] = []
        self._stderr_lock = threading.Lock()
        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stdout(self) -> None:
        assert self._proc.stdout is not None
        try:
            for line in self._proc.stdout:
                self._stdout_queue.put(line)
        finally:
            self._stdout_queue.put(None)

    def _read_stderr(self) -> None:
        assert self._proc.stderr is not None
        for line in self._proc.stderr:
            with self._stderr_lock:
                self._stderr_lines.append(line)

    def stderr_tail(self, max_chars: int = 4000) -> str:
        with self._stderr_lock:
            joined = "".join(self._stderr_lines)
        return joined[-max_chars:]

    def request(
        self,
        req_id: int,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        if self._proc.stdin is None:
            raise RuntimeError(f"[{self.label}] stdin is closed")
        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params if params is not None else {},
        }
        try:
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
        except OSError as exc:
            raise AssertionError(
                f"[{self.label}] failed writing {method} to stdin: {exc}\n"
                f"stderr:\n{self.stderr_tail()}"
            ) from exc

        try:
            raw_line = self._stdout_queue.get(timeout=timeout)
        except queue.Empty as exc:
            raise AssertionError(
                f"[{self.label}] timed out after {timeout}s waiting for {method}\n"
                f"stderr:\n{self.stderr_tail()}"
            ) from exc

        if raw_line is None:
            rc = self._proc.poll()
            raise AssertionError(
                f"[{self.label}] process exited (rc={rc}) before replying to {method}\n"
                f"stderr:\n{self.stderr_tail()}"
            )

        stripped = raw_line.strip()
        try:
            message = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise AssertionError(
                f"[{self.label}] non-JSON stdout contamination during {method}: {raw_line!r}\n"
                f"stderr:\n{self.stderr_tail()}"
            ) from exc

        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise AssertionError(
                f"[{self.label}] invalid JSON-RPC envelope for {method}: {message!r}"
            )
        if message.get("id") != req_id:
            raise AssertionError(
                f"[{self.label}] mismatched id for {method}: expected {req_id}, got {message.get('id')!r}"
            )
        if "error" in message:
            raise AssertionError(
                f"[{self.label}] {method} returned JSON-RPC error: {message['error']!r}\n"
                f"stderr:\n{self.stderr_tail()}"
            )
        result = message.get("result")
        if not isinstance(result, dict):
            raise AssertionError(
                f"[{self.label}] {method} did not return an object result: {message!r}"
            )
        return result

    def close(self, *, timeout: float = 20.0) -> int:
        if self._proc.stdin is not None and not self._proc.stdin.closed:
            try:
                self._proc.stdin.close()
            except OSError:
                pass
        try:
            rc = self._proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self._proc.kill()
            self._proc.wait(timeout=5)
            raise AssertionError(
                f"[{self.label}] process did not exit within {timeout}s after stdin EOF\n"
                f"stderr:\n{self.stderr_tail()}"
            ) from exc
        finally:
            self._stdout_thread.join(timeout=2)
            self._stderr_thread.join(timeout=2)
            if self._proc.stdout is not None:
                self._proc.stdout.close()
            if self._proc.stderr is not None:
                self._proc.stderr.close()
        return rc


def run_headless_rpc_smoke(
    launcher_argv: list[str],
    vtmb_definition: dict[str, Any],
    *,
    label: str,
    expect_builtin_games: tuple[str, ...] = ("oblivion_remastered",),
    extra_env: dict[str, str] | None = None,
) -> None:
    """Drive ``<launcher_argv> headless --stdio`` through handshake + games.list + Bloodlines."""
    with tempfile.TemporaryDirectory(prefix=f"amethyst-rpc-{label}-") as tmp:
        root = Path(tmp)
        home = root / "home"
        cwd = root / "empty-cwd"
        home.mkdir(parents=True)
        cwd.mkdir(parents=True)
        env = _clean_base_env(home, extra_env=extra_env)

        session = HeadlessRpcSession(
            [*launcher_argv, "headless", "--stdio"],
            cwd=cwd,
            env=env,
            label=label,
        )
        try:
            hs = session.request(
                1,
                "system.handshake",
                {
                    "protocol_version": 1,
                    "client": {"name": "ci-headless-smoke", "version": "1.0"},
                },
            )
            proto = hs.get("protocol") or {}
            if proto.get("name") != "amethyst.headless" or proto.get("version") != 1:
                raise AssertionError(f"[{label}] unexpected handshake protocol: {proto!r}")
            methods = set((hs.get("capabilities") or {}).get("methods") or [])
            if "games.list" not in methods:
                raise AssertionError(f"[{label}] games.list missing from handshake methods")

            initial = session.request(2, "games.list", {"configured_only": False})
            failures = initial.get("load_failures")
            if failures != []:
                raise AssertionError(f"[{label}] handler load_failures on startup: {failures!r}")
            initial_ids = {str(g.get("id")) for g in (initial.get("games") or [])}
            for expected_id in expect_builtin_games:
                if expected_id not in initial_ids:
                    raise AssertionError(
                        f"[{label}] expected built-in game {expected_id!r} missing from games.list "
                        f"(got {len(initial_ids)} games)"
                    )

            validated = session.request(
                3, "games.custom.validate", {"definition": vtmb_definition}
            )
            norm_defn = validated.get("definition") or {}
            if norm_defn.get("game_id") != "vampirebloodlines":
                raise AssertionError(f"[{label}] unexpected validated definition: {norm_defn!r}")
            up_dest = ((norm_defn.get("vortex_mod_types") or {}).get("vtmb-up-modtype") or {}).get("dest")
            if up_dest != "Unofficial_Patch":
                raise AssertionError(f"[{label}] vtmb-up-modtype dest mismatch: {up_dest!r}")

            plan = session.request(
                4, "games.custom.save.plan", {"definition": vtmb_definition}
            )
            revision = plan.get("revision")
            if not isinstance(revision, str) or not revision:
                raise AssertionError(f"[{label}] games.custom.save.plan missing revision: {plan!r}")

            started = session.request(
                5,
                "games.custom.save.start",
                {
                    "definition": vtmb_definition,
                    "revision": revision,
                    "confirm": True,
                },
            )
            job_id = str((started.get("job") or {}).get("id") or "")
            if not job_id:
                raise AssertionError(f"[{label}] games.custom.save.start returned no job id: {started!r}")

            req_id = 6
            deadline = time.monotonic() + 30.0
            final_job: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                snap = session.request(req_id, "jobs.get", {"job_id": job_id})
                req_id += 1
                job = snap.get("job") or {}
                if job.get("state") in ("succeeded", "failed", "cancelled"):
                    final_job = job
                    break
                time.sleep(0.05)
            if final_job is None or final_job.get("state") != "succeeded":
                raise AssertionError(
                    f"[{label}] games.custom.save job did not succeed: {final_job!r}\n"
                    f"stderr:\n{session.stderr_tail()}"
                )

            updated = session.request(req_id, "games.list", {"configured_only": False})
            if updated.get("load_failures") != []:
                raise AssertionError(
                    f"[{label}] load_failures after saving vampirebloodlines: {updated.get('load_failures')!r}"
                )
            by_id = {str(g.get("id")): g for g in (updated.get("games") or [])}
            if "vampirebloodlines" not in by_id:
                raise AssertionError(
                    f"[{label}] vampirebloodlines missing from games.list after custom save"
                )
            vtmb_row = by_id["vampirebloodlines"]
            steam_ids = {str(x) for x in (vtmb_row.get("steam_app_ids") or [])}
            if "2600" not in steam_ids and str(vtmb_row.get("effective_steam_app_id") or "") != "2600":
                raise AssertionError(
                    f"[{label}] vampirebloodlines missing Steam app id 2600: {vtmb_row!r}"
                )
        finally:
            rc = session.close()

        if rc != 0:
            raise AssertionError(
                f"[{label}] headless --stdio exited with non-zero code {rc}\n"
                f"stderr:\n{session.stderr_tail()}"
            )
    print(f"[ok] {label}: system.handshake (v1), games.list, and vampirebloodlines verified.")


def inspect_appimage_and_load_vtmb(appimage: Path) -> dict[str, Any]:
    """Extract *appimage*, verify bundled tools/manifests, and return Bloodlines definition."""
    if not appimage.is_file():
        raise FileNotFoundError(f"AppImage not found: {appimage}")
    appimage.chmod(appimage.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    if not matches_nexus_bridge_launcher_glob(appimage.name):
        raise AssertionError(
            f"AppImage name {appimage.name!r} does not match nexus-bridge find_launcher globs {APPIMAGE_GLOBS}"
        )

    with tempfile.TemporaryDirectory(prefix="amethyst-appimage-extract-") as tmp:
        extract_dir = Path(tmp)
        env = _clean_base_env(extract_dir / "home")
        (extract_dir / "home").mkdir(parents=True)
        res = subprocess.run(
            [str(appimage), "--appimage-extract"],
            cwd=str(extract_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if res.returncode != 0:
            raise AssertionError(
                f"--appimage-extract failed (rc={res.returncode}):\n{res.stdout}\n{res.stderr}"
            )

        squashfs = extract_dir / "squashfs-root"
        app_share = squashfs / "share" / "amethyst-mod-manager"
        required_files = (
            app_share / "amethyst_filegraph.abi3.so",
            app_share / "cli.py",
            app_share / "Utils" / "games" / "vortex_manifests" / "index.json",
            app_share / "Utils" / "games" / "vortex_manifests" / "vampirebloodlines.json",
            squashfs / "bin" / "7zzs",
            squashfs / "bin" / "bsdtar",
            squashfs / "bin" / "innoextract",
        )
        for req in required_files:
            if not req.exists():
                raise AssertionError(f"Bundled path missing inside AppImage: {req.relative_to(squashfs)}")

        inno_bin = squashfs / "bin" / "innoextract"
        if not os.access(inno_bin, os.X_OK):
            raise AssertionError("Bundled bin/innoextract is not executable")

        # Run bundled innoextract with a minimal PATH so sharun + bundled boost/lzma
        # libraries are exercised without relying on any host innoextract package.
        inno_env = _clean_base_env(
            extract_dir / "home",
            extra_env={"PATH": "/usr/bin:/bin"},
        )
        inno_res = subprocess.run(
            [str(inno_bin), "--version"],
            cwd=str(extract_dir),
            env=inno_env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        inno_out = f"{inno_res.stdout}\n{inno_res.stderr}".strip()
        if inno_res.returncode != 0 or "innoextract" not in inno_out.lower():
            raise AssertionError(
                f"Bundled innoextract --version failed (rc={inno_res.returncode}): {inno_out!r}"
            )
        print(f"[ok] bundled innoextract: {inno_out.splitlines()[0]}")

        # Verify Utils.archives.inno.find_innoextract() resolves the AppImage's binary
        # and Utils.games.vortex_adapter loads every adaptable manifest from app_share.
        probe_code = textwrap.dedent(
            """
            import json
            from pathlib import Path
            from Utils.archives.inno import find_innoextract
            from Utils.games.vortex_adapter import adaptable_game_ids, definition_for_game, load_manifests_dir

            app_share = Path(__import__("os").environ["PROBE_APP_SHARE"]).resolve()
            squashfs = app_share.parents[1]

            inno_path = Path(find_innoextract())
            if not inno_path.parent.samefile(squashfs / "bin"):
                raise SystemExit(f"find_innoextract resolved outside AppDir/bin: {inno_path}")

            manifests_dir = load_manifests_dir().resolve()
            if not manifests_dir.is_relative_to(app_share):
                raise SystemExit(f"manifests_dir resolved outside AppImage: {manifests_dir}")

            ok_ids, skipped = adaptable_game_ids()
            if len(ok_ids) < 60 or "vampirebloodlines" not in ok_ids:
                raise SystemExit(f"unexpected adaptable manifests count={len(ok_ids)}: {skipped}")

            vtmb = definition_for_game("vampirebloodlines")["definition"]
            rule_ids = {r.get("rule_id") for r in vtmb.get("custom_routing_rules", [])}
            expected_rules = {"vtmb-root-folders", "vtmb-bin", "vtmb-loader", "vtmb-source-dirs"}
            if not expected_rules.issubset(rule_ids):
                raise SystemExit(f"missing Bloodlines routing rules: {rule_ids}")

            print(json.dumps({"adaptable_count": len(ok_ids), "skipped_count": len(skipped), "vtmb": vtmb}))
            """
        )
        probe_env = _clean_base_env(
            extract_dir / "home",
            extra_env={
                "PATH": f"{squashfs / 'bin'}:/usr/bin:/bin",
                "PYTHONPATH": str(app_share),
                "PROBE_APP_SHARE": str(app_share),
            },
        )
        probe_res = subprocess.run(
            [sys.executable, "-c", probe_code],
            cwd=str(extract_dir),
            env=probe_env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if probe_res.returncode != 0:
            raise AssertionError(
                f"AppImage vortex_manifests / inno probe failed (rc={probe_res.returncode}):\n"
                f"stdout:\n{probe_res.stdout}\nstderr:\n{probe_res.stderr}"
            )
        parsed = json.loads(probe_res.stdout.strip().splitlines()[-1])
        print(
            f"[ok] bundled vortex_manifests: {parsed['adaptable_count']} adaptable, "
            f"{parsed['skipped_count']} flagged bespoke."
        )
        return parsed["vtmb"]


def verify_standalone_abi3_so(
    filegraph_so: Path,
    repo_root: Path,
    vtmb_definition: dict[str, Any],
) -> None:
    """Verify standalone ``amethyst_filegraph.abi3.so`` in a PySide6-free Python venv."""
    if not filegraph_so.is_file():
        raise FileNotFoundError(f"amethyst_filegraph.abi3.so not found: {filegraph_so}")

    # Confirm the current Python environment has NO PySide6 installed, proving
    # headless mode needs neither Qt/PySide6 nor a Rust toolchain on the host.
    pyside_check = subprocess.run(
        [sys.executable, "-c", "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('PySide6') is None else 1)"],
        capture_output=True,
        text=True,
        check=False,
    )
    if pyside_check.returncode != 0:
        raise AssertionError("Standalone abi3 smoke test venv unexpectedly has PySide6 installed")

    target_so = repo_root / "src" / "amethyst_filegraph.abi3.so"
    had_existing = target_so.exists()
    # `--filegraph-so src/amethyst_filegraph.abi3.so` is a legitimate local
    # invocation: copying a file onto itself raises SameFileError, and the
    # restore step would delete the very file under test. Skip staging when
    # source and target are the same file.
    same_file = had_existing and filegraph_so.samefile(target_so)
    backup_bytes = target_so.read_bytes() if had_existing and not same_file else None
    if not same_file:
        shutil.copy2(filegraph_so, target_so)
    try:
        print(
            f"[info] testing standalone {filegraph_so.name} on Python "
            f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        )
        run_headless_rpc_smoke(
            [sys.executable, str(repo_root / "src" / "cli.py")],
            vtmb_definition,
            label="standalone-abi3-so",
        )
    finally:
        if same_file:
            pass
        elif had_existing and backup_bytes is not None:
            target_so.write_bytes(backup_bytes)
        else:
            target_so.unlink(missing_ok=True)


def run_full_smoke(appimage: Path, filegraph_so: Path, repo_root: Path) -> None:
    vtmb_definition = inspect_appimage_and_load_vtmb(appimage)

    # Stage the AppImage under a temporary ~/Applications/AmethystModManager-x86_64.AppImage
    # matching the published release asset name and nexus-bridge's find_launcher layout.
    with tempfile.TemporaryDirectory(prefix="amethyst-applications-") as tmp_apps:
        installed = Path(tmp_apps) / "Applications" / "AmethystModManager-x86_64.AppImage"
        installed.parent.mkdir(parents=True)
        shutil.copy2(appimage, installed)
        installed.chmod(0o755)
        if not matches_nexus_bridge_launcher_glob(installed.name):
            raise AssertionError(f"Release asset name {installed.name!r} rejected by find_launcher glob")
        run_headless_rpc_smoke([str(installed)], vtmb_definition, label="appimage")
        e2e_script = repo_root / "tools" / "smoke_appimage_headless.py"
        if e2e_script.is_file():
            subprocess.run(
                [sys.executable, str(e2e_script), "--appimage", str(installed)],
                check=True,
            )

    verify_standalone_abi3_so(filegraph_so, repo_root, vtmb_definition)


class SmokeHarnessSelfTest(unittest.TestCase):
    """Targeted unit tests for the JSON-RPC smoke harness and launcher globs."""

    FAKE_SERVER = textwrap.dedent(
        """
        import json
        import os
        import sys

        if os.environ.get("FAKE_POLLUTE_STDOUT") == "1":
            sys.stdout.write("banner leak\\n")
            sys.stdout.flush()

        saved_vtmb = False
        for raw in sys.stdin:
            req = json.loads(raw)
            rid = req["id"]
            method = req["method"]
            if method == "system.handshake":
                res = {
                    "protocol": {"name": "amethyst.headless", "version": 1},
                    "capabilities": {"methods": ["system.handshake", "games.list"]},
                }
            elif method == "games.list":
                games = [{"id": "oblivion_remastered", "name": "Oblivion Remastered", "steam_app_ids": ["2623190"]}]
                if saved_vtmb:
                    games.append({
                        "id": "vampirebloodlines",
                        "name": "Vampire: The Masquerade - Bloodlines",
                        "steam_app_ids": ["2600"],
                        "nexus_domains": ["vampirebloodlines"],
                    })
                failures = [{"handler": "broken.py", "error": "boom"}] if os.environ.get("FAKE_LOAD_FAILURE") == "1" else []
                res = {"games": games, "load_failures": failures}
            elif method == "games.custom.validate":
                res = {"definition": req["params"]["definition"]}
            elif method == "games.custom.save.plan":
                res = {"revision": "rev-1"}
            elif method == "games.custom.save.start":
                saved_vtmb = True
                res = {"job": {"id": "job-1", "state": "running"}}
            elif method == "jobs.get":
                res = {"job": {"id": req["params"]["job_id"], "state": "succeeded"}}
            else:
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": method}}) + "\\n")
                sys.stdout.flush()
                continue
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": res}) + "\\n")
            sys.stdout.flush()
        """
    )

    SAMPLE_VTMB = {
        "name": "Vampire: The Masquerade - Bloodlines",
        "game_id": "vampirebloodlines",
        "exe_name": "Vampire.exe",
        "deploy_type": "standard",
        "mod_data_path": "Vampire",
        "steam_id": "2600",
        "nexus_game_domain": "vampirebloodlines",
        "vortex_mod_types": {"vtmb-up-modtype": {"dest": "Unofficial_Patch"}},
    }

    def _write_fake_launcher(self, folder: Path) -> Path:
        script = folder / "fake-launcher.py"
        script.write_text(self.FAKE_SERVER, encoding="utf-8")
        return script

    def test_launcher_globs_match_release_and_versioned_names(self) -> None:
        self.assertTrue(matches_nexus_bridge_launcher_glob("AmethystModManager-x86_64.AppImage"))
        self.assertTrue(matches_nexus_bridge_launcher_glob("AmethystModManager-2.6.4-x86_64.AppImage"))
        self.assertFalse(matches_nexus_bridge_launcher_glob("amethyst_filegraph.abi3.so"))
        self.assertFalse(matches_nexus_bridge_launcher_glob("AmethystModManager-x86_64.AppImage.zsync"))

    def test_rpc_smoke_succeeds_against_valid_stdio_server(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = self._write_fake_launcher(Path(tmp))
            run_headless_rpc_smoke(
                [sys.executable, str(script)],
                self.SAMPLE_VTMB,
                label="fake-ok",
            )

    def test_rpc_smoke_rejects_stdout_contamination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = self._write_fake_launcher(Path(tmp))
            with self.assertRaisesRegex(AssertionError, "non-JSON stdout contamination"):
                run_headless_rpc_smoke(
                    [sys.executable, str(script)],
                    self.SAMPLE_VTMB,
                    label="fake-polluted",
                    extra_env={"FAKE_POLLUTE_STDOUT": "1"},
                )

    def test_standalone_abi3_accepts_in_place_so_path(self) -> None:
        # `--filegraph-so src/amethyst_filegraph.abi3.so` must not trip
        # SameFileError on copy, nor delete the file under test on restore.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "src" / "amethyst_filegraph.abi3.so"
            target.parent.mkdir()
            target.write_bytes(b"fake-abi3")
            seen: dict[str, Any] = {}

            def fake_smoke(cmd: list[str], vtmb: dict[str, Any], label: str) -> None:
                seen["cmd"] = cmd
                seen["bytes_at_test_time"] = target.read_bytes()

            with mock.patch.object(sys.modules[__name__], "run_headless_rpc_smoke", fake_smoke):
                verify_standalone_abi3_so(target, root, self.SAMPLE_VTMB)
            self.assertEqual(seen["bytes_at_test_time"], b"fake-abi3")
            self.assertEqual(target.read_bytes(), b"fake-abi3")

    def test_rpc_smoke_rejects_handler_load_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = self._write_fake_launcher(Path(tmp))
            with self.assertRaisesRegex(AssertionError, "load_failures"):
                run_headless_rpc_smoke(
                    [sys.executable, str(script)],
                    self.SAMPLE_VTMB,
                    label="fake-load-fail",
                    extra_env={"FAKE_LOAD_FAILURE": "1"},
                )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selftest", action="store_true", help="Run local unit tests for this script")
    parser.add_argument("--appimage", type=Path, help="Path to built Linux x86_64 AppImage")
    parser.add_argument("--filegraph-so", type=Path, help="Path to built amethyst_filegraph.abi3.so")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="Repository root containing src/cli.py",
    )
    args = parser.parse_args()

    if args.selftest:
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(SmokeHarnessSelfTest)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        if not result.wasSuccessful():
            return 1
        e2e_script = args.repo_root.resolve() / "tools" / "smoke_appimage_headless.py"
        if e2e_script.is_file():
            return subprocess.run([sys.executable, str(e2e_script), "--selftest"], check=False).returncode
        return 0

    if args.appimage is None or args.filegraph_so is None:
        parser.error("--appimage and --filegraph-so are required unless --selftest is passed")

    run_full_smoke(args.appimage.resolve(), args.filegraph_so.resolve(), args.repo_root.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
