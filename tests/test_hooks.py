"""The hook half: app-chat scoping, notification filtering, and the self-edit guard.

These tests import ``__init__.py`` the way the loader does and drive the hook functions directly.
Session lookups use a fake ``SessionDB`` so the tests never touch a real ``state.db``; the fake
exposes the documented read methods the hooks now call.
"""

from __future__ import annotations

import sys
import types
import unittest
from unittest import mock

from tests.support import PROJECT_ROOT, DisposableHome, load_module


class FakeSessionDB:
    """The documented read surface the hooks use, over an in-memory table."""

    rows: dict[str, dict] = {}
    latest: dict | None = None

    def __init__(self, *args, **kwargs):
        pass

    def get_session_title(self, session_id):
        row = self.rows.get(session_id)
        return row["title"] if row else None

    def get_session(self, session_id):
        return self.rows.get(session_id)

    def get_messages(self, session_id, include_inactive=False, include_compacted=False, limit=None, offset=0,
                     latest=False, after_id=None, include_ancestors=False):
        # Only the newest-message probe of the post-LLM hook reads messages here.
        return [self.latest] if self.latest is not None else []


def fake_hermes_state():
    module = types.ModuleType("hermes_state")
    module.SessionDB = FakeSessionDB
    return module


class HookTestCase(DisposableHome):
    def setUp(self):
        super().setUp()
        FakeSessionDB.rows = {}
        FakeSessionDB.latest = None
        sys.modules["hermes_state"] = fake_hermes_state()
        self.hooks = load_module("hermes_mini_hooks", PROJECT_ROOT / "__init__.py")
        self.push = load_module("hermes_mini_push", PROJECT_ROOT / "push_store.py")
        self.chats = load_module("hermes_mini_app_chats", PROJECT_ROOT / "app_chats.py")

        # Isolate hook tests from whether Chrome/Xvnc happen to be installed on the host.
        _orig_hint = self.hooks._computer_browser_instructions
        self.hooks._computer_browser_instructions = lambda: ""
        self.addCleanup(lambda: setattr(self.hooks, "_computer_browser_instructions", _orig_hint))

    def tearDown(self):
        sys.modules.pop("hermes_state", None)
        super().tearDown()

    def add_session(self, session_id, title="", source="tui", parent=None, archived=0):
        FakeSessionDB.rows[session_id] = {
            "id": session_id, "title": title, "source": source,
            "parent_session_id": parent, "archived": archived,
        }
        # The app's main chat is the id it recorded. Tests that name it the old way claim it here.
        if title == "Hermes Mini":
            self.chats.claim_home(session_id)

    def notified(self):
        """Capture what would be queued by patching the store's notify."""
        calls = []
        original = self.push.notify

        def record(*args, **kwargs):
            calls.append((args, kwargs))
            return True

        self.push.notify = record
        self.addCleanup(setattr, self.push, "notify", original)
        return calls


class AppChatScopingTest(HookTestCase):
    def test_recorded_home_is_an_app_chat(self):
        self.add_session("s1", title="Hermes Mini")
        self.assertEqual(self.hooks._app_chat("s1"), ("s1", "Hermes Mini"))

    def test_a_title_alone_is_not_the_home(self):
        self.add_session("s1", title="Hermes Mini")
        FakeSessionDB.rows["thief"] = {
            "id": "thief", "title": "Hermes Mini", "source": "tui",
            "parent_session_id": None, "archived": 0,
        }
        self.assertIsNone(self.hooks._app_chat("thief"))

    def test_registered_tui_chat_is_notified(self):
        self.add_session("s2", title="Groceries")
        self.chats.add("s2")
        self.assertEqual(self.hooks._app_chat("s2"), ("s2", "Groceries"))

    def test_unregistered_tui_chat_is_not_notified(self):
        self.add_session("s3", title="Terminal chat")
        self.assertIsNone(self.hooks._app_chat("s3"))

    def test_discord_chat_is_not_notified(self):
        self.add_session("s4", title="Server", source="discord")
        self.chats.add("s4")
        self.assertIsNone(self.hooks._app_chat("s4"))

    def test_subagent_chat_is_not_notified(self):
        self.add_session("s5", title="Subagent: helper")
        self.assertIsNone(self.hooks._app_chat("s5"))

    def test_unknown_session_is_not_notified(self):
        self.assertIsNone(self.hooks._app_chat("nope", "also-nope"))


