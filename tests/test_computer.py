"""Tests for Hermes Mini's self-contained opt-in Remote Computer subsystem."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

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
