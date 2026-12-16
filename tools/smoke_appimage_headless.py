#!/usr/bin/env python3
"""Standalone AppImage ``headless --stdio`` E2E smoke test.

Exercises the prebuilt ``AmethystModManager-x86_64.AppImage`` directly against
isolated fake game, Proton prefix, and XDG directories across five areas:

1. AppImage execution, ``system.handshake``, ``system.ping``, ``games.list``.
2. Bloodlines (``vampirebloodlines``, Steam 2600): Vortex definition -> validate
   -> save, configure, FOMOD choices/conflicts (``installer_choices_required`` ->
   ``installers.sessions.*``), Caine/UP layouts, bundled ``innoextract``
   probe, ``mods.set_enabled.start``, ``mods.move.start``, ``deploy.start``,
   ``restore.start``.
3. Oblivion Remastered (``oblivion_remastered``): native ``games.configure.start``
   with fake ``prefix_path``, ``wine.dll_overrides.get``, FOMOD/ESP install,
   ``plugins.move.start``, ``deploy.start``, LOOT ``plugins.sort.start`` via
   bundled ``libloot``, ``restore.start``.
4. Deus Ex (``deusex``, Steam 6910): bundled ``vortex_manifests`` lookup via
   ``games.custom.vortex.definition``, validate/save/configure, ``System/`` +
   loose-DLL mods, ``deploy.start``, ``restore.start``.
5. Nexus search/browse (``nexus.mods.search.start`` without credentials) and
   ``collections.*`` error/validation/export-import flows.
6. Factorio / Dragon Age: Origins prefix known-folder deploys.
7. Shadowrun Returns (bundled Vortex manifest): ``mods.create.start``, files
   written into the mods outside Amethyst, ``mods.refresh.start``, then
   ``deploy.start`` places the content pack under ``ContentPacks/`` and the
   root-folder mod in the game root; ``restore.start``.

Usage::

    python3 tools/smoke_appimage_headless.py
    python3 tools/smoke_appimage_headless.py --appimage /path/to/AppImage
    python3 tools/smoke_appimage_headless.py --selftest
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from typing import Any

DEFAULT_APPIMAGE = Path("/tmp/amethyst-appimage-test/AmethystModManager-x86_64.AppImage")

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


def resolve_appimage_path(cli_path: Path | None = None) -> Path:
    """Resolve the AppImage path from CLI flag, ``AMETHYST_APPIMAGE``, or default."""
    if cli_path is not None:
        return cli_path.expanduser().resolve()
    env_path = os.environ.get("AMETHYST_APPIMAGE", "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()
    return DEFAULT_APPIMAGE


def make_tes4_plugin(
    author: str = "Test",
    description: str = "Test ESP",
    *,
    is_master: bool = False,
    masters: tuple[str, ...] = (),
) -> bytes:
    """Build a minimal valid Oblivion TES4 ``.esp``/``.esm`` binary for LOOT."""
    hedr_data = struct.pack("<fiI", 1.0, 0, 0x800)
    hedr = b"HEDR" + struct.pack("<H", len(hedr_data)) + hedr_data
    cnam_bytes = author.encode("utf-8") + b"\x00"
    cnam = b"CNAM" + struct.pack("<H", len(cnam_bytes)) + cnam_bytes
    snam_bytes = description.encode("utf-8") + b"\x00"
    snam = b"SNAM" + struct.pack("<H", len(snam_bytes)) + snam_bytes
    mast_chunks = b""
    for master in masters:
        master_bytes = master.encode("utf-8") + b"\x00"
        mast_chunks += b"MAST" + struct.pack("<H", len(master_bytes)) + master_bytes
        mast_chunks += b"DATA" + struct.pack("<H", 8) + (b"\x00" * 8)
    body = hedr + cnam + snam + mast_chunks
    flags = 0x00000001 if is_master else 0
    header = b"TES4" + struct.pack("<IIII", len(body), flags, 0, 0)
    return header + body


def make_zip(path: Path, files: dict[str, str | bytes]) -> Path:
    """Write a deterministic ZIP archive containing *files*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, data in files.items():
            zf.writestr(rel, data.encode("utf-8") if isinstance(data, str) else data)
    return path


def _isolated_env(xdg_root: Path, *, extract_and_run: bool = False) -> dict[str, str]:
    env = {}
    for key in ("PATH", "LANG", "LC_ALL", "TERM", "TMPDIR", "SSL_CERT_FILE", "SSL_CERT_DIR"):
        if key in os.environ:
            env[key] = os.environ[key]
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    for key in SCRUBBED_ENV_KEYS:
        env.pop(key, None)

    home = xdg_root / "home"
    cfg = xdg_root / "config"
    data = xdg_root / "data"
    state = xdg_root / "state"
    cache = xdg_root / "cache"
    for folder in (home, cfg, data, state, cache):
        folder.mkdir(parents=True, exist_ok=True)

    env["HOME"] = str(home)
    env["XDG_CONFIG_HOME"] = str(cfg)
    env["XDG_DATA_HOME"] = str(data)
    env["XDG_STATE_HOME"] = str(state)
    env["XDG_CACHE_HOME"] = str(cache)
    env["AMM_STDERR_TEED"] = "1"
    if extract_and_run:
        env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
    return env