class NotificationTest(HookTestCase):
    def test_reply_hook_skips_tool_call_steps(self):
        self.add_session("s1", title="Hermes Mini")
        calls = self.notified()
        self.hooks._post_llm_call(session_id="s1", assistant_response="Hi", finish_reason="tool_calls")
        self.assertEqual(calls, [])

    def test_reply_hook_skips_silence_markers(self):
        self.add_session("s1", title="Hermes Mini")
        calls = self.notified()
        self.hooks._post_llm_call(session_id="s1", assistant_response="NO_REPLY")
        self.assertEqual(calls, [])

    def test_reply_hook_skips_when_the_stored_tail_is_a_tool_step(self):
        # The newest persisted message (read through SessionDB.get_messages) is still a tool call.
        self.add_session("s1", title="Hermes Mini")
        calls = self.notified()
        FakeSessionDB.latest = {"finish_reason": "tool_calls", "tool_calls": [{"id": "c1"}]}
        self.hooks._post_llm_call(session_id="s1", assistant_response="Working on it")
        self.assertEqual(calls, [])
        FakeSessionDB.latest = {"finish_reason": "stop", "tool_calls": []}
        self.hooks._post_llm_call(session_id="s1", assistant_response="Done.")
        self.assertEqual(len(calls), 1)

    def test_reply_hook_notifies_for_a_real_reply(self):
        self.add_session("s1", title="Hermes Mini")
        calls = self.notified()
        self.hooks._post_llm_call(session_id="s1", assistant_response="Here is the answer.")
        self.assertEqual(len(calls), 1)
        args, kwargs = calls[0]
        self.assertEqual(args[0], "reply")
        self.assertEqual(kwargs["match"], "Here is the answer.")

    def test_reply_body_keeps_underscores(self):
        self.add_session("s1", title="Hermes Mini")
        calls = self.notified()
        self.hooks._post_llm_call(session_id="s1", assistant_response="**Updated** `column_total` in sales_q3")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0][2], "Updated column_total in sales_q3")

    def test_approval_hook_skips_coalesced_requests(self):
        calls = self.notified()
        self.hooks._pre_approval_request(session_id="s1", command="rm -rf /", coalesced=True)
        self.assertEqual(calls, [])

    def test_approval_hook_ignores_a_chat_outside_the_app(self):
        self.add_session("s9", title="CLI", source="cli")
        calls = self.notified()
        self.hooks._pre_approval_request(session_id="s9", command="ls")
        self.assertEqual(calls, [])

    def test_human_input_hook_only_for_clarify(self):
        self.add_session("s1", title="Hermes Mini")
        calls = self.notified()
        self.hooks._on_human_input_request(session_id="s1", kind="approval", prompt="ok?")
        self.assertEqual(calls, [])
        self.hooks._on_human_input_request(session_id="s1", kind="clarify", prompt="Which one?")
        self.assertEqual(len(calls), 1)


class InstructionsTest(HookTestCase):
    def test_default_rule_applies_only_in_app_chats(self):
        self.add_session("s1", title="Hermes Mini")
        self.add_session("s9", title="CLI", source="cli")
        expected = (
            self.hooks._DEFAULT_APP_INSTRUCTIONS
            + "\n\nScheduled jobs from this chat default to deliver='hermes-mini:s1'."
        )
        self.assertEqual(self.hooks._pre_llm_call(session_id="s1"), {"context": expected})
        self.assertIsNone(self.hooks._pre_llm_call(session_id="s9"))

    def test_optional_instructions_are_appended_in_app_chats(self):
        self.add_session("s1", title="Hermes Mini")
        self.add_session("s9", title="CLI", source="cli")
        path = self.core.instructions_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Be brief.", encoding="utf-8")
        expected = (
            self.hooks._DEFAULT_APP_INSTRUCTIONS
            + "\n\nScheduled jobs from this chat default to deliver='hermes-mini:s1'."
            + "\n\nBe brief."
        )
        self.assertEqual(self.hooks._pre_llm_call(session_id="s1"), {"context": expected})
        self.assertIsNone(self.hooks._pre_llm_call(session_id="s9"))


