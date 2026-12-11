"""Tests for Hermes Mini's self-contained opt-in Remote Computer subsystem."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.support import DASHBOARD, load_module

PLUGIN_DIR = Path(__file__).resolve().parent.parent


def _load_runtime():
    spec = importlib.util.spec_from_file_location("test_hm_computer_runtime", PLUGIN_DIR / "computer_runtime.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ComputerRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.rt = _load_runtime()
        self.comp = self.rt.MiniComputer(data_dir=Path(self.tmp.name))

    def test_defaults_and_status_snapshot(self):
        snap = self.comp.status_snapshot()
        self.assertEqual(snap["display"], ":22")
        self.assertEqual(snap["cdp_port"], 9224)
        self.assertIsInstance(snap["supported"], bool)
        self.assertIsInstance(snap["installed"], bool)
        self.assertIsInstance(snap["missing"], list)
        self.assertIsInstance(snap["node_ok"], bool)
        self.assertFalse(snap["running"])
        self.assertEqual(snap["lease"]["holder"], "agent")

    def test_lease_acquire_and_release(self):
        self.assertFalse(self.comp.human_holds())
        res = asyncio.run(self.comp.acquire_lease("viewer-a"))
        self.assertEqual(res["lease"]["holder"], "human")
        self.assertTrue(self.comp.human_holds())
        self.assertTrue(self.comp.viewer_holds("viewer-a"))
        self.assertFalse(self.comp.viewer_holds("viewer-b"))

        rel = asyncio.run(self.comp.release_lease("viewer-a"))
        self.assertEqual(rel["lease"]["holder"], "agent")
        self.assertFalse(self.comp.human_holds())

    def test_observe_refuses_when_stopped_and_tickets_are_single_use(self):
        with self.assertRaises(RuntimeError):
            self.comp.mint_observe()

        self.comp.is_running = lambda: True  # type: ignore[method-assign]
        obs = self.comp.mint_observe("v1")
        self.assertEqual(obs["path"], "/api/plugins/hermes-mini/computer/ws")
        self.assertEqual(obs["viewer_id"], "v1")
        ticket = obs["ticket"]
        self.assertEqual(self.comp.consume_ticket(ticket), "v1")
        self.assertIsNone(self.comp.consume_ticket(ticket))

    def test_cross_process_viewer_tracking(self):
        old_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self.tmp.name
        try:
            comp = self.rt.MiniComputer(data_dir=Path(self.tmp.name) / "data" / "hermes-mini")
            self.assertFalse(self.rt.has_active_viewers_from_disk())
            comp.viewer_connected()
            self.assertTrue(self.rt.has_active_viewers_from_disk())
            comp.viewer_disconnected()
            self.assertFalse(self.rt.has_active_viewers_from_disk())
        finally:
            if old_home is None:
                os.environ.pop("HERMES_HOME", None)
            else:
                os.environ["HERMES_HOME"] = old_home



    def test_stop_cleans_up_pid_files_when_handles_are_absent(self):
        self.comp.xvnc_pid_path.write_text("999999", encoding="utf-8")
        self.comp.chrome_pid_path.write_text("999998", encoding="utf-8")
        self.comp._stop_sync()
        self.assertFalse(self.comp.xvnc_pid_path.exists())
        self.assertFalse(self.comp.chrome_pid_path.exists())



    def test_second_runtime_preserves_existing_human_lease_on_disk(self):
        import json
        asyncio.run(self.comp.acquire_lease("v-human"))
        self.assertEqual(json.loads(self.comp.lease_path.read_text())["holder"], "human")
        other = self.rt.MiniComputer(data_dir=Path(self.tmp.name))
        self.assertEqual(json.loads(other.lease_path.read_text())["holder"], "human")

    def test_viewer_disconnect_releases_lease_when_holder_drops(self):
        asyncio.run(self.comp.acquire_lease("v-drop"))
        self.comp.viewer_connected("v-drop")
        self.assertTrue(self.comp.human_holds())
        self.comp.viewer_disconnected("v-drop")
        self.assertFalse(self.comp.human_holds())

    def test_stop_from_idle_task_does_not_cancel_itself(self):
        async def run_from_idle():
            self.comp._idle_task = asyncio.current_task()
            snap = await self.comp.stop()
            return snap
        snap = asyncio.run(run_from_idle())
        self.assertFalse(snap["running"])


class ComputerFrontendOptInTest(unittest.TestCase):
    def test_markup_and_screen_have_opt_in_setup_flow(self):
        markup = (PLUGIN_DIR / "dashboard/computer/markup.js").read_text(encoding="utf-8")
        screen = (PLUGIN_DIR / "dashboard/computer/screen.js").read_text(encoding="utf-8")
        app = (PLUGIN_DIR / "dashboard/app.js").read_text(encoding="utf-8")
        activity = (PLUGIN_DIR / "dashboard/activity.js").read_text(encoding="utf-8")
        init_py = (PLUGIN_DIR / "__init__.py").read_text(encoding="utf-8")
        plugin_api = (PLUGIN_DIR / "dashboard/plugin_api.py").read_text(encoding="utf-8")
        comp_api = (PLUGIN_DIR / "dashboard/computer_api.py").read_text(encoding="utf-8")

        self.assertIn("bsInstall", markup)
        self.assertIn("buildInstallPrompt", screen)
        self.assertIn("sendInstallPrompt", app)
        self.assertIn("/api/plugins/hermes-mini/computer", app)
        self.assertIn("browser_cli\\.mjs", activity)
        self.assertIn("browser_cli\\.mjs", init_py)
        # Zero private tools.bot_desktop imports remain
        self.assertNotIn("tools.bot_desktop", init_py)
        self.assertNotIn("tools.bot_desktop", plugin_api)
        self.assertNotIn("tools.bot_desktop", comp_api)



    @unittest.skipUnless(importlib.util.find_spec('fastapi') is not None, 'FastAPI not installed')
    def test_plugin_api_mounts_computer_routes_without_double_prefix(self):
        import importlib.util
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        spec = importlib.util.spec_from_file_location("test_hm_plugin_api_routes", PLUGIN_DIR / "dashboard/plugin_api.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        app = FastAPI()
        app.include_router(mod.router)

        # OpenAPI schema resolves all mounted HTTP routes across both flat (FastAPI <0.165)
        # and nested-router (FastAPI >=0.165) internal representations.
        openapi_paths = set(app.openapi().get("paths", {}).keys())
        for expected in (
            "/computer/status",
            "/computer/start",
            "/computer/stop",
            "/computer/observe",
            "/computer/lease/acquire",
            "/computer/lease/release",
            "/computer/clipboard",
            "/computer/clipboard-image",
        ):
            self.assertIn(expected, openapi_paths)
            self.assertNotIn(f"/computer{expected}", openapi_paths)

        # Verify live request routing and WebSocket mounting without double-prefixing.
        client = TestClient(app)
        resp = client.get("/computer/status")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("running", body)
        self.assertIn("supported", body)
        self.assertEqual(client.get("/computer/computer/status").status_code, 404)

        # Walk both flat routes and nested included routers to confirm /computer/ws is mounted once.
        def _collect_paths(routes, prefix=""):
            found = set()
            for r in routes:
                r_path = getattr(r, "path", None)
                if r_path is not None:
                    found.add(prefix + r_path)
                included = getattr(r, "original_router", None)
                ctx = getattr(r, "include_context", None)
                if included is not None:
                    sub_prefix = prefix + (getattr(ctx, "prefix", "") or "")
                    found.update(_collect_paths(getattr(included, "routes", ()), sub_prefix))
            return found

        all_paths = _collect_paths(mod.router.routes)
        self.assertIn("/computer/ws", all_paths)
        self.assertNotIn("/computer/computer/ws", all_paths)

if __name__ == "__main__":
    unittest.main()


class ComputerKeepAliveTest(unittest.TestCase):
    def test_rfb_ws_and_viewer_send_empty_keepalive_frames(self):
        root = Path(__file__).resolve().parent.parent
        api_src = (root / "dashboard" / "computer_api.py").read_text(encoding="utf-8")
        self.assertIn("asyncio.wait_for(reader.read(65536), timeout=25.0)", api_src)
        self.assertIn('await ws.send_bytes(b"")', api_src)
        screen_src = (root / "dashboard" / "computer" / "screen.js").read_text(encoding="utf-8")
        self.assertIn("ws.send(new Uint8Array(0))", screen_src)


def _scope_none():
    """Patch the ambient terminal policy scope so the guard reads env/config deterministically."""
    fake = types.ModuleType("tools.terminal_scope")
    fake.TerminalPolicyRefusal = type("TerminalPolicyRefusal", (dict,), {})
    fake.get_terminal_scope = lambda: None
    fake.terminal_env = lambda name, default="": os.environ.get(name, default)
    return mock.patch.dict(sys.modules, {"tools.terminal_scope": fake})


def _js_depth_at(text: str, stop: int) -> int:
    """Brace nesting at *stop*, skipping strings, template literals and comments."""
    depth = 0
    i = 0
    quote = ""
    while i < stop:
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "\"'`":
            quote = ch
            i += 1
            continue
        if ch == "/" and text.startswith("//", i):
            newline = text.find("\n", i)
            i = stop if newline < 0 else min(newline + 1, stop)
            continue
        if ch == "/" and text.startswith("/*", i):
            close = text.find("*/", i)
            i = stop if close < 0 else close + 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    return depth


class ComputerSupportGateTest(unittest.TestCase):
    """The Computer control follows the host environment, never whether the packages are installed."""

    def setUp(self):
        self.rt = _load_runtime()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        env_patch = mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home)}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        old_terminal_env = os.environ.pop("TERMINAL_ENV", None)
        self.addCleanup(lambda: os.environ.__setitem__("TERMINAL_ENV", old_terminal_env)
                        if old_terminal_env is not None else None)

    def _supported(self) -> bool:
        return self.rt.MiniComputer(data_dir=self.home / "state").is_supported()

    def test_linux_local_backend_is_supported_without_desktop_packages(self):
        with mock.patch.object(sys, "platform", "linux"), _scope_none(), \
                mock.patch.object(self.rt.shutil, "which", return_value=None), \
                mock.patch.object(self.rt, "_find_chrome_bin", return_value=None):
            comp = self.rt.MiniComputer(data_dir=self.home / "state")
            self.assertTrue(self.rt.is_computer_supported())
            self.assertTrue(comp.is_supported())
            self.assertFalse(comp.is_installed())
            self.assertTrue(self.rt.missing_packages())

    def test_linux_remote_env_backend_is_unsupported(self):
        for backend in ("docker", "ssh", "modal", "daytona", "singularity"):
            with self.subTest(backend=backend):
                with mock.patch.object(sys, "platform", "linux"), _scope_none(), \
                        mock.patch.dict(os.environ, {"TERMINAL_ENV": backend}, clear=False):
                    self.assertFalse(self.rt.is_computer_supported())
                    self.assertFalse(self._supported())

    def test_linux_remote_config_backend_is_unsupported(self):
        cfg = self.home / "config.yaml"
        cfg.write_text("terminal:\n  backend: ssh\n", encoding="utf-8")
        with mock.patch.object(sys, "platform", "linux"), _scope_none():
            self.assertFalse(self.rt.is_computer_supported())
            self.assertFalse(self._supported())
        cfg.write_text("terminal:\n  backend: local\n", encoding="utf-8")
        with mock.patch.object(sys, "platform", "linux"), _scope_none():
            self.assertTrue(self.rt.is_computer_supported())
            self.assertTrue(self._supported())

    def test_non_linux_hosts_are_unsupported(self):
        for platform in ("darwin", "win32"):
            with self.subTest(platform=platform):
                with mock.patch.object(sys, "platform", platform), _scope_none():
                    self.assertFalse(self.rt.is_computer_supported())
                    self.assertFalse(self._supported())


def _has_fastapi() -> bool:
    try:
        import fastapi  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False


class DesktopPrerequisitesTest(unittest.TestCase):
    """``/capabilities``, ``/status`` and the instructions must share the runtime's environment check."""

    def setUp(self):
        if not _has_fastapi():
            self.skipTest("FastAPI is not installed in this environment")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        env_patch = mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home)}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        old_terminal_env = os.environ.pop("TERMINAL_ENV", None)
        self.addCleanup(lambda: os.environ.__setitem__("TERMINAL_ENV", old_terminal_env)
                        if old_terminal_env is not None else None)
        self.api = load_module("hermes_dashboard_plugin_hermes-mini_gate", DASHBOARD / "plugin_api.py")

    def test_prerequisites_true_on_linux_local_without_desktop_packages(self):
        with mock.patch.object(sys, "platform", "linux"), _scope_none(), \
                mock.patch("shutil.which", return_value=None):
            self.assertTrue(self.api._desktop_prerequisites())

    def test_prerequisites_false_with_remote_env_backend(self):
        with mock.patch.object(sys, "platform", "linux"), _scope_none(), \
                mock.patch.dict(os.environ, {"TERMINAL_ENV": "docker"}, clear=False):
            self.assertFalse(self.api._desktop_prerequisites())

    def test_prerequisites_false_off_linux(self):
        for platform in ("darwin", "win32"):
            with self.subTest(platform=platform):
                with mock.patch.object(sys, "platform", platform), _scope_none():
                    self.assertFalse(self.api._desktop_prerequisites())


