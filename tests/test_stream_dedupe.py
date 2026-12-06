"""A streamed reply never doubles (re-sent chunks) and survives a reload mid-reply (inflight seeding)."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest

from tests.support import DASHBOARD


def _fn(app: str, name: str) -> str:
    body = app.split(f"\nfunction {name}(", 1)[1].split("\nfunction ", 1)[0]
    return f"function {name}(" + body.split("\n}\n", 1)[0] + "\n}\n"


class StreamDedupeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = (DASHBOARD / "app.js").read_text(encoding="utf-8")

    def case(self, name):
        return self.app.split(f'case "{name}": {{', 1)[1].split("\n    case ", 1)[0]

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_stream_chunk_behaviour(self):
        script = _fn(self.app, "streamChunk") + r"""
const out = [];
const s = { turnId: "t", segment: 0, applied: 0 };
const d = (segment, offset, text, turn_id = "t") => streamChunk(s, { text, segment, offset, turn_id });
out.push(d(0, 0, "Hello "));          // new text
out.push(d(0, 6, "world"));           // continues
out.push(d(0, 0, "Hello "));          // re-sent: dropped
out.push(d(0, 3, "lo wor"));          // inside what is applied: dropped
out.push(d(0, 8, "rld!!"));           // overlaps: only the tail
out.push(d(0, 20, "gap"));            // a gap: kept
out.push(d(1, 0, "Next"));            // new segment without an interim: seal
out.push(d(0, 23, "late"));           // an old segment: dropped
out.push(streamChunk(s, { text: "plain" }));              // unstamped: appended
out.push(streamChunk(null, { text: "x", segment: 0, offset: 0 }));
const seeded = { turnId: null, segment: 0, applied: 0 };
out.push(streamChunk(seeded, { text: "more", segment: 2, offset: 40, turn_id: "u" }));  // adopt after a reload
out.push(seeded);
out.push(streamChunk(seeded, { text: "more", segment: 2, offset: 40, turn_id: "u" }));  // and dedupe from there
process.stdout.write(JSON.stringify(out));
"""
        got = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(got, [
            {"text": "Hello ", "seal": False},
            {"text": "world", "seal": False},
            {"text": "", "seal": False},
            {"text": "", "seal": False},
            {"text": "!!", "seal": False},
            {"text": "gap", "seal": False},
            {"text": "Next", "seal": True},
            {"text": "", "seal": False},
            {"text": "plain", "seal": False},
            {"text": "x", "seal": False},
            {"text": "more", "seal": False},
            {"turnId": "u", "segment": 2, "applied": 44},
            {"text": "", "seal": False},
        ])

    def test_delta_goes_through_stream_chunk(self):
        delta = self.case("message.delta")
        self.assertLess(delta.index("if (state.hiddenTurn) {"), delta.index("streamChunk(state.stream, payload)"))
        self.assertIn("if (chunk.seal) sealSegment();", delta)
        self.assertIn("turn.text += visibleChunk;", delta)
        self.assertNotIn("turn.text += payload.text;", delta)

    def test_start_and_interim_keep_the_cursor(self):
        start = self.case("message.start")
        self.assertIn("state.stream.turnId === payload.turn_id) break;", start)
        self.assertIn("state.stream = { turnId: payload.turn_id || null, segment: 0, applied: 0 };", start)
        interim = self.case("message.interim")
        self.assertIn("if (payload.segment < stream.segment) break;", interim)
        self.assertIn("stream.segment = payload.segment + 1;", interim)
        finish = self.app.split("function finishTurn(", 1)[1].split("\nfunction ", 1)[0]
        self.assertIn("state.stream = null;", finish)

    def test_a_reattach_seeds_the_running_reply(self):
        attach = self.app.split("function finishAttach(", 1)[1].split("\nfunction ", 1)[0]
        self.assertIn("if (running) seedInflight(inflight);", attach)
        self.assertEqual(self.app.count("resumed.inflight || null"), 2)  # home and other chats
        seed = _fn(self.app, "seedInflight")
        self.assertIn('inflight.display_kind === "hidden"', seed)
        self.assertIn("if (!text.startsWith(covered)) return;", seed)
        self.assertIn("turn.seeded = true;", seed)
        self.assertIn("state.turn.seeded", self.case("message.complete"))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_seed_inflight_adopts_turn_id_and_message_start_preserves_restored_tree(self):
        seed_fn = _fn(self.app, "seedInflight")
        chunk_fn = _fn(self.app, "streamChunk")
        start_case = self.case("message.start")
        script = seed_fn + "\n" + chunk_fn + "\n" + r"""