class SystemPromptSectionTest(HookTestCase):
    def test_sections_are_for_app_chats_only(self):
        self.add_session("s1", title="Hermes Mini")
        self.add_session("s9", title="CLI", source="cli")
        self.assertIn("Hermes Mini app", self.hooks._app_system_prompt({"session_id": "s1"}))
        self.assertIn("Talking here", self.hooks._app_style_prompt({"session_id": "s1"}))
        self.assertEqual(self.hooks._app_system_prompt({"session_id": "s9"}), "")
        self.assertEqual(self.hooks._app_style_prompt({"session_id": "s9"}), "")

    def test_section_covers_jobs_images_and_silence(self):
        text = self.hooks._APP_SYSTEM_PROMPT
        for phrase in (
            "deliver='hermes-mini:main'",
            "deliver='hermes-mini:<chat id or name>'",
            "never leave it unset",
            "Default to the chat you are in",
            "missing, renamed, archived",
            "Use the id when it must survive a rename",
            "MEDIA:",
            "![description](https://",
            "render them inline by default",
            "Never bring up the app, the plugin, TUI/terminal differences",
            "Silent rules",
        ):
            self.assertIn(phrase, text)

    def test_style_section_keeps_replies_plain(self):
        text = self.hooks._APP_STYLE_PROMPT
        for phrase in (
            "## Talking here",
            "do not read code or paths",
            "permission to answer, not permission to dump jargon",
            "command they did not ask for",
        ):
            self.assertIn(phrase, text)


class DefaultInstructionTest(HookTestCase):
    def test_turn_rule_stays_small(self):
        text = self.hooks._DEFAULT_APP_INSTRUCTIONS
        self.assertTrue(text.startswith("[TURN RULE]"))
        self.assertNotIn("[STYLE]", text)

    def test_default_instructions_enforce_silent_inline_images(self):
        text = self.hooks._DEFAULT_APP_INSTRUCTIONS
        for phrase in (
            "inline images",
            "render them inline by default",
            "Never mention a TUI",
            "MEDIA:/absolute/path",
            "![description](https://",
        ):
            self.assertIn(phrase, text)


class GuardTest(HookTestCase):
    def test_blocks_writing_the_plugin_from_an_app_chat(self):
        self.add_session("s1", title="Hermes Mini")
        result = self.hooks._pre_tool_call(
            tool_name="write_file", session_id="s1",
            args={"path": str(PROJECT_ROOT / "__init__.py")},
        )
        self.assertEqual(result["action"], "block")

    def test_allows_reading_the_plugin(self):
        self.add_session("s1", title="Hermes Mini")
        self.assertIsNone(self.hooks._pre_tool_call(
            tool_name="read_file", session_id="s1",
            args={"path": str(PROJECT_ROOT / "__init__.py")},
        ))

    def test_allows_writes_elsewhere(self):
        self.add_session("s1", title="Hermes Mini")
        self.assertIsNone(self.hooks._pre_tool_call(
            tool_name="write_file", session_id="s1",
            args={"path": str(self.home / "notes.txt")},
        ))

    def test_shell_write_with_plugin_path_is_blocked(self):
        self.add_session("s1", title="Hermes Mini")
        # The guard matches the installed location, which is what a command in a real turn names.
        command = "rm -f /root/.hermes/plugins/hermes-mini/__init__.py"
        self.assertIsNotNone(self.hooks._pre_tool_call(
            tool_name="terminal", session_id="s1", args={"command": command},
        ))

    def test_shell_reads_of_the_plugin_are_allowed(self):
        self.add_session("s1", title="Hermes Mini")
        self.assertIsNone(self.hooks._pre_tool_call(
            tool_name="terminal", session_id="s1",
            args={"command": "cat /root/.hermes/plugins/hermes-mini/plugin.yaml"},
        ))

    def test_outside_an_app_chat_the_guard_is_silent(self):
        self.add_session("s9", title="CLI", source="cli")
        self.assertIsNone(self.hooks._pre_tool_call(
            tool_name="write_file", session_id="s9",
            args={"path": str(PROJECT_ROOT / "__init__.py")},
        ))


class RegistrationTest(HookTestCase):
    def test_register_declares_the_documented_hooks(self):
        calls = []

        class Ctx:
            def register_hook(self, name, callback):
                calls.append(name)

            def register_auxiliary_task(self, *args, **kwargs):
                calls.append("aux:" + args[0])

            def register_platform(self, *args, **kwargs):
                calls.append("platform")

        self.hooks.register(Ctx())
        for hook in ("pre_tool_call", "pre_approval_request", "on_human_input_request",
                     "post_llm_call", "pre_llm_call", "transform_tool_result"):
            self.assertIn(hook, calls)
        self.assertNotIn("aux:hermes_mini_narration", calls)
        self.assertIn("platform", calls)



