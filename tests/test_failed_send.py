"""A failed send leaves no bubble that looks sent, and a failed first send in a draft remains retryable."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest

from tests.support import DASHBOARD


class FailedSendTest(unittest.TestCase):
    def test_a_failed_send_removes_its_bubble_in_every_chat(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        send = app.split("\nasync function send() {", 1)[1].split("\nasync function ", 1)[0]
        failure = send.split("} catch (error) {\n    // Nothing was submitted", 1)[1].split("} finally {", 1)[0]
        self.assertIn("els.input.value = saved.text;", failure)
        removal = failure.index("userRow?.remove();")
        # Not only for the first message of a new chat: the removal is outside the viewedUnsent branch.
        self.assertNotIn("if (state.viewedUnsent) {", failure[:removal])

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_failed_first_send_promotes_draft_and_reuses_live_session_on_retry_or_archives_on_leave(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        open_fresh = app[app.index("async function openFreshChat() {"):app.index("\n// A New chat has no server id now")]
        cleanup_fn = app[app.index("let unsentCreatedSid = null;"):app.index("\nfunction openDraft(")]
        send_fn = app[app.index("async function send() {"):app.index("\nconst LOST_SESSION_TEXT =")]

        script = f"""
import assert from "node:assert/strict";

const rpcCalls = [];
const apiCalls = [];
let submitShouldFail = true;
let draftEpoch = 1;
const state = {{
  resettingMain: false,
  composerLocked: false,
  readOnly: false,
  streaming: false,
  sending: false,
  editing: false,
  ready: true,
  viewedUnsent: true,
  viewedId: null,
  storedId: null,
  liveSid: null,
  viewedTitle: "",
  homeId: null,
  viewedEmpty: true,
  attachments: [],
  pastes: [],
  mentions: [],
  narration: {{ request: "" }},
}};
const els = {{
  input: {{ value: "Hello first message" }},
  log: {{ lastElementChild: {{ removed: false, remove() {{ this.removed = true; }} }} }},
}};
const modelUi = {{
  async ensureDraftDefault() {{}},
  draftCreateParams() {{ return {{}}; }},
  async applyDraftModel() {{ return {{ model: "gpt" }}; }},
  resetDraft() {{}},
  setInfo() {{}},
}};
const activity = {{ setRequest() {{}} }};
const rpc = async (method, params) => {{
  rpcCalls.push({{ method, params }});
  if (method === "session.create") {{
    return {{ session_id: "live-1", stored_session_id: "stored-1", info: {{}} }};
  }}
  if (method === "prompt.submit") {{
    if (submitShouldFail) throw new Error("network blip");
    return {{ ok: true }};
  }}
  return {{}};
}};
const api = async (url, opts) => {{ apiCalls.push({{ url, opts }}); return {{}}; }};
const registerNewChat = async () => {{}};
const registerAppChat = async () => {{}};
const persistView = () => {{}};
const updateCaption = () => {{}};
const updateComposer = () => {{}};
const refreshDockedDrawer = () => {{}};
const showPersistentToast = () => {{}};
const errorText = (e) => e?.message || String(e);
const sysLine = () => {{}};
const openCards = () => [];
const closeOpenCards = () => {{}};
const expandPastes = (v) => v;
const expandMentions = (v) => v;
const draftSkills = () => [];
const clearComposer = () => {{ els.input.value = ""; }};
const addUserBubble = () => {{}};
const scheduleTurnPaint = () => {{}};
const ensureTurn = () => ({{}});
const scrollToBottom = () => {{}};
const autosize = () => {{}};
const renderTray = () => {{}};
const syncMentions = () => {{}};
const finishTurn = () => {{ state.streaming = false; }};
const steer = () => {{ throw new Error("unexpected steer"); }};
const stop = () => {{ throw new Error("unexpected stop"); }};
const submitEdit = () => {{ throw new Error("unexpected submitEdit"); }};
const setEmptyState = (v) => {{ state.viewedEmpty = v; }};
const isLostSession = () => false;
const reattachChat = async () => {{}};

{cleanup_fn}
{open_fresh}
{send_fn}

// 1. First attempt fails on prompt.submit after openFreshChat created live-1/stored-1.
await send();
assert.equal(rpcCalls.filter((c) => c.method === "session.create").length, 1);
assert.equal(state.liveSid, "live-1");
assert.equal(state.viewedId, "stored-1");
assert.equal(state.viewedUnsent, false);
assert.equal(els.input.value, "Hello first message");
assert.equal(state.sending, false);

// 2. Second attempt succeeds and reuses live-1 without calling session.create again.
submitShouldFail = false;
await send();
assert.equal(rpcCalls.filter((c) => c.method === "session.create").length, 1);
assert.equal(rpcCalls.filter((c) => c.method === "prompt.submit").length, 2);
assert.equal(unsentCreatedSid, null);

// 3. If a fresh chat fails and the user leaves without retrying, the empty orphan is archived.
state.streaming = false;
state.viewedUnsent = true;
state.viewedId = null;
state.storedId = null;
state.liveSid = null;
els.input.value = "Abandoned";
submitShouldFail = true;
await send();
assert.equal(unsentCreatedSid, "stored-1");
cleanupAbandonedUnsentChat(state.viewedId);
assert.ok(rpcCalls.some((c) => c.method === "session.archive" && c.params.session_id === "stored-1" && c.params.archived === true));
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == "__main__":
    unittest.main()