const assert = require('node:assert/strict');
const painted = [];
const state = { historyRows: [], hiddenTurn: false, stream: null, streaming: false };
const turnObj = { text: '', seeded: false };
const ensureTurn = () => turnObj;
const scheduleTurnPaint = (t) => painted.push(t.text);
const messageText = (r) => r.text || '';
const stripActivityDirectives = (t) => String(t || '');
const createDirectiveParser = () => ({ feed: (t) => ({ text: t, directives: [] }), flush: () => ({ text: '', directives: [] }) });

// 1. seedInflight adopts inflight.turn_id and streamChunk syncs offset cleanly on first stamped delta
seedInflight({ turn_id: 'turn-42', assistant: 'Part 1 ' });
assert.equal(state.stream.turnId, 'turn-42');
assert.equal(turnObj.text, 'Part 1 ');
assert.equal(turnObj.seeded, true);
assert.deepEqual(streamChunk(state.stream, { turn_id: 'turn-42', segment: 0, offset: 7, text: 'Part 2' }), { text: 'Part 2', seal: false });
assert.deepEqual(streamChunk(state.stream, { turn_id: 'turn-42', segment: 0, offset: 7, text: 'Part 2' }), { text: '', seal: false });

// 2. When seedInflight left turnId null (or restored tree is active), message.start adopts turn_id without abandoning tree
let startTurnCalls = 0;
let hasActive = true;
const activity = {
  startTurn: () => { startTurnCalls += 1; hasActive = false; },
  hasActiveTree: () => hasActive,
};
state.streaming = true;
state.stream = { turnId: null, segment: 0, applied: 0, seeded: true };
const runStart = new Function('payload', 'state', 'activity', `
  const modelUi = { setInfo() {} };
  const showRemoteUserMessage = () => {};
  const ensureTurn = () => ({});
  const scheduleTurnPaint = () => {};
  const updateComposer = () => {};
  switch ("message.start") {
    case "message.start": {
""" + start_case + r"""
  }
`);
runStart({ turn_id: 'turn-99' }, state, activity);
assert.equal(state.stream.turnId, 'turn-99');
assert.equal(startTurnCalls, 0);
assert.equal(hasActive, true);
"""
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)


    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_fresh_message_start_still_creates_its_activity_tree(self):
        start_case = self.case("message.start")
        script = r"""
const assert = require('node:assert/strict');
const started = [];
const activity = { startTurn: (id) => started.push(id), hasActiveTree: () => false };
const state = {
  streaming: true, stream: null, hiddenTurn: false, localStartAt: 0, sealedSegment: '',
  stoppedByUser: false, expectSteerAck: false,
  narration: { token: 0, events: [], thinking: '', dirty: false, calls: 0, inflight: false, timer: 0 },
};
const ensureTurn = () => ({ row: {} });
const scheduleTurnPaint = () => {};
const updateComposer = () => {};
const showRemoteUserMessage = () => {};
const createDirectiveParser = () => ({ feed: (t) => ({ text: t, directives: [] }), flush: () => ({ text: '', directives: [] }) });
const runStart = new Function('payload', 'state', 'activity', 'ensureTurn', 'scheduleTurnPaint', 'updateComposer', 'showRemoteUserMessage', 'createDirectiveParser', `
  switch ("message.start") {
    case "message.start": {
""" + start_case + r"""
  }
`);
runStart({ turn_id: 'turn-fresh', message: 'hi' }, state, activity, ensureTurn, scheduleTurnPaint, updateComposer, showRemoteUserMessage, createDirectiveParser);
assert.deepEqual(started, ['turn-fresh'], 'a fresh turn must still start its own activity tree');
assert.equal(state.stream.turnId, 'turn-fresh');
"""
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

if __name__ == "__main__":
    unittest.main()