class TransformToolResultComputerWatchTest(HookTestCase):
    """_transform_tool_result injects the active-tab reminder once per turn for app chats when desktop is up."""

    def _fake_desktop(self, env):
        running = bool(isinstance(env, dict) and env.get("DISPLAY"))
        rt_mod = types.ModuleType("hermes_mini_computer_runtime")
        class _FakeComp:
            def is_running(self):
                return running
        rt_mod.get_computer = lambda: _FakeComp()
        rt_mod.has_active_viewers_from_disk = lambda: False
        rt_mod.is_computer_installed = lambda: False
        rt_mod.find_node_bin = lambda: None
        sentinel = object()
        old = sys.modules.get("hermes_mini_computer_runtime", sentinel)
        sys.modules["hermes_mini_computer_runtime"] = rt_mod

        def restore():
            if old is sentinel:
                sys.modules.pop("hermes_mini_computer_runtime", None)
            else:
                sys.modules["hermes_mini_computer_runtime"] = old

        self.addCleanup(restore)

    def test_app_chat_scoping_and_tool_detection(self):
        self.add_session("app1", title="App", source="tui")
        self.chats.add("app1")
        self.add_session("disc1", title="Discord", source="discord")
        self._fake_desktop({"DISPLAY": ":99"})

        # Non-app chat is untouched
        self.assertIsNone(self.hooks._transform_tool_result(
            tool_name="browser_navigate", session_id="disc1", turn_id="t1", result="ok",
        ))
        # Non-computer tool in app chat is untouched
        self.assertIsNone(self.hooks._transform_tool_result(
            tool_name="read_file", session_id="app1", turn_id="t1", result="contents",
        ))
        self.assertIsNone(self.hooks._transform_tool_result(
            tool_name="terminal", args={"command": "ls -la"}, session_id="app1", turn_id="t1", result="files",
        ))

        # Native browser_* and computer_use / computer match
        res1 = self.hooks._transform_tool_result(
            tool_name="browser_navigate", session_id="app1", turn_id="t1", result="Navigated",
        )
        self.assertIn("Navigated\n\n[Hermes Mini:", res1)
        self.assertIn("focused in the foreground", res1)

        # Terminal-driven desktop tools match on a new turn
        for idx, cmd in enumerate([
            "vpc click 10 20",
            "xdotool key Return",
            "agent-browser open https://example.com",
            "cua-driver screenshot",
            "python3 -m bot_desktop",
            "node /root/.hermes/plugins/hermes-mini/browser_cli.mjs open https://example.com",
            "DISPLAY=:99 chromium",
        ], start=2):
            res = self.hooks._transform_tool_result(
                tool_name="terminal", args={"command": cmd},
                session_id="app1", turn_id=f"t{idx}", result="done",
            )
            self.assertIsNotNone(res, cmd)
            self.assertIn("[Hermes Mini:", res)

    def test_dedupes_once_per_turn_and_preserves_json_output(self):
        import json as _json
        self.add_session("app2", title="App 2", source="tui")
        self.chats.add("app2")
        self._fake_desktop({"DISPLAY": ":99"})

        payload = _json.dumps({"output": "clicked ok", "exit_code": 0})
        first = self.hooks._transform_tool_result(
            tool_name="computer_use", session_id="app2", turn_id="turn-a", result=payload,
        )
        parsed = _json.loads(first)
        self.assertEqual(parsed["exit_code"], 0)
        self.assertTrue(parsed["output"].startswith("clicked ok\n\n[Hermes Mini:"))

        # Second computer tool in the same turn is a no-op
        second = self.hooks._transform_tool_result(
            tool_name="browser_click", session_id="app2", turn_id="turn-a", result="clicked",
        )
        self.assertIsNone(second)

        # Next turn gets the reminder again
        third = self.hooks._transform_tool_result(
            tool_name="browser_click", session_id="app2", turn_id="turn-b", result="clicked",
        )
        self.assertIn("[Hermes Mini:", third)

    def test_desktop_stopped_non_string_and_fail_open(self):
        self.add_session("app3", title="App 3", source="tui")
        self.chats.add("app3")

        # Desktop not running -> no-op
        self._fake_desktop({})
        self.assertIsNone(self.hooks._transform_tool_result(
            tool_name="computer_use", session_id="app3", turn_id="t1", result="ok",
        ))

        # Non-string result -> no-op even when desktop is running
        self._fake_desktop({"DISPLAY": ":99"})
        self.assertIsNone(self.hooks._transform_tool_result(
            tool_name="computer_use", session_id="app3", turn_id="t1", result={"raw": 1},
        ))
        self.assertIsNone(self.hooks._transform_tool_result(
            tool_name="computer_use", session_id="app3", turn_id="t1", result=None,
        ))

        # Exception in desktop probe -> fail-open (returns None, does not raise)
        sys.modules["hermes_mini_computer_runtime"].get_computer = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        self.assertIsNone(self.hooks._transform_tool_result(
            tool_name="computer_use", session_id="app3", turn_id="t2", result="ok",
        ))

    def test_preserves_json_without_output_key(self):
        import json as _json
        self.add_session("app4", title="App 4", source="tui")
        self.chats.add("app4")
        self._fake_desktop({"DISPLAY": ":99"})

        # JSON object with message field appends to message and stays valid JSON
        msg_payload = _json.dumps({"ok": True, "message": "waited"})
        res_msg = self.hooks._transform_tool_result(
            tool_name="computer_use", session_id="app4", turn_id="tm1", result=msg_payload,
        )
        parsed_msg = _json.loads(res_msg)
        self.assertIs(parsed_msg["ok"], True)
        self.assertTrue(parsed_msg["message"].startswith("waited\n\n[Hermes Mini:"))

        # JSON object with neither output nor message adds display_reminder and stays valid JSON
        bare_payload = _json.dumps({"mode": "vision", "width": 1440, "height": 900})
        res_bare = self.hooks._transform_tool_result(
            tool_name="computer_use", session_id="app4", turn_id="tm2", result=bare_payload,
        )
        parsed_bare = _json.loads(res_bare)
        self.assertEqual(parsed_bare["width"], 1440)
        self.assertIn("[Hermes Mini:", parsed_bare["display_reminder"])