class ComputerCapabilityListenerTest(unittest.TestCase):
    """The listener must exist in every browser, not only where Web Push is available.

    A static structural check: this suite has no DOM harness for app.js, so the brace depth at the
    registration proves it sits at module scope rather than inside the ``if (pushBtn)`` gate.
    """

    def setUp(self):
        self.app = (PLUGIN_DIR / "dashboard/app.js").read_text(encoding="utf-8")
        self.marker = 'document.addEventListener("hermes-mini-capabilities"'

    def test_listener_registers_outside_the_web_push_gate(self):
        self.assertEqual(self.app.count(self.marker), 1)
        offset = self.app.index(self.marker)
        self.assertLess(self.app.index("if (pushBtn) {"), offset)
        self.assertEqual(_js_depth_at(self.app, offset), 0)

    def test_listener_hides_the_computer_without_web_push(self):
        offset = self.app.index(self.marker)
        body = self.app[offset:self.app.index("});", offset)]
        self.assertIn("detail.push === false && pushBtn", body)
        self.assertIn("detail.computer === false && els.screenBtn", body)
        self.assertIn("els.screenBtn.hidden = true", body)
        self.assertIn("detail.dictation === false && els.micBtn", body)


class ComputerRuntimeIsolationTest(unittest.TestCase):
    """Profile-scoped home resolution and minimal subprocess environment for Chrome/xclip."""

    def test_hermes_home_resolves_through_hermes_constants_per_call(self):
        import types
        import computer_runtime as cr

        calls = ["/tmp/profile-a", "/tmp/profile-b"]
        fake_mod = types.SimpleNamespace(get_hermes_home=lambda: calls.pop(0))
        with mock.patch.dict(sys.modules, {"hermes_constants": fake_mod}):
            self.assertEqual(cr._hermes_home(), Path("/tmp/profile-a"))
            self.assertEqual(cr._computer_data_dir(), Path("/tmp/profile-b/data/hermes-mini"))

    def test_hermes_home_falls_back_to_env_without_hermes(self):
        import computer_runtime as cr

        with mock.patch.dict(sys.modules, {"hermes_constants": None}),                 mock.patch.dict(os.environ, {"HERMES_HOME": "/tmp/fallback-home"}, clear=False):
            self.assertEqual(cr._hermes_home(), Path("/tmp/fallback-home"))

    def test_desktop_env_only_passes_minimal_allowlisted_vars(self):
        import computer_runtime as cr

        comp = cr.MiniComputer(data_dir=Path("/tmp/test-mini-data"))
        with mock.patch.dict(
            os.environ,
            {
                "PATH": "/usr/bin:/bin",
                "HOME": "/home/tester",
                "LANG": "en_US.UTF-8",
                "OPENAI_API_KEY": "sk-secret-must-not-leak",
                "HERMES_SECRET_TOKEN": "top-secret",
            },
            clear=True,
        ):
            env = comp._desktop_env()
        self.assertEqual(env["PATH"], "/usr/bin:/bin")
        self.assertEqual(env["HOME"], "/home/tester")
        self.assertEqual(env["LANG"], "en_US.UTF-8")
        self.assertEqual(env["DISPLAY"], comp.display)
        self.assertEqual(env["XAUTHORITY"], str(comp.xauth_path))
        self.assertEqual(env["XDG_CONFIG_HOME"], str(comp.xdg_dir))
        self.assertEqual(env["XDG_CACHE_HOME"], str(comp.xdg_dir / ".cache"))
        self.assertEqual(env["XDG_DATA_HOME"], str(comp.xdg_dir / ".local-share"))
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("HERMES_SECRET_TOKEN", env)

    def test_cleanup_orphaned_display_terminates_matching_xvnc_and_clears_stale_locks(self):
        import computer_runtime as cr

        with tempfile.TemporaryDirectory() as tmp:
            comp = cr.MiniComputer(data_dir=Path(tmp), display=":98")
            lock_path = Path("/tmp/.X98-lock")
            x11_sock = Path("/tmp/.X11-unix/X98")
            lock_path.write_text("   999999\n", encoding="utf-8")
            killed = []
            calls = [0]

            def fake_find(display, rfb_sock, lp=None):
                calls[0] += 1
                return [424242] if calls[0] == 1 else []

            try:
                with mock.patch.object(cr, "_find_orphaned_xvnc_pids", side_effect=fake_find), \
                     mock.patch.object(cr, "_terminate_pid", side_effect=lambda pid: killed.append(pid)):
                    comp._cleanup_orphaned_display()
                self.assertEqual(killed, [424242])
                self.assertFalse(lock_path.exists())
                self.assertFalse(x11_sock.exists())
            finally:
                lock_path.unlink(missing_ok=True)
                x11_sock.unlink(missing_ok=True)

    def test_is_matching_xvnc_pid_ignores_other_displays_and_non_xvnc(self):
        import computer_runtime as cr

        sock = Path("/root/.hermes/data/hermes-mini/computer/rfb.sock")
        with mock.patch.object(cr, "_pid_alive", return_value=True):
            with mock.patch.object(Path, "read_bytes", return_value=b"/usr/bin/Xvnc\x00:22\x00-rfbunixpath\x00/root/.hermes/data/hermes-mini/computer/rfb.sock\x00"):
                self.assertTrue(cr._is_matching_xvnc_pid(12345, ":22", sock))
                self.assertFalse(cr._is_matching_xvnc_pid(12345, ":21", Path("/other/rfb.sock")))
            with mock.patch.object(Path, "read_bytes", return_value=b"/usr/bin/python3\x00:22\x00"):
                self.assertFalse(cr._is_matching_xvnc_pid(12345, ":22", sock))

    def test_cleanup_preserves_lock_when_unrelated_live_server_owns_it(self):
        import computer_runtime as cr

        with tempfile.TemporaryDirectory() as tmp:
            comp = cr.MiniComputer(data_dir=Path(tmp), display=":97")
            lock_path = Path("/tmp/.X97-lock")
            lock_path.write_text(f"{os.getpid()}\n", encoding="utf-8")
            try:
                with mock.patch.object(cr, "_find_orphaned_xvnc_pids", return_value=[]):
                    comp._cleanup_orphaned_display()
                self.assertTrue(lock_path.exists())
            finally:
                lock_path.unlink(missing_ok=True)


    def test_v1_plugin_ws_ticket_wiring_and_fallback(self):
        root = Path(__file__).resolve().parent.parent
        app_js = (root / "dashboard/app.js").read_text(encoding="utf-8")
        screen_js = (root / "dashboard/computer/screen.js").read_text(encoding="utf-8")
        inline_js = (root / "dashboard/computer/inline-stream.js").read_text(encoding="utf-8")

        self.assertIn("/api/webapp/socket-ticket?socket=plugin&plugin=", app_js)
        self.assertGreaterEqual(app_js.count("mintPluginSocketTicket"), 3)
        for source in (screen_js, inline_js):
            self.assertIn("hermes-plugin-v1", source)
            self.assertIn("hermes-plugin-ticket.", source)
            self.assertIn("pluginNameFromPath", source)
