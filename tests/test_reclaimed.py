"""A chat whose live session Hermes closed reopens instead of spinning and failing every send."""

from __future__ import annotations

import shutil
import subprocess
import unittest

from tests.support import DASHBOARD


class ReclaimedSessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = (DASHBOARD / "app.js").read_text(encoding="utf-8")

    def test_session_reclaimed_for_this_chat_reattaches(self):
        body = self.app.split('case "session.reclaimed": {', 1)[1].split("\n    case ", 1)[0]
        self.assertIn("if (isThisChat(payload)) void reattachChat();", body)

    def test_reattach_drops_the_dead_id_stops_the_dots_and_resumes(self):
        fn = self.app.split("function reattachChat(", 1)[1].split("\nfunction ", 1)[0]
        self.assertIn("if (reattachRun) return reattachRun;", fn)
        self.assertIn("state.liveSid = null;", fn)
        self.assertIn("if (state.streaming) finishTurn();", fn)
        self.assertIn("await attachThread();", fn)
        self.assertIn("dropSocket(state.ws)", fn)  # a failed resume goes through the reconnect path

    def test_a_send_that_finds_no_session_says_so_and_reattaches(self):
        send = self.app.split("\nasync function send() {", 1)[1].split("\nasync function ", 1)[0]
        self.assertIn("const lost = isLostSession(error);", send)
        self.assertIn("LOST_SESSION_TEXT", send)
        self.assertIn("if (lost) void reattachChat();", send)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_replay_gap_preserves_live_turn_until_resume_and_reattaches(self):
        reattach_fn = "let reattachRun = null;\nfunction reattachChat(" + self.app.split("function reattachChat(", 1)[1].split("\nfunction ", 1)[0]
        replay_case = self.app.split('case "session.replay_gap": {', 1)[1].split("\n    default:", 1)[0]
        script = r"""
const assert = require('node:assert/strict');
(async () => {
  const events = [];
  const state = {
    liveSid: 'live-1',
    ready: true,
    streaming: true,
    readOnly: false,
    viewedUnsent: false,
    ws: { id: 1 },
    turn: { row: 'row-1' },
  };
  const updateComposer = () => events.push('updateComposer');
  const finishTurn = () => { events.push('finishTurn'); state.streaming = false; state.turn = null; };
  const loadHistory = async () => { events.push('loadHistory'); };
  const dropSocket = () => events.push('dropSocket');
  const scheduleReconnect = () => events.push('scheduleReconnect');
  const attachThread = async () => {
    events.push('attachThread:streaming=' + state.streaming + ':liveSid=' + state.liveSid);
    await loadHistory();
    events.push('finishAttach');
  };
""" + reattach_fn + r"""
  const onReplayGap = new Function('state', 'reattachChat', 'loadHistory', `
    switch ("session.replay_gap") {
      case "session.replay_gap": {
""" + replay_case + r"""
    }
  `);

  // 1. Live turn during replay_gap: reattaches via attachThread WITHOUT calling finishTurn first
  onReplayGap(state, reattachChat, loadHistory);
  await reattachRun;
  assert.deepEqual(events, ['attachThread:streaming=true:liveSid=live-1', 'loadHistory', 'finishAttach']);
  assert.equal(state.streaming, true);

  // 2. Read-only chat falls back to loadHistory directly
  events.length = 0;
  state.readOnly = true;
  state.streaming = false;
  onReplayGap(state, reattachChat, loadHistory);
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(events, ['loadHistory']);

  // 3. Standard session.reclaimed (preserveLive=false) still clears liveSid and calls finishTurn before attachThread
  events.length = 0;
  state.readOnly = false;
  state.streaming = true;
  await reattachChat();
  assert.equal(events[0], 'finishTurn');
  assert.equal(events[1], 'updateComposer');
  assert.equal(events[2], 'attachThread:streaming=false:liveSid=null');
})();
"""
        subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)


if __name__ == "__main__":
    unittest.main()