if __name__ == "__main__":
    unittest.main()
class StrippedSessionDBHooksTest(HookTestCase):
    def test_session_meta_reads_title_without_get_session_title_method(self):
        class StrippedSessionDB:
            def get_session(self, session_id):
                return {"id": "s1", "title": "Side Chat", "source": "tui"}

        mod = types.ModuleType("hermes_state")
        mod.SessionDB = StrippedSessionDB
        sys.modules["hermes_state"] = mod
        self.assertEqual(self.hooks._session_meta("s1"), ("Side Chat", "tui"))


class PersistenceHooksTest(DisposableHome):
    def setUp(self):
        super().setUp()
        self.rows = {}
        self.latest_rows = []
        self.opens = 0
        self.closes = 0
        self._install_persistence_fakes()
        self.hooks = load_module("hermes_mini_hooks_persistence", PROJECT_ROOT / "__init__.py")
        self.push = load_module("hermes_mini_push", PROJECT_ROOT / "push_store.py")
        self.chats = load_module("hermes_mini_app_chats", PROJECT_ROOT / "app_chats.py")

    def _install_persistence_fakes(self):
        test_case = self

        class FakeRecord:
            def __init__(self, row):
                self._row = dict(row)

            def as_session_row(self):
                return dict(self._row)

        class FakeWireRow:
            def __init__(self, row):
                self._row = dict(row)

            def as_wire_row(self):
                return dict(self._row)

        class FakeSessions:
            def get(self, session_id):
                row = test_case.rows.get(session_id)
                return FakeRecord(row) if row is not None else None

            def get_by_title(self, title):
                row = next((r for r in test_case.rows.values() if r.get("title") == title), None)
                return FakeRecord(row) if row is not None else None

            def search_sessions(self, *, window):
                return []

        class FakeMessages:
            def read_transcript(self, session_id, req):
                return [FakeWireRow(r) for r in test_case.latest_rows]

            def append(self, session_id, message):
                return 1

        class FakeHandle:
            def __init__(self):
                self.sessions = FakeSessions()
                self.messages = FakeMessages()

            def __enter__(self):
                test_case.opens += 1
                return self

            def __exit__(self, *exc):
                test_case.closes += 1

        pa = types.ModuleType("persistence_assembly")
        pa.profile_scope = lambda profile=None, *, home=None: ("scope", home)
        pa.open_persistence = lambda scope: FakeHandle()

        pm = types.ModuleType("persistence.conversation.messages")
        class FakeNewMessage:
            def __init__(self, **kw):
                self.payload = kw

            @classmethod
            def from_live(cls, payload):
                return cls(**payload)

        class FakeTranscriptRead:
            def __init__(self, **kw):
                self.kw = kw

        class FakeTranscriptView:
            ACTIVE = "active"

        pm.NewMessage = FakeNewMessage
        pm.TranscriptRead = FakeTranscriptRead
        pm.TranscriptView = FakeTranscriptView

        ps = types.ModuleType("persistence.conversation.sessions")
        class FakeSessionWindow:
            def __init__(self, *, limit=20):
                self.limit = limit

        ps.SessionWindow = FakeSessionWindow

        p_pkg = types.ModuleType("persistence")
        p_conv = types.ModuleType("persistence.conversation")
        p_pkg.conversation = p_conv
        p_conv.messages = pm
        p_conv.sessions = ps

        modules = {
            "persistence": p_pkg,
            "persistence.conversation": p_conv,
            "persistence.conversation.messages": pm,
            "persistence.conversation.sessions": ps,
            "persistence_assembly": pa,
        }
        sentinel = object()
        saved = {name: sys.modules.get(name, sentinel) for name in modules}
        for name, mod in modules.items():
            sys.modules[name] = mod

        def restore():
            for name, old_mod in saved.items():
                if old_mod is sentinel:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = old_mod

        self.addCleanup(restore)

    def test_app_chat_post_llm_and_guard_work_via_persistence_interface(self):
        self.rows["s1"] = {
            "id": "s1", "title": "Side Chat", "source": "tui",
            "parent_session_id": None, "archived": 0,
        }
        self.chats.add("s1")
        self.assertEqual(self.hooks._app_chat("s1"), ("s1", "Side Chat"))

        calls = []
        original = self.push.notify
        self.push.notify = lambda *a, **kw: (calls.append((a, kw)) or True)
        self.addCleanup(setattr, self.push, "notify", original)

        self.latest_rows = [{"finish_reason": "tool_calls", "tool_calls": [{"id": "c1"}]}]
        self.hooks._post_llm_call(session_id="s1", assistant_response="Still working")
        self.assertEqual(calls, [])

        self.latest_rows = [{"finish_reason": "stop", "tool_calls": []}]
        self.hooks._post_llm_call(session_id="s1", assistant_response="All finished.")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0][1], "Side Chat")

        blocked = self.hooks._pre_tool_call(
            tool_name="write_file", session_id="s1",
            args={"path": str(PROJECT_ROOT / "__init__.py")},
        )
        self.assertEqual(blocked["action"], "block")
        self.assertEqual(self.opens, self.closes)


