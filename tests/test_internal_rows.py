"""Internal gateway text never shows as the person's own message (mirrors Hermes's session_history.py)."""

from __future__ import annotations

import shutil
import subprocess
import unittest

from tests.support import DASHBOARD


class InternalRowsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        cls.entries = cls.app.split("function chatEntries(", 1)[1].split("\nfunction ", 1)[0]

    def test_system_marker_user_rows_are_skipped(self):
        self.assertIn('startsWith("[System:")', self.entries)
        self.assertIn("LEADING_SYSTEM_NOTICE", self.entries)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_model_switch_markers_are_hidden_but_other_chat_rows_stay(self):
        script = (
            "const expandMerged = (rows) => rows; const displayMetadata = () => null;\n"
            "const NOTICE_KINDS = new Set(), HIDDEN_NOTICE_KINDS = new Set();\n"
            "const messageText = (row) => row.content, failureText = (text) => text;\n"
            'const displayText = (text) => text, isSilenceMarker = () => false;\n'
            "const LEGACY_HEARTBEAT = /^never matches/, describeSkillInvocation = () => null;\n"
            "const ATTACHED_CONTEXT_TAIL = /^$/, CONTEXT_WARNINGS_TAIL = /^$/, DISCORD_TRIGGERING_NOTE = /^$/;\n"
            "const FILE_REF = /(?!)/g, OTHER_REF = /(?!)/g, STEER_WRAP = /(?!)/g;\n"
            f"function chatEntries({self.entries}\n"
            "const marker = '[System: The active model for this chat has changed to claude-opus-5-5[1m] via provider example.]';\n"
            "const rows = [\n"
            "  {role: 'user', content: marker, display_kind: 'model_switch'},\n"
            "  {role: 'user', content: marker},\n"
            "  {role: 'user', content: marker + '\\n\\n66 Groceries cash go', display_kind: 'hidden'},\n"
            "  {role: 'user', content: marker + '\\n\\nTry again.'},\n"
            "  {role: 'assistant', content: 'Switched to the next topic.'},\n"
            "  {role: 'user', content: 'Turn failed', display_kind: 'failed_turn'},\n"
            "];\n"
            "process.stdout.write(JSON.stringify(chatEntries(rows, {notices: true}).map(row => row.text)));"
        )
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, '["66 Groceries cash go","Try again.","Switched to the next topic.","Turn failed"]')

    def test_discord_triggering_note_is_stripped_from_user_text(self):
        self.assertIn('.replace(DISCORD_TRIGGERING_NOTE, "$1")', self.entries)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_discord_note_regex_matches_the_hermes_text(self):
        line = next(l for l in self.app.splitlines() if l.lstrip().startswith("/(^|\\n)\\[Triggering message id"))
        regex = line.strip().rstrip(";")
        script = (
            f"const re = {regex};\n"
            "const t = 'hi\\n[Triggering message id: `123` — use as `message_id` for reply/react/pin via the discord "
            "tools.]\\n\\nthere';\n"
            "process.stdout.write(JSON.stringify(t.replace(re, '$1')));"
        )
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, '"hi\\nthere"')




class InternalUserNoticeFilterTest(unittest.TestCase):
    @unittest.skipUnless(__import__('importlib.util').util.find_spec('fastapi') is not None, 'FastAPI not installed')
    def test_plugin_api_hides_internal_notices_and_keeps_skills(self):
        import importlib.util
        from pathlib import Path
        spec = importlib.util.spec_from_file_location("test_hm_plugin_api_notices", Path(__file__).resolve().parent.parent / "dashboard/plugin_api.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        hidden_samples = [
            "[System: The active model for this chat has changed to X]",
            "[IMPORTANT: Background process proc_abc matched watch pattern \"Listening\".\nCommand: Xvnc :99]",
            "[IMPORTANT: Background process proc_abc exited (exit code 0).]",
            "[IMPORTANT: 2 background processes completed for this session.]",
            "[IMPORTANT: 3 background subagent delegations finished.]",
            "[IMPORTANT: MCP servers have been reloaded. Tool list updated.]",
            "[Background process proc_abc heartbeat #1 — still running]",
            "[Background process proc_abc finished with code 0]",
            "[Your active task list was preserved across context compression]",
            "[CONTEXT summary follows]",
            "[PRIOR CONTEXT from earlier turns]",
        ]
        for sample in hidden_samples:
            self.assertEqual(mod._search_user_text(sample), "", sample)
            self.assertTrue(mod._is_hidden_notice_part(None, sample), sample)

        # Skill invocation wrapper MUST NOT be hidden
        skill_msg = (
            "[IMPORTANT: The user has invoked the \"demo\" skill. The full skill content is loaded below.]\n"
            "The user has provided the following instruction alongside the skill invocation: hello world"
        )
        self.assertIn("hello world", mod._search_user_text(skill_msg))
        self.assertFalse(mod._is_hidden_notice_part(None, skill_msg))

        # Regular user message MUST NOT be hidden
        self.assertEqual(mod._search_user_text("Hello there!"), "Hello there!")


if __name__ == "__main__":
    unittest.main()