class HeadlessClient:
    """Strict NDJSON JSON-RPC 2.0 client driving ``AppImage headless --stdio``."""

    def __init__(
        self,
        appimage: Path,
        xdg_root: Path,
        *,
        extract_and_run: bool = False,
        argv: list[str] | None = None,
    ) -> None:
        self.appimage = appimage
        self.xdg_root = xdg_root
        self.extract_and_run = extract_and_run
        self._argv = list(argv) if argv is not None else [str(appimage), "headless", "--stdio"]
        self._id = 0
        self._proc = subprocess.Popen(
            self._argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            cwd=str(xdg_root),
            env=_isolated_env(xdg_root, extract_and_run=extract_and_run),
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
            return "".join(self._stderr_lines)[-max_chars:]

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        allow_error: bool = False,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        assert self._proc.stdin is not None
        self._id += 1
        req_id = self._id
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        self._proc.stdin.write(json.dumps(payload) + "\n")
        self._proc.stdin.flush()

        try:
            raw_line = self._stdout_queue.get(timeout=timeout)
        except queue.Empty as exc:
            raise AssertionError(
                f"Timed out after {timeout}s waiting for {method}\nstderr:\n{self.stderr_tail()}"
            ) from exc

        if raw_line is None:
            rc = self._proc.poll()
            raise AssertionError(
                f"AppImage exited (rc={rc}) before replying to {method}\n"
                f"stderr:\n{self.stderr_tail()}"
            )

        try:
            resp = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            raise AssertionError(
                f"Non-JSON stdout from AppImage during {method}: {raw_line!r}\n"
                f"stderr:\n{self.stderr_tail()}"
            ) from exc

        if resp.get("jsonrpc") != "2.0" or resp.get("id") != req_id:
            raise AssertionError(f"Invalid JSON-RPC envelope for {method}: {resp!r}")

        if "error" in resp:
            if allow_error:
                return resp
            raise AssertionError(f"RPC error on {method}: {json.dumps(resp['error'], indent=2)}")
        return resp["result"]

    def run_job(
        self,
        method: str,
        params: dict[str, Any],
        *,
        allow_failure: bool = False,
        timeout: float = 90.0,
    ) -> dict[str, Any]:
        res = self.call(method, params, allow_error=allow_failure, timeout=timeout)
        if "error" in res:
            return res
        job_id = res["job"]["id"]
        deadline = time.monotonic() + timeout
        after = 0
        events: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            ev = self.call("jobs.events", {"job_id": job_id, "after": after, "wait_ms": 500})
            events.extend(ev.get("events", []))
            after = ev.get("next_after", after)
            snap = ev.get("job") or self.call("jobs.get", {"job_id": job_id})["job"]
            state = snap["state"]
            if state in ("succeeded", "failed", "cancelled", "waiting_for_input"):
                if state == "failed" and not allow_failure:
                    raise AssertionError(
                        f"Job {method} ({job_id}) failed: {json.dumps(snap, indent=2)}\n"
                        f"events: {json.dumps(events[-10:], indent=2)}"
                    )
                return {"job": snap, "events": events}
        raise TimeoutError(f"Job {method} ({job_id}) timed out after {timeout}s")

    def close(self, *, timeout: float = 20.0) -> int:
        if self._proc.stdin is not None and not self._proc.stdin.closed:
            try:
                self._proc.stdin.close()
            except OSError:
                pass
        rc = self._proc.wait(timeout=timeout)
        self._stdout_thread.join(timeout=2)
        self._stderr_thread.join(timeout=2)
        if self._proc.stdout is not None:
            self._proc.stdout.close()
        if self._proc.stderr is not None:
            self._proc.stderr.close()
        return rc


def _open_client(appimage: Path, xdg_root: Path) -> HeadlessClient:
    """Start ``headless --stdio`` directly, falling back to ``APPIMAGE_EXTRACT_AND_RUN=1``."""
    client = HeadlessClient(appimage, xdg_root, extract_and_run=False)
    try:
        client.call("system.ping", timeout=30.0)
        return client
    except AssertionError:
        try:
            client.close(timeout=5.0)
        except Exception:
            pass
    fallback_xdg = xdg_root.parent / f"{xdg_root.name}-extract"
    fallback_xdg.mkdir(parents=True, exist_ok=True)
    client = HeadlessClient(appimage, fallback_xdg, extract_and_run=True)
    client.call("system.ping", timeout=45.0)
    return client


def _reopen_client(client: HeadlessClient, *, timeout: float = 45.0) -> HeadlessClient:
    """Close *client* and spawn a fresh process against the same ``xdg_root``."""
    argv = list(client._argv)
    appimage = client.appimage
    xdg_root = client.xdg_root
    extract_and_run = client.extract_and_run
    rc = client.close()
    if rc != 0:
        raise AssertionError(
            f"headless --stdio exited with code {rc} before reload\nstderr:\n{client.stderr_tail()}"
        )
    reopened = HeadlessClient(appimage, xdg_root, extract_and_run=extract_and_run, argv=argv)
    reopened.call("system.ping", timeout=timeout)
    return reopened


def run_external_mod_files_scenario(client: HeadlessClient, games_root: Path) -> None:
    """Shadowrun Returns (Vortex manifest): mods filled outside Amethyst deploy after ``mods.refresh.start``.

    This is the Vortex Bridge's Vortex -> Amethyst migration: it makes empty mods with ``mods.create.start`` and
    hardlinks Vortex's staged files into them. Deploy reads Amethyst's file catalogue, which only Amethyst's own
    writes update, so without ``mods.refresh.start`` such a deploy placed 0 mod files.
    """
    game = "shadowrunreturns"
    sr_vortex = client.call("games.custom.vortex.definition", {"game": game})
    sr_def = client.call("games.custom.validate", {"definition": sr_vortex["definition"]})["definition"]
    sr_plan = client.call("games.custom.save.plan", {"definition": sr_def})
    client.run_job("games.custom.save.start", {"confirm": True, "definition": sr_def, "revision": sr_plan["revision"]})
    sr_dir = games_root / "Shadowrun Returns"
    packs = sr_dir / "Shadowrun_Data" / "StreamingAssets" / "ContentPacks"
    (packs / "Core").mkdir(parents=True)
    (packs / "Core" / "project.cpack.bytes").write_text("vanilla campaign")
    (sr_dir / "Shadowrun.exe").write_bytes(b"MZ" + b"\x00" * 64)
    client.run_job("games.configure.start", {"game": game, "game_path": str(sr_dir)})

    profile = {"game": game, "profile": "default"}
    for name, root_folder in (("Life on a Limb", False), ("Voice Pack", True)):
        revision = client.call("mods.list", profile)["group_revision"]
        client.run_job("mods.create.start", {**profile, "name": name, "revision": revision, "position": "top",
                                             "enabled": True, "root_folder": root_folder})
    folders = {m["name"]: Path(m["path"]) for m in client.call("mods.list", profile)["mods"]
               if m.get("kind") != "separator"}
    pack = "Shadowrun Identity - Life on a Limb-17-0-5275"   # Vortex's per-mod folder (mergeMods: false)
    external = {
        folders["Life on a Limb"] / pack / "project.cpack.bytes": "limb project",
        folders["Life on a Limb"] / pack / "art" / "limb.png": "png",
        folders["Voice Pack"] / "dinput8.dll": "MZ doorstop",
        folders["Voice Pack"] / "BepInEx" / "plugins" / "VoicePack.dll": "MZ voice",
    }
    for path, text in external.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    refreshed = client.run_job("mods.refresh.start", {**profile, "mods": ["Life on a Limb", "Voice Pack"]})
    result = refreshed["job"]["result"]
    assert sorted(result["refreshed"]) == ["Life on a Limb", "Voice Pack"], result
    assert result["unchanged"] == [] and result["needs_deployment"] is True, result
    again = client.run_job("mods.refresh.start", {**profile, "mods": ["Life on a Limb", "Voice Pack"]})
    assert sorted(again["job"]["result"]["unchanged"]) == ["Life on a Limb", "Voice Pack"], again["job"]["result"]
    missing = client.run_job("mods.refresh.start", {**profile, "mods": ["Not Installed"]}, allow_failure=True)
    assert missing["job"]["state"] == "failed", missing["job"]

    client.run_job("deploy.start", profile)
    assert (packs / pack / "project.cpack.bytes").read_text() == "limb project"
    assert (packs / pack / "art" / "limb.png").read_text() == "png"
    assert (packs / "Core" / "project.cpack.bytes").read_text() == "vanilla campaign"
    assert (sr_dir / "dinput8.dll").read_text() == "MZ doorstop"
    assert (sr_dir / "BepInEx" / "plugins" / "VoicePack.dll").read_text() == "MZ voice"
    assert not (packs / "dinput8.dll").exists() and not (packs / "project.cpack.bytes").exists()

    client.run_job("restore.start", profile)
    assert not (packs / pack).exists()
    assert not (sr_dir / "dinput8.dll").exists()
    assert (packs / "Core" / "project.cpack.bytes").read_text() == "vanilla campaign"


def run_appimage_e2e(appimage: Path) -> None:
    """Execute all 7 E2E verification scenarios against *appimage* in a temp dir."""
    if not appimage.is_file():
        raise FileNotFoundError(f"AppImage not found: {appimage}")
    appimage.chmod(appimage.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    with tempfile.TemporaryDirectory(prefix="amethyst-appimage-e2e-") as tmp:
        root = Path(tmp)
        xdg = root / "xdg"
        games_root = root / "fake_games"
        archives_root = root / "archives"
        xdg.mkdir(parents=True)
        games_root.mkdir(parents=True)
        archives_root.mkdir(parents=True)

        client = _open_client(appimage, xdg)
        try:
            # 1. AppImage execution & handshake
            hs = client.call(
                "system.handshake",
                {"client": {"name": "appimage-e2e-smoke", "version": "1.0"}, "protocol_version": 1},
            )
            assert hs["protocol"]["name"] == "amethyst.headless"
            assert hs["protocol"]["version"] == 1
            gl = client.call("games.list")
            assert gl.get("load_failures") == [], f"Unexpected load_failures: {gl.get('load_failures')!r}"
            assert any(g["id"] == "oblivion_remastered" for g in gl["games"])
            print(f"[ok] 1. AppImage handshake & games.list ({len(gl['games'])} games, 0 load_failures)")

            # 2. Bloodlines (Steam 2600)
            vtmb_vortex = client.call("games.custom.vortex.definition", {"game": "vampirebloodlines"})
            vtmb_def = client.call("games.custom.validate", {"definition": vtmb_vortex["definition"]})["definition"]
            vtmb_plan = client.call("games.custom.save.plan", {"definition": vtmb_def})
            vtmb_save = client.run_job(
                "games.custom.save.start",
                {"confirm": True, "definition": vtmb_def, "revision": vtmb_plan["revision"]},
            )
            assert vtmb_save["job"]["result"]["saved"] is True

            vtmb_dir = games_root / "Vampire The Masquerade - Bloodlines"
            (vtmb_dir / "Vampire").mkdir(parents=True)
            (vtmb_dir / "Vampire.exe").write_bytes(b"MZ" + b"\x00" * 64)
            client.run_job("games.configure.start", {"game": "vampirebloodlines", "game_path": str(vtmb_dir)})

            fomod_xml = """<?xml version="1.0" encoding="utf-8"?>
<config xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <moduleName>VTMB FOMOD Test</moduleName>
  <installSteps order="Explicit">
    <installStep name="Core Choice">
      <optionalFileGroups order="Explicit">
        <group name="HUD Style" type="SelectExactlyOne">
          <plugins order="Explicit">
            <plugin name="Classic HUD">
              <description>Original HUD</description>
              <files><folder source="classic" destination="Vampire/resource" priority="0"/></files>
              <conditionFlags><flag name="hud_mode">classic</flag></conditionFlags>
              <typeDescriptor><type name="Recommended"/></typeDescriptor>
            </plugin>
            <plugin name="Wesp HUD">
              <description>Modern HUD</description>
              <files><folder source="wesp" destination="Vampire/resource" priority="0"/></files>
              <conditionFlags><flag name="hud_mode">wesp</flag></conditionFlags>
              <typeDescriptor><type name="Optional"/></typeDescriptor>
            </plugin>
          </plugins>
        </group>
      </optionalFileGroups>
    </installStep>
    <installStep name="Conflicting Extras">
      <optionalFileGroups order="Explicit">
        <group name="Extras" type="SelectAny">
          <plugins order="Explicit">
            <plugin name="Addon A">
              <description>NotUsable when Classic HUD is selected</description>
              <files><file source="extras/addon_a.txt" destination="Vampire/addon_a.txt" priority="1"/></files>
              <typeDescriptor>
                <dependencyType>
                  <defaultType name="Optional"/>
                  <patterns>
                    <pattern>
                      <dependencies operator="And"><flagDependency flag="hud_mode" value="classic"/></dependencies>
                      <type name="NotUsable"/>
                    </pattern>
                  </patterns>
                </dependencyType>
              </typeDescriptor>
            </plugin>
            <plugin name="Addon B">
              <description>Always optional</description>
              <files><file source="extras/addon_b.txt" destination="Vampire/addon_b.txt" priority="1"/></files>
              <typeDescriptor><type name="Optional"/></typeDescriptor>
            </plugin>
          </plugins>
        </group>
      </optionalFileGroups>
    </installStep>
  </installSteps>
</config>
"""
            vtmb_fomod_zip = make_zip(
                archives_root / "vtmb_fomod.zip",
                {
                    "fomod/ModuleConfig.xml": fomod_xml,
                    "classic/hud.res": "classic_hud",
                    "wesp/hud.res": "wesp_hud",
                    "extras/addon_a.txt": "addon_a",
                    "extras/addon_b.txt": "addon_b",
                },
            )
            choices_err = client.run_job(
                "downloads.install.start",
                {"game": "vampirebloodlines", "profile": "default", "archive_path": str(vtmb_fomod_zip)},
                allow_failure=True,
            )
            assert choices_err["job"]["state"] == "failed"
            assert choices_err["job"]["error"]["name"] == "installer_choices_required"

            sess_open = client.run_job(
                "installers.sessions.open.start",
                {
                    "game": "vampirebloodlines",
                    "profile": "default",
                    "archive_path": str(vtmb_fomod_zip),
                    "name": "VTMB FOMOD Mod",
                },
            )
            sess_id = sess_open["job"]["result"]["session"]["id"]
            sess_state = client.call("installers.sessions.get", {"session_id": sess_id})["session"]
            assert sess_state["steps"][1]["groups"][0]["options"][0]["type"] == "NotUsable"

            upd1 = client.call(
                "installers.sessions.update",
                {"session_id": sess_id, "revision": sess_state["revision"], "step": 0, "group": 0, "option": "Wesp HUD"},
            )["session"]
            assert upd1["steps"][1]["groups"][0]["options"][0]["type"] == "Optional"

            upd2 = client.call(
                "installers.sessions.update",
                {"session_id": sess_id, "revision": upd1["revision"], "step": 1, "group": 0, "option": "Addon A"},
            )["session"]
            client.run_job(
                "installers.sessions.install.start",
                {"session_id": sess_id, "revision": upd2["revision"], "confirm": True},
            )

            vtmb_up_zip = make_zip(
                archives_root / "vtmb_up.zip",
                {"Unofficial_Patch/vdata/system/clan.txt": "up_clan", "Vampire/cfg/autoexec.cfg": "echo up"},
            )
            client.run_job(
                "downloads.install.start",
                {
                    "game": "vampirebloodlines",
                    "profile": "default",
                    "archive_path": str(vtmb_up_zip),
                    "name": "VTMB UP Mod",
                },
            )
            vtmb_caine_zip = make_zip(
                archives_root / "vtmb_caine.zip",
                {"loader/caine.vtm": "caine_vtm", "caine-licenses/LICENSE.txt": "MIT", "bin/SDL3.dll": "sdl3"},
            )
            client.run_job(
                "downloads.install.start",
                {
                    "game": "vampirebloodlines",
                    "profile": "default",
                    "archive_path": str(vtmb_caine_zip),
                    "name": "VTMB Caine Loader",
                },
            )

            # Verify FOMOD destination conflict detection against installed VTMB FOMOD Mod
            vtmb_conflict_zip = make_zip(
                archives_root / "vtmb_fomod_conflict.zip",
                {
                    "fomod/ModuleConfig.xml": fomod_xml,
                    "classic/hud.res": "classic_hud",
                    "wesp/hud.res": "wesp_hud_2",
                    "extras/addon_a.txt": "addon_a_2",
                    "extras/addon_b.txt": "addon_b_2",
                },
            )
            conflict_job = client.run_job(
                "downloads.install.start",
                {
                    "game": "vampirebloodlines",
                    "profile": "default",
                    "archive_path": str(vtmb_conflict_zip),
                    "name": "VTMB FOMOD Conflict",
                },
                allow_failure=True,
            )["job"]
            assert conflict_job["error"]["name"] == "installer_choices_required"
            wesp_conflicts = conflict_job["error"]["details"]["steps"][0]["groups"][0]["options"][1]["conflicts"]
            assert "VTMB FOMOD Mod" in wesp_conflicts["mods"]

            # Verify bundled innoextract is invoked cleanly on a non-Inno .exe (no missing shared libs)
            fake_exe = archives_root / "not_inno_setup.exe"
            fake_exe.write_bytes(b"MZ" + b"\x00" * 128)
            inno_probe = client.run_job(
                "downloads.inspect.start",
                {
                    "game": "vampirebloodlines",
                    "profile": "default",
                    "archive_path": str(fake_exe),
                    "name": "Fake Exe",
                },
                allow_failure=True,
            )["job"]
            assert inno_probe["state"] == "failed" and inno_probe["error"]["name"] == "install_failed"

            mods_before = client.call("mods.list", {"game": "vampirebloodlines", "profile": "default"})["mods"]
            client.run_job(
                "mods.set_enabled.start",
                {
                    "game": "vampirebloodlines",
                    "profile": "default",
                    "changes": [
                        {"name": "VTMB UP Mod", "enabled": True},
                        {"name": "VTMB Caine Loader", "enabled": True},
                        {"name": "VTMB FOMOD Mod", "enabled": True},
                    ],
                },
            )
            client.run_job(
                "mods.move.start",
                {
                    "game": "vampirebloodlines",
                    "profile": "default",
                    "mods": ["VTMB UP Mod"],
                    "position": {"after": "VTMB FOMOD Mod"},
                },
            )
            mods_after = client.call("mods.list", {"game": "vampirebloodlines", "profile": "default"})["mods"]
            assert [(m["name"], m["priority"]) for m in mods_after] != [
                (m["name"], m["priority"]) for m in mods_before
            ]

            client.run_job("deploy.start", {"game": "vampirebloodlines", "profile": "default"})
            assert (vtmb_dir / "Unofficial_Patch" / "resource" / "hud.res").read_text() == "wesp_hud"
            assert (vtmb_dir / "Vampire" / "addon_a.txt").read_text() == "addon_a"
            assert (vtmb_dir / "Unofficial_Patch" / "vdata" / "system" / "clan.txt").read_text() == "up_clan"
            assert (vtmb_dir / "Unofficial_Patch" / "bin" / "loader" / "caine.vtm").read_text() == "caine_vtm"

            client.run_job("restore.start", {"game": "vampirebloodlines", "profile": "default"})
            assert not (vtmb_dir / "Unofficial_Patch" / "resource" / "hud.res").exists()
            assert not (vtmb_dir / "Vampire" / "addon_a.txt").exists()
            print("[ok] 2. Bloodlines (vortex.definition, FOMOD session/conflicts, Caine/UP, move, deploy, restore)")

            # 3. Oblivion Remastered + LOOT
            ob_root = games_root / "Oblivion Remastered"
            ob_game = ob_root / "OblivionRemastered"
            (ob_game / "Binaries" / "Win64").mkdir(parents=True)
            (ob_game / "Binaries" / "Win64" / "OblivionRemastered-Win64-Shipping.exe").write_bytes(b"MZ" + b"\x00" * 64)
            ob_data = ob_game / "Content" / "Dev" / "ObvData" / "Data"
            ob_data.mkdir(parents=True)
            (ob_data / "Oblivion.esm").write_bytes(make_tes4_plugin("Bethesda", "Master", is_master=True))
            (ob_data / "Plugins.txt").write_text("Oblivion.esm\n", encoding="utf-8")

            ob_prefix = root / "fake_prefixes" / "2623190" / "pfx"
            (ob_prefix / "drive_c" / "users" / "steamuser" / "Documents" / "My Games" / "Oblivion Remastered").mkdir(
                parents=True
            )
            (ob_prefix / "system.reg").write_text("WINE REGISTRY Version 2\n", encoding="utf-8")
            (ob_prefix / "user.reg").write_text("WINE REGISTRY Version 2\n", encoding="utf-8")

            client.run_job(
                "games.configure.start",
                {"game": "oblivion_remastered", "game_path": str(ob_root), "prefix_path": str(ob_prefix)},
            )
            ob_wine = client.call(
                "wine.dll_overrides.get", {"game": "oblivion_remastered", "profile": "default"}
            )["wine_overrides"]
            assert ob_wine["registry_available"] is True
            assert "dwmapi" in ob_wine["handler_overrides"]

            ob_fomod = """<?xml version="1.0" encoding="utf-8"?>
<config xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <moduleName>OBR Test Plugins</moduleName>
  <installSteps order="Explicit">
    <installStep name="Plugins">
      <optionalFileGroups order="Explicit">
        <group name="ESPs" type="SelectExactlyOne">
          <plugins order="Explicit">
            <plugin name="Test ESPs">
              <description>Master/dependent ESP pair</description>
              <files>
                <file source="ModB.esp" destination="ModB.esp" priority="0"/>
                <file source="ModA.esp" destination="ModA.esp" priority="0"/>
              </files>
              <typeDescriptor><type name="Recommended"/></typeDescriptor>
            </plugin>
          </plugins>
        </group>
      </optionalFileGroups>
    </installStep>
  </installSteps>
</config>
"""
            ob_zip = make_zip(
                archives_root / "obr_fomod_esp.zip",
                {
                    "fomod/ModuleConfig.xml": ob_fomod,
                    "ModA.esp": make_tes4_plugin("Tester", "Base ESP"),
                    "ModB.esp": make_tes4_plugin("Tester", "Dependent ESP", masters=("Oblivion.esm", "ModA.esp")),
                },
            )
            client.run_job(
                "downloads.install.start",
                {
                    "game": "oblivion_remastered",
                    "profile": "default",
                    "archive_path": str(ob_zip),
                    "name": "OBR Test ESP",
                    "installer_policy": "defaults",
                },
            )
            client.run_job(
                "mods.set_enabled.start",
                {
                    "game": "oblivion_remastered",
                    "profile": "default",
                    "changes": [{"name": "OBR Test ESP", "enabled": True}],
                },
            )
            pl_before = client.run_job("plugins.list.start", {"game": "oblivion_remastered", "profile": "default"})
            names_before = [p["name"] for p in pl_before["job"]["result"]["plugins"]]
            if names_before.index("ModA.esp") < names_before.index("ModB.esp"):
                client.run_job(
                    "plugins.move.start",
                    {
                        "game": "oblivion_remastered",
                        "profile": "default",
                        "plugins": ["ModB.esp"],
                        "position": {"before": "ModA.esp"},
                    },
                )
            client.run_job("deploy.start", {"game": "oblivion_remastered", "profile": "default"})
            assert (ob_data / "ModA.esp").is_file() and (ob_data / "ModB.esp").is_file()

            ob_sort = client.run_job(
                "plugins.sort.start",
                {"game": "oblivion_remastered", "profile": "default", "apply_order": True},
            )["job"]["result"]
            assert ob_sort["order"] == ["Oblivion.esm", "ModA.esp", "ModB.esp"]
            assert ob_sort["changed"] is True

            client.run_job("restore.start", {"game": "oblivion_remastered", "profile": "default"})
            assert not (ob_data / "ModA.esp").exists() and not (ob_data / "ModB.esp").exists()
            assert (ob_data / "Plugins.txt").read_text(encoding="utf-8") == "Oblivion.esm\n"
            print("[ok] 3. Oblivion Remastered (prefix_path, FOMOD/ESP, deploy/restore, LOOT plugins.sort.start)")

            # 4. Deus Ex (deusex, Steam 6910)
            dx_vortex = client.call("games.custom.vortex.definition", {"game": "deusex"})
            assert dx_vortex["game_id"] == "deusex"
            dx_def = client.call("games.custom.validate", {"definition": dx_vortex["definition"]})["definition"]
            dx_plan = client.call("games.custom.save.plan", {"definition": dx_def})
            client.run_job(
                "games.custom.save.start",
                {"confirm": True, "definition": dx_def, "revision": dx_plan["revision"]},
            )
            dx_dir = games_root / "Deus Ex"
            (dx_dir / "System").mkdir(parents=True)
            (dx_dir / "Maps").mkdir(parents=True)
            (dx_dir / "System" / "DeusEx.exe").write_bytes(b"MZ" + b"\x00" * 64)
            client.run_job("games.configure.start", {"game": "deusex", "game_path": str(dx_dir)})

            dx_sys_zip = make_zip(
                archives_root / "dx_sys.zip",
                {"System/CustomMod.u": "unrealscript", "Maps/TestMap.dx": "mapdata"},
            )
            dx_dll_zip = make_zip(
                archives_root / "dx_dll.zip",
                {"d3d10.dll": "MZ_FAKE_DLL", "d3d10drv/shader.fx": "shader"},
            )
            client.run_job(
                "downloads.install.start",
                {"game": "deusex", "profile": "default", "archive_path": str(dx_sys_zip), "name": "DX System Mod"},
            )
            client.run_job(
                "downloads.install.start",
                {"game": "deusex", "profile": "default", "archive_path": str(dx_dll_zip), "name": "DX Loose DLL"},
            )
            client.run_job(
                "mods.set_enabled.start",
                {
                    "game": "deusex",
                    "profile": "default",
                    "changes": [
                        {"name": "DX System Mod", "enabled": True},
                        {"name": "DX Loose DLL", "enabled": True},
                    ],
                },
            )
            client.run_job("deploy.start", {"game": "deusex", "profile": "default"})
            assert (dx_dir / "System" / "CustomMod.u").read_text() == "unrealscript"
            assert (dx_dir / "Maps" / "TestMap.dx").read_text() == "mapdata"
            assert (dx_dir / "System" / "d3d10.dll").read_text() == "MZ_FAKE_DLL"
            assert not (dx_dir / "d3d10.dll").exists()

            client.run_job("restore.start", {"game": "deusex", "profile": "default"})
            assert not (dx_dir / "System" / "CustomMod.u").exists()
            assert not (dx_dir / "Maps" / "TestMap.dx").exists()
            assert not (dx_dir / "System" / "d3d10.dll").exists()
            print("[ok] 4. Deus Ex (bundled vortex_manifests, System/ + loose-DLL mods, deploy, restore)")

            # 5. Nexus search/browse & Collections RPC paths
            auth = client.call("nexus.auth.get")
            assert auth["credentials"]["authenticated"] is False

            for search_params in (
                {"game": "oblivion_remastered", "mode": "browse", "limit": 5},
                {"game": "oblivion_remastered", "mode": "name", "query": "patch", "limit": 5},
            ):
                job = client.run_job("nexus.mods.search.start", search_params, allow_failure=True)["job"]
                assert job["state"] == "failed" and job["error"]["name"] == "nexus_not_authenticated"

            col_list = client.call("collections.installed.list", {"game": "oblivion_remastered", "profile": "default"})
            assert col_list["counts"]["installations"] == 0

            col_search = client.run_job(
                "nexus.collections.search.start",
                {"game": "oblivion_remastered", "limit": 3},
                allow_failure=True,
            )["job"]
            assert col_search["error"]["name"] == "nexus_not_authenticated"

            col_inst = client.run_job(
                "collections.install.start",
                {"game": "oblivion_remastered", "profile": "col_noauth", "slug": "nonexistent-slug"},
                allow_failure=True,
            )["job"]
            assert col_inst["error"]["name"] == "nexus_not_authenticated"

            col_manual = client.call(
                "collections.manual.get", {"job_id": col_inst["id"]}, allow_error=True
            )
            assert col_manual["error"]["data"]["name"] == "collection_manual_unavailable"

            col_missing = client.call(
                "collections.import.start",
                {"game": "oblivion_remastered", "profile": "col_missing", "path": "/tmp/does-not-exist.amethyst"},
                allow_error=True,
            )
            assert col_missing["error"]["data"]["name"] == "resource_unavailable"

            wrong_domain_json = archives_root / "wrong_domain.json"
            wrong_domain_json.write_text(
                json.dumps(
                    {
                        "info": {"author": "E2E", "name": "Wrong Game", "domainName": "skyrimspecialedition"},
                        "mods": [
                            {
                                "name": "Dummy",
                                "version": "1.0",
                                "optional": False,
                                "domainName": "skyrimspecialedition",
                                "source": {"type": "nexus", "modId": 1, "fileId": 1},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            col_mismatch = client.run_job(
                "collections.import.start",
                {"game": "oblivion_remastered", "profile": "col_mismatch", "path": str(wrong_domain_json)},
                allow_failure=True,
            )["job"]
            assert col_mismatch["error"]["name"] == "collection_game_mismatch"

            exp_preview = client.run_job(
                "profiles.export.get.start", {"game": "oblivion_remastered", "profile": "default"}
            )
            export_path = archives_root / "obr_exported.amethyst"
            client.run_job(
                "profiles.export.start",
                {
                    "game": "oblivion_remastered",
                    "profile": "default",
                    "path": str(export_path),
                    "revision": exp_preview["job"]["result"]["revision"],
                    "overwrite": True,
                },
            )
            col_imp = client.run_job(
                "collections.import.start",
                {
                    "game": "oblivion_remastered",
                    "profile": "col_import_ok",
                    "path": str(export_path),
                    "accept_game_version_mismatch": True,
                },
            )["job"]["result"]
            assert col_imp["ok"] is True and col_imp["report"]["verified"] is True

            imported = client.call(
                "collections.installed.list", {"game": "oblivion_remastered", "profile": "col_import_ok"}
            )
            assert imported["counts"]["installations"] == 1
            print("[ok] 5. Nexus search/browse (unauthenticated) & Collections RPC validation/import")

            # 6. Prefix-folder custom games (platform_known_folder & known_folder) + fresh session reload
            isolated_home = client.xdg_root / "home"
            host_decoys = {
                isolated_home / ".factorio" / "mods" / "decoy.txt": "host-factorio-decoy",
                isolated_home
                / "Documents"
                / "BioWare"
                / "Dragon Age"
                / "packages"
                / "core"
                / "override"
                / "decoy.txt": "host-dao-decoy",
            }
            for decoy_path, decoy_text in host_decoys.items():
                decoy_path.parent.mkdir(parents=True, exist_ok=True)
                decoy_path.write_text(decoy_text, encoding="utf-8")

            prefix_scenarios = [
                {
                    "game_id": "factorio",
                    "appid": "427520",
                    "exe_rel": "bin/x64/Factorio.exe",
                    "mod_rel": "drive_c/users/steamuser/AppData/Roaming/Factorio/mods",
                    "mod_file": "testmod_1.0.0/info.json",
                    "mod_content": '{"name":"testmod"}',
                    "pass_compat_parent": True,
                },
                {
                    "game_id": "dragonage",
                    "appid": "17450",
                    "exe_rel": "bin_ship/daorigins.exe",
                    "mod_rel": "drive_c/users/steamuser/Documents/BioWare/Dragon Age/packages/core/override",
                    "mod_file": "dao_override/patch.uti",
                    "mod_content": "uti-data",
                    "pass_compat_parent": False,
                },
            ]

            for sc in prefix_scenarios:
                gid = sc["game_id"]
                vortex_def = client.call("games.custom.vortex.definition", {"game": gid})
                validated = client.call("games.custom.validate", {"definition": vortex_def["definition"]})["definition"]
                save_plan = client.call("games.custom.save.plan", {"definition": validated})
                save_res = client.run_job(
                    "games.custom.save.start",
                    {"confirm": True, "definition": validated, "revision": save_plan["revision"]},
                )
                assert save_res["job"]["result"]["saved"] is True

                gdir = games_root / gid
                (gdir / sc["exe_rel"]).parent.mkdir(parents=True, exist_ok=True)
                (gdir / sc["exe_rel"]).write_bytes(b"MZ" + b"\x00" * 64)
                compat_dir = root / "fake_prefixes" / sc["appid"]
                pfx_dir = compat_dir / "pfx"
                # Fresh prefix: only drive_c exists; intermediate user folders are missing.
                (pfx_dir / "drive_c").mkdir(parents=True, exist_ok=True)

                vfs_err = client.run_job(
                    "games.configure.start",
                    {
                        "game": gid,
                        "game_path": str(gdir),
                        "prefix_path": str(pfx_dir),
                        "deploy_mode": "vfs",
                    },
                    allow_failure=True,
                )["job"]
                assert vfs_err["state"] == "failed"
                assert vfs_err["error"]["name"] == "game_deploy_mode_unsupported"

                cfg = client.run_job(
                    "games.configure.start",
                    {
                        "game": gid,
                        "game_path": str(gdir),
                        "prefix_path": str(compat_dir if sc["pass_compat_parent"] else pfx_dir),
                    },
                )["job"]["result"]
                assert cfg["prefix_path"] == str(pfx_dir)

                gstate = client.call("games.get", {"game": gid})["game"]
                assert gstate["configured"] is True
                assert gstate["features"]["vfs_deploy"] is False

                mod_zip = make_zip(archives_root / f"{gid}_mod.zip", {sc["mod_file"]: sc["mod_content"]})
                client.run_job(
                    "downloads.install.start",
                    {"game": gid, "profile": "default", "archive_path": str(mod_zip), "name": f"{gid} Mod"},
                )
                client.run_job(
                    "mods.set_enabled.start",
                    {"game": gid, "profile": "default", "changes": [{"name": f"{gid} Mod", "enabled": True}]},
                )
                client.run_job("deploy.start", {"game": gid, "profile": "default"})
                deployed_path = pfx_dir / sc["mod_rel"] / sc["mod_file"]
                assert deployed_path.is_file(), f"Expected deployed file inside pfx: {deployed_path}"

            # Fresh session reload: spawn a new AppImage headless --stdio process on the same XDG_* dirs.
            client = _reopen_client(client)
            hs2 = client.call(
                "system.handshake",
                {"client": {"name": "appimage-e2e-smoke-reload", "version": "1.0"}, "protocol_version": 1},
            )
            assert hs2["protocol"]["version"] == 1

            for sc in prefix_scenarios:
                gid = sc["game_id"]
                pfx_dir = root / "fake_prefixes" / sc["appid"] / "pfx"
                g_reloaded = client.call("games.get", {"game": gid})["game"]
                assert g_reloaded["configured"] is True
                assert g_reloaded["deploy_active"] is True
                assert g_reloaded["features"]["vfs_deploy"] is False

                wine_info = client.call("wine.dll_overrides.get", {"game": gid, "profile": "default"})["wine_overrides"]
                assert wine_info["prefix_path"] == str(pfx_dir)

                client.run_job("restore.start", {"game": gid, "profile": "default"})
                assert not (pfx_dir / sc["mod_rel"] / sc["mod_file"]).exists()
                g_restored = client.call("games.get", {"game": gid})["game"]
                assert g_restored["deploy_active"] is False

                reconf_plan = client.call(
                    "games.reconfigure.plan",
                    {"game": gid, "profile": "default", "deploy_mode": "symlink"},
                )["plan"]
                assert reconf_plan["current"]["prefix_path"] == str(pfx_dir)

            for decoy_path, decoy_text in host_decoys.items():
                assert decoy_path.read_text(encoding="utf-8") == decoy_text
            assert sorted((isolated_home / ".factorio").rglob("*")) == [
                isolated_home / ".factorio" / "mods",
                isolated_home / ".factorio" / "mods" / "decoy.txt",
            ]
            assert sorted((isolated_home / "Documents").rglob("*")) == [
                isolated_home / "Documents" / "BioWare",
                isolated_home / "Documents" / "BioWare" / "Dragon Age",
                isolated_home / "Documents" / "BioWare" / "Dragon Age" / "packages",
                isolated_home / "Documents" / "BioWare" / "Dragon Age" / "packages" / "core",
                isolated_home / "Documents" / "BioWare" / "Dragon Age" / "packages" / "core" / "override",
                isolated_home / "Documents" / "BioWare" / "Dragon Age" / "packages" / "core" / "override" / "decoy.txt",
            ]
            print("[ok] 6. Factorio (platform_known_folder) & DAO (known_folder) pfx persistence, reload, deploy/restore")

            # 7. Shadowrun Returns: mod files written outside Amethyst, mods.refresh.start, deploy
            run_external_mod_files_scenario(client, games_root)
            print("[ok] 7. Shadowrun Returns (mods.create + external files, mods.refresh.start, deploy, restore)")
        finally:
            rc = client.close()
            if rc != 0:
                raise AssertionError(
                    f"AppImage headless --stdio exited with code {rc}\nstderr:\n{client.stderr_tail()}"
                )


class SmokeAppImageSelfTest(unittest.TestCase):
    """Offline unit tests for smoke helper builders and AppImage path resolution."""

    def test_make_tes4_plugin_writes_valid_20_byte_header_and_masters(self) -> None:
        raw = make_tes4_plugin("Alice", "Desc", is_master=True, masters=("Oblivion.esm",))
        self.assertEqual(raw[:4], b"TES4")
        data_size, flags, _form_id, _vc = struct.unpack("<IIII", raw[4:20])
        self.assertEqual(flags, 1)
        self.assertEqual(len(raw) - 20, data_size)
        self.assertEqual(raw[20:24], b"HEDR")
        self.assertIn(b"MAST", raw)
        self.assertIn(b"Oblivion.esm\x00", raw)

    def test_resolve_appimage_path_prefers_cli_then_env_then_default(self) -> None:
        self.assertEqual(resolve_appimage_path(Path("/tmp/custom.AppImage")), Path("/tmp/custom.AppImage").resolve())
        prev = os.environ.get("AMETHYST_APPIMAGE")
        try:
            os.environ["AMETHYST_APPIMAGE"] = "/tmp/env.AppImage"
            self.assertEqual(resolve_appimage_path(), Path("/tmp/env.AppImage").resolve())
            os.environ.pop("AMETHYST_APPIMAGE", None)
            self.assertEqual(resolve_appimage_path(), DEFAULT_APPIMAGE)
        finally:
            if prev is None:
                os.environ.pop("AMETHYST_APPIMAGE", None)
            else:
                os.environ["AMETHYST_APPIMAGE"] = prev

    def test_reopen_client_preserves_xdg_root_and_extract_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            xdg = root / "xdg-extract"
            xdg.mkdir()
            script = root / "echo_env.py"
            script.write_text(
                "\n".join([
                    "import json, os, sys",
                    "for raw in sys.stdin:",
                    "    req = json.loads(raw)",
                    "    res = {'pong': True, 'xdg_config': os.environ.get('XDG_CONFIG_HOME'), "
                    "'extract': os.environ.get('APPIMAGE_EXTRACT_AND_RUN')}",
                    "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': res}) + '\\n')",
                    "    sys.stdout.flush()",
                ]),
                encoding="utf-8",
            )
            client = HeadlessClient(
                root / "dummy.AppImage",
                xdg,
                extract_and_run=True,
                argv=[sys.executable, str(script)],
            )
            try:
                first = client.call("system.ping")
                self.assertEqual(first["xdg_config"], str(xdg / "config"))
                self.assertEqual(first["extract"], "1")
                client = _reopen_client(client)
                second = client.call("system.ping")
                self.assertEqual(second["xdg_config"], str(xdg / "config"))
                self.assertEqual(second["extract"], "1")
                self.assertEqual(client.xdg_root, xdg)
            finally:
                rc = client.close()
                self.assertEqual(rc, 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--appimage", type=Path, help="Path to AmethystModManager-x86_64.AppImage")
    parser.add_argument("--selftest", action="store_true", help="Run offline unit tests for helper builders")
    args = parser.parse_args()

    if args.selftest:
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(SmokeAppImageSelfTest)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        return 0 if result.wasSuccessful() else 1

    run_appimage_e2e(resolve_appimage_path(args.appimage))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