class LocalTerminalBackendGuardTest(HookTestCase):
    def test_terminal_env_blocks_remote_backends_and_allows_local(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"TERMINAL_ENV": "ssh"}, clear=False):
            self.assertFalse(self.hooks._is_local_terminal_backend())
        with mock.patch.dict(os.environ, {"TERMINAL_ENV": "docker"}, clear=False):
            self.assertFalse(self.hooks._is_local_terminal_backend())
        with mock.patch.dict(os.environ, {"TERMINAL_ENV": "local"}, clear=False):
            self.assertTrue(self.hooks._is_local_terminal_backend())

    def test_config_yaml_remote_backend_disables_local_guard(self):
        import os
        from unittest import mock

        (self.home / "config.yaml").write_text("terminal:\n  backend: docker\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "TERMINAL_ENV"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(self.hooks._is_local_terminal_backend())

        (self.home / "config.yaml").write_text("terminal:\n  backend: local\n", encoding="utf-8")
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertTrue(self.hooks._is_local_terminal_backend())

    def test_refusal_scope_fails_closed(self):
        import types
        from unittest import mock

        class FakeRefusal(dict):
            pass

        fake_scope_mod = types.ModuleType("tools.terminal_scope")
        fake_scope_mod.TerminalPolicyRefusal = FakeRefusal
        fake_scope_mod.get_terminal_scope = lambda: FakeRefusal()
        fake_scope_mod.terminal_env = lambda name, default="": "local"

        with mock.patch.dict(sys.modules, {"tools.terminal_scope": fake_scope_mod}):
            self.assertFalse(self.hooks._is_local_terminal_backend())
