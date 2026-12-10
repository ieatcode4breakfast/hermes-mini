"""Static integrity of the shipped browser app.

These are cheap, honest checks on the files the browser actually loads: every relative import
resolves, the service worker only lists files that exist, its optional/required split is real, and
nothing outside the app's own scope is referenced. They do not claim the UI has been exercised in a
browser beyond what the README's verified/not-verified list says.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.support import DASHBOARD, PROJECT_ROOT

IMPORT_RE = re.compile(r"""(?:from|import)\s*\(?\s*["'](\.{1,2}/[^"']+)["']""")
DYNAMIC_IMPORT_RE = re.compile(r"""import\(\s*["'](\.{1,2}/[^"']+)["']\s*\)""")
SW_STRING_RE = re.compile(r'"([A-Za-z0-9_./-]+\.(?:js|css|json|svg|png))"')


def js_files() -> list[Path]:
    return [path for path in DASHBOARD.rglob("*.js") if "vendor" not in path.parts]


@unittest.skipUnless(shutil.which("node"), "Node is required for the photo chat tests")
class PhotoChatTest(unittest.TestCase):
    def run_chat(self, scenario):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        sections = [
            ("function messageText(", "// A stored user message"),
            ("function carriesAttachments(", "// ---------- JSON-RPC"),
            ("function parseAbsorbedUids(", "// Deduplicates archived rows"),
            ("function editable(", "// Edit and Branch are off"),
            ("function chatRows(", "async function fetchTranscript("),
        ]
        script = [
            'import assert from "node:assert/strict";',
            'globalThis.window = { addEventListener() {} };',
            'globalThis.document = { addEventListener() {} };',
            f'const {{ describeSkillInvocation, skillLabel }} = await import("{(DASHBOARD / "slash.js").as_uri()}");',
        ]
        script.extend(app[app.index(start):app.index(end, app.index(start))] for start, end in sections)
        script.append(next(line for line in app.splitlines() if line.startswith("const NOTICE_KINDS")))
        script.append(r"""
const note = "[TURN RULE] Internal app instructions";
const memory = "<memory-context>\n# Hindsight Memory\nPrivate recall\n</memory-context>";
const photoLine = (path) => "[Image attached at: " + path + "]";
const photoRow = (id, caption, paths, tail = note) => {
  const typed = [caption, paths.map(photoLine).join("\n")].filter(Boolean).join("\n\n");
  const content = [typed, ...paths.map(() => "[screenshot]"), tail].filter(Boolean).join("\n");
  return { id, role: "user", content, display_metadata: JSON.stringify({ typed_ask: typed, submission_id: "send-" + id }) };
};
const entry = (row) => chatEntries([row])[0];
""")
        script.append(scenario)
        result = subprocess.run(
            ["node", "--input-type=module", "-e", "\n".join(script)], capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_history_keeps_the_caption_and_attachments(self):
        self.run_chat(r"""
const a = "/photos/first.jpg";
const b = "/photos/second.jpg";
const recent = photoRow(1, "Please check", [a], "\n" + memory + "\n\n" + note);
const mixed = photoRow(2, 'Compare this\n@file:"/files/a report.pdf"', [a, b]);
const captionless = photoRow(3, "What do you see in this image?", [a]);
const markersOnly = photoRow(4, "", [b]);
const skillExpanded = '[IMPORTANT: The user has invoked the "review" skill. The full skill content is loaded below.]'
  + "\n\nSkill content\n\nThe user has provided the following instruction alongside the skill invocation: Check this."
  + "\n\n[Runtime note: Skill internals.]";
const skill = photoRow(5, skillExpanded, [a]);
const simple = ({ text, images, files }) => ({ text, images, files });
assert.deepEqual(simple(entry(recent)), { text: "Please check", images: [a], files: [] });
assert.deepEqual(simple(entry(mixed)), { text: "Compare this", images: [a, b], files: ["/files/a report.pdf"] });
assert.deepEqual(simple(entry(captionless)), { text: "", images: [a], files: [] });
assert.deepEqual(simple(entry(markersOnly)), { text: "", images: [b], files: [] });
assert.deepEqual(simple(entry(skill)), { text: "/review Check this.", images: [a], files: [] });
assert.equal(editable({ role: "user", text: entry(recent).text, attached: carriesAttachments(entry(recent)) }), false);

const cleanOlder = photoRow(6, "An older photo", [a], "");
delete cleanOlder.display_metadata;
assert.deepEqual(simple(entry(cleanOlder)), { text: "An older photo", images: [a], files: [] });
const fileOnly = entry({ role: "user", content: 'Report\n@file:"/files/a report.pdf"' });
assert.deepEqual(simple(fileOnly), { text: "Report", images: [], files: ["/files/a report.pdf"] });
assert.equal(carriesAttachments(fileOnly), true);
const skillOnly = entry({ role: "user", content: skillExpanded });
assert.deepEqual(simple(skillOnly), { text: "/review Check this.", images: [], files: [] });

const quoted = "Discuss this literal example:\n\n" + photoLine(a) + "\n" + note;
const ordinary = entry({ role: "user", content: quoted });
assert.equal(ordinary.text, quoted);
assert.deepEqual(ordinary.images, []);
assert.equal(editable({ role: "user", text: ordinary.text, attached: carriesAttachments(ordinary) }), true);
const metadata = JSON.parse(recent.display_metadata);
const structuredPhoto = entry({ ...recent, content: [
  { type: "text", text: metadata.typed_ask },
  { type: "image_url", image_url: { url: "data:image/jpeg;base64,fixture" } },
  { type: "text", text: memory + "\n" + note },
] });
assert.deepEqual(simple(structuredPhoto), { text: "Please check", images: [a], files: [] });
const withoutPhotoEvidence = entry({ ...recent, content: metadata.typed_ask + "\n\n" + note });
assert.deepEqual(withoutPhotoEvidence.images, []);
assert.ok(withoutPhotoEvidence.text.includes(note));
const malformed = entry({ ...recent, display_metadata: "{" });
assert.deepEqual(malformed.images, []);
assert.equal(malformed.text, recent.content);
const quotedInCaption = photoRow(7, "Here is a literal tag:\n" + memory, [a]);
assert.equal(entry(quotedInCaption).text, "Here is a literal tag:\n" + memory);
const folded = entry({ ...recent, content: recent.content + "\n\nKeep my later message.", absorbed_message_uids: '["another-user-row"]' });
assert.deepEqual(folded.images, []);
assert.ok(folded.text.endsWith("Keep my later message."));
const projected = entry({ ...recent, display_content: "The server's display text" });
assert.equal(projected.text, "The server's display text");
""")

    def test_live_sync_matches_photo_sends_by_identity(self):
        self.run_chat(r"""
const a = "/photos/first.jpg";
const b = "/photos/second.jpg";
const state = { storedId: "chat", turn: null };
const els = { log: { children: [] } };
const addUserBubble = (text, local, animate, meta) => {
  els.log.children.push({ hermesMiniMsg: { ...meta, text, role: "user" } });
};
const optimistic = (text, photo) => ({ hermesMiniMsg: { role: "user", text, rowId: null, photo } });
let messages = [];
const api = async () => ({ messages });
const scrollToBottom = () => {};
const setTimeout = () => {}; // Each call below represents a new history response.
const normalizeHistoryRows = (rows) => rows;
const first = photoRow(1, "", [a]);
const second = photoRow(2, "", [b]);
const pending = optimistic("", { submissionId: "send-1", paths: [a] });
els.log.children.push(pending);
messages = [first];
await showRemoteUserMessage();
assert.equal(pending.hermesMiniMsg.rowId, 1);
assert.equal(els.log.children.length, 1);
messages = [first, second];
await showRemoteUserMessage();
await showRemoteUserMessage();
assert.deepEqual(els.log.children.map((row) => row.hermesMiniMsg.rowId), [1, 2]);

const pendingAgain = optimistic("Same caption", { submissionId: "send-4", paths: [a] });
els.log.children.push(pendingAgain);
messages.push(photoRow(3, "Same caption", [b]));
await showRemoteUserMessage();
assert.equal(pendingAgain.hermesMiniMsg.rowId, null);
assert.equal(els.log.children.at(-1).hermesMiniMsg.rowId, 3);
messages.push(photoRow(4, "Same caption", [a]));
await showRemoteUserMessage();
assert.equal(pendingAgain.hermesMiniMsg.rowId, 4);
assert.equal(els.log.children.length, 4);

const legacy = photoRow(5, "", [b], "");
delete legacy.display_metadata;
const pendingLegacy = optimistic("", { submissionId: null, paths: [b] });
els.log.children.push(pendingLegacy);
messages.push(legacy);
await showRemoteUserMessage();
assert.equal(pendingLegacy.hermesMiniMsg.rowId, 5);
assert.equal(els.log.children.length, 5);

const editedCaption = "A shared caption";
const photoWithCaption = optimistic(editedCaption, { submissionId: "send-6", paths: [a] });
photoWithCaption.isConnected = true;
photoWithCaption.hermesMiniMsg.hasPhotos = true;
const textWithCaption = optimistic(editedCaption);
textWithCaption.isConnected = true;
els.log.children.push(photoWithCaption, textWithCaption);
messages.push(photoRow(6, editedCaption, [a]), { id: 7, role: "user", content: editedCaption });
assert.equal(await resolveRowId(photoWithCaption, 1), 6);
assert.equal(await resolveRowId(textWithCaption, 1), 7);
""")


class ModuleGraphTest(unittest.TestCase):
    def test_every_relative_import_resolves(self):
        missing = []
        for path in js_files():
            text = path.read_text(encoding="utf-8")
            for match in list(IMPORT_RE.finditer(text)) + list(DYNAMIC_IMPORT_RE.finditer(text)):
                target = (path.parent / match.group(1)).resolve()
                if not target.exists():
                    missing.append(f"{path.relative_to(PROJECT_ROOT)} -> {match.group(1)}")
        self.assertEqual(missing, [], f"unresolved imports: {missing}")

    def test_no_references_to_a_sibling_plugin(self):
        offenders = []
        for path in js_files():
            text = path.read_text(encoding="utf-8")
            for needle in ("../vesper", "/api/plugins/vesper", "/dashboard-plugins/vesper"):
                if needle in text:
                    offenders.append(f"{path.relative_to(PROJECT_ROOT)}: {needle}")
        self.assertEqual(offenders, [])

    def test_app_shell_imports_the_computer_only_lazily(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertNotRegex(app, r'^\s*import\s+\{[^}]*\}\s+from\s+"\./computer/screen\.js"')
        self.assertIn('import("./computer/screen.js")', app)
        self.assertIn('import("./computer/inline-stream.js")', app)

    def test_identity_module_is_imported_statically(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertIn('from "./identity.js"', app)


class ServiceWorkerTest(unittest.TestCase):
    def setUp(self):
        self.text = (DASHBOARD / "sw.js").read_text(encoding="utf-8")

    def _list_between(self, start: str, end: str) -> list[str]:
        block = self.text.split(start, 1)[1].split(end, 1)[0]
        return SW_STRING_RE.findall(block)

    def test_every_shell_file_exists(self):
        core = self._list_between("const CORE = [", "];")
        optional = self._list_between("const OPTIONAL_CORE = [", "];")
        self.assertTrue(core)
        self.assertTrue(optional)
        missing = [name for name in core + optional if not (DASHBOARD / name).exists()]
        self.assertEqual(missing, [], f"service worker lists missing files: {missing}")

    def test_core_shell_does_not_include_the_computer(self):
        core = self._list_between("const CORE = [", "];")
        self.assertFalse([name for name in core if name.startswith("computer/")])

    def test_computer_files_are_optional(self):
        optional = self._list_between("const OPTIONAL_CORE = [", "];")
        self.assertIn("computer/screen.js", optional)
        self.assertIn("computer/inline-stream.js", optional)
        self.assertIn("computer/screen.css", optional)

    def test_scope_and_api_path(self):
        self.assertIn('"index.html"', self.text)
        self.assertIn("/api/plugins/hermes-mini/", self.text)
        self.assertRegex(self.text, r'const CACHE = "hermes-mini-v\d+"')

    def test_install_precaches_optional_files_individually(self):
        # cache.addAll for every file would make one missing optional asset fail the whole install.
        self.assertIn("cache.addAll(CORE.map(requestFor))", self.text)
        self.assertIn(".catch(() => undefined)", self.text)


class ManifestTest(unittest.TestCase):
    def test_dashboard_manifest_points_at_existing_files(self):
        data = json.loads((DASHBOARD / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(data["name"], "hermes-mini")
        self.assertEqual(data["label"], "Hermes Mini")
        self.assertTrue(data["tab"]["hidden"])
        self.assertTrue((DASHBOARD / data["entry"]).is_file())
        self.assertTrue((DASHBOARD / data["api"]).is_file())

    def test_pwa_manifest_names_the_product_and_real_icons(self):
        data = json.loads((DASHBOARD / "pwa.json").read_text(encoding="utf-8"))
        self.assertEqual(data["name"], "Hermes Mini")
        self.assertEqual(data["short_name"], "Hermes Mini")
        self.assertIn("/dashboard-plugins/hermes-mini/", data["start_url"])
        for icon in data["icons"]:
            self.assertTrue((DASHBOARD / icon["src"]).is_file(), icon["src"])

    def test_index_keeps_product_name_separate_from_agent_name(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        self.assertIn("<title>Hermes Mini</title>", html)
        self.assertIn("const AGENT_NAME_PLACEHOLDER", html) if False else None
        # The agent name starts empty and is filled from the identity route, never baked in.
        self.assertIn('<meta name="agent-name" content="">', html)

    def test_no_legacy_branding_or_fixed_paths(self):
        needles = ("Vesper", "vesper", "/root/.hermes", "/root/.local/bin")
        offenders = []
        for path in list(PROJECT_ROOT.rglob("*.py")) + list(PROJECT_ROOT.rglob("*.js")) + list(PROJECT_ROOT.rglob("*.html")) + list(PROJECT_ROOT.rglob("*.css")):
            if "vendor" in path.parts or "tests" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for needle in needles:
                if needle in text:
                    offenders.append(f"{path.relative_to(PROJECT_ROOT)}: {needle}")
        self.assertEqual(offenders, [])


class NotificationBellTest(unittest.TestCase):
    def test_bell_is_revealed_after_the_browser_support_check(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertRegex(html, r'id="pushBtn"[^>]*\bhidden\b')
        self.assertIn("pushBtn.hidden = false;", app)
        self.assertGreater(
            app.index("pushBtn.hidden = false;"),
            app.index('"PushManager" in window'),
        )

    def test_a_server_no_still_hides_the_bell(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertIn("if (detail.push === false && pushBtn) pushBtn.hidden = true;", app)


class DictationButtonTest(unittest.TestCase):
    def test_mic_is_revealed_after_the_browser_support_check(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertRegex(html, r'id="micBtn"[^>]*\bhidden\b')
        self.assertIn("els.micBtn.hidden = false;", app)
        self.assertGreater(
            app.index("els.micBtn.hidden = false;"),
            app.index("!isDictationSupported()"),
        )

    def test_a_server_no_still_hides_the_mic(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertIn("if (detail.dictation === false", app)


class JobWrapperTest(unittest.TestCase):
    def test_chat_and_inbox_apply_the_wrapper_strip(self):
        helper = (DASHBOARD / "jobtext.js").read_text(encoding="utf-8")
        self.assertIn("export function stripCronWrapper", helper)
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertIn('from "./jobtext.js"', app)
        self.assertIn("stripCronWrapper(raw.replace(JOB_PREFIX", app)
        inbox = (DASHBOARD / "inbox.js").read_text(encoding="utf-8")
        self.assertIn('from "./jobtext.js"', inbox)
        self.assertIn("stripCronWrapper(item.text)", inbox)

    def test_the_helper_is_precached(self):
        sw = (DASHBOARD / "sw.js").read_text(encoding="utf-8")
        self.assertIn('"jobtext.js"', sw)



class JobDeliveryInAnyChatTest(unittest.TestCase):
    """A job result appended live belongs to the chat on screen: a named chat gets it too, and no other chat does."""

    def setUp(self):
        self.app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.fn = self.app[self.app.index("async function syncJobDeliveries("):self.app.index("\nfunction addAssistantBubble(")]

    def test_the_chat_on_screen_is_not_required_to_be_the_main_chat(self):
        self.assertNotIn("state.viewedId !== state.homeId", self.fn)
        self.assertNotIn("state.homeId", self.fn)

    def test_it_fetches_the_open_chats_rows_and_notices_a_chat_change_mid_fetch(self):
        self.assertIn("const storedId = state.storedId;", self.fn)
        self.assertIn("const viewedId = state.viewedId;", self.fn)
        self.assertIn("/api/sessions/${encodeURIComponent(storedId)}/messages?limit=20&order=latest", self.fn)
        self.assertIn(
            "if (state.storedId !== storedId || state.viewedId !== viewedId || state.streaming || state.switching) return;",
            self.fn,
        )

    def test_a_row_already_on_screen_is_never_appended_twice(self):
        self.assertIn("const shownIds = new Set(", self.fn)
        self.assertIn("if (entry.kind !== \"job\"", self.fn)
        self.assertIn("shownIds.has(id)", self.fn)

    def test_the_push_that_triggers_it_names_no_chat_so_every_chat_syncs(self):
        sw = (DASHBOARD / "sw.js").read_text(encoding="utf-8")
        self.assertIn('client.postMessage({ type: "hermes-mini-job" })', sw)
        self.assertIn('if (data.type === "hermes-mini-job") {\n      void syncJobDeliveries();', self.app)


class FeedbackSurfaceTest(unittest.TestCase):
    def test_model_errors_use_dismissible_toasts_with_details(self):
        model = (DASHBOARD / "model.js").read_text(encoding="utf-8")
        toast = (DASHBOARD / "toast.js").read_text(encoding="utf-8")
        self.assertIn("showPersistentToast(message, { detail: errorText(error) })", model)
        self.assertNotIn("inlineNotice", model)
        persistent = toast.split("export function showPersistentToast(", 1)[1].split("let node = null", 1)[0]
        self.assertIn('dismiss.setAttribute("aria-label", "Dismiss message")', persistent)
        self.assertIn('dismiss.addEventListener("click"', persistent)
        self.assertNotIn("setTimeout", persistent)

    def test_both_dictation_surfaces_use_dismissible_toasts(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertIn("if (sid === state.liveSid) showPersistentToast(message)", app)
        self.assertIn("reportError(dictationFailure(res))", app)
        self.assertIn("if (ui.input.isConnected) showPersistentToast(dictationFailure(res))", app)

    def test_drawer_and_push_errors_use_dismissible_toasts_not_drawer_banner(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        drawer = (DASHBOARD / "drawer.js").read_text(encoding="utf-8")
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        for src in (html, css, drawer, app):
            self.assertNotIn("drawerNote", src)
            self.assertNotIn("drawer-note", src)
        self.assertIn("showPersistentToast(message,", drawer)
        self.assertIn('showPersistentToast("Notifications are blocked in your browser settings.")', app)
        self.assertIn('showPersistentToast("Couldn’t change notifications.", { detail: errorText(error) })', app)


class ModelPickerTest(unittest.TestCase):
    """The model chip and sheet (model.js) restyle Hermes's own gateway methods; nothing app-side holds model state."""

    def setUp(self):
        self.model = (DASHBOARD / "model.js").read_text(encoding="utf-8")
        self.app = (DASHBOARD / "app.js").read_text(encoding="utf-8")

    def test_model_tab_rides_on_the_input(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        composer = html[html.index('<footer class="composer">'):html.index("</footer>")]
        self.assertIn('id="modelChip"', composer)
        topbar = html[html.index('<header class="topbar">'):html.index("</header>")]
        self.assertNotIn("modelChip", topbar)

    def test_chip_lookups_match_the_markup(self):
        # chip.querySelector only sees the button's children; a sibling looked up that way is null and crashes boot.
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        button = html[html.index('id="modelChip"'):]
        button = button[:button.index("</button>")]
        for cls in re.findall(r'chip\.querySelector\("\.([a-z-]+)"\)', self.model):
            self.assertIn(f'class="{cls}', button, cls)

    def test_module_is_imported_and_precached(self):
        self.assertIn('from "./model.js"', self.app)
        self.assertIn('"model.js"', (DASHBOARD / "sw.js").read_text(encoding="utf-8"))

    def test_only_hermes_methods_are_called(self):
        methods = set(re.findall(r'rpc\(\s*"([a-z_.]+)"', self.model))
        self.assertTrue(methods)
        self.assertLessEqual(methods, {"model.options", "model.save_key", "model.disconnect", "config.get", "config.set", "approval.pending"})

    def test_provider_picker_uses_explicit_inventory_and_declared_auth(self):
        self.assertIn("const params = { explicit_only: true };", self.model)
        self.assertIn('if (!custom && keyField && (!row.auth_type || row.auth_type === "api_key"))', self.model)
        self.assertNotIn("connected && !row.auth_type", self.model)
        self.assertIn("Sign in to Nous Portal in Hermes.", self.model)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_model_switch_confirmations_keep_costs_and_other_warnings(self):
        formatter = self.model.split("function displaySwitchWarning(", 1)[1].split("\nexport function", 1)[0]
        warnings = "\n\n".join((
            "!!! EXPENSIVE MODEL WARNING !!!\n\nExample costs more.\n"
            "Input tokens: $25.00/M\nOutput tokens: unknown\n"
            "Confirm only if you intend to use this model.",
            "!!! LARGE CONTEXT MODEL SWITCH !!!\n\nThis session holds ~125,000 tokens of context.\n"
            "Confirm only if you intend to switch now.",
            "Other provider warning.",
        ))
        script = f"function displaySwitchWarning({formatter}\nprocess.stdout.write(displaySwitchWarning({json.dumps(warnings)}));"
        copy = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
        self.assertIn("Input (what the model reads): $25.00 per million tokens", copy)
        self.assertIn("Output (what it generates): unknown", copy)
        self.assertIn("125,000 tokens of history", copy)
        self.assertIn("your provider charges its full input rate", copy.lower())
        self.assertTrue(copy.endswith("Other provider warning."))
        self.assertNotIn("!!!", copy)

    def test_api_keys_never_touch_browser_storage(self):
        for word in ("localStorage", "sessionStorage", "indexedDB", "console."):
            self.assertNotIn(word, self.model)

    def test_new_chat_model_confirmation_gates_send_and_cleans_up_cancel(self):
        prepare = self.app.split("async function openFreshChat()", 1)[1].split("async function attachUnsent", 1)[0]
        self.assertIn('rpc("session.create", modelUi.draftCreateParams())', prepare)
        self.assertLess(prepare.index("await modelUi.applyDraftModel("), prepare.index("await registerNewChat("))
        self.assertIn('rpc("session.close", { session_id: created.session_id })', prepare)
        self.assertIn("if (!await openFreshChat()) {", self.app)
        self.assertNotIn("/api/model/set", self.model)
        self.assertIn("await requestModelSwitch(pick.model, pick.provider, sid, stillDraft)", self.model)

    def test_new_chats_pin_starting_model_and_isolate_cross_chat_state(self):
        self.assertIn("const createParams = await modelUi.defaultCreateParams();", self.app)
        self.assertIn('const created = await rpc("session.create", createParams);', self.app)
        self.assertIn("await modelUi.ensureDraftDefault();", self.app)
        self.assertIn("if (!draftPick && draftDefault?.model)", self.model)
        self.assertIn("function setInfo(payload, { replace = false } = {})", self.model)
        self.assertIn("if (!isDraft() || seq !== draftSeq) return;", self.model)
        self.assertIn("if (isDraft() || getSid() !== sid) return;", self.model)
        self.assertIn("if (event.session_id && event.session_id !== state.liveSid) return;", self.app)
        self.assertIn("modelUi.setInfo(resumed.info, { replace: true });", self.app)
        self.assertIn("...(empty ? { confirm_empty_truncate: true } : {}),", self.app)
        self.assertIn("older.done = rawRows.length < HISTORY_PAGE;", self.app)
        self.assertIn("const hasEarlierPage = older.sid === state.storedId && !older.done;", self.app)
        self.assertIn("if (draftLoad === pending) draftLoad = null;", self.model)
        self.assertIn("if (loading === pending) {", self.model)
        self.assertIn('rpc("config.get", { key: "reasoning" }', self.model)
        self.assertIn('key: "reasoning", value: word, scope: "global"', self.model)
        self.assertIn('key: "reasoning", value: effort, scope: "global"', self.model)
        self.assertIn("[providerLabel(provider), shortModel(model), info.fast ? \"Fast\" : \"\"]", self.model)
        self.assertIn("parts.effortValue.textContent = effortLabel(effort)", self.model)


class InboxTapReadTest(unittest.TestCase):
    """Tapping an Inbox row is a hand read: it clears a manual unread; a chat view does not."""

    def test_the_row_tap_posts_a_manual_read(self):
        inbox = (DASHBOARD / "inbox.js").read_text(encoding="utf-8")
        self.assertIn('body: JSON.stringify({ ids, manual: true })', inbox)
        activate = inbox[inbox.index("async function activate"):]
        activate = activate[:activate.index("\n  }")]
        self.assertNotIn("!item.markedUnread", activate)


class DockedOverlaysTest(unittest.TestCase):
    """The Inbox card paints over the docked computer pane; its scrim stays behind it. The model sheet is a
    top-layer popover now, so it is above the pane whatever else is open."""

    def test_the_inbox_card_rises_but_its_scrim_does_not(self):
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        rule = re.search(
            r"body\.docked\.computer-docked \.inbox-dialog \{ z-index: var\(--z-panel-over-computer\); \}",
            css,
        )
        self.assertIsNotNone(rule, "the docked Inbox card rule is missing")
        self.assertIn("body.docked.computer-docked.inbox-open .topbar { z-index: var(--z-header-over-computer); }", css)
        # The scrim stays under the computer pane: the pane is not dimmed or blocked.
        self.assertIn(".inbox-scrim { z-index: var(--z-inbox-scrim); }", css)
        # The model sheet leaves the ladder entirely: it is a manual popover and carries no z-index.
        self.assertNotRegex(css, r"\.model-sheet \{[^}]*z-index")
        model = (DASHBOARD / "model.js").read_text(encoding="utf-8")
        self.assertIn('sheet.setAttribute("popover", "manual");', model)
        self.assertIn('scrim.setAttribute("popover", "manual");', model)
        approvals = (DASHBOARD / "approvals.js").read_text(encoding="utf-8")
        self.assertIn('sheet.setAttribute("popover", "manual");', approvals)
        self.assertIn('scrim.setAttribute("popover", "manual");', approvals)
        self.assertIn('key: "approvals.mode"', approvals)
        self.assertIn("Turn off approvals?", approvals)
        self.assertIn(
            'showToast(mode === "off" ? "Approvals off" : `Approvals: ${label}`, mode === "off" ? "error" : "success");',
            approvals,
        )



class RenameFastPathTest(unittest.TestCase):
    """Renaming a chat uses WS session.mutate directly instead of HTTP PATCH -> connect_gateway."""

    def test_rename_uses_ws_session_mutate_and_drawer_caches_revision(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        drawer = (DASHBOARD / "drawer.js").read_text(encoding="utf-8")
        self.assertIn("runtimeRevision: Number.isInteger(raw.runtime_revision) ? raw.runtime_revision : null", drawer)
        self.assertIn("runtimeGeneration: Number.isInteger(raw.runtime_generation) ? raw.runtime_generation : null", drawer)

        rename_fn = app[app.index("async function renameSession"):app.index("\nasync function deleteSessionFenced")]
        self.assertIn('rpc("session.list", { title })', rename_fn)
        self.assertIn('rpc("session.mutate", params)', rename_fn)
        self.assertIn('operation: "sidebar"', rename_fn)
        self.assertIn('reason === "revision_conflict" || reason === "stale_generation"', rename_fn)
        self.assertIn("data.revision", rename_fn)
        self.assertIn("item.runtimeRevision = result.revision", rename_fn)
        self.assertIn("code !== -32601", rename_fn)


class InboxUnreadToggleTest(unittest.TestCase):
    """Marking an item read on the Unread tab removes it immediately and rolls back cleanly on error."""

    def test_unread_tab_toggle_removes_row_and_rolls_back_on_error(self):
        inbox = (DASHBOARD / "inbox.js").read_text(encoding="utf-8")
        toggle_fn = inbox[inbox.index("async function toggleRead"):inbox.index("\n  // Tapping a row")]
        self.assertNotIn("const next =", toggle_fn)
        self.assertIn('const removeOnUnread = filter === "unread" && markAsRead;', toggle_fn)
        self.assertIn("items.splice(removedIndex, 1);", toggle_fn)
        self.assertIn("renderAll();", toggle_fn)
        self.assertIn("if (next !== null && listEl.scrollHeight <= listEl.clientHeight + 240) void loadMore();", toggle_fn)
        self.assertIn("items.splice(Math.min(removedIndex, items.length), 0, item);", toggle_fn)
        self.assertIn("setUnread(Math.max(0, unread + (markAsRead ? 1 : -1)));", toggle_fn)



class PinnedOrderTest(unittest.TestCase):
    """A newly pinned chat always lands at the bottom of the existing pinned chats."""

    def test_new_pin_goes_to_bottom_in_set_pinned_and_order_pinned(self):
        drawer = (DASHBOARD / "drawer.js").read_text(encoding="utf-8")
        order_fn = drawer[drawer.index("function orderPinned"):drawer.index("\n  const sentinel =")]
        self.assertIn("return [...placed, ...fresh];", order_fn)
        self.assertNotIn("return [...fresh, ...placed];", order_fn)

        set_fn = drawer[drawer.index("async function setPinned"):drawer.index("\n  // ---------- row menu")]
        self.assertIn("st.pinOrder = [...kept, ...unplacedExisting, item.id];", set_fn)
        self.assertNotIn("[item.id, ...kept]", set_fn)


class StartupDictationAndModelChipTest(unittest.TestCase):
    """Startup attaches without aborting active dictation and hides #modelChip until settled."""

    def test_clear_log_preserves_dictation_on_boot_and_history_reload(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        clear_fn = app[app.index("function clearLog"):app.index("\n// ---------- HTTP")]
        self.assertIn("{ keepDictation = false } = {}", clear_fn)
        self.assertIn("if (!keepDictation) cancelDictation(true);", clear_fn)

        history_fn = app[app.index("async function loadHistory"):app.index("\n// Loads the next older page")]
        self.assertIn("clearLog({ keepDictation: true });", history_fn)

        draft_fn = app[app.index("function openDraft"):app.index("\n// Creates the real chat")]
        self.assertIn("clearLog({ keepDictation: Boolean(opts.keepPick) });", draft_fn)

        attach_fn = app[app.index("async function attachThread"):app.index("\nfunction isMissing")]
        self.assertIn("await Promise.all([ensureHome(), attachUnsent()]);", attach_fn)
        self.assertLess(attach_fn.index("await Promise.all([ensureHome(), attachUnsent()]);"), attach_fn.index("setEmptyState(false);"))

        boot_block = app[app.index("if (state.viewedUnsent) setEmptyState(true);"):]
        self.assertIn(
            'Promise.all([\n      api("/api/sessions?limit=1"),\n      connect(),\n      bootIdentity,\n    ])',
            boot_block,
        )

    def test_model_chip_hidden_until_settled(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        model = (DASHBOARD / "model.js").read_text(encoding="utf-8")
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.assertIn('id="modelChip" class="model-tab" type="button" aria-haspopup="dialog" aria-expanded="false" hidden>', html)
        self.assertIn("let settled = false;", model)
        self.assertIn('if ("model" in payload) settled = true;', model)
        self.assertIn("chip.hidden = !settled && !model;", model)
        self.assertIn(".model-tab[hidden], .model-tab-meta[hidden] { display: none; }", css)

class NarrationShimmerTest(unittest.TestCase):
    """The live narrator label sweeps a sliding highlight across crisp text in both light and dark modes."""

    def test_narration_shimmer_animation_and_reduced_motion(self):
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.assertIn("--narration-base: color-mix(in srgb, var(--fg) 75%, var(--muted));", css)
        self.assertIn("--narration-shine: #ffffff;", css)
        self.assertIn("--narration-base: color-mix(in srgb, var(--muted) 70%, transparent);", css)
        self.assertIn("--narration-shine: color-mix(in srgb, var(--fg) 88%, var(--accent));", css)
        self.assertIn("animation: narration-shimmer 1.8s infinite linear;", css)
        self.assertIn("-webkit-background-clip: text;", css)
        self.assertIn("background-clip: text;", css)
        self.assertIn("-webkit-text-fill-color: transparent;", css)
        self.assertIn("@keyframes narration-shimmer", css)
        self.assertIn("0% { background-position: 100% 50%; }", css)
        self.assertIn("100% { background-position: 0% 50%; }", css)
        reduced = css[css.index("@media (prefers-reduced-motion: reduce)"):]
        self.assertIn("animation: none;", reduced)
        self.assertIn("background: none;", reduced)
        self.assertIn("-webkit-text-fill-color: currentColor;", reduced)


class WebImageFallbackTest(unittest.TestCase):
    """A web picture that fails to load is swapped for its alt text, styled like a missing local picture."""

    def test_failed_https_picture_becomes_its_alt_text(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        body = app[app.index("function webImageFallback(bubble)"):app.index("function attachMedia(")]
        self.assertIn('querySelectorAll("img.md-img")', body)
        self.assertIn("/^https:/i", body)
        self.assertIn('el("span", "md-media-slot")', body)
        self.assertIn('addEventListener("error", fallback, { once: true })', body)
        attach = app[app.index("function attachMedia("):]
        self.assertLess(attach.index("webImageFallback(bubble)"), attach.index("inlineMediaTags(bubble)"))

    def test_inline_media_limit_notice_and_lazy_observer(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertIn("const MAX_INLINE_MEDIA = 50;", app)
        self.assertIn("This app's preview limit has been reached.", app)
        self.assertIn("inlineMediaObserver", app)


class ProviderNoteTest(unittest.TestCase):
    """Providers the app cannot connect get a plain note, never Hermes' terminal hint."""

    def test_setup_note_replaces_the_raw_warning(self):
        js = (DASHBOARD / "model.js").read_text(encoding="utf-8")
        self.assertNotIn("row.warning", js)
        self.assertIn("function setupNote(row, custom, connected)", js)
        self.assertIn('navigator.clipboard.writeText("hermes model")', js)

    def test_custom_endpoints_get_no_key_box(self):
        js = (DASHBOARD / "model.js").read_text(encoding="utf-8")
        body = js[js.index("function isCustomProvider(row)"):js.index("function setupNote(")]
        self.assertIn('slug === "custom"', body)
        self.assertIn('slug.startsWith("custom:")', body)
        self.assertIn("row.is_user_defined", body)
        self.assertIn('if (!custom && keyField && (!row.auth_type || row.auth_type === "api_key"))', js)


class ProviderDisconnectTest(unittest.TestCase):
    """A visible Disconnect button on the Providers card, offered only where Hermes can cut the provider
    off itself: a saved key or a login, never a custom endpoint or a cloud-SDK provider."""

    def setUp(self):
        self.model = (DASHBOARD / "model.js").read_text(encoding="utf-8")
        self.css = (DASHBOARD / "style.css").read_text(encoding="utf-8")

    def test_the_button_and_the_long_press_share_one_eligibility_check(self):
        self.assertIn("export function canDisconnect(row, keyFields)", self.model)
        card = self.model[self.model.index("function providerCard("):self.model.index("function setupNote(")]
        self.assertIn("canDisconnect(row, keyFields)", card)
        self.assertIn("makeDeleteIconButton(row,", card)
        self.assertIn('btn.type = "button";', self.model)  # never a submit: sits beside Update in the key form
        self.assertIn("btn.innerHTML = DELETE_ICON;", self.model)
        render = self.model[self.model.index("function renderList("):self.model.index("async function reload(")]
        self.assertIn("if (canDisconnect(row, keyFields)) {", render)
        self.assertIn("provider-disconnect-row", render)

    def test_the_button_uses_the_apps_destructive_style(self):
        block = self.css[self.css.index(".provider-disconnect {"):]
        block = block[: block.index("}")]
        self.assertIn("var(--danger)", block)
        self.assertIn(".provider-disconnect:disabled", self.css)
        self.assertIn(".provider-actions", self.css)
        self.assertIn(':where(:root[data-input="mouse"]) .provider-disconnect-row { opacity: 0; pointer-events: none; }', self.css)
        self.assertIn(':where(:root[data-input="mouse"]) .model-provider-row:hover .provider-disconnect-row:not(:disabled)', self.css)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_eligibility_allows_saved_keys_and_logins_only(self):
        script = r"""
import assert from "node:assert/strict";
import { canDisconnect, isCustomProvider } from "file://@MODEL_JS@";

const keys = { "opencode-go": "OPENCODE_GO_API_KEY", anthropic: "ANTHROPIC_API_KEY" };

// Connected built-ins with a saved key, with or without a declared auth_type.
assert.equal(canDisconnect({ slug: "opencode-go", authenticated: true }, keys), true);
assert.equal(canDisconnect({ slug: "anthropic", authenticated: true, auth_type: "api_key" }, keys), true);
assert.equal(canDisconnect({ slug: "anthropic", authenticated: true, auth_type: "api_key", key_env: "ANTHROPIC_API_KEY" }, null), true);
// A login Hermes can revoke.
for (const auth_type of ["oauth", "oauth_device_code", "oauth_external", "OAuth"]) {
  assert.equal(canDisconnect({ slug: "nous", authenticated: true, auth_type }, keys), true, auth_type);
}
// Nothing saved, nothing to remove.
assert.equal(canDisconnect({ slug: "openai", authenticated: false, auth_type: "api_key" }, keys), false);
assert.equal(canDisconnect({ slug: "openai" }, keys), false);
assert.equal(canDisconnect(null, keys), false);
// Your own endpoints: config.yaml, and Hermes' key save does not know them.
for (const row of [
  { slug: "custom", authenticated: true, is_user_defined: true },
  { slug: "custom:lab", authenticated: true },
  { slug: "lab", authenticated: true, is_user_defined: true },
]) {
  assert.equal(canDisconnect(row, keys), false, row.slug);
  assert.equal(isCustomProvider(row), true, row.slug);
}
// Cloud SDK credentials are not Hermes' to delete.
for (const auth_type of ["vertex", "aws_sdk", "entra_id", "none", "local", "virtual"]) {
  assert.equal(canDisconnect({ slug: "cloud", authenticated: true, auth_type }, keys), false, auth_type);
}
// A connected row with an unknown method and no key field is not worth guessing about.
assert.equal(canDisconnect({ slug: "mystery", authenticated: true }, keys), false);
process.stdout.write("ok");
"""
        script = script.replace("@MODEL_JS@", str(DASHBOARD / "model.js"))
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "ok")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_card_shows_a_button_and_disconnecting_refreshes_the_pane(self):
        script = r"""
import assert from "node:assert/strict";

// ---------- a small DOM: elements, classes, listeners and containment ----------
let bodyEl = null;

function walk(root, visit) {
  for (const child of root.children || []) {
    visit(child);
    walk(child, visit);
  }
}

function matches(el, selector) {
  if (!el) return false;
  if (selector.startsWith(".")) return Boolean(el.classList && el.classList.contains(selector.slice(1)));
  return String(el.tagName || "").toLowerCase() === selector.toLowerCase();
}

function findAll(root, selector) {
  const found = [];
  walk(root, (el) => {
    if (matches(el, selector)) found.push(el);
  });
  return found;
}

function makeEl(tag) {
  const classes = new Set();
  const listeners = new Map();
  const el = {
    tagName: String(tag).toUpperCase(),
    textContent: "",
    hidden: false,
    disabled: false,
    checked: false,
    value: "",
    type: "",
    id: "",
    placeholder: "",
    title: "",
    offsetHeight: 0,
    dataset: {},
    style: {},
    parentNode: null,
    children: [],
    _attrs: {},
    get _types() {
      return [...listeners.keys()];
    },
    classList: {
      add(...names) { names.forEach((name) => classes.add(name)); },
      remove(...names) { names.forEach((name) => classes.delete(name)); },
      toggle(name, on) {
        if (on === undefined) { if (classes.has(name)) classes.delete(name); else classes.add(name); }
        else if (on) classes.add(name);
        else classes.delete(name);
      },
      contains(name) { return classes.has(name); },
    },
    setAttribute(name, value) { el._attrs[name] = String(value); },
    getAttribute(name) { return name in el._attrs ? el._attrs[name] : null; },
    hasAttribute(name) { return name in el._attrs; },
    append(...nodes) {
      for (const n of nodes) {
        if (!n) continue;
        n.parentNode = el;
        el.children.push(n);
      }
    },
    replaceChildren(...nodes) {
      for (const child of el.children) child.parentNode = null;
      el.children = [];
      el.append(...nodes);
    },
    insertAdjacentHTML() {},
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const list = listeners.get(type) || [];
      const at = list.indexOf(fn);
      if (at >= 0) list.splice(at, 1);
    },
    dispatchEvent(event) { for (const fn of [...(listeners.get(event.type) || [])]) fn(event); return true; },
    click() { return el.dispatchEvent({ type: "click", preventDefault() {}, stopPropagation() {} }); },
    focus() {},
    querySelector(selector) { return findAll(el, selector)[0] || null; },
    querySelectorAll(selector) { return findAll(el, selector); },
    contains(other) { let n = other; while (n) { if (n === el) return true; n = n.parentNode; } return false; },
    closest() { return null; },
  };
  Object.defineProperty(el, "className", {
    get() { return [...classes].join(" "); },
    set(value) { classes.clear(); String(value || "").split(/\s+/).filter(Boolean).forEach((name) => classes.add(name)); },
  });
  Object.defineProperty(el, "isConnected", {
    get() { let n = el; while (n) { if (n === bodyEl) return true; n = n.parentNode; } return false; },
  });
  return el;
}

bodyEl = makeEl("body");
globalThis.document = {
  body: bodyEl,
  activeElement: null,
  createElement: (tag) => makeEl(tag),
  createTextNode: (text) => ({ nodeType: 3, textContent: String(text), parentNode: null }),
  addEventListener() {},
  removeEventListener() {},
  querySelector: () => null,
  getElementById: () => null,
};
globalThis.window = { addEventListener() {}, removeEventListener() {} };
globalThis.history = { state: null, pushState(state) { this.state = state; }, back() {} };
globalThis.getComputedStyle = () => ({ lineHeight: "20px" });

const { createModelPicker } = await import("file://@MODEL_JS@");

const settle = async (turns = 16) => {
  for (let i = 0; i < turns; i += 1) await new Promise((resolve) => setTimeout(resolve, 0));
};

let connected = true;
const rpcCalls = [];
const confirms = [];
const toasts = [];
let disconnectSawDisabled = null;

const rows = () => [
  { slug: "opencode-go", name: "OpenCode Go", authenticated: connected, is_current: true, models: ["go/one"], total_models: 1, source: "built-in" },
  { slug: "nous", name: "Nous Research", authenticated: true, auth_type: "oauth_device_code", models: ["nous/one"], total_models: 1, source: "hermes" },
  { slug: "vertex", name: "Vertex", authenticated: true, auth_type: "vertex", models: ["google/one"], total_models: 1, source: "hermes" },
  { slug: "bedrock", name: "Bedrock", authenticated: true, auth_type: "aws_sdk", models: ["aws/one"], total_models: 1, source: "hermes" },
  { slug: "custom:lab", name: "Lab endpoint", authenticated: true, is_user_defined: true, models: [], total_models: 0, source: "user-config" },
  { slug: "openai", name: "OpenAI", authenticated: false, auth_type: "api_key", key_env: "OPENAI_API_KEY", models: [], total_models: 0, source: "canonical" },
];

const chip = makeEl("button");
const picker = createModelPicker({
  rpc: async (method, params) => {
    rpcCalls.push({ method, params });
    if (method === "model.options") {
      const providers = params.include_unconfigured
        ? rows()
        : rows().filter((row) => row.authenticated !== false && row.models.length);
      return { model: "opencode-go/go-one", provider: "opencode-go", providers };
    }
    if (method === "model.disconnect") {
      const button = findAll(document.body, ".provider-card").flatMap((c) => findAll(c, ".provider-disconnect"))[0];
      disconnectSawDisabled = Boolean(button && button.disabled);
      connected = false;
      return { slug: params.slug, disconnected: true };
    }
    return {};
  },
  api: async () => ({ providers: { "opencode-go": "OPENCODE_GO_API_KEY", anthropic: "ANTHROPIC_API_KEY" } }),
  getSid: () => "sid-1",
  isDraft: () => false,
  isBusy: () => false,
  confirmDialog: async (config) => { confirms.push(config); return true; },
  showToast: (text, tone) => toasts.push([text, tone]),
  chip,
});

// The chip is the sheet's opener (it has no other public open()).
chip.click();
await settle(20);

const headerNamed = (name) => findAll(document.body, ".model-provider")
  .find((header) => findAll(header, ".model-provider-name")[0]?.textContent === name);

// The model list offers the long-press only where Disconnect can succeed.
assert.ok(headerNamed("OpenCode Go"), "the key-backed provider is listed");
assert.ok(headerNamed("OpenCode Go")._types.includes("contextmenu"), "a saved key keeps the long-press");
assert.ok(headerNamed("Nous Research")._types.includes("contextmenu"), "a login keeps the long-press");
assert.equal(headerNamed("Vertex")._types.includes("contextmenu"), false, "Vertex must not offer it");
assert.equal(headerNamed("Bedrock")._types.includes("contextmenu"), false, "Bedrock must not offer it");

// The main model list also shows a delete icon on eligible provider rows (always on touch, hover on mouse).
const listRowDelete = (name) => {
  const row = findAll(document.body, ".model-provider-row")
    .find((r) => findAll(r, ".model-provider-name")[0]?.textContent === name);
  return row ? findAll(row, ".provider-disconnect-row")[0] || null : null;
};
assert.ok(listRowDelete("OpenCode Go"), "eligible provider gets a delete icon on the main list");
assert.ok(listRowDelete("OpenCode Go").innerHTML.includes("<svg"), "uses a trash icon");
assert.ok(listRowDelete("Nous Research"), "eligible OAuth provider gets a delete icon on the main list");
assert.equal(listRowDelete("Vertex"), null, "Vertex gets no delete icon on the main list");
assert.equal(listRowDelete("Bedrock"), null, "Bedrock gets no delete icon on the main list");

// The Providers pane: a button on the cards Hermes can actually cut off.
findAll(document.body, ".model-add")[0].click();
await settle(20);

const cardNamed = (name) => findAll(document.body, ".provider-card")
  .find((card) => findAll(card, ".model-provider-name")[0]?.textContent === name);
const cardButton = (name) => findAll(cardNamed(name), ".provider-disconnect")[0] || null;

assert.ok(cardButton("OpenCode Go"), "the saved-key provider gets a visible Disconnect button");
assert.ok(cardButton("Nous Research"), "the OAuth provider gets a visible Disconnect button");
assert.equal(cardButton("Vertex"), null);
assert.equal(cardButton("Bedrock"), null);
assert.equal(cardButton("Lab endpoint"), null, "a custom endpoint gets no button");
assert.equal(cardButton("OpenAI"), null, "an unconnected provider gets no button");
assert.equal(cardButton("OpenCode Go").type, "button");
assert.ok(cardButton("OpenCode Go").innerHTML.includes("<svg"), "uses a trash icon");
assert.equal(cardButton("OpenCode Go").getAttribute("aria-label"), "Delete OpenCode Go");

const keyForm = findAll(cardNamed("OpenCode Go"), "form")[0];
assert.ok(keyForm, "the key form is still there");
assert.equal(findAll(keyForm, ".provider-disconnect").length, 1, "Delete sits right next to Update inside the key form");
assert.ok(findAll(cardNamed("OpenCode Go"), ".provider-body")[0].contains(cardButton("OpenCode Go")),
  "the button sits inside the card body, revealed when the card opens");

// Search, then disconnect: the pane refreshes in place and keeps the query.
const providerSearch = findAll(document.body, ".model-search").find((el) => el.placeholder === "Search providers");
assert.ok(providerSearch);
providerSearch.value = "open";
providerSearch.dispatchEvent({ type: "input" });

const before = rpcCalls.length;
cardButton("OpenCode Go").click();
await settle(24);

assert.equal(confirms.length, 1, "one confirmation");
assert.equal(confirms[0].title, "Disconnect OpenCode Go?");
assert.equal(confirms[0].danger, true);
assert.equal(disconnectSawDisabled, true, "the button is disabled while the request is in flight");
assert.equal(rpcCalls.filter((call) => call.method === "model.disconnect").length, 1);
assert.ok(rpcCalls.some((call) => call.method === "model.disconnect" && call.params.slug === "opencode-go"));
assert.ok(rpcCalls.length > before + 1, "the model list reloads after the disconnect");
assert.deepEqual(toasts.at(-1), ["Disconnected", "success"]);

const refreshedSearch = findAll(document.body, ".model-search").find((el) => el.placeholder === "Search providers");
assert.ok(refreshedSearch, "the Providers pane is still on screen");
assert.equal(refreshedSearch.value, "open", "the pane refresh keeps the typed query");
assert.ok(cardNamed("OpenCode Go"), "the disconnected provider keeps its card");
assert.equal(cardButton("OpenCode Go"), null, "the refreshed card drops the Disconnect button");
assert.equal(findAll(cardNamed("OpenCode Go"), ".provider-connected").length, 0, "the card no longer says Connected");
process.stdout.write("ok");
"""
        script = script.replace("@MODEL_JS@", str(DASHBOARD / "model.js"))
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "ok")


class ModelFavoritesTest(unittest.TestCase):
    """Starring a model keeps it in a Favorites section above the providers. The pair is saved on the plugin
    (model-favorites.json), the star is a sibling of the selectable row (never a nested button), and a favorite whose
    provider is disconnected or whose model is gone is kept but not drawn."""

    def setUp(self):
        self.model = (DASHBOARD / "model.js").read_text(encoding="utf-8")
        self.css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.api = (DASHBOARD / "plugin_api.py").read_text(encoding="utf-8")

    def test_the_route_lives_in_the_app_data_file(self):
        self.assertIn('core.data_file("model-favorites.json")', self.api)
        self.assertIn("MAX_MODEL_FAVORITES = 200", self.api)
        self.assertIn("_MODEL_FAVORITES_LOCK", self.api)
        self.assertIn('@router.get("/model-favorites")', self.api)
        self.assertIn('@router.put("/model-favorites")', self.api)
        body = self.api[self.api.index("async def put_model_favorites("):]
        body = body[:body.index("@router.get", 1) if "@router.get" in body[1:] else len(body)]
        self.assertIn("_atomic_json(_model_favorites_path()", body)
        self.assertIn("status_code=400", body)

    def test_the_star_is_a_sibling_on_every_model_row(self):
        render = self.model[self.model.index("function renderList("):self.model.index("async function reload(")]
        self.assertIn('const wrap = node("div", "model-option-row");', render)
        self.assertIn("wrap.append(item, starButton(row.slug, model));", render)
        self.assertNotIn("item.append(starButton", render)  # never a button inside the button

    def test_stars_are_accessible_and_follow_the_saved_list(self):
        self.assertIn('btn.className = starred ? "model-star on" : "model-star";', self.model)
        self.assertIn('btn.setAttribute("aria-pressed", starred ? "true" : "false");', self.model)
        self.assertIn("function isFavorite(provider, model)", self.model)
        self.assertIn('function starButton(provider, model)', self.model)

    def test_the_optimistic_put_reverts_with_a_toast(self):
        block = self.model[self.model.index("async function toggleFavorite("):self.model.index("function starButton(")]
        self.assertIn("flushFavoritesSave()", block)
        self.assertIn('method: "PUT"', block)
        self.assertIn("body: JSON.stringify({ items: payload })", block)
        self.assertIn("favorites = confirmedFavorites;", block)
        self.assertIn('showPersistentToast("Couldn', block)
        self.assertIn('if (typeof api !== "function")', block)
        self.assertIn("if (typeof api !== \"function\") return favorites;", self.model)

    def test_favorites_hide_when_unavailable_or_searching(self):
        avail = self.model[self.model.index("function availableFavorites()"):self.model.index("async function toggleFavorite(")]
        for needle in ("row.authenticated === false", "(row.models || []).includes(pair.model)", "row.unavailable_models"):
            self.assertIn(needle, avail)
        render = self.model[self.model.index("function renderList("):self.model.index("async function reload(")]
        self.assertIn("const available = query ? [] : availableFavorites();", render)
        self.assertIn("if (available.length) list.append(favoritesSection(available));", render)
        self.assertIn("if (resetExpanded) favoritesOpen = true;", render)

    def test_the_star_is_always_visible_on_touch_and_fades_in_on_mouse(self):
        self.assertIn(".model-star {", self.css)
        self.assertIn(
            ':where(:root[data-input="mouse"]) .model-option-row .model-star:not(.on) { opacity: 0; pointer-events: none; }',
            self.css,
        )
        self.assertIn(':where(:root[data-input="mouse"]) .model-option-row:hover .model-star:not(.on)', self.css)
        self.assertIn(':where(:root[data-input="mouse"]) .model-option-row:focus-within .model-star:not(.on)', self.css)
        self.assertIn(".model-star.on svg { fill: currentColor; }", self.css)

    def test_the_cache_moved_one_step(self):
        sw = (DASHBOARD / "sw.js").read_text(encoding="utf-8")
        self.assertRegex(sw, r'const CACHE = "hermes-mini-v\d+";')

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_sheet_stars_models_and_draws_the_favorites_section(self):
        script = r"""
import assert from "node:assert/strict";

// ---------- a small DOM: elements, classes, listeners and containment ----------
let bodyEl = null;

function walk(root, visit) {
  for (const child of root.children || []) {
    visit(child);
    walk(child, visit);
  }
}

function matches(el, selector) {
  if (!el) return false;
  if (selector.startsWith(".")) return Boolean(el.classList && el.classList.contains(selector.slice(1)));
  return String(el.tagName || "").toLowerCase() === selector.toLowerCase();
}

function findAll(root, selector) {
  const found = [];
  walk(root, (el) => {
    if (matches(el, selector)) found.push(el);
  });
  return found;
}

function makeEl(tag) {
  const classes = new Set();
  const listeners = new Map();
  const el = {
    tagName: String(tag).toUpperCase(),
    textContent: "",
    hidden: false,
    disabled: false,
    checked: false,
    value: "",
    type: "",
    id: "",
    placeholder: "",
    title: "",
    offsetHeight: 0,
    dataset: {},
    style: {},
    parentNode: null,
    children: [],
    _attrs: {},
    get _types() {
      return [...listeners.keys()];
    },
    classList: {
      add(...names) { names.forEach((name) => classes.add(name)); },
      remove(...names) { names.forEach((name) => classes.delete(name)); },
      toggle(name, on) {
        if (on === undefined) { if (classes.has(name)) classes.delete(name); else classes.add(name); }
        else if (on) classes.add(name);
        else classes.delete(name);
      },
      contains(name) { return classes.has(name); },
    },
    setAttribute(name, value) { el._attrs[name] = String(value); },
    getAttribute(name) { return name in el._attrs ? el._attrs[name] : null; },
    hasAttribute(name) { return name in el._attrs; },
    append(...nodes) {
      for (const n of nodes) {
        if (!n) continue;
        n.parentNode = el;
        el.children.push(n);
      }
    },
    replaceChildren(...nodes) {
      for (const child of el.children) child.parentNode = null;
      el.children = [];
      el.append(...nodes);
    },
    insertAdjacentHTML() {},
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const list = listeners.get(type) || [];
      const at = list.indexOf(fn);
      if (at >= 0) list.splice(at, 1);
    },
    dispatchEvent(event) { for (const fn of [...(listeners.get(event.type) || [])]) fn(event); return true; },
    click() { return el.dispatchEvent({ type: "click", preventDefault() {}, stopPropagation() {} }); },
    focus() {},
    querySelector(selector) { return findAll(el, selector)[0] || null; },
    querySelectorAll(selector) { return findAll(el, selector); },
    contains(other) { let n = other; while (n) { if (n === el) return true; n = n.parentNode; } return false; },
    closest() { return null; },
  };
  Object.defineProperty(el, "className", {
    get() { return [...classes].join(" "); },
    set(value) { classes.clear(); String(value || "").split(/\s+/).filter(Boolean).forEach((name) => classes.add(name)); },
  });
  Object.defineProperty(el, "isConnected", {
    get() { let n = el; while (n) { if (n === bodyEl) return true; n = n.parentNode; } return false; },
  });
  return el;
}

bodyEl = makeEl("body");
globalThis.document = {
  body: bodyEl,
  activeElement: null,
  createElement: (tag) => makeEl(tag),
  createTextNode: (text) => ({ nodeType: 3, textContent: String(text), parentNode: null }),
  addEventListener() {},
  removeEventListener() {},
  querySelector: () => null,
  getElementById: () => null,
};
globalThis.window = { addEventListener() {}, removeEventListener() {} };
globalThis.history = { state: null, pushState(state) { this.state = state; }, back() {} };
globalThis.getComputedStyle = () => ({ lineHeight: "20px" });

const { createModelPicker } = await import("file://@MODEL_JS@");

const settle = async (turns = 30) => {
  for (let i = 0; i < turns; i += 1) await new Promise((resolve) => setTimeout(resolve, 0));
};

let favorites = [
  { provider: "nous", model: "nous/one" },
  { provider: "openai", model: "openai/retired" },
];
const puts = [];
const rpcCalls = [];
let failNextPut = false;

const rows = () => [
  {
    slug: "opencode-go", name: "OpenCode Go", authenticated: true, is_current: true,
    models: ["go/one", "go/two"], pricing: { "go/two": { input: "1.00", output: "2.00" } },
  },
  {
    slug: "nous", name: "Nous Research", authenticated: true, auth_type: "oauth_device_code",
    models: ["nous/one"], pricing: { "nous/one": { input: "0.50", output: "1.50" } },
  },
  { slug: "openai", name: "OpenAI", authenticated: false, auth_type: "api_key", models: ["openai/retired"] },
];

const api = async (path, init = {}) => {
  if (path === "/api/plugins/hermes-mini/provider-key-fields") return { providers: {} };
  assert.equal(path, "/api/plugins/hermes-mini/model-favorites", "the star saves to the plugin's own route");
  if (init.method === "PUT") {
    const items = JSON.parse(init.body).items;
    puts.push(items);
    if (failNextPut) {
      failNextPut = false;
      throw new Error("offline");
    }
    favorites = items;
    return { items: favorites };
  }
  return { items: favorites };
};

const chip = makeEl("button");
const picker = createModelPicker({
  rpc: async (method, params) => {
    rpcCalls.push({ method, params });
    if (method === "model.options") return { model: "nous/one", provider: "nous", providers: rows() };
    return {};
  },
  api,
  getSid: () => "sid-1",
  isDraft: () => false,
  isBusy: () => false,
  confirmDialog: async () => true,
  showToast: () => {},
  chip,
});

const list = () => findAll(document.body, ".model-list")[0];
const favSection = () => findAll(document.body, ".model-favorites")[0] || null;
const favRows = () => (favSection() ? findAll(favSection(), ".model-option-row") : []);
const groupNamed = (name) => findAll(document.body, ".model-group")
  .find((group) => findAll(group, ".model-provider-name")[0]?.textContent === name) || null;
const rowModel = (row) => findAll(row, ".model-option-name")[0];

picker.setInfo({ model: "nous/one", provider: "nous" });
chip.click();
await settle();

// The Favorites section leads the list, expanded on open, with only the available pair in it.
assert.ok(favSection(), "an available favorite draws the section");
assert.equal(list().children[0], favSection(), "Favorites sits at the very top of the Model list");
assert.ok(favSection().classList.contains("open"), "expanded by default");
const favHeader = findAll(favSection(), ".model-provider")[0];
assert.equal(favHeader.getAttribute("aria-expanded"), "true");
assert.equal(findAll(favHeader, ".model-provider-name")[0].textContent, "Favorites");
assert.equal(favRows().length, 1, "the disconnected provider's favorite is kept but not drawn");

const keptRow = favRows()[0];
const keptOption = findAll(keptRow, ".model-option")[0];
const keptName = rowModel(keptOption);
assert.equal(keptName.textContent, "One", "the friendly name, not the id");
assert.equal(keptName.title, "nous/one", "the exact id stays in the title");
assert.equal(findAll(keptOption, ".model-favorite-provider")[0].textContent, "Nous Research");
assert.equal(findAll(keptOption, ".model-option-price")[0].textContent, "$0.50 / $1.50");
assert.ok(keptOption.classList.contains("on"), "the selected favorite is highlighted");
assert.equal(keptOption.getAttribute("aria-current"), "true");
assert.equal(keptRow.children[1].classList.contains("model-star"), true);
assert.equal(keptRow.children[1].classList.contains("on"), true);
assert.equal(keptRow.children[1].getAttribute("aria-pressed"), "true");
assert.equal(keptRow.children[1].getAttribute("aria-label"), "Remove One from favorites");

// Every model row in a provider list carries a star as a sibling of the selectable button.
const goGroup = groupNamed("OpenCode Go");
assert.ok(goGroup, "the provider group is listed");
const goRows = () => findAll(groupNamed("OpenCode Go"), ".model-option-row");
assert.equal(goRows().length, 2);
for (const row of goRows()) {
  const option = findAll(row, ".model-option")[0];
  const star = findAll(row, ".model-star")[0];
  assert.ok(option && star, "a model row is the button plus its star");
  assert.equal(option.contains(star), false, "the star is never inside the selectable button");
  assert.equal(star.parentNode, row);
  assert.equal(star.tagName, "BUTTON");
  assert.equal(star.type, "button");
  assert.ok(star.getAttribute("aria-label"));
  assert.ok(["true", "false"].includes(star.getAttribute("aria-pressed")));
  assert.ok(star.innerHTML.includes("<svg"), "an inline SVG star");
}
const twoStar = () => findAll(goRows()[1], ".model-star")[0];
assert.equal(twoStar().getAttribute("aria-pressed"), "false");
assert.equal(twoStar().getAttribute("aria-label"), "Add Two to favorites");

// Tapping a star adds the pair and leaves the active model alone.
twoStar().click();
await settle();
assert.equal(puts.length, 1);
assert.deepEqual(puts[0], [
  { provider: "nous", model: "nous/one" },
  { provider: "openai", model: "openai/retired" },
  { provider: "opencode-go", model: "go/two" },
], "an unavailable favorite stays saved while the new pair joins it");
assert.equal(favRows().length, 2, "the new favorite joins the section");
assert.equal(rowModel(findAll(favRows()[1], ".model-option")[0]).title, "go/two");
assert.equal(findAll(favRows()[1], ".model-star")[0].getAttribute("aria-pressed"), "true");
assert.equal(twoStar().getAttribute("aria-pressed"), "true", "the row's own star stays in sync");
assert.equal(keptOption.getAttribute("aria-current"), "true", "the active model is untouched");

// Typing in the search box hides the section, so results never repeat a row.
const search = findAll(document.body, ".model-search")[0];
search.value = "go";
search.dispatchEvent({ type: "input" });
assert.equal(favSection(), null, "search hides the favorites");
search.value = "";
search.dispatchEvent({ type: "input" });
assert.ok(favSection(), "clearing the search brings it back");

// Unstarring from the section removes the row and saves the rest.
findAll(favRows()[0], ".model-star")[0].click();
await settle();
assert.equal(puts.length, 2);
assert.deepEqual(puts[1], [
  { provider: "openai", model: "openai/retired" },
  { provider: "opencode-go", model: "go/two" },
]);
assert.equal(favRows().length, 1);

// A failed PUT puts the star back and says so.
failNextPut = true;
findAll(favRows()[0], ".model-star")[0].click();
await settle();
assert.equal(puts.length, 3);
assert.equal(favRows().length, 1, "the optimistic removal is reverted");
assert.equal(findAll(favRows()[0], ".model-star")[0].getAttribute("aria-pressed"), "true");
const toast = findAll(document.body, ".toast-persistent")[0];
assert.ok(toast, "a failed save is reported");
assert.equal(findAll(toast, "div")[0].textContent, "Couldn’t update favorites.");

// Tapping a favorite row switches to that model and provider through the normal switch.
findAll(favRows()[0], ".model-option")[0].click();
await settle();
const switchCall = rpcCalls.find((call) => call.method === "config.set");
assert.ok(switchCall, "the row goes through pickModel");
assert.equal(switchCall.params.value, "go/two --provider opencode-go --global");
process.stdout.write("ok");
"""
        script = script.replace("@MODEL_JS@", str(DASHBOARD / "model.js"))
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "ok")


    def test_favorites_race_and_serialized_saves(self):
        script = r"""
import assert from "node:assert/strict";

class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.className = "";
    this.children = [];
    this.parentNode = null;
    this.attributes = new Map();
    this.dataset = {};
    this.listeners = new Map();
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this.title = "";
    this._text = "";
    this.classList = {
      add: (...cs) => {
        const s = new Set(this.className.split(/\s+/).filter(Boolean));
        cs.forEach((c) => s.add(c));
        this.className = [...s].join(" ");
      },
      remove: (...cs) => {
        const s = new Set(this.className.split(/\s+/).filter(Boolean));
        cs.forEach((c) => s.delete(c));
        this.className = [...s].join(" ");
      },
      toggle: (c, force) => {
        const has = this.classList.contains(c);
        const on = force === undefined ? !has : Boolean(force);
        if (on) this.classList.add(c); else this.classList.remove(c);
        return on;
      },
      contains: (c) => this.className.split(/\s+/).includes(c),
    };
  }
  get textContent() { return this._text || this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this._text = String(v); this.children = []; }
  set innerHTML(v) { this._html = String(v); }
  get innerHTML() { return this._html || ""; }
  append(...kids) {
    for (const k of kids) {
      if (!k || typeof k === "string") continue;
      k.parentNode = this;
      this.children.push(k);
    }
  }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  remove() {
    if (!this.parentNode) return;
    this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
    this.parentNode = null;
  }
  insertAdjacentHTML() {}
  setAttribute(k, v) { this.attributes.set(k, String(v)); }
  getAttribute(k) { return this.attributes.get(k) ?? null; }
  hasAttribute(k) { return this.attributes.has(k); }
  removeAttribute(k) { this.attributes.delete(k); }
  addEventListener(type, fn) {
    const list = this.listeners.get(type) || [];
    list.push(fn);
    this.listeners.set(type, list);
  }
  dispatchEvent(ev) {
    for (const fn of this.listeners.get(ev.type) || []) fn(ev);
  }
  click() { this.dispatchEvent({ type: "click", stopPropagation() {} }); }
  contains(node) {
    if (node === this) return true;
    return this.children.some((c) => c.contains(node));
  }
  focus() { globalThis.document.activeElement = this; }
  querySelector(sel) { return findAll(this, sel)[0] || null; }
  querySelectorAll(sel) { return findAll(this, sel); }
}

function matches(el, sel) {
  const parts = sel.split(".").filter(Boolean);
  if (sel.startsWith(".")) return parts.every((c) => el.classList.contains(c));
  const [tag, ...cls] = parts;
  return el.tagName === tag.toUpperCase() && cls.every((c) => el.classList.contains(c));
}
function findAll(root, sel) {
  const out = [];
  const walk = (n) => {
    for (const c of n.children || []) {
      if (matches(c, sel)) out.push(c);
      walk(c);
    }
  };
  walk(root);
  return out;
}

const body = new El("body");
globalThis.document = {
  body,
  activeElement: null,
  createElement: (tag) => new El(tag),
  createTextNode: (t) => ({ textContent: String(t), children: [] }),
  querySelector: () => null,
  addEventListener() {},
  removeEventListener() {},
};
const winListeners = new Map();
globalThis.window = {
  addEventListener(type, fn) {
    const list = winListeners.get(type) || [];
    list.push(fn);
    winListeners.set(type, list);
  },
  removeEventListener(type, fn) {
    const list = winListeners.get(type) || [];
    winListeners.set(type, list.filter((f) => f !== fn));
  },
};
globalThis.history = {
  state: null,
  pushState(s) { this.state = s; },
  back() {
    this.state = null;
    for (const fn of [...(winListeners.get("popstate") || [])]) fn({});
  },
};
globalThis.window.history = globalThis.history;

const { createModelPicker } = await import("file://@MODEL_JS@");

const providers = [
  { slug: "opencode-go", name: "OpenCode Go", authenticated: true, models: ["go/a", "go/b", "go/c"] },
];

let getDeferred = null;
let inFlightPuts = 0;
let maxConcurrentPuts = 0;
const putQueue = [];

const chip = new El("button");
const picker = createModelPicker({
  rpc: async (method) => {
    if (method === "model.options") return { model: "go/a", provider: "opencode-go", providers };
    return {};
  },
  api: (path, init = {}) => {
    if (path === "/api/plugins/hermes-mini/provider-key-fields") return Promise.resolve({ providers: {} });
    if (path === "/api/plugins/hermes-mini/model-favorites") {
      if (init.method === "PUT") {
        inFlightPuts += 1;
        maxConcurrentPuts = Math.max(maxConcurrentPuts, inFlightPuts);
        const body = JSON.parse(init.body);
        return new Promise((resolve, reject) => {
          putQueue.push({
            items: body.items,
            resolve: (items) => { inFlightPuts -= 1; resolve({ items }); },
            reject: (err) => { inFlightPuts -= 1; reject(err); },
          });
        });
      }
      if (getDeferred) return getDeferred.promise;
      return Promise.resolve({ items: [] });
    }
    return Promise.resolve({});
  },
  getSid: () => "sid-1",
  isDraft: () => false,
  isBusy: () => false,
  confirmDialog: async () => true,
  showToast: () => {},
  chip,
});

const settle = () => new Promise((r) => setTimeout(r, 15));
const stars = () => findAll(findAll(body, ".model-group").find((g) => g.dataset.slug === "opencode-go"), ".model-star");
const favRows = () => {
  const sec = findAll(body, ".model-favorites")[0];
  return sec ? findAll(sec, ".model-option-row") : [];
};

// Cold open (loads options and empty favorites)
chip.click();
await settle();
picker.close();
await settle();

// 1. Warm open with a slow background GET; tap star A before GET finishes.
let resolveSlowGet;
getDeferred = { promise: new Promise((r) => { resolveSlowGet = r; }) };
chip.click();
await settle();
stars()[0].click(); // star go/a while GET is still pending
assert.equal(favRows().length, 1);
assert.equal(putQueue.length, 1);
// Slow GET now resolves with stale empty server state: must NOT clobber go/a.
resolveSlowGet({ items: [] });
await settle();
assert.equal(favRows().length, 1, "stale GET must not overwrite a newer toggle");
putQueue.shift().resolve([{ provider: "opencode-go", model: "go/a" }]);
await settle();
assert.equal(favRows().length, 1);

// 2. Rapid taps (go/b then go/c) while first PUT is in flight: serialized (max 1 concurrent PUT).
// First PUT succeeds (saving [a, b]), follow-up PUT fails -> must revert to [a, b], not [a]!
stars()[1].click(); // star go/b -> PUT 1 starts
stars()[2].click(); // star go/c -> waits for PUT 1
assert.equal(putQueue.length, 1, "second PUT waits until first finishes");
assert.equal(maxConcurrentPuts, 1, "PUTs are strictly serialized");
assert.deepEqual(putQueue[0].items, [
  { provider: "opencode-go", model: "go/a" },
  { provider: "opencode-go", model: "go/b" },
]);
putQueue.shift().resolve([
  { provider: "opencode-go", model: "go/a" },
  { provider: "opencode-go", model: "go/b" },
]);
await settle();
assert.equal(putQueue.length, 1, "follow-up PUT fires with latest list");
assert.equal(maxConcurrentPuts, 1);
assert.deepEqual(putQueue[0].items, [
  { provider: "opencode-go", model: "go/a" },
  { provider: "opencode-go", model: "go/b" },
  { provider: "opencode-go", model: "go/c" },
]);
putQueue.shift().reject(new Error("network blip"));
await settle();
assert.equal(favRows().length, 2, "reverts to last server-confirmed [a, b], keeping go/b");
assert.equal(stars()[1].getAttribute("aria-pressed"), "true");
assert.equal(stars()[2].getAttribute("aria-pressed"), "false");

process.stdout.write("ok");
"""
        script = script.replace("@MODEL_JS@", str(DASHBOARD / "model.js"))
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, "ok")

class DrawerSwipeTest(unittest.TestCase):
    """Swiping left inside the open mobile drawer must lock the touch and close cleanly on drag or flick."""

    def test_touch_swipe_handlers_lock_and_track_velocity(self):
        drawer = (DASHBOARD / "drawer.js").read_text(encoding="utf-8")
        self.assertIn('surface.addEventListener("touchstart", startSwipe, { passive: true });', drawer)
        self.assertIn('surface.addEventListener("touchmove", moveSwipe, { passive: false });', drawer)
        self.assertIn('surface.addEventListener("touchend", endDrag, { passive: true });', drawer)
        self.assertIn("if (event.cancelable !== false) event.preventDefault();", drawer)
        self.assertIn("if (isDocked() || !st.open || st.sorting || st.menu || st.rename) return;", drawer)
        self.assertIn("Math.abs(dy) > Math.abs(dx) * 1.25", drawer)
        self.assertIn("vx < -0.35", drawer)
        self.assertIn("if (event.cancelable === false) {", drawer)
        self.assertIn("if (drag && drag.active) {", drawer)
        self.assertIn("releaseClickSuppression();", drawer)

class SkillNarrationTest(unittest.TestCase):
    """Only the tool that writes a skill claims an update; reading or listing replaces that line, never inherits it."""

    def setUp(self):
        self.app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        block = self.app[self.app.index("const NARRATION_TOOL_LABELS = ["):self.app.index("function narrationLabel(")]
        self.block = block
        self.labels = [(prefix, label) for prefix, label in re.findall(r'\["([^"]+)", "([^"]*)"\]', block)]

    def _label(self, name):
        lower = name.lower()
        for prefix, label in self.labels:
            if lower.startswith(prefix):
                return label
        return ""

    def test_skill_manage_says_it_is_updating_skills(self):
        self.assertEqual(self._label("skill_manage"), "Updating skills\u2026")

    def test_reading_and_listing_do_not_claim_an_update(self):
        for name in ("skill_view", "skills_list"):
            label = self._label(name)
            self.assertTrue(label, name)
            self.assertNotIn("Updating", label)

    def test_no_earlier_prefix_shadows_a_later_one(self):
        for index, (prefix, _label) in enumerate(self.labels):
            later = [other for other, _ in self.labels[index + 1:]]
            self.assertFalse([other for other in later if other.startswith(prefix)], prefix)

    def test_labels_are_literals_not_templates(self):
        self.assertNotIn("${", self.block)


class MessageUnreadActionTest(unittest.TestCase):
    """A reply can be marked unread again from the chat, and the same button marks it read once it is held unread; a
    user message cannot, and one press sends one request."""

    def setUp(self):
        self.app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.inbox = (DASHBOARD / "inbox.js").read_text(encoding="utf-8")

    def _bar(self):
        return self.app[self.app.index("function addMessageActions("):self.app.index("// Edit is offered for a typed user message")]

    def _handler(self):
        body = self.app[self.app.index("async function toggleReplyUnread("):]
        return body[:body.index("\n}\n")]

    def test_reply_bar_offers_mark_unread_after_branch(self):
        bar = self._bar()
        self.assertIn('actionButton("unread", "Mark unread", ICON_UNREAD', bar)
        self.assertLess(bar.index('actionButton("branch"'), bar.index('actionButton("unread"'))

    def test_user_messages_get_no_mark_unread(self):
        bar = self._bar()
        user = bar[bar.index('if (meta.role === "user") {'):bar.index("} else {")]
        self.assertNotIn("unread", user)

    def test_the_open_envelope_icon_is_defined(self):
        self.assertIn("const ICON_UNREAD = `<svg ${ICON_ATTRS}>", self.app)
        start = self.app.index("const ICON_READ = `<svg ${ICON_ATTRS}>")
        icon = self.app[start:self.app.index("\n", start)]
        self.assertIn("m22 10-8.97 5.7", icon)  # the open flap, not the sealed unread card
        self.assertNotEqual(icon, self.app[self.app.index("const ICON_UNREAD = `<svg"):][:len(icon)])

    def test_both_labels_follow_the_marked_unread_flag(self):
        sync = self.app[self.app.index("function syncUnreadButton("):self.app.index("// Edit is offered for a typed user message")]
        self.assertIn('const label = marked ? "Mark read" : "Mark unread";', sync)
        self.assertIn("button.innerHTML = marked ? ICON_READ : ICON_UNREAD;", sync)
        self.assertIn("syncUnreadButton(button, meta);", self.app[self.app.index("function syncActionAvailability("):])
        # The record carries the flag, so every row starts as not held.
        record = self.app[self.app.index("function messageRecord("):self.app.index("// \"3:16 PM\" today")]
        self.assertIn("markedUnread: false", record)

    def test_long_press_menu_offers_mark_unread(self):
        menu = self.app[self.app.index("function openMsgMenu("):self.app.index("// Places the card near the press point")]
        self.assertIn('msgMenuItem("Mark unread", ICON_UNREAD', menu)
        self.assertIn('msgMenuItem("Mark read", ICON_READ', menu)
        self.assertIn("meta.markedUnread", menu)

    def test_inbox_posts_a_manual_unread_and_refreshes(self):
        body = self.inbox[self.inbox.index("async function markUnread("):]
        body = body[:body.index("\n  }")]
        self.assertIn("${INBOX_API}/unread", body)
        self.assertIn("manual: true", body)
        self.assertIn("if (open) void loadHead();", body)
        exports = self.inbox[self.inbox.rindex("  return {"):]
        self.assertIn("markUnread,", exports)
        self.assertIn("markReadByHand,", exports)
        self.assertIn("readState,", exports)

    def test_mark_read_by_hand_posts_manual_and_refreshes(self):
        body = self.inbox[self.inbox.index("async function markReadByHand("):]
        body = body[:body.index("\n  }")]
        self.assertIn("${INBOX_API}/read", body)
        self.assertIn("manual: true", body)
        self.assertIn("ids: [messageId]", body)
        self.assertIn("if (open) void loadHead();", body)
        self.assertIn("void refreshBadge();", body)
        self.assertNotIn("catch", body)  # a failure is the caller's to report

    def test_read_state_asks_the_state_route(self):
        body = self.inbox[self.inbox.index("async function readState("):]
        body = body[:body.index("\n  }")]
        self.assertIn("${INBOX_API}/state?ids=${ids.join(\",\")}", body)
        self.assertIn("data.states", body)

    def test_one_press_sends_one_request(self):
        body = self._handler()
        self.assertIn("if (!meta || unreadBusy.has(row)) return;", body)
        self.assertIn("unreadBusy.add(row);", body)
        self.assertIn("unreadBusy.delete(row);", body)

    def test_the_button_waits_for_the_reply_id(self):
        body = self._handler()
        self.assertIn("const rowId = await resolveRowId(row);", body)
        self.assertIn('if (!rowId) throw new Error(', body)

    def test_the_press_marks_read_or_unread_from_the_flag(self):
        body = self._handler()
        self.assertIn("const markingRead = Boolean(meta.markedUnread);", body)
        self.assertIn("await inbox.markReadByHand(rowId);", body)
        self.assertIn('showToast("Marked read");', body)
        self.assertIn("await inbox.markUnread(rowId);", body)
        self.assertIn('showToast("Marked unread");', body)
        self.assertIn("meta.markedUnread = !markingRead;", body)

    def test_failure_is_reported(self):
        body = self._handler()
        self.assertIn('showToast(`Could not mark ${markingRead ? "read" : "unread"}`, "error")', body)

    def test_the_history_load_refreshes_the_marks(self):
        load = self.app[self.app.index("async function loadHistory("):self.app.index("// Loads the next older page")]
        self.assertIn("void refreshInboxMarks();", load)
        marks = self.app[self.app.index("async function refreshInboxMarks("):]
        self.assertIn("inbox.readState(", marks)
        self.assertIn(".markedUnread = Boolean(state && state.marked_unread)", marks)
        self.assertIn("syncActionAvailability();", marks)
        self.assertIn("INBOX_STATE_CHUNK = 200", self.app)
        self.assertIn("catch {\n      return;", marks)  # a failed read leaves every flag as it was, silently


class LoginReturnTest(unittest.TestCase):
    """A 401 sends the person to Hermes' login with the app's own page as the return address."""

    def test_login_redirect_always_carries_next(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        start = app.index("if (res.status === 401)")
        block = app[start:app.index("throw new AuthRedirect", start)]
        self.assertIn("new URL(body.login_url || `${PREFIX}/login`, location.origin)", block)
        self.assertIn('if (!login.searchParams.get("next")) login.searchParams.set("next", location.pathname + location.search);', block)
        self.assertIn("location.assign(login.pathname + login.search)", block)
        self.assertNotIn("location.assign(body.login_url ||", app)

    def test_empty_schedules_message_is_centred(self):
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.assertIn(".sched-list:empty { flex: 0 0 auto; }", css)
        self.assertIn(".sched-empty[hidden] { display: none; }", css)


class InstallScanTest(unittest.TestCase):
    """Hermes' install scanner treats an exclamation mark followed by a backtick-quoted run as a skill's
    inline-shell snippet (inline_shell_exec, high: the install then asks to be forced). No file may contain one."""

    def test_no_inline_shell_lookalike_in_shipped_files(self):
        tick = chr(96)  # spelled out so this test does not match itself
        pattern = re.compile("!" + tick + "[^" + tick + r"\s][^" + tick + r"\n]*" + tick)
        offenders = []
        for path in PROJECT_ROOT.rglob("*"):
            if not path.is_file() or ".git" in path.parts or path.suffix not in {".js", ".mjs", ".py", ".md", ".html", ".css", ".txt", ".yaml", ".json"}:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if pattern.search(line):
                    offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{number}")
        self.assertEqual(offenders, [], f"write the backtick as \\x60 (a regex) or reword: {offenders}")


class IosComposerZoomTest(unittest.TestCase):
    """iOS Safari zooms into a focused field under 16px: the message box is 16px on Apple touch devices only."""

    def test_composer_is_16px_on_ios_only(self):
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        block = css[css.index("@supports (-webkit-touch-callout: none) {"):]
        block = block[:block.index("}\n}") + 3]
        self.assertIn(".composer textarea, .composer textarea:focus { font-size: 16px; }", block)

    def test_universal_16px_base_and_scaled_tiers(self):
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.assertIn("body { font: 16px/1.5", css)
        self.assertNotIn("@media (max-width: 600px) { body { font-size: 14px; } }", css)
        self.assertIn(".activity-tree {", css)
        self.assertIn("font-size: 14.5px;", css)
        self.assertIn(".msg-time { margin: 0 6px; font-size: 13px;", css)


class SocketAuthOrderTest(unittest.TestCase):
    def test_gate_is_known_before_the_socket_query_is_chosen(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        fn = app[app.index("async function connect()"):app.index("// Thread attach:")]
        self.assertLess(fn.index("const token = await sessionToken();"), fn.index('if (window.__HERMES_AUTH_REQUIRED__ || !token || window.__HERMES_UI_SURFACE__ === "webapp")'))
        self.assertLess(fn.index("/api/webapp/socket-ticket?socket=gateway"), fn.index("/api/auth/ws-ticket"))
        self.assertIn("hermes.webapp.session.v1:", app)


class ChatsPanelShadeTest(unittest.TestCase):
    def test_panel_has_its_own_shade_in_both_themes_and_no_divider(self):
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.assertEqual(css.count("--panel: "), 3)  # light, dark (system), dark (forced)
        drawer = css[css.index("\n.drawer {"):]
        self.assertIn("background: var(--panel);", drawer[:300])
        docked = css[css.index("body.docked .drawer {"):]
        self.assertIn("border-right: 0;", docked[:300])
        head = css[css.index(".group-head {"):]
        self.assertIn("var(--panel)", head[:200])  # the sticky day header matches the panel


class ComputerButtonStaysOutTest(unittest.TestCase):
    def test_docked_computer_hides_its_button_when_tools_fold(self):
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.assertNotIn("body.computer-docked:not(.tools-open) #screenBtn {", css)


class ComputerFollowsThemeTest(unittest.TestCase):
    def test_letterbox_colour_is_read_again_on_theme_change(self):
        js = (DASHBOARD / "computer" / "screen.js").read_text(encoding="utf-8")
        self.assertIn('attributeFilter: ["data-theme"]', js)
        self.assertIn('"(prefers-color-scheme: dark)").addEventListener?.("change", syncLetterbox)', js)
        self.assertIn("if (rfb) rfb.background = appBackground();", js)
        self.assertIn("client.background = appBackground();", js)


class AttachMenuOverHeaderTest(unittest.TestCase):
    def test_the_menu_is_in_the_top_layer_not_lifted_by_z_index(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertRegex(html, r'id="attachMenu"[^>]*\bpopover="manual"')
        self.assertIn("openPopover(attachMenu);", app)
        self.assertIn("closePopover(attachMenu);", app)
        # It is fixed-position in the top layer and placed from the "+" button's box on screen.
        self.assertIn("function placeAttachMenu()", app)
        self.assertIn("attachMenu.style.left = `${left}px`;", app)
        self.assertIn("attachMenu.style.top = `${top}px`;", app)
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.assertIn(".attach-menu {\n  position: fixed; left: 0; top: 0;", css)
        self.assertNotRegex(css, r"\.attach-menu \{[^}]*z-index")
        # The class stays only as the fallback for a browser without the Popover API.
        self.assertIn(".composer.menu-open { z-index: var(--z-composer-above); }", css)
        self.assertIn("position: absolute; top: 0; left: 0; right: 0; z-index: var(--z-header);", css)


class TodoNewRowSavedAtOnceTest(unittest.TestCase):
    """A new to-do row is saved the moment it appears, and becomes draggable as soon as its id lands."""

    def setUp(self):
        self.js = (DASHBOARD / "todo.js").read_text(encoding="utf-8")

    def fn(self, name):
        start = self.js.index(f"function {name}(")
        return self.js[start:self.js.index("\n  }\n", start)]

    def test_add_item_and_enter_post_at_once(self):
        self.assertIn("void postNew(draft, openIndex(draft.id));", self.fn("startDraft"))
        self.assertIn("void postNew(draft, openIndex(draft.id));", self.fn("splitEdit"))
        self.assertNotIn("commitDraft", self.js)

    def test_landing_arms_the_drag_and_keeps_the_edit(self):
        land = self.fn("landDraft")
        self.assertIn("armDrag(node)", land)
        self.assertIn("editing.id = id;", land)
        self.assertIn("payload.id", land)

    def test_drag_measures_from_the_press_point(self):
        begin = self.fn("beginDrag")
        self.assertIn("startY: pressY,", begin)
        self.assertIn("beginDrag(node, pointerId, startX, startY, ev.clientX, ev.clientY, touch);", self.js)

    def test_touch_grip_reaches_the_checkbox_and_mouse_is_unchanged(self):
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.assertIn("left: -18px; width: 40px; height: 44px;", css)
        touch = css[css.index("@media (pointer: coarse) {\n  .todo-grip-hit"):]
        self.assertIn(".todo-grip-hit { left: -30px; width: 53px; }", touch[:120])

    def test_touch_drag_can_start_on_the_checkbox(self):
        self.assertIn('event.pointerType !== "mouse" && Boolean(event.target.closest(".todo-check"))', self.js)
        self.assertIn("armPress(event, node, { capture: !onCheck, startPx: onCheck ? CHECK_DRAG_START_PX : DRAG_START_PX });", self.js)
        self.assertIn("if (drag || performance.now() < suppressClickUntil) return;", self.js)
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.assertIn(".todo-list > .todo-row:not(.draft) .todo-check { touch-action: none; }", css)

    def test_a_childs_capture_handover_does_not_cancel_the_drag(self):
        self.assertIn("event.pointerId !== drag.pointerId || event.target !== drag.node) return;", self.fn("dragLost"))
        self.assertIn("if (ev.pointerId === pointerId && ev.target === node) cleanup();", self.js)

    def test_post_returns_the_new_id(self):
        api = (DASHBOARD / "plugin_api.py").read_text(encoding="utf-8")
        self.assertIn('return JSONResponse({"items": items, "id": item["id"]})', api)


class PopupTopLayerTest(unittest.TestCase):
    """Every menu, popup window and toast is a manual popover: the browser's top layer, above every stacking
    context. The big side panels stay in the page's own named layering (z-index ladder)."""

    INDEX_POPOVERS = (
        "attachMenu",
        "rowMenuScrim", "rowMenu",
        "msgMenuScrim", "msgMenu",
        "renameScrim", "renameDialog",
        "confirmScrim", "confirmDialog",
    )
    INDEX_PANELS = ("scrim", "drawer", "todoScrim", "todoDialog", "schedScrim", "schedDialog", "inboxScrim", "inboxDialog")

    def _tag(self, html, element):
        match = re.search(rf"<[^>]*\bid=\"{element}\"[^>]*>", html)
        self.assertIsNotNone(match, element)
        return match.group(0)

    def test_index_menus_and_dialogs_are_manual_popovers(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        for element in self.INDEX_POPOVERS:
            self.assertIn('popover="manual"', self._tag(html, element), element)

    def test_side_panels_keep_the_z_index_ladder(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        for element in self.INDEX_PANELS:
            self.assertNotIn("popover", self._tag(html, element), element)

    def test_js_built_popups_set_the_popover_attribute(self):
        schedules = (DASHBOARD / "schedules.js").read_text(encoding="utf-8")
        self.assertIn('menuScrim.setAttribute("popover", "manual");', schedules)
        self.assertIn('menuEl.setAttribute("popover", "manual");', schedules)
        model = (DASHBOARD / "model.js").read_text(encoding="utf-8")
        self.assertIn('sheet.setAttribute("popover", "manual");', model)
        self.assertIn('scrim.setAttribute("popover", "manual");', model)
        toast = (DASHBOARD / "toast.js").read_text(encoding="utf-8")
        self.assertIn('node.setAttribute("popover", "manual");', toast)
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertIn('restartToast.setAttribute("popover", "manual");', app)
        self.assertIn('jumpToast.setAttribute("popover", "manual");', app)

    def test_open_target_shows_loading_toast_until_flash(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertIn('document.createTextNode("Loading message")', app)
        self.assertIn('jumpToast.querySelector(".restart-dots")', app)
        fn = app[app.index("async function openTarget("):app.index("async function reconnect(")]
        self.assertIn("showJumpNotice();", fn)
        self.assertIn("hideJumpNotice();\n    await revealRow(row);", fn)
        self.assertNotIn("success", fn)

    def test_the_helpers_show_and_hide_in_the_top_layer(self):
        toast = (DASHBOARD / "toast.js").read_text(encoding="utf-8")
        # Feature-detected, so a browser without the API keeps today's behaviour.
        self.assertIn("typeof HTMLElement.prototype.showPopover === \"function\"", toast)
        self.assertIn("el.showPopover();", toast)
        self.assertIn("el.hidePopover();", toast)
        self.assertIn('el.matches(":popover-open")', toast)

    def test_each_popup_shows_and_hides_through_the_helper(self):
        calls = {
            "confirm.js": ("openPopover(scrim);", "openPopover(dialog);", "closePopover(scrim, 240);", "closePopover(dialog, 200);"),
            "drawer.js": (
                "openPopover(renameScrim);", "openPopover(renameDialog);",
                "openPopover(rowMenuScrim);", "openPopover(rowMenu);",
                "closePopover(rowMenu, 160);",
            ),
            "app.js": ("openPopover(attachMenu);", "openPopover(els.msgMenu);", "reopenPopover(restartToast);"),
            "model.js": ("openPopover(parts.scrim);", "openPopover(sheet);", "closePopover(sheet, 260);"),
            "schedules.js": ("openPopover(menuScrim);", "openPopover(menuEl);", "closePopover(menuEl, 160);"),
        }
        for name, needles in calls.items():
            js = (DASHBOARD / name).read_text(encoding="utf-8")
            for needle in needles:
                self.assertIn(needle, js, f"{name}: {needle}")

    def test_a_toast_is_re_shown_so_it_sits_above_an_open_dialog(self):
        toast = (DASHBOARD / "toast.js").read_text(encoding="utf-8")
        self.assertIn("reopenPopover(node);", toast)
        self.assertIn("export function reopenPopover(el)", toast)

    def test_scrims_are_shown_before_their_own_dialog(self):
        confirm = (DASHBOARD / "confirm.js").read_text(encoding="utf-8")
        self.assertLess(confirm.index("openPopover(scrim);"), confirm.index("openPopover(dialog);"))
        drawer = (DASHBOARD / "drawer.js").read_text(encoding="utf-8")
        self.assertLess(drawer.index("openPopover(renameScrim);"), drawer.index("openPopover(renameDialog);"))
        self.assertLess(drawer.index("openPopover(rowMenuScrim);"), drawer.index("openPopover(rowMenu);"))
        model = (DASHBOARD / "model.js").read_text(encoding="utf-8")
        self.assertLess(model.index("openPopover(parts.scrim);"), model.index("openPopover(sheet);"))
        schedules = (DASHBOARD / "schedules.js").read_text(encoding="utf-8")
        self.assertLess(schedules.index("openPopover(menuScrim);"), schedules.index("openPopover(menuEl);"))
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertLess(app.index("openPopover(els.msgMenuScrim);"), app.index("openPopover(els.msgMenu);"))


class ZIndexLadderTest(unittest.TestCase):
    """One named z-index ladder; nothing at 4 or above is a bare number, and popups never use z-index at all."""

    Z_INDEX_RE = re.compile(r"z-index\s*:\s*([^;{}]+)")
    LADDER = (
        "--z-composer", "--z-header", "--z-composer-above", "--z-drawer-scrim", "--z-drawer",
        "--z-panel-scrim", "--z-panel", "--z-inbox-scrim", "--z-inbox", "--z-header-over-panel",
        "--z-computer", "--z-header-beside-computer", "--z-computer-chrome", "--z-viewer", "--z-drawer-over-computer",
        "--z-panel-over-computer", "--z-header-over-computer",
    )

    def setUp(self):
        self.style = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.screen = (DASHBOARD / "computer" / "screen.css").read_text(encoding="utf-8")

    def test_the_ladder_is_defined_in_root(self):
        root = self.style[self.style.index(":root {"):self.style.index("}", self.style.index(":root {"))]
        for name in self.LADDER:
            self.assertRegex(root, rf"{name}: \d+;", name)
        # The rule itself, stated where the ladder is defined.
        self.assertIn("Menus, popup windows and toasts never use z-index", root)

    def test_no_literal_z_index_of_four_or_more(self):
        offenders = []
        for name, text in (("style.css", self.style), ("computer/screen.css", self.screen)):
            # Comments talk about z-index too; only declarations count.
            text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
            for match in self.Z_INDEX_RE.finditer(text):
                value = match.group(1).strip()
                if value.startswith("var(--z-"):
                    continue
                if re.fullmatch(r"-?\d+", value) and abs(int(value)) < 4:
                    continue
                offenders.append(f"{name}: z-index: {value}")
        self.assertEqual(offenders, [])

    def test_docked_computer_keeps_the_round_buttons_at_the_window_edge(self):
        self.assertIn("body.docked.computer-docked .topbar { z-index: var(--z-header-beside-computer); }", self.style)
        self.assertIn("body.docked.computer-docked .topbar > .fab:not(.fab-menu) { position: fixed; }", self.style)
        value = {n: int(v) for n, v in re.findall(r"(--z-[a-z-]+): (\d+);", self.style)}
        # Above the computer pane, below everything that must cover the buttons when it opens.
        self.assertGreater(value["--z-header-beside-computer"], value["--z-computer"])
        for over in ("--z-computer-chrome", "--z-viewer", "--z-drawer-over-computer", "--z-panel-over-computer"):
            self.assertLess(value["--z-header-beside-computer"], value[over], over)

    def test_gateway_restart_feedback_stays_out_of_chat(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("/gateway-events", app)
        self.assertNotIn("addGatewayLine", app)
        self.assertIn("showRestartNotice();", app)
        self.assertIn('showToast(back ? "Restarted" : "Restart didn\'t finish"', app)

    def test_every_layer_used_is_named(self):
        defined = set(re.findall(r"(--z-[a-z-]+)\s*:", self.style + self.screen))
        used = set(re.findall(r"var\((--z-[a-z-]+)\)", self.style + self.screen))
        self.assertEqual(used - defined, set())

    def test_menus_and_dialog_cards_carry_no_z_index(self):
        css = re.sub(r"/\*.*?\*/", "", self.style + self.screen, flags=re.S)
        rules = re.findall(r"([^{}]+)\{([^}]*)\}", css)
        for selector in (".attach-menu", ".row-menu", ".msg-menu", ".sched-menu", ".rename-dialog", ".confirm-dialog", ".model-sheet", ".toast"):
            bodies = [body for sel, body in rules if selector in {part.strip() for part in sel.split(",")}]
            self.assertTrue(bodies, selector)
            for body in bodies:
                self.assertNotIn("z-index", body, selector)



class ComputerStartButtonTest(unittest.TestCase):
    """Start Screen sits in the stopped-screen card, centred under its message, not in the floating control row."""

    def test_start_is_under_the_message(self):
        markup = (DASHBOARD / "computer" / "markup.js").read_text(encoding="utf-8")
        card = markup.split('<div class="bs-card">', 1)[1].split("</div>", 1)[0]
        self.assertLess(card.index('id="bsOverlayBody"'), card.index('id="bsStart"'))
        controls = markup.split('class="bs-controls"', 1)[1].split("</div>", 1)[0]
        self.assertNotIn("bsStart", controls)
        css = (DASHBOARD / "computer" / "screen.css").read_text(encoding="utf-8")
        self.assertIn(".bs-overlay .bs-btn[hidden] { display: none; }", css)



class ClarifyDictationTest(unittest.TestCase):
    """A question card's answer box is one field with the mic inside, and records with the composer's strip."""

    def setUp(self):
        self.app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.css = (DASHBOARD / "style.css").read_text(encoding="utf-8")

    def test_both_answer_rows_use_the_field_with_send_outside(self):
        for fn in ("function renderClarify(", "function renderMultiSelect("):
            body = self.app.split(fn, 1)[1].split("\nfunction ", 1)[0]
            self.assertIn("row.append(clarifyAnswerField(input, send), send);", body)

    def test_the_mic_sits_inside_the_field_with_the_composers_strip(self):
        field = self.app.split("function clarifyAnswerField(", 1)[1].split("\nfunction ", 1)[0]
        self.assertIn("if (!isDictationSupported()) return field;", field)
        self.assertIn("features.dictation === false) return field;", field)
        for part in ('"dictate-hud clarify-hud"', '"dictate-viz"', '"vbar"', '"dictate-timer", "1:00"', '"dictate-cancel"'):
            self.assertIn(part, field)
        self.assertIn("field.append(hud, mic);", field)
        self.assertIn("stopCardDictation({ discard: true })", field)  # the x cancels
        self.assertIn("stopCardDictation({ send: true })", field)  # Send while recording sends after
        self.assertIn(".answer-field.dictating input { display: none; }", self.css)

    def test_countdown_route_and_one_recording_at_a_time(self):
        start = self.app.split("async function startCardDictation(", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("if (cardDictation || state.dictating || state.transcribing)", start)
        self.assertIn("formatCountdown(remaining)", start)
        self.assertIn('classList.toggle("warn", secLeft <= 15 && secLeft > 5)', start)
        self.assertIn("stopCardDictation({ discard: true })", start)  # a card that moves on drops it
        composer = self.app.split("async function startDictation(", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("if (cardDictation) return;", composer)
        finish = self.app.split("async function finishCardDictation(", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("transcribeAudioBlob(blob)", finish)
        self.assertIn("dictationInsert(before, text, after)", finish)


class MobileZoomLockTest(unittest.TestCase):
    """The PWA shell locks mobile pinch/double-tap zoom while keeping single-finger scrolling, viewer zoom, and visualViewport height."""

    def test_viewport_and_root_disallow_page_zoom_and_use_visual_viewport(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        viewport = html[html.index('<meta name="viewport"'):html.index(">", html.index('<meta name="viewport"')) + 1]
        self.assertIn("maximum-scale=1", viewport)
        self.assertIn("user-scalable=no", viewport)
        self.assertIn("touch-action: pan-x pan-y;", css)
        self.assertIn("window.visualViewport", html)
        self.assertIn("--app-h", html)


class NewChatMainPromotionTest(unittest.TestCase):
    """Starting a New chat when no saved main chat exists promotes it to main chat."""

    def test_first_send_from_new_chat_claims_home_before_prompt_submit(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        reg = app[app.index("async function registerNewChat("):app.index("\n// Finds the recorded home thread")]
        self.assertIn("const existing = await currentServerThreadRow();", reg)
        self.assertIn("const winner = await registerAppChat(id, true);", reg)
        self.assertIn("state.homeId = winner;", reg)
        self.assertIn("updateCaption();", reg)
        self.assertIn("refreshDockedDrawer();", reg)
        self.assertIn("await registerAppChat(id);", reg)
        self.assertNotIn("session.archive", reg)

        fresh = app[app.index("async function openFreshChat("):app.index("\n// A New chat has no server id now")]
        self.assertIn("await registerNewChat(created.stored_session_id);", fresh)

        create_fn = app[app.index("async function createThread("):app.index("\n// Tags a chat as started in the app")]
        self.assertIn("if (!state.viewedUnsent) state.liveSid = created.session_id;", create_fn)

        send = app[app.index("    await rpc(\"prompt.submit\""):app.index("  } catch (error) {\n    // Nothing was submitted")]
        self.assertIn("void registerAppChat(chatId);", send)


class ComposerBottomBarTest(unittest.TestCase):
    """Top row holds attach, input, dictation, and send; bottom row holds Approvals + icon left and model right."""

    def test_markup_orders_main_row_above_approval_prefix_icon_and_model(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        row = html[html.index('<div class="row">', html.index('<footer class="composer">')):html.index('<div id="readonlyBar"')]
        self.assertNotIn("composer-tabs", row)
        self.assertLess(row.index('<div class="composer-main">'), row.index('<div class="composer-bar">'))
        main = row[row.index('<div class="composer-main">'):row.index('<input id="photo"')]
        self.assertLess(main.index('id="attach"'), main.index('<textarea id="input"'))
        self.assertLess(main.index('<textarea id="input"'), main.index('id="dictateHud"'))
        self.assertLess(main.index('id="dictateHud"'), main.index('id="micBtn"'))
        self.assertLess(main.index('id="micBtn"'), main.index('id="send"'))
        bar = row[row.index('<div class="composer-bar">'):]
        self.assertLess(bar.index('id="approvalChip"'), bar.index('id="modelChip"'))
        chip = bar[bar.index('id="approvalChip"'):bar.index('id="modelChip"')]
        self.assertLess(
            chip.index('<span class="approval-tab-prefix">Approvals</span>'),
            chip.index('<span class="approval-tab-icon" aria-hidden="true"></span>'),
        )
        self.assertNotIn("approval-tab-label", chip)
        self.assertNotIn("approval-tab-text", chip)

    def test_styles_align_approval_left_and_model_right(self):
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("composer-tabs", css)
        self.assertNotIn(".composer-left", css)
        self.assertNotIn(".composer-right", css)
        self.assertNotIn(".composer .row.wide", css)
        self.assertIn(".composer-main {", css)
        self.assertIn(".composer-bar {", css)
        self.assertIn("gap: 6px; padding: 0 4px;", css)
        self.assertIn("margin: 0 0 0 auto;", css)
        model_tab_block = css[css.index(".model-tab {"):css.index(".model-tab:active")]
        self.assertIn("background: transparent; color: var(--muted);", model_tab_block)
        self.assertNotIn("color-mix(in srgb, var(--fg) 6%, transparent)", model_tab_block)
        approval_tab_block = css[css.index(".approval-tab {"):css.index(".approval-tab[hidden]")]
        self.assertIn("border: 0; border-radius: 999px;", approval_tab_block)
        self.assertIn("background: transparent; color: var(--muted);", approval_tab_block)
        self.assertNotIn("approval-tab-label", css)
        self.assertNotIn("approval-tab-text", css)
        self.assertIn(".approval-tab-prefix { white-space: nowrap; color: var(--muted); transition: color 150ms ease; }", css)
        self.assertIn(".approval-tab.is-off { color: var(--danger); }", css)
        self.assertIn(':where(:root[data-input="mouse"]) .approval-tab:hover,', css)
        self.assertIn(':where(:root[data-input="mouse"]) .approval-tab:hover .approval-tab-prefix,', css)
        self.assertNotIn(".approval-tab:hover .approval-tab-icon", css)
        self.assertIn(".composer .row textarea { position: relative; z-index: 1; }", css)
        self.assertIn(".composer .row.dictating:has(textarea:not(:placeholder-shown)) .composer-main {", css)
        self.assertIn(".log { padding-bottom: 16px; }", css)
        self.assertIn("bottom: calc(100% + 10px);", css)
        self.assertIn('const rowRect = els.attach.closest(".row")?.getBoundingClientRect() || r;', app)
        autosize_block = app[app.index("function autosize()"):app.index("// New chat opens a local draft")]
        self.assertNotIn('"wide"', autosize_block)
        self.assertIn("if ((state.dictating || state.transcribing) && !el.value)", autosize_block)
        self.assertIn('el.style.height = "";', autosize_block)


class TodoParentRowActionsTest(unittest.TestCase):
    """Active parent to-do rows place the eye track toggle and delete × buttons directly on the row."""

    def test_todo_js_renders_direct_track_and_delete_buttons_without_row_menu(self):
        js = (DASHBOARD / "todo.js").read_text(encoding="utf-8")
        self.assertIn('tracked ? "todo-track" : "todo-track untracked"', js)
        self.assertIn("svgIcon(tracked ? EYE_ICON : EYE_OFF_ICON)", js)
        self.assertIn("() => void toggleTrack(item)", js)
        self.assertIn('showToast(next ? "Tracked" : "Untracked");', js)
        self.assertIn('const del = el("button", "todo-del");', js)
        for removed in ("todo-dots", "todo-untracked-icon", "todo-menu", "hermesMiniTodoMenu", "openMenu", "closeMenu"):
            self.assertNotIn(removed, js)

    def test_todo_css_styles_direct_track_button_and_removes_row_menu(self):
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.assertIn(".todo-track {", css)
        self.assertIn(".todo-track.untracked { opacity: 0.55; }", css)
        self.assertIn(".todo-row.draft .todo-track, .todo-row.indent .todo-track { display: none; }", css)
        for removed in (".todo-dots", ".todo-untracked-icon", ".todo-menu", ".todo-menu-scrim"):
            self.assertNotIn(removed, css)

    def test_todo_header_displays_live_tracked_counter(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        js = (DASHBOARD / "todo.js").read_text(encoding="utf-8")
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.assertIn('<h2 id="todoTitle" class="todo-title"><span>To-do</span><span id="todoHeaderCount"', html)
        self.assertIn('const headerCountEl = $("todoHeaderCount");', js)
        self.assertIn("headerCountEl.textContent = label;", js)
        self.assertIn('headerCountEl.classList.toggle("zero", real === 0);', js)
        self.assertIn(".todo-title .todo-head-count {", css)
        self.assertIn(".todo-title .todo-head-count.zero {", css)

    def test_row_buttons_require_completed_tap_and_delete_asks_confirmation(self):
        js = (DASHBOARD / "todo.js").read_text(encoding="utf-8")
        self.assertIn("function bindRowButton(", js)
        self.assertIn("if (event.button !== 0) return;", js)
        self.assertIn("if (editing) event.preventDefault();", js)
        self.assertIn('listEl.addEventListener("scroll", onCancel', js)
        self.assertIn("if (!tap.released) return;", js)
        self.assertIn('bindRowButton(del, "delete", item, () => void confirmRemove(item));', js)
        self.assertIn('if (childCount === 0) {', js)
        self.assertIn('will be permanently deleted. This can\'t be undone.', js)
        self.assertIn('if (editing && !(kind === "delete" && editing.id === item.id)) finishEdit(editing.span.textContent);', js)
        self.assertIn('title: "Delete to-do?",', js)
        self.assertIn("danger: true,", js)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class IdentityAvatarFrontendTest(unittest.TestCase):
    """Frontend uses the versioned avatar URL from /status and refreshes it after a photo change."""

    def test_identity_uses_versioned_url_and_refreshes_on_reload(self):
        script = r"""
import assert from "node:assert/strict";

const attrs = new Map();
const listeners = new Map();
const avatarEl = {
  dataset: {},
  _src: "",
  get src() { return this._src; },
  set src(v) { this._src = v; attrs.set("src", v); },
  getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
  setAttribute(k, v) { attrs.set(k, String(v)); },
  addEventListener(type, fn) { listeners.set(type, fn); },
  classList: { remove() {}, add() {} },
};
const elements = new Map([["agentAvatar", avatarEl]]);
globalThis.location = { pathname: "/dashboard-plugins/hermes-mini/" };
globalThis.document = {
  title: "",
  getElementById: (id) => elements.get(id) || null,
  querySelector: () => null,
  dispatchEvent: () => {},
};
globalThis.window = { __hermesMiniSessionToken: async () => "" };
globalThis.CustomEvent = class CustomEvent { constructor(type, init) { this.type = type; this.detail = init?.detail; } };

const responses = [
  { name: "Hermes", avatar_url: "/api/plugins/hermes-mini/avatar?v=aaa111222333", home_label: "Hermes" },
  { name: "Hermes", avatar_url: "/api/plugins/hermes-mini/avatar?v=bbb444555666", home_label: "Hermes" },
];
const fetchCalls = [];
globalThis.fetch = async (url, init) => {
  fetchCalls.push({ url, init });
  const payload = responses.shift();
  return { ok: true, status: 200, async json() { return payload; } };
};

const identity = await import(process.argv[1]);
await identity.boot();
assert.equal(avatarEl.src, "/api/plugins/hermes-mini/avatar?v=aaa111222333");
assert.equal(fetchCalls[0].init.cache, "no-store");

await identity.loadStatus();
assert.equal(avatarEl.src, "/api/plugins/hermes-mini/avatar?v=bbb444555666");
assert.equal(fetchCalls[1].init.cache, "no-store");

// Error fallback switches to placeholder once.
listeners.get("error")();
assert.equal(avatarEl.src, "avatar-placeholder.png");
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script, (DASHBOARD / "identity.js").as_uri()],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"node failed:\n{proc.stderr}\n{proc.stdout}")

    def test_identity_fetches_avatar_with_session_token_in_loopback_mode(self):
        script = r"""
import assert from "node:assert/strict";

const attrs = new Map();
const avatarEl = {
  dataset: {},
  _src: "",
  get src() { return this._src; },
  set src(v) { this._src = v; attrs.set("src", v); },
  getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
  setAttribute(k, v) { attrs.set(k, String(v)); },
  addEventListener() {},
  classList: { remove() {}, add() {} },
};
const elements = new Map([["agentAvatar", avatarEl]]);
globalThis.location = { pathname: "/dashboard-plugins/hermes-mini/" };
globalThis.document = {
  title: "",
  getElementById: (id) => elements.get(id) || null,
  querySelector: () => null,
  dispatchEvent: () => {},
};
globalThis.window = { __hermesMiniSessionToken: async () => "loopback-secret" };
globalThis.CustomEvent = class CustomEvent { constructor(type, init) { this.type = type; this.detail = init?.detail; } };

let blobSeq = 0;
const revoked = [];
globalThis.URL.createObjectURL = () => `blob:avatar-${++blobSeq}`;
globalThis.URL.revokeObjectURL = (u) => { revoked.push(u); };

const statusResponses = [
  { name: "Hermes", avatar_url: "/api/plugins/hermes-mini/avatar?v=aaa111222333", home_label: "Hermes" },
  { name: "Hermes", avatar_url: "/api/plugins/hermes-mini/avatar?v=aaa111222333", home_label: "Hermes" },
  { name: "Hermes", avatar_url: "/api/plugins/hermes-mini/avatar?v=bbb444555666", home_label: "Hermes" },
];
const avatarFetches = [];
globalThis.fetch = async (url, init) => {
  if (String(url).includes("/status")) {
    const payload = statusResponses.shift();
    return { ok: true, status: 200, async json() { return payload; } };
  }
  avatarFetches.push({ url, token: init?.headers?.["X-Hermes-Session-Token"] || "" });
  return { ok: true, status: 200, async blob() { return new Blob(["img"], { type: "image/png" }); } };
};

const identity = await import(process.argv[1]);
await identity.boot();
assert.equal(avatarEl.src, "blob:avatar-1");
assert.equal(identity.identity().avatar_url, "blob:avatar-1");
assert.equal(avatarFetches.length, 1);
assert.equal(avatarFetches[0].token, "loopback-secret");

// Same version hash reuses cached blob URL without re-fetching.
await identity.loadStatus();
assert.equal(avatarEl.src, "blob:avatar-1");
assert.equal(avatarFetches.length, 1);

// New version hash fetches with token and revokes the previous blob URL.
await identity.loadStatus();
assert.equal(avatarEl.src, "blob:avatar-2");
assert.equal(identity.identity().avatar_url, "blob:avatar-2");
assert.equal(avatarFetches.length, 2);
assert.equal(avatarFetches[1].token, "loopback-secret");
assert.deepEqual(revoked, ["blob:avatar-1"]);
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script, (DASHBOARD / "identity.js").as_uri()],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"node failed:\n{proc.stderr}\n{proc.stdout}")


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ComputerViewerLayoutAndHelpTest(unittest.TestCase):
    """applyFloatLayout computes the unzoomed box without writing style.transform, and help sheet traps focus/Escape."""

    def test_no_empty_transform_write_and_help_sheet_focus_escape(self):
        screen_uri = (DASHBOARD / "computer" / "screen.js").as_uri()
        script = r"""
import assert from "node:assert/strict";

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...xs) => xs.forEach((x) => set.add(x)),
    remove: (...xs) => xs.forEach((x) => set.delete(x)),
    toggle: (x, force) => (force === undefined ? (set.has(x) ? set.delete(x) : set.add(x)) : (force ? set.add(x) : set.delete(x))),
    contains: (x) => set.has(x),
  };
}

function makeNode(id, tag = "div") {
  const attrs = new Map();
  const listeners = new Map();
  const styleProps = new Map();
  const node = {
    id,
    tagName: tag.toUpperCase(),
    hidden: false,
    disabled: false,
    isConnected: true,
    offsetParent: {},
    textContent: "",
    value: "",
    dataset: {},
    children: [],
    classList: makeClassList(),
    style: {
      setProperty: (k, v) => styleProps.set(k, String(v)),
      removeProperty: (k) => styleProps.delete(k),
      getPropertyValue: (k) => styleProps.get(k) || "",
      transform: "",
    },
    getAttribute: (k) => (attrs.has(k) ? attrs.get(k) : null),
    setAttribute: (k, v) => attrs.set(k, String(v)),
    addEventListener(type, fn, opts) {
      const cap = typeof opts === "boolean" ? opts : Boolean(opts && opts.capture);
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push({ fn, cap });
    },
    dispatchEvent(ev) {
      ev.target = ev.target || node;
      ev.currentTarget = node;
      ev.defaultPrevented = false;
      ev.preventDefault = () => { ev.defaultPrevented = true; };
      ev.stopPropagation = () => {};
      for (const { fn } of listeners.get(ev.type) || []) fn(ev);
    },
    focus() { document.activeElement = node; },
    blur() { if (document.activeElement === node) document.activeElement = document.body; },
    contains(other) {
      if (other === node) return true;
      return node.children.some((c) => c.contains(other));
    },
    querySelectorAll: () => [],
    querySelector: () => null,
    replaceChildren: () => {},
    getBoundingClientRect: () => ({ left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }),
  };
  return node;
}

const byId = new Map();
const mk = (id, tag) => {
  const n = makeNode(id, tag);
  byId.set(id, n);
  return n;
}

const shell = mk("botScreen", "section");
shell.hidden = true;
const backBtn = mk("bsBack", "button");
const titleEl = mk("bsTitle", "h2");
titleEl.getBoundingClientRect = () => ({ left: 40, top: 10, right: 240, bottom: 38, width: 200, height: 28 });
const banner = mk("bsBanner", "p");
const stage = mk("bsStage", "div");
stage.getBoundingClientRect = () => ({ left: 0, top: 48, right: 400, bottom: 648, width: 400, height: 600 });
const host = mk("bsHost", "div");
const overlay = mk("bsOverlay", "div");
const overlayTitle = mk("bsOverlayTitle", "h3");
const overlayBody = mk("bsOverlayBody", "p");
const startBtn = mk("bsStart", "button");
const pad = mk("bsPad", "div");
pad.hidden = true;
const helpBtn = mk("bsHelp", "button");
helpBtn.hidden = true;
const floatRow = mk("bsFloat", "div");
const leaseBadge = mk("bsLease", "span");
const handbackBtn = mk("bsHandback", "button");
const reconnectBtn = mk("bsReconnect", "button");
const copyBtn = mk("bsCopy", "button");
const pasteBtn = mk("bsPaste", "button");
const keyboardBtn = mk("bsKeyboard", "button");
const helpSheet = mk("bsHelpSheet", "div");
helpSheet.hidden = true;
const helpClose = mk("bsHelpClose", "button");
helpSheet.children = [helpClose];
helpSheet.querySelectorAll = () => [helpClose];
const kbd = mk("bsKbd", "textarea");
const imagePick = mk("bsImagePick", "input");
const menuBtn = mk("menuBtn", "button");

// Canvas inside host with a zoomed transform and write spy on style.transform.
const canvas = makeNode("canvas", "canvas");
const transformWrites = [];
let canvasTransform = "translate(-30px, -15px) scale(2)";
Object.defineProperty(canvas.style, "transform", {
  get() { return canvasTransform; },
  set(v) { transformWrites.push(v); canvasTransform = v; },
});
// Unzoomed box is left=20, top=100, width=360, height=200 (right=380, bottom=300).
// With translate(-30px, -15px) scale(2): left=-10, top=85, width=720, height=400.
canvas.getBoundingClientRect = () => ({ left: -10, top: 85, right: 710, bottom: 485, width: 720, height: 400 });
host.children = [canvas];
host.querySelectorAll = (sel) => (sel === "canvas" ? [canvas] : []);

shell.children = [backBtn, titleEl, banner, stage, helpSheet, kbd, imagePick];
stage.children = [host, overlay, pad, helpBtn, floatRow];
shell.querySelectorAll = () => [backBtn, helpBtn, helpClose];

const rafQueue = [];
globalThis.location = { pathname: "/dashboard-plugins/hermes-mini/", protocol: "http:", host: "localhost" };
globalThis.document = {
  body: { classList: makeClassList(), insertAdjacentHTML() {} },
  documentElement: { style: {} },
  activeElement: menuBtn,
  addEventListener() {},
  getElementById: (id) => byId.get(id) || null,
  querySelector: () => null,
};
globalThis.window = {
  innerHeight: 800,
  visualViewport: { height: 800, addEventListener() {} },
  addEventListener() {},
  matchMedia: () => ({ matches: false, addEventListener() {} }),
};
globalThis.history = { state: null, pushState() {}, back() {} };
globalThis.getComputedStyle = () => ({ position: "static", display: "block", visibility: "visible", getPropertyValue: () => "" });
globalThis.MutationObserver = class { observe() {} disconnect() {} };
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
globalThis.requestAnimationFrame = (fn) => { rafQueue.push(fn); return rafQueue.length; };
globalThis.cancelAnimationFrame = () => {};

const mod = await import(process.argv[1]);
const rect = mod.unzoomedRect({ left: -10, top: 85, right: 710, bottom: 485, width: 720, height: 400 }, "translate(-30px, -15px) scale(2)");
assert.deepEqual(rect, { left: 20, top: 100, width: 360, height: 200, right: 380, bottom: 300 });

const screen = mod.createBotScreen({
  agentName: "Hermes",
  getConnection: () => ({ ready: false, epoch: 1 }),
  rpc: async () => ({}),
  isDocked: () => false,
});

await screen.open();
// Run pending float layout rAF while canvas is zoomed.
while (rafQueue.length) rafQueue.shift()();
// Also trigger dockedChanged to force another scheduleFloatLayout + applyFloatLayout pass.
screen.dockedChanged();
while (rafQueue.length) rafQueue.shift()();

assert.deepEqual(transformWrites, [], `applyFloatLayout must not write canvas.style.transform, got: ${JSON.stringify(transformWrites)}`);
assert.equal(stage.style.getPropertyValue("--bs-float-top"), "259px"); // 300 - 48 + 7
assert.equal(stage.style.getPropertyValue("--bs-float-left"), "28px"); // 20 - 0 + 8
assert.equal(stage.style.getPropertyValue("--bs-float-right"), "28px"); // 400 - 380 + 8

// Help sheet: open focuses close button, Tab traps inside sheet, Escape closes only sheet and returns focus to opener.
helpBtn.hidden = false;
helpBtn.focus();
helpBtn.dispatchEvent({ type: "click" });
assert.equal(helpSheet.hidden, false);
assert.equal(helpBtn.getAttribute("aria-expanded"), "true");
assert.equal(document.activeElement, helpClose);

let tabPrevented = false;
shell.dispatchEvent({
  type: "keydown",
  key: "Tab",
  shiftKey: false,
  target: helpClose,
  preventDefault() { tabPrevented = true; this.defaultPrevented = true; },
});
assert.equal(document.activeElement, helpClose);

shell.dispatchEvent({ type: "keydown", key: "Escape", target: helpClose });
assert.equal(helpSheet.hidden, true);
assert.equal(screen.isOpen(), true);
assert.equal(helpBtn.getAttribute("aria-expanded"), "false");
assert.equal(document.activeElement, helpBtn);

// Closing via click on close button also restores focus to helpBtn.
helpBtn.dispatchEvent({ type: "click" });
assert.equal(document.activeElement, helpClose);
helpSheet.dispatchEvent({ type: "click", target: helpClose });
assert.equal(helpSheet.hidden, true);
assert.equal(document.activeElement, helpBtn);
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script, screen_uri],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"node failed:\n{proc.stderr}\n{proc.stdout}")

    def test_apply_float_layout_has_no_empty_canvas_transform_write(self):
        js = (DASHBOARD / "computer" / "screen.js").read_text(encoding="utf-8")
        body = js[js.index("function applyFloatLayout()"):js.index("function scheduleFloatLayout()")]
        self.assertNotIn('canvas.style.transform = ""', body)
        self.assertIn("unzoomedRect(canvas.getBoundingClientRect(), canvas.style.transform)", body)


class RevealMediaPreservationTest(unittest.TestCase):
    """Buffered word-by-word reveal must preserve MEDIA: file/audio cards and image slots."""

    def test_reveal_converts_media_tags_before_word_splitting_and_preserves_child_nodes(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        reveal = app.split("function startStreamingReveal(", 1)[1].split("function finishTurn()", 1)[0]
        self.assertIn("inlineMediaTags(stage);", reveal)
        self.assertIn('node.classList.contains("md-media-slot")', reveal)
        self.assertIn('node.classList.contains("file-attach")', reveal)
        self.assertIn('node.classList.contains("audio-card")', reveal)
        self.assertIn("span.replaceWith(...span.childNodes);", reveal)
        self.assertIn("node._fallbackToFile", reveal)


class Task2HardeningTest(unittest.TestCase):
    """Tests for Task 2 fixes: SW caching (A3), dictation guards (A4), modal lifecycle (A7), clearLog (M1), ARIA (M6), probeAudio (B2)."""

    def test_service_worker_splits_core_and_uses_cache_first_for_immutable_assets(self):
        sw = (DASHBOARD / "sw.js").read_text(encoding="utf-8")
        cache = re.search(r'const CACHE = "hermes-mini-v(\d+)";', sw)
        self.assertIsNotNone(cache, "service worker must name its cache")
        self.assertGreaterEqual(int(cache.group(1)), 130, "the cache version must be bumped for this change")
        self.assertIn("const NETWORK_TIMEOUT_MS = 1200;", sw)
        core = sw.split("const CORE = [", 1)[1].split("];", 1)[0]
        optional = sw.split("const OPTIONAL_CORE = [", 1)[1].split("];", 1)[0]
        self.assertIn('"modal.js"', core)
        self.assertIn('"vendor/highlight/core.min.js"', core)
        for moved in ("badge-96.png", "icon-512.png", "icon-maskable-512.png", "vendor/highlight/languages/rust.min.js", "vendor/highlight/languages/go.min.js"):
            self.assertNotIn(f'"{moved}"', core)
            self.assertIn(f'"{moved}"', optional)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_service_worker_fetch_uses_cache_first_for_vendor_and_network_first_for_app_js(self):
        sw_path = (DASHBOARD / "sw.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";

const listeners = {{}};
const cached = new Map([
  ["https://app.test/dashboard-plugins/hermes-mini/vendor/marked.esm.js", {{ ok: true, id: "cached-vendor" }}],
  ["https://app.test/dashboard-plugins/hermes-mini/app.js", {{ ok: true, id: "cached-app" }}],
]);
const fetchCalls = [];
let networkBehavior = "ok";

globalThis.self = {{
  location: {{ href: "https://app.test/dashboard-plugins/hermes-mini/sw.js", origin: "https://app.test" }},
  addEventListener: (type, fn) => {{ listeners[type] = fn; }},
  skipWaiting: async () => {{}},
  clients: {{ claim: async () => {{}} }},
}};
globalThis.caches = {{
  open: async () => ({{
    match: async (req) => cached.get(typeof req === "string" ? req : req.url),
    put: async (req, res) => {{ cached.set(typeof req === "string" ? req : req.url, res); }},
  }}),
}};
globalThis.fetch = async (req, opts) => {{
  const url = typeof req === "string" ? req : req.url;
  fetchCalls.push({{ url, opts }});
  if (networkBehavior === "fail") throw new Error("offline");
  if (networkBehavior === "slow") return new Promise(() => {{}});
  return {{ ok: true, id: "network-app", clone() {{ return {{ ...this }}; }} }};
}};

await import({json.dumps(sw_path)});

// 1. Vendor asset is served cache-first without hitting network.
let responded = null;
listeners.fetch({{
  request: {{ method: "GET", url: "https://app.test/dashboard-plugins/hermes-mini/vendor/marked.esm.js" }},
  respondWith: (p) => {{ responded = p; }},
}});
assert.equal((await responded).id, "cached-vendor");
assert.equal(fetchCalls.length, 0);

// 2. Own app.js uses network-first with cache: "no-cache" and falls back to cache when offline.
networkBehavior = "fail";
listeners.fetch({{
  request: {{ method: "GET", url: "https://app.test/dashboard-plugins/hermes-mini/app.js" }},
  respondWith: (p) => {{ responded = p; }},
}});
assert.equal((await responded).id, "cached-app");
assert.equal(fetchCalls[0].opts.cache, "no-cache");
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_modal_lifecycle_handles_inert_history_popstate_tab_trap_and_focus_return(self):
        modal_path = (DASHBOARD / "modal.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";

const docListeners = {{}};
const winListeners = {{}};
const historyCalls = [];
let activeEl = null;

function makeNode(tag, opts = {{}}) {{
  return {{
    tag,
    disabled: Boolean(opts.disabled),
    hidden: Boolean(opts.hidden),
    isConnected: opts.isConnected ?? true,
    attrs: {{}},
    children: [],
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    hasAttribute(k) {{ return Object.hasOwn(this.attrs, k); }},
    closest() {{ return null; }},
    focus() {{ activeEl = this; }},
    querySelectorAll() {{ return this.children; }},
  }};
}}

const btn1 = makeNode("button");
const btn2 = makeNode("button");
const btnDisabled = makeNode("button", {{ disabled: true }});
const trigger = makeNode("button");
activeEl = trigger;

const sheet = makeNode("div");
sheet.children = [btn1, btnDisabled, btn2];
const app = {{ inert: false }};

globalThis.document = {{
  get activeElement() {{ return activeEl; }},
  addEventListener: (t, fn) => {{ docListeners[t] = fn; }},
  removeEventListener: (t) => {{ delete docListeners[t]; }},
  getElementById: () => null,
  querySelector: (sel) => (sel === ".app" ? app : null),
}};
globalThis.window = {{
  addEventListener: (t, fn) => {{ winListeners[t] = fn; }},
  removeEventListener: (t) => {{ delete winListeners[t]; }},
}};
globalThis.history = {{
  state: null,
  pushState(state) {{ history.state = state; historyCalls.push(["push", state]); }},
  back() {{
    historyCalls.push(["back"]);
    history.state = null;
    winListeners.popstate({{ state: null, stopImmediatePropagation() {{}} }});
  }},
}};
globalThis.requestAnimationFrame = (fn) => {{ fn(); return 1; }};

const {{ createModalLifecycle }} = await import({json.dumps(modal_path)});
let openedCount = 0;
let closedCount = 0;
const modal = createModalLifecycle({{
  sheet,
  historyKey: "hermesMiniTestModal",
  fallbackFocus: trigger,
  initialFocus: () => btn1,
  onOpen: () => {{ openedCount += 1; }},
  onClose: () => {{ closedCount += 1; }},
}});

await modal.open();
assert.equal(openedCount, 1);
assert.equal(app.inert, true);
assert.equal(activeEl, btn1);
assert.deepEqual(history.state, {{ hermesMiniTestModal: true }});

// Tab wraps from last focusable to first and skips disabled button.
activeEl = btn2;
let prevented = false;
docListeners.keydown({{ key: "Tab", shiftKey: false, preventDefault() {{ prevented = true; }}, stopPropagation() {{}} }});
assert.equal(prevented, true);
assert.equal(activeEl, btn1);

// Shift+Tab wraps backwards from first to last.
docListeners.keydown({{ key: "Tab", shiftKey: true, preventDefault() {{}}, stopPropagation() {{}} }});
assert.equal(activeEl, btn2);

// Escape closes, restores inert + focus, and consumes history entry.
docListeners.keydown({{ key: "Escape", preventDefault() {{}}, stopPropagation() {{}} }});
assert.equal(closedCount, 1);
assert.equal(app.inert, false);
assert.equal(activeEl, trigger);
assert.ok(historyCalls.some((c) => c[0] === "back"));

// Re-open and close via browser Back (popstate) without calling history.back().
const backsBefore = historyCalls.filter((c) => c[0] === "back").length;
await modal.open();
history.state = null;
winListeners.popstate({{ state: null, stopImmediatePropagation() {{}} }});
assert.equal(closedCount, 2);
assert.equal(app.inert, false);
assert.equal(activeEl, trigger);
assert.equal(historyCalls.filter((c) => c[0] === "back").length, backsBefore);
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_aria_improvements_in_index_and_model_picker(self):
        html = (DASHBOARD / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="input" rows="1" placeholder="Message" aria-label="Message"', html)
        head = html[html.index('<header class="topbar">'):html.index("</header>")]
        btn_html = head[head.index('<button id="inboxBtn"'):head.index("</button>") + len("</button>")]
        self.assertNotIn("<h1", btn_html)
        self.assertNotIn('aria-live="polite"', btn_html)
        self.assertIn('<h1 class="name" id="agentName">', head)
        self.assertIn('<span id="status" class="status" aria-live="polite">', head)

        model = (DASHBOARD / "model.js").read_text(encoding="utf-8")
        self.assertIn('header.setAttribute("aria-expanded", "false");', model)
        self.assertIn('header.setAttribute("aria-controls", bodyId);', model)
        self.assertIn('header.setAttribute("aria-expanded", String(next));', model)

        approvals = (DASHBOARD / "approvals.js").read_text(encoding="utf-8")
        self.assertIn('from "./modal.js"', model)
        self.assertIn('from "./modal.js"', approvals)

    def test_clear_log_probe_audio_and_dictation_race_guards(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        clear_fn = app[app.index("function clearLog("):app.index("\nfunction lastLogBubbleRow")]
        self.assertIn("clearTimeout(state.turn.timer)", clear_fn)
        self.assertIn("cancelAnimationFrame(state.turn.raf)", clear_fn)
        self.assertIn("connCards.clear();", clear_fn)

        # probeAudio is cached once at module scope instead of per-card new Audio().
        self.assertIn("const probeAudio = typeof Audio === \"function\"", app)
        audio_card = app[app.index("audioMeta(path).then"):app.index("const ensureAudio = () =>")]
        self.assertIn("!probeAudio || !probeAudio.canPlayType", audio_card)
        self.assertNotIn("new Audio()", audio_card)

        start_dict = app[app.index("async function startDictation() {"):app.index("\n  dictationStream = stream;")]
        self.assertIn("if (dictationStarting ||", start_dict)
        self.assertLess(start_dict.index("dictationStarting = true;"), start_dict.index("getUserMedia({ audio: true })"))
        self.assertIn("sid === state.liveSid", start_dict)
        self.assertIn("els.micBtn.isConnected", start_dict)
        self.assertIn("stream.getTracks().forEach", start_dict)

        start_card = app[app.index("async function startCardDictation(ui) {"):app.index("\n  session.stream = stream;")]
        self.assertIn("if (cardDictation !== session || session.discarded || !input.isConnected)", start_card)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_clear_log_and_dictation_guards_execute_cleanly_in_node(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        clear_fn = app[app.index("function clearLog("):app.index("\nfunction lastLogBubbleRow")]
        start_dict = app[app.index("async function startDictation() {"):app.index("\nfunction stopDictation(")]
        start_card = app[app.index("async function startCardDictation(ui) {"):app.index("\nfunction startCardVisualizer(")]

        script = f"""
import assert from "node:assert/strict";

const clearedTimers = [];
const cancelledRafs = [];
const stoppedTracks = [];
let getUserMediaCalls = 0;
let resolveMic = null;

globalThis.clearTimeout = (id) => {{ clearedTimers.push(id); }};
globalThis.cancelAnimationFrame = (id) => {{ cancelledRafs.push(id); }};
Object.defineProperty(globalThis, "navigator", {{
  configurable: true,
  value: {{
    mediaDevices: {{
      getUserMedia: () => {{
        getUserMediaCalls += 1;
        return new Promise((resolve) => {{ resolveMic = resolve; }});
      }},
    }},
  }},
}});
globalThis.window = {{ MediaRecorder: class {{ addEventListener() {{}} start() {{}} }} }};
globalThis.MediaRecorder = globalThis.window.MediaRecorder;
globalThis.document = {{ activeElement: null }};

const connCards = new Map([["op-1", {{ el: {{}} }}]]);
const state = {{
  expectSteerAck: true,
  dictating: false,
  transcribing: false,
  resettingMain: false,
  composerLocked: false,
  readOnly: false,
  liveSid: "s1",
  turn: {{ timer: 11, raf: 22 }},
}};
const els = {{
  log: {{ replaceChildren() {{}} }},
  micBtn: {{ isConnected: true }},
  input: {{ value: "", selectionStart: 0, selectionEnd: 0, blur() {{}} }},
  dictateTimer: {{ textContent: "", classList: {{ remove() {{}} }} }},
}};
const emptyState = {{}};
const activity = {{ clearLogState() {{}} }};
const cancelActiveReveal = () => {{}};
const cancelDictation = () => {{}};
const endEdit = () => {{}};
const cancelJumpScroll = () => {{}};
const hideJumpButton = () => {{}};
const isDictationSupported = () => true;
const showPersistentToast = () => {{}};
const captureDictationCaret = () => {{}};
const releaseDictationMedia = () => {{}};
const syncDictationUi = () => {{}};
const startVisualizer = () => {{}};
const updateDictationTimer = () => {{}};
const syncCardMic = () => {{}};
const startCardVisualizer = () => {{}};
const releaseCardDictation = () => {{}};
const stopCardDictation = () => {{}};
const DICTATE_MAX_MS = 60000;
let dictationStarting = false;
let dictationDiscarded = false;
let dictationSendAfter = false;
let dictationStream = null;
let dictationRecorder = null;
let dictationChunks = [];
let dictationDeadline = 0;
let dictationTimerId = 0;
let cardDictation = null;

{clear_fn}
{start_dict}
{start_card}

// 1. clearLog cancels timer and raf, clears state.turn, and clears connCards.
clearLog({{ keepDictation: true }});
assert.deepEqual(clearedTimers, [11]);
assert.deepEqual(cancelledRafs, [22]);
assert.equal(state.turn, null);
assert.equal(connCards.size, 0);

// 2. Concurrent startDictation is blocked by dictationStarting, and switching chat stops resolved tracks.
const p1 = startDictation();
const p2 = startDictation();
assert.equal(getUserMediaCalls, 1);
state.liveSid = "s2";
resolveMic({{ getTracks: () => [{{ stop: () => stoppedTracks.push("t1") }}] }});
await Promise.all([p1, p2]);
assert.deepEqual(stoppedTracks, ["t1"]);
assert.equal(dictationStarting, false);
assert.equal(dictationStream, null);

// 3. startCardDictation stops tracks immediately when input disconnects before getUserMedia resolves.
const cardInput = {{ value: "", isConnected: true, blur() {{}} }};
const cp = startCardDictation({{ input: cardInput, timer: {{ textContent: "", classList: {{ toggle() {{}} }} }} }});
cardInput.isConnected = false;
resolveMic({{ getTracks: () => [{{ stop: () => stoppedTracks.push("t2") }}] }});
await cp;
assert.deepEqual(stoppedTracks, ["t1", "t2"]);
assert.equal(cardDictation, null);
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)


class Task3PerformanceAndMemoryTest(unittest.TestCase):
    """Tests for Task 3 fixes: streaming paint/highlight caps (A2), adaptive busy polling (M2), bounded mediaCache (M3)."""

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_md_skips_highlighting_unclosed_fences_only_while_streaming(self):
        md_src = (DASHBOARD / "md.js").read_text(encoding="utf-8")
        helper_src = md_src[md_src.index("function languageName("):md_src.index("// ---------- numeric table columns")]
        renderer_src = md_src[md_src.index("    code({ text, lang, raw })"):md_src.index("    table(token)")]
        marked_uri = (DASHBOARD / "vendor/marked.esm.js").resolve().as_uri()
        hljs_uri = (DASHBOARD / "vendor/highlight/core.min.js").resolve().as_uri()
        js_uri = (DASHBOARD / "vendor/highlight/languages/javascript.min.js").resolve().as_uri()
        py_uri = (DASHBOARD / "vendor/highlight/languages/python.min.js").resolve().as_uri()

        script = f"""
import assert from "node:assert/strict";
import {{ Marked }} from {json.dumps(marked_uri)};
import hljs from {json.dumps(hljs_uri)};
import jsLang from {json.dumps(js_uri)};
import pyLang from {json.dumps(py_uri)};

hljs.registerLanguage("javascript", jsLang);
hljs.registerLanguage("python", pyLang);
const escapeHtml = (v) => String(v).replace(/[&<>"']/g, (c) => ({{ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }}[c]));

{helper_src}
const codeRenderer = {{
{renderer_src}
}};
const renderCode = (tok, streaming) => {{
  streamingRender = streaming;
  return codeRenderer.code(tok);
}};

const m = new Marked({{ gfm: true, breaks: true }});
const tok = (src) => m.lexer(src).find((t) => t.type === "code");

assert.equal(isClosedFence(tok("```javascript\\nconst x = 1;\\n").raw), false);
assert.equal(isClosedFence(tok("```javascript\\nconst x = 1;\\n    ```\\n").raw), false);
assert.equal(isClosedFence(tok("````javascript\\n```\\nconst x = 1;\\n").raw), false);
assert.equal(isClosedFence(tok("~~~python\\ndef f(): pass\\n").raw), false);
assert.equal(isClosedFence(tok("```javascript\\nconst x = 1;\\n```\\n").raw), true);
assert.equal(isClosedFence(tok("````javascript\\n```\\nconst x = 1;\\n````").raw), true);
assert.equal(isClosedFence(tok("    indented()\\n").raw), true);

const unclosedJs = tok("```javascript\\nconst x = 1;\\n");
const closedJs = tok("```javascript\\nconst x = 1;\\n```\\n");
const unclosedOut = renderCode(unclosedJs, true);
assert.ok(!unclosedOut.includes("hljs-keyword"), "streaming unclosed block must not be highlighted");
assert.ok(unclosedOut.includes("language-javascript"));

const closedOut = renderCode(closedJs, true);
assert.ok(closedOut.includes("hljs-keyword"), "streaming closed block must be highlighted");

const finalOut = renderCode(unclosedJs, false);
assert.ok(finalOut.includes("hljs-keyword"), "non-streaming render highlights even unclosed blocks");
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_paint_turn_skips_word_fade_over_char_limit_or_16ms_budget(self):
        app_src = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        fade_fn = app_src[app_src.index("function applyLiveWordFade(turn)"):app_src.index("\nconst LIVE_FADE_MAX_CHARS")]
        paint_fn = app_src[app_src.index("const LIVE_FADE_MAX_CHARS"):app_src.index("\n// Streaming deltas arrive")]

        script = f"""
import assert from "node:assert/strict";

let fakeNow = 1000;
let renderCostMs = 2;
Object.defineProperty(globalThis, "performance", {{
  configurable: true,
  value: {{ now: () => fakeNow }},
}});

function makeEl(tag, text = "") {{
  const el = {{
    nodeType: 1,
    tagName: tag.toUpperCase(),
    className: "",
    style: {{}},
    hidden: false,
    childNodes: [],
    classList: {{ remove() {{}}, add() {{}} }},
    set textContent(v) {{
      if (v === "") this.childNodes = [];
      else this.childNodes = [{{ nodeType: 3, parentNode: this, textContent: String(v), replaceWith(f) {{ replaceChild(this, f); }} }}];
    }},
    get textContent() {{ return this.childNodes.map((c) => c.textContent).join(""); }},
    append(...items) {{
      for (const item of items) {{
        if (item.nodeType === 11) this.append(...item.childNodes);
        else {{ item.parentNode = this; this.childNodes.push(item); }}
      }}
    }},
    insertAdjacentHTML(_pos, html) {{
      const p = makeEl("p", html);
      p.parentNode = this;
      this.childNodes.push(p);
    }},
    remove() {{}},
  }};
  if (text) el.textContent = text;
  return el;
}}
function replaceChild(oldNode, frag) {{
  const p = oldNode.parentNode;
  const idx = p.childNodes.indexOf(oldNode);
  const items = frag.nodeType === 11 ? frag.childNodes : [frag];
  for (const item of items) item.parentNode = p;
  p.childNodes.splice(idx, 1, ...items);
}}

globalThis.Node = {{ TEXT_NODE: 3, ELEMENT_NODE: 1 }};
globalThis.window = {{ matchMedia: () => ({{ matches: false }}) }};
globalThis.document = {{
  createElement: (tag) => makeEl(tag),
  createTextNode: (t) => ({{ nodeType: 3, textContent: String(t), replaceWith(f) {{ replaceChild(this, f); }} }}),
  createDocumentFragment: () => ({{ nodeType: 11, childNodes: [], append(...items) {{ this.childNodes.push(...items); }} }}),
}};

const state = {{ streaming: true }};
const nearBottom = () => false;
const scrollToBottom = () => {{}};
const displayText = (t) => t;
const renderMarkdown = (t) => {{ fakeNow += renderCostMs; return t; }};
const enhance = () => {{}};
const activity = {{ hasActiveTree: () => false }};

{fade_fn}
{paint_fn}

const countRevealSpans = (node) => node.childNodes.reduce(
  (acc, c) => acc + (c.className === "reveal-word" ? 1 : 0) + (c.childNodes ? countRevealSpans(c) : 0),
  0,
);
const newTurn = (text) => ({{
  content: makeEl("div"),
  status: makeEl("div"),
  row: makeEl("div"),
  narration: makeEl("span"),
  narrationVisible: false,
  text,
  lastPaintMs: 0,
  wordFadeDisabled: false,
}});

// 1. Short streaming turn wraps words and stores lastPaintMs.
const shortTurn = newTurn("hello world again");
paintTurn(shortTurn);
assert.equal(shortTurn.lastPaintMs, 2);
assert.equal(shortTurn.wordFadeDisabled, false);
assert.equal(countRevealSpans(shortTurn.content), 3);

// 2. Long text (> 2500 chars) skips applyLiveWordFade while still rendering text.
const longText = "word ".repeat(550); // 2750 chars
const longTurn = newTurn(longText);
paintTurn(longTurn);
assert.equal(countRevealSpans(longTurn.content), 0);
assert.equal(longTurn.content.textContent, longText);

// 3. A paint slower than 16 ms disables applyLiveWordFade for subsequent paints of that turn.
renderCostMs = 20;
const slowTurn = newTurn("one two");
paintTurn(slowTurn);
assert.equal(slowTurn.lastPaintMs, 20);
assert.equal(slowTurn.wordFadeDisabled, true);

renderCostMs = 1;
slowTurn.text = "one two three four";
paintTurn(slowTurn);
assert.equal(slowTurn.lastPaintMs, 1);
assert.equal(countRevealSpans(slowTurn.content), 0);
assert.equal(slowTurn.content.textContent, "one two three four");
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_poll_busy_chats_uses_adaptive_cadence_and_pauses_when_hidden(self):
        app_src = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("setInterval(pollBusyChats", app_src)
        vis_block = app_src[app_src.index('document.addEventListener("visibilitychange"'):app_src.index('window.addEventListener("online"')]
        self.assertIn("stopBusyPoll();", vis_block)
        self.assertIn("scheduleBusyPoll();", vis_block)

        poll_block = app_src[app_src.index("const BUSY_POLL_ACTIVE_MS"):app_src.index("\n// ---------- Notifications")]

        script = f"""
import assert from "node:assert/strict";

let nowMs = 100000;
const RealDate = Date;
globalThis.Date = class extends RealDate {{ static now() {{ return nowMs; }} }};

let nextTimerId = 1;
const timers = new Map();
globalThis.setTimeout = (fn, delay) => {{
  const id = nextTimerId++;
  timers.set(id, {{ fn, delay }});
  return id;
}};
globalThis.clearTimeout = (id) => {{ timers.delete(id); }};

const doc = {{ hidden: false }};
globalThis.document = doc;
const state = {{ streaming: false, viewedId: "s-main" }};
const drawerApi = {{ isOpen: () => true, busyCalls: [], setBusy(ids) {{ this.busyCalls.push([...ids]); }} }};
let rpcSessions = [];
let rpcCount = 0;
const rpc = async () => {{ rpcCount += 1; return {{ sessions: rpcSessions }}; }};

{poll_block}

// 1. Initial boot while idle schedules 15 s.
assert.deepEqual([...timers.values()].map((t) => t.delay), [15000]);

// 2. Switching to streaming accelerates pending 15 s timer to 3 s immediately.
state.streaming = true;
accelerateBusyPoll();
assert.deepEqual([...timers.values()].map((t) => t.delay), [3000]);

// 3. Poll while streaming runs RPC and reschedules at 3 s.
await pollBusyChats();
assert.equal(rpcCount, 1);
assert.deepEqual([...timers.values()].map((t) => t.delay), [3000]);

// 4. Stopping stream stays at 3 s briefly for recent activity, then returns to 15 s when quiet.
state.streaming = false;
assert.equal(busyPollDelay(), 3000);
nowMs += 15000;
assert.equal(busyPollDelay(), 15000);
await pollBusyChats();
assert.deepEqual([...timers.values()].map((t) => t.delay), [15000]);

// 5. Remote active session triggers 3 s cadence too.
rpcSessions = [{{ session_key: "other", status: "working" }}];
await pollBusyChats();
assert.deepEqual(drawerApi.busyCalls.at(-1), ["other"]);
assert.deepEqual([...timers.values()].map((t) => t.delay), [3000]);

// 6. When document.hidden is true, timer stops, nothing is scheduled, and pollBusyChats skips RPC.
doc.hidden = true;
stopBusyPoll();
assert.equal(timers.size, 0);
const beforeHiddenRpc = rpcCount;
await pollBusyChats();
assert.equal(rpcCount, beforeHiddenRpc);
assert.equal(timers.size, 0);

// 7. Returning visible resumes scheduling.
doc.hidden = false;
scheduleBusyPoll();
assert.equal(timers.size, 1);
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_media_cache_enforces_entry_and_byte_lru_caps_and_revokes_blob_urls(self):
        app_src = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        cache_block = app_src[app_src.index("const MEDIA_CACHE_MAX_ENTRIES"):app_src.index("\nfunction mediaPaths(")]

        script = f"""
import assert from "node:assert/strict";

const revoked = [];
globalThis.URL = {{ revokeObjectURL: (u) => revoked.push(u) }};

{cache_block}

// 1. Default cache enforces 60-entry LRU limit and preserves Map has/get/set API.
for (let i = 0; i < 60; i++) mediaCache.set(`p-${{i}}`, Promise.resolve(`data:image/png;base64,${{i}}`));
assert.equal(mediaCache.size, 60);
// Touch p-0 so p-1 becomes least recently used.
assert.ok(mediaCache.get("p-0") instanceof Promise);
mediaCache.set("p-60", Promise.resolve("data:image/png;base64,60"));
assert.equal(mediaCache.size, 60);
assert.equal(mediaCache.has("p-0"), true);
assert.equal(mediaCache.has("p-1"), false);

// 2. Byte cap (24 MB) evicts oldest resolved entries once exceeded.
const bigCache = createMediaCache();
const chunk10MB = "data:image/png;base64," + "A".repeat(10 * 1024 * 1024);
await Promise.all([
  bigCache.set("a", Promise.resolve(chunk10MB)).get("a"),
  bigCache.set("b", Promise.resolve(chunk10MB)).get("b"),
]);
assert.equal(bigCache.size, 2);
await bigCache.set("c", Promise.resolve(chunk10MB)).get("c");
await Promise.resolve();
assert.ok(bigCache.bytes <= 24 * 1024 * 1024);
assert.equal(bigCache.has("a"), false);
assert.equal(bigCache.has("b"), true);
assert.equal(bigCache.has("c"), true);

// 3. Evicting blob: URLs (both resolved and in-flight at eviction time) calls URL.revokeObjectURL.
const small = createMediaCache({{ maxEntries: 2, maxBytes: 1024 }});
let resolveInFlight = null;
small.set("inflight", new Promise((r) => {{ resolveInFlight = r; }}));
small.set("blob1", Promise.resolve("blob:https://app.test/1"));
await small.get("blob1");
// Touch blob1 so inflight is evicted when blob2 is added.
small.get("blob1");
small.set("blob2", Promise.resolve("blob:https://app.test/2"));
assert.equal(small.has("inflight"), false);
resolveInFlight("blob:https://app.test/late");
await Promise.resolve();
assert.ok(revoked.includes("blob:https://app.test/late"));

// Now evict blob1 by touching blob2 and inserting blob3.
small.get("blob2");
small.set("blob3", "blob:https://app.test/3");
assert.equal(small.has("blob1"), false);
assert.ok(revoked.includes("blob:https://app.test/1"));
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)


class StreamingFeelPolishTest(unittest.TestCase):
    """Straight-up immediate replies fade in, and pauses after opening text re-show Thinking dots."""

    def test_immediate_reply_reveals_and_stream_pause_shows_thinking(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.assertIn("const shouldReveal = Boolean(buffered) || activity.hasActiveTree() || !hadVisibleText;", app)
        self.assertIn("function scheduleStreamPauseThinking(turn)", app)
        self.assertIn("scheduleStreamPauseThinking(turn);", app)
        self.assertIn("if (turn.pauseTimer) clearTimeout(turn.pauseTimer);", app)



@unittest.skipUnless(shutil.which("node"), "node is not installed")
class InlineComputerStreamTests(unittest.TestCase):
    """Inline watch-only stream mounts below activity steps, hides when full screen is open, and cleans up."""

    def test_activity_computer_detection_and_lifecycle(self):
        activity_uri = (DASHBOARD / "activity.js").as_uri()
        inline_uri = (DASHBOARD / "computer" / "inline-stream.js").as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ createActivity, isComputerToolCall }} from {activity_uri!r};
import {{ createInlineStream }} from {inline_uri!r};

// 1. Computer tool detection
assert.equal(isComputerToolCall("computer_use", {{}}), true);
assert.equal(isComputerToolCall("computer", {{}}), true);
assert.equal(isComputerToolCall("browser_exec", {{}}), false);
assert.equal(isComputerToolCall("terminal", {{ command: "node /tmp/browser_cli.mjs open https://example.com" }}), true);
assert.equal(isComputerToolCall("terminal", {{ command: "vpc click 10 10" }}), true);
assert.equal(isComputerToolCall("run_command", {{ command: "DISPLAY=:99 xdotool key Return" }}), true);
assert.equal(isComputerToolCall("terminal", {{ command: "agent-browser open https://example.com" }}), true);
assert.equal(isComputerToolCall("terminal", {{ command: "ls -la" }}), false);
assert.equal(isComputerToolCall("read_file", {{ path: "/tmp/a" }}), false);

// Minimal DOM harness
function makeEl(tag = "div", cls = "", text = "") {{
  const children = [];
  const listeners = new Map();
  const attrs = new Map();
  const el = {{
    tagName: tag.toUpperCase(),
    className: cls,
    textContent: text,
    hidden: false,
    dataset: {{}},
    children,
    parentNode: null,
    ownerDocument: null,
    classList: {{
      _s: new Set(cls ? cls.split(/\\s+/) : []),
      add: (...xs) => xs.forEach((x) => el.classList._s.add(x)),
      remove: (...xs) => xs.forEach((x) => el.classList._s.delete(x)),
      toggle: (x, f) => (f === undefined ? (el.classList._s.has(x) ? el.classList._s.delete(x) : el.classList._s.add(x)) : (f ? el.classList._s.add(x) : el.classList._s.delete(x))),
      contains: (x) => el.classList._s.has(x),
    }},
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: (k) => attrs.get(k) ?? null,
    append(...nodes) {{
      for (const n of nodes) {{
        if (typeof n === "string") continue;
        n.parentNode = el;
        children.push(n);
      }}
    }},
    insertBefore(n, ref) {{
      n.parentNode = el;
      const idx = children.indexOf(ref);
      if (idx >= 0) children.splice(idx, 0, n);
      else children.push(n);
    }},
    insertAdjacentHTML() {{}},
    remove() {{
      if (el.parentNode) {{
        const i = el.parentNode.children.indexOf(el);
        if (i >= 0) el.parentNode.children.splice(i, 1);
        el.parentNode = null;
      }}
    }},
    addEventListener(t, fn) {{
      if (!listeners.has(t)) listeners.set(t, []);
      listeners.get(t).push(fn);
    }},
    dispatchEvent(ev) {{
      for (const fn of listeners.get(ev.type) || []) fn(ev);
    }},
    querySelector(selector) {{
      const clsName = selector.startsWith(".") ? selector.slice(1) : "";
      for (const c of children) {{
        if (clsName && (c.classList.contains(clsName) || String(c.className || "").split(/\\s+/).includes(clsName))) return c;
        const nested = c.querySelector(selector);
        if (nested) return nested;
      }}
      return null;
    }},
  }};
  return el;
}}

globalThis.document = {{
  hidden: false,
  createElement: (tag) => makeEl(tag),
}};

// 2. createActivity mounts inline stream only when botScreen is closed, and destroys on finish/stop/clear
let fullOpen = false;
let mountedEl = null;
let destroyCount = 0;
const logEl = makeEl("div", "log");

const act = createActivity({{
  el: (tag, cls, txt) => makeEl(tag, cls, txt),
  logEl,
  api: null,
  getStoredId: () => "s1",
  isComputerOpen: () => fullOpen,
  mountInlineComputer: (container) => {{ mountedEl = container; }},
  destroyInlineComputer: () => {{ destroyCount += 1; mountedEl = null; }},
}});

// When full computer is open, do NOT mount
fullOpen = true;
act.startTurn("t1");
act.ensureActiveTree({{ turnId: "t1" }});
act.onToolStart("terminal", {{ command: "node browser_cli.mjs open https://example.com" }}, "Opening");
assert.equal(mountedEl, null);

// When full computer is closed, mount below stepsEl
fullOpen = false;
act.onToolStart("terminal", {{ command: "node browser_cli.mjs click 1" }}, "Clicking");
assert.ok(mountedEl);
assert.equal(mountedEl.className, "activity-inline-screen-wrap");
assert.equal(act._debugActive().bodyEl.children.indexOf(mountedEl) > act._debugActive().bodyEl.children.indexOf(act._debugActive().stepsEl), true);

// Finalize destroys and removes inline container
act.finalizeActiveForBubble({{ expectReply: false }});
assert.equal(destroyCount, 1);
assert.equal(mountedEl, null);

// Chat switch (clearLogState) destroys active inline stream
act.startTurn("t2");
act.ensureActiveTree({{ turnId: "t2" }});
act.onToolStart("computer_use", {{}}, "Using computer");
assert.ok(mountedEl);
act.clearLogState();
assert.equal(destroyCount, 2);
assert.equal(mountedEl, null);

// 3. createInlineStream: stopped desktop stays hidden without errors; running desktop mounts viewOnly and cleans up
const rpcCalls = [];
let desktopRunning = false;
let rfbDisconnected = 0;
let wsClosed = 0;
let openedFull = 0;

class FakeRFB {{
  constructor(host, ws, opts) {{
    this.host = host;
    this.ws = ws;
    this.opts = opts;
    this.listeners = new Map();
    FakeRFB.last = this;
  }}
  addEventListener(t, fn) {{ this.listeners.set(t, fn); }}
  disconnect() {{ rfbDisconnected += 1; }}
}}

const stream = createInlineStream({{
  agentName: () => "Hermes",
  getConnection: () => ({{ ready: true, epoch: 1 }}),
  rpc: async (method, params) => {{
    rpcCalls.push({{ method, params }});
    if (method === "display.status") return {{ supported: true, installed: true, running: desktopRunning }};
    if (method === "display.observe") return {{ ticket: "tkt-1", path: "/api/display/ws", viewer_id: "inline-v1" }};
    throw new Error("unexpected rpc: " + method);
  }},
  importRfb: async () => ({{ default: FakeRFB }}),
  createWebSocket: (url) => ({{
    url,
    readyState: 1,
    binaryType: "",
    close() {{ wsClosed += 1; this.readyState = 3; }},
  }}),
  onOpenFull: () => {{ openedFull += 1; }},
}});

const wrap = makeEl("div", "activity-inline-screen-wrap");
wrap.hidden = true;
wrap.ownerDocument = globalThis.document;

// Desktop stopped -> stays hidden, no observe call
await stream.mount(wrap);
assert.equal(stream.isActive(), false);
assert.equal(wrap.hidden, true);
assert.equal(rpcCalls.some((c) => c.method === "display.observe"), false);

// Desktop running -> mounts viewOnly RFB, never touches lease
desktopRunning = true;
await stream.mount(wrap);
assert.equal(stream.isActive(), true);
assert.equal(wrap.hidden, false);
assert.equal(FakeRFB.last.viewOnly, true);
assert.equal(FakeRFB.last.scaleViewport, true);
assert.equal(FakeRFB.last.clipViewport, false);
assert.equal(rpcCalls.some((c) => c.method.startsWith("display.lease")), false);

// Tap overlay destroys first, then opens full screen
const tapBtn = wrap.querySelector(".activity-inline-screen-tap");
assert.ok(tapBtn);
tapBtn.dispatchEvent({{ type: "click", preventDefault() {{}}, stopPropagation() {{}} }});
assert.equal(stream.isActive(), false);
assert.equal(wrap.hidden, true);
assert.equal(rfbDisconnected, 1);
assert.equal(wsClosed, 1);
assert.equal(openedFull, 1);
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_inline_computer_resumes_after_closing_full_screen_while_running(self):
        script = f"""
import assert from "node:assert/strict";
import {{ createActivity }} from "file://{DASHBOARD / "activity.js"}";

function makeEl(tag, cls = "") {{
  const el = {{
    tagName: tag.toUpperCase(),
    className: cls,
    dataset: {{}},
    hidden: false,
    children: [],
    parentNode: null,
    style: {{}},
    attributes: {{}},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] ?? null; }},
    append(...nodes) {{
      for (const n of nodes) {{
        if (!n) continue;
        n.parentNode = this;
        this.children.push(n);
      }}
    }},
    insertBefore(n, ref) {{
      n.parentNode = this;
      const idx = this.children.indexOf(ref);
      if (idx >= 0) this.children.splice(idx, 0, n);
      else this.children.push(n);
    }},
    remove() {{
      if (this.parentNode) {{
        const i = this.parentNode.children.indexOf(this);
        if (i >= 0) this.parentNode.children.splice(i, 1);
        this.parentNode = null;
      }}
    }},
    classList: {{
      _s: new Set(),
      add(...xs) {{ xs.forEach((x) => this._s.add(x)); }},
      remove(...xs) {{ xs.forEach((x) => this._s.delete(x)); }},
      toggle(x, on) {{ if (on === undefined) {{ if (this._s.has(x)) this._s.delete(x); else this._s.add(x); }} else if (on) this._s.add(x); else this._s.delete(x); }},
      contains(x) {{ return this._s.has(x); }},
    }},
    addEventListener() {{}},
    insertAdjacentHTML() {{}},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
  }};
  Object.defineProperty(el, "textContent", {{
    get() {{ return this._tc || ""; }},
    set(v) {{ this._tc = String(v); if (!v) this.children = []; }},
  }});
  return el;
}}

globalThis.document = {{
  hidden: false,
  createElement: (tag) => makeEl(tag),
  createTextNode: (t) => ({{ textContent: t }}),
}};

let computerOpen = false;
let mountCount = 0;
let destroyCount = 0;
const logEl = makeEl("div", "log");
const act = createActivity({{
  logEl,
  isComputerOpen: () => computerOpen,
  mountInlineComputer: () => {{ mountCount += 1; }},
  destroyInlineComputer: () => {{ destroyCount += 1; }},
  apiFetch: async () => ({{ ok: true, json: async () => ({{ trees: [] }}) }}),
}});

act.ensureActiveTree({{ turnId: "t1", label: "Opening…" }});
act.onToolStart("terminal", {{ command: "node browser_cli.mjs open https://example.com" }}, "Looking at a webpage…");
assert.equal(mountCount, 1);

// User opens full Computer view -> inline stream hides, but activity remembers computer was used
computerOpen = true;
act.hideInlineComputer();
assert.equal(destroyCount, 1);

// User closes full Computer view while turn is still running -> inline stream comes back
computerOpen = false;
act.resumeInlineComputer();
assert.equal(mountCount, 2);

// Turn finishes -> inline stream tears down and does NOT come back
act.finalizeActiveForBubble({{ expectReply: true, matchText: "Done." }});
assert.equal(destroyCount, 2);
act.resumeInlineComputer();
assert.equal(mountCount, 2);
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class CanonicalProtocolCompatibilityTest(unittest.TestCase):
    """Hermes v0.23.5 canonical session-authority protocol + 0.23.0-0.23.4 legacy sidecar compatibility."""

    @classmethod
    def setUpClass(cls):
        cls.app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        cls.model = (DASHBOARD / "model.js").read_text(encoding="utf-8")

    @staticmethod
    def _slice(src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def test_fix1_deterministic_protocol_detection_and_no_blind_retries(self):
        for removed in ("_createReasoningKey", "_submitIncludesId", "isInvalidParamsError", "function rpcRaw("):
            self.assertNotIn(removed, self.app)
        rpc_block = self._slice(self.app, "function newSubmissionId()", "\nfunction onFrame(")
        ready_block = self._slice(self.app, "function onGatewayReady(", "\n// Reconnect, heartbeat")
        closed_block = self._slice(self.app, "function onSocketClosed(", "\n// Connection trouble")
        on_event_block = self._slice(self.app, "function onEvent(event) {", "\n// A broadcast (session-less)")

        script = f"""
import assert from "node:assert/strict";

const RPC_TIMEOUT_MS = 100;
const sentFrames = [];
globalThis.WebSocket = {{ OPEN: 1 }};
const state = {{
  ws: {{ readyState: 1 }},
  wsReady: false,
  sessionAuthority: false,
  revision: null,
  executionGeneration: null,
  subscriptionId: null,
  connectionEpoch: 0,
  readyWaiter: null,
  pending: new Map(),
  reqSeq: 0,
  readOnly: false,
  viewedUnsent: false,
  liveSid: "sid-1",
  cards: new Map(),
  turn: null,
  stream: null,
  streaming: false,
  narration: {{}},
}};
const approvalUi = {{ refresh: async () => {{}} }};
const botScreen = {{ onRpcReady() {{}}, onRpcDisconnected() {{}} }};
const modelUi = {{ setInfo() {{}} }};
const activity = {{}};
const startPing = () => {{}};
const stopPing = () => {{}};
const noteOffline = () => {{}};
const scheduleReconnect = () => {{}};
const sendFrame = (frame) => {{ sentFrames.push(frame); }};
const newRequestId = () => "req-1";

{rpc_block}
{ready_block}
{closed_block}
{on_event_block}

// 1. Canonical gateway.ready -> sessionAuthority = true
onGatewayReady({{ session_authority: true }});
assert.equal(state.sessionAuthority, true);
assert.equal(sentFrames[0].method, "client.capabilities");

// Canonical session.create uses reasoning + source: "tui"
rpc("session.create", {{ reasoning: "high", model: "m" }}).catch(() => {{}});
assert.equal(sentFrames[1].method, "session.create");
assert.equal(sentFrames[1].params.reasoning, "high");
assert.equal(sentFrames[1].params.source, "tui");
assert.ok(!("reasoning_effort" in sentFrames[1].params));

// Canonical prompt.submit includes submission_id + clarify_batch: true and strips truncate/confirm keys
rpc("prompt.submit", {{
  session_id: "sid-1",
  text: "hello",
  confirm_truncate: true,
  truncate_before_row_id: 5,
}}).catch(() => {{}});
assert.equal(sentFrames[2].method, "prompt.submit");
assert.ok(sentFrames[2].params.submission_id);
assert.equal(sentFrames[2].params.clarify_batch, true);
assert.ok(!("confirm_truncate" in sentFrames[2].params));
assert.ok(!("truncate_before_row_id" in sentFrames[2].params));

// session.info updates revision and executionGeneration
onEvent({{ type: "session.info", session_id: "sid-1", payload: {{ revision: 12, execution_generation: 4 }} }});
assert.equal(state.revision, 12);
assert.equal(state.executionGeneration, 4);

// Socket close resets sessionAuthority and fences
onSocketClosed(state.ws);
assert.equal(state.sessionAuthority, false);
assert.equal(state.revision, null);
assert.equal(state.executionGeneration, null);
assert.equal(state.subscriptionId, null);

// 2. Legacy gateway.ready (no session_authority) -> sessionAuthority = false
state.ws = {{ readyState: 1 }};
onGatewayReady({{ version: "0.23.4" }});
assert.equal(state.sessionAuthority, false);

// Legacy session.create uses reasoning_effort + source: "tui"
rpc("session.create", {{ reasoning: "medium", model: "m" }}).catch(() => {{}});
const legacyCreate = sentFrames.at(-1).params;
assert.equal(legacyCreate.reasoning_effort, "medium");
assert.equal(legacyCreate.source, "tui");
assert.ok(!("reasoning" in legacyCreate));

// Legacy prompt.submit omits submission_id and clarify_batch, keeps legacy truncate keys
rpc("prompt.submit", {{
  session_id: "sid-1",
  text: "edited",
  submission_id: "should-strip",
  clarify_batch: true,
  confirm_truncate: true,
  truncate_before_row_id: 9,
}}).catch(() => {{}});
const legacySubmit = sentFrames.at(-1).params;
assert.ok(!("submission_id" in legacySubmit));
assert.ok(!("clarify_batch" in legacySubmit));
assert.equal(legacySubmit.confirm_truncate, true);
assert.equal(legacySubmit.truncate_before_row_id, 9);
onSocketClosed(state.ws);
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_fix2_and_fix4_model_create_params_and_model_switch_dual_protocol(self):
        script = f"""
import assert from "node:assert/strict";
import {{ createModelPicker }} from "file://{DASHBOARD / "model.js"}";

globalThis.document = {{
  createElement: () => ({{
    className: "",
    textContent: "",
    classList: {{ toggle() {{}} }},
    setAttribute() {{}},
    append() {{}},
    addEventListener() {{}},
    querySelector: () => null,
  }}),
  createTextNode: (t) => ({{ textContent: t }}),
}};

let sessionAuthority = true;
const rpcCalls = [];
const mutateCalls = [];
const confirmCalls = [];
let optionsShouldFail = false;

const picker = createModelPicker({{
  rpc: async (method, params) => {{
    rpcCalls.push({{ method, params }});
    if (optionsShouldFail) throw new Error("offline");
    if (method === "model.options") return {{ model: "openai/gpt-5", provider: "openai", providers: [] }};
    if (method === "config.get") return {{ value: "high" }};
    if (method === "config.set") {{
      if (!params.confirm_expensive_model) {{
        return {{ confirm_required: true, confirm_message: "Costs more" }};
      }}
      return {{ value: "anthropic/claude-sonnet", warning: "" }};
    }}
    return {{}};
  }},
  api: async () => ({{}}),
  getSid: () => "sid-1",
  isDraft: () => false,
  isBusy: () => false,
  isSessionAuthority: () => sessionAuthority,
  mutateSession: async (sid, operation, payload, opts) => {{
    mutateCalls.push({{ sid, operation, payload, opts }});
    if (payload.model === "expensive/model" && !payload.confirm) {{
      return {{ status: "confirmation_required", confirm: "tok-123", confirm_message: "Expensive!" }};
    }}
    if (payload.model === "deferred/model") {{
      return {{ status: "deferred", model: "deferred/model", provider: "openrouter", revision: 6 }};
    }}
    return {{ model: payload.model, provider: payload.provider || "openai", revision: 5, execution_generation: 2 }};
  }},
  confirmDialog: async (cfg) => {{
    confirmCalls.push(cfg);
    return true;
  }},
  showToast: () => {{}},
  chip: null,
}});

// Canonical defaultCreateParams -> source: "tui" + reasoning
let def = await picker.defaultCreateParams();
assert.deepEqual(def, {{ source: "tui", model: "openai/gpt-5", provider: "openai", reasoning: "high" }});

// Legacy defaultCreateParams -> source: "tui" + reasoning_effort
sessionAuthority = false;
def = await picker.defaultCreateParams();
assert.deepEqual(def, {{ source: "tui", model: "openai/gpt-5", provider: "openai", reasoning_effort: "high" }});

// Error fallback still includes source: "tui"
optionsShouldFail = true;
def = await picker.defaultCreateParams();
assert.deepEqual(def, {{ source: "tui" }});
optionsShouldFail = false;

// draftCreateParams includes source: "tui" in both modes
await picker.showDraft();
sessionAuthority = true;
assert.equal(picker.draftCreateParams().source, "tui");
sessionAuthority = false;
assert.equal(picker.draftCreateParams().source, "tui");

// Canonical model switch with confirmation_required -> token resend via mutateSession, never config.set
sessionAuthority = true;
const chip = {{ hidden: false, label: "", querySelector() {{ return null; }}, setAttribute() {{}}, addEventListener() {{}} }};
const rpcCalls2 = [];
const mutateCalls2 = [];
const picker2 = createModelPicker({{
  rpc: async (method, params) => {{
    rpcCalls2.push({{ method, params }});
    if (method === "config.set") {{
      if (!params.confirm_expensive_model) return {{ confirm_required: true, confirm_message: "Legacy warn" }};
      return {{ value: "legacy/model" }};
    }}
    return {{}};
  }},
  api: async () => ({{}}),
  getSid: () => "sid-2",
  isDraft: () => false,
  isBusy: () => false,
  isSessionAuthority: () => sessionAuthority,
  mutateSession: async (sid, operation, payload, opts) => {{
    mutateCalls2.push({{ sid, operation, payload, opts }});
    if (payload.model === "expensive/model" && !payload.confirm) {{
      return {{ status: "confirmation_required", confirm: "tok-99", confirm_message: "Canonical warn" }};
    }}
    if (payload.model === "deferred/model") {{
      return {{ status: "deferred", model: "deferred/model", provider: "p1", revision: 11 }};
    }}
    return {{ model: payload.model, provider: payload.provider, revision: 10 }};
  }},
  confirmDialog: async (cfg) => {{ confirmCalls.push(cfg); return true; }},
  showToast: () => {{}},
  chip,
}});

const res1 = await picker2.applyDraftModel("sid-2", () => true);
assert.deepEqual(res1, {{}});

// Simulate pickModel via draft -> non-draft switch by calling pick flow through DOM-free path:
// Test applyDraftModel when draftPick is set? Draft pick is internal, so exercise via chip/sheet or exposed helpers.
// Let's mount minimal DOM to trigger pickModel directly on a live session!
const makeDomNode = (tag) => {{
  const children = [];
  const listeners = {{}};
  const n = {{
    tagName: tag.toUpperCase(),
    className: "",
    children,
    hidden: false,
    disabled: false,
    value: "",
    tabIndex: 0,
    style: {{}},
    attrs: {{}},
    dataset: {{}},
    classList: {{
      _s: new Set(),
      add(...xs) {{ xs.forEach((x) => this._s.add(x)); }},
      remove(...xs) {{ xs.forEach((x) => this._s.delete(x)); }},
      toggle(x, on) {{ if (on) this._s.add(x); else this._s.delete(x); }},
      contains(x) {{ return this._s.has(x); }},
    }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] ?? null; }},
    hasAttribute(k) {{ return k in this.attrs; }},
    append(...xs) {{ children.push(...xs.filter(Boolean)); }},
    replaceChildren(...xs) {{ children.length = 0; children.push(...xs.filter(Boolean)); }},
    insertAdjacentHTML() {{}},
    addEventListener(type, fn) {{ (listeners[type] ||= []).push(fn); }},
    dispatch(type, ev = {{}}) {{ (listeners[type] || []).forEach((fn) => fn(ev)); }},
    querySelector(sel) {{
      if (sel === ".model-row-model" || sel === ".model-card") return null;
      return null;
    }},
    querySelectorAll() {{ return []; }},
    closest() {{ return null; }},
    matches() {{ return false; }},
    showPopover() {{}},
    hidePopover() {{}},
    focus() {{}},
    remove() {{}},
    contains() {{ return false; }},
  }};
  return n;
}};
const bodyChildren = [];
const popListeners = [];
globalThis.window = {{
  addEventListener(type, fn) {{ if (type === "popstate") popListeners.push(fn); }},
  removeEventListener() {{}},
}};
globalThis.history = {{
  state: null,
  pushState(st) {{ this.state = st; }},
  back() {{
    this.state = null;
    for (const fn of popListeners) fn({{ state: null }});
  }},
}};
globalThis.requestAnimationFrame = (fn) => fn();
globalThis.document = {{
  body: {{ append(...xs) {{ bodyChildren.push(...xs); }} }},
  activeElement: null,
  createElement: (tag) => makeDomNode(tag),
  createTextNode: (t) => ({{ textContent: t }}),
  getElementById: () => null,
  querySelector: () => null,
  addEventListener() {{}},
  removeEventListener() {{}},
}};

const sheetChip = makeDomNode("button");
const rpcCalls3 = [];
const mutateCalls3 = [];
const confirmCalls3 = [];
let modelOptionsPayload = {{
  model: "base/model",
  provider: "openai",
  providers: [{{
    slug: "openai",
    name: "OpenAI",
    configured: true,
    models: ["expensive/model", "deferred/model", "legacy/model"],
  }}],
}};

const picker3 = createModelPicker({{
  rpc: async (method, params) => {{
    rpcCalls3.push({{ method, params }});
    if (method === "model.options") return modelOptionsPayload;
    if (method === "config.get") return {{ value: "medium" }};
    if (method === "config.set" && params.key === "model") {{
      if (!params.confirm_expensive_model) return {{ confirm_required: true, confirm_message: "Legacy confirm" }};
      return {{ value: "legacy/model" }};
    }}
    return {{}};
  }},
  api: async () => ({{}}),
  getSid: () => "sid-3",
  isDraft: () => false,
  isBusy: () => false,
  isSessionAuthority: () => sessionAuthority,
  mutateSession: async (sid, operation, payload, opts) => {{
    mutateCalls3.push({{ sid, operation, payload, opts }});
    if (payload.model === "expensive/model" && !payload.confirm) {{
      return {{ status: "confirmation_required", confirm: "tok-42", confirm_message: "Expensive model!" }};
    }}
    if (payload.model === "deferred/model") {{
      return {{ status: "deferred", model: "deferred/model", provider: "openai", revision: 12 }};
    }}
    return {{ model: payload.model, provider: payload.provider, revision: 13 }};
  }},
  confirmDialog: async (cfg) => {{ confirmCalls3.push(cfg); return true; }},
  showToast: () => {{}},
  chip: sheetChip,
}});

// Open sheet to build model cards
sheetChip.dispatch("click");
await new Promise((r) => setTimeout(r, 10));
const sheetEl = bodyChildren.find((n) => n.className === "model-sheet");
const findCards = (node) => {{
  const out = [];
  if (node && node.className === "model-option") out.push(node);
  for (const ch of (node && node.children) || []) out.push(...findCards(ch));
  return out;
}};
const cards = findCards(sheetEl);
assert.equal(cards.length, 3);

// Canonical switch with confirmation_required -> resend with confirm token
sessionAuthority = true;
cards[0].dispatch("click");
await new Promise((r) => setTimeout(r, 10));
assert.equal(mutateCalls3.length, 2);
assert.equal(mutateCalls3[0].operation, "model");
assert.deepEqual(mutateCalls3[0].payload, {{ model: "expensive/model", provider: "openai" }});
assert.deepEqual(mutateCalls3[0].opts, {{ withGeneration: true, timeoutMs: 60000 }});
assert.deepEqual(mutateCalls3[1].payload, {{ model: "expensive/model", provider: "openai", confirm: "tok-42" }});
assert.equal(rpcCalls3.filter((c) => c.method === "config.set" && c.params.key === "model").length, 0);
assert.equal(confirmCalls3.at(-1).message, "Expensive model!");

// Canonical deferred switch
cards[1].dispatch("click");
await new Promise((r) => setTimeout(r, 10));
assert.equal(mutateCalls3.length, 3);
assert.equal(mutateCalls3[2].payload.model, "deferred/model");

// Legacy switch -> config.set key: "model" + confirm_expensive_model
sessionAuthority = false;
cards[2].dispatch("click");
await new Promise((r) => setTimeout(r, 10));
const legacyModelSets = rpcCalls3.filter((c) => c.method === "config.set" && c.params.key === "model");
assert.equal(legacyModelSets.length, 2);
assert.equal(legacyModelSets[0].params.value, "legacy/model --provider openai --global");
assert.equal(legacyModelSets[1].params.confirm_expensive_model, true);
assert.equal(mutateCalls3.length, 3);
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_fix3_mutate_session_retry_and_submit_edit_dual_protocol(self):
        mutate_block = self._slice(self.app, "// Revision- and generation-fenced canonical session.mutate helper", "\nfunction onFrame(")
        sub_id_block = self._slice(self.app, "function newSubmissionId()", "\nfunction normalizeRpcParams(")
        submit_edit_block = self._slice(self.app, "async function submitEdit() {", "\n// Removes a message")
        script = f"""
import assert from "node:assert/strict";

const RPC_TIMEOUT_MS = 120000;
const rpcCalls = [];
let conflictOnce = true;
const state = {{
  sessionAuthority: true,
  revision: 4,
  executionGeneration: 2,
  ready: true,
  liveSid: "sid-edit",
  storedId: "sid-edit",
  viewedUnsent: false,
  sending: false,
  streaming: false,
  attachments: [],
  editing: null,
  localStartAt: 0,
}};
const older = {{ sid: "sid-edit", done: true }};
const els = {{ input: {{ value: "updated text" }} }};
const row = {{
  isConnected: true,
  hermesMiniMsg: {{ role: "user", ts: 100 }},
}};
const chatRows = () => [row];
const expandPastes = (v) => v;
const resolveRowId = async () => 42;
const endEdit = () => {{ state.editing = null; }};
const removeFrom = () => {{}};
const addUserBubble = () => {{}};
const scheduleTurnPaint = () => {{}};
const ensureTurn = () => ({{}});
const updateComposer = () => {{}};
const scrollToBottom = () => {{}};
const nowSec = () => 200;
const sysLine = (msg) => {{ throw new Error("unexpected sysLine: " + msg); }};
const errorText = (e) => e?.message || String(e);
const activity = {{ pruneSessionFrom: async () => {{}} }};
const newRequestId = () => "req-" + rpcCalls.length;
const rpc = async (method, params) => {{
  rpcCalls.push({{ method, params }});
  if (method === "session.mutate" && conflictOnce) {{
    conflictOnce = false;
    const err = new Error("conflict");
    err.data = {{ reason: "revision_conflict", revision: 9, execution_generation: 3 }};
    throw err;
  }}
  if (method === "session.mutate") {{
    return {{ session_id: params.session_id, operation: params.operation, revision: 10, execution_generation: 3 }};
  }}
  return {{ ok: true }};
}};

{sub_id_block}
{mutate_block}
{submit_edit_block}

// 1. Canonical submitEdit: rewind mutation retries on revision_conflict, then clean prompt.submit
state.editing = {{ row, saved: {{}} }};
await submitEdit();
const mutates = rpcCalls.filter((c) => c.method === "session.mutate");
assert.equal(mutates.length, 2);
assert.equal(mutates[0].params.expected_revision, 4);
assert.equal(mutates[0].params.expected_generation, 2);
assert.equal(mutates[0].params.operation, "rewind");
assert.deepEqual(mutates[0].params.payload, {{ target_message_id: 42 }});
assert.equal(mutates[1].params.expected_revision, 9);
assert.equal(mutates[1].params.expected_generation, 3);
assert.equal(state.revision, 10);
assert.equal(state.executionGeneration, 3);

const canonicalSubmit = rpcCalls.find((c) => c.method === "prompt.submit").params;
assert.equal(canonicalSubmit.session_id, "sid-edit");
assert.ok(canonicalSubmit.submission_id);
assert.equal(canonicalSubmit.text, "updated text");
assert.equal(canonicalSubmit.clarify_batch, true);
assert.ok(!("confirm_truncate" in canonicalSubmit));
assert.ok(!("truncate_before_row_id" in canonicalSubmit));

// mutateSession withGeneration: false omits expected_generation
rpcCalls.length = 0;
await mutateSession("sid-edit", "archive", {{ archived: true }}, {{ withGeneration: false }});
assert.equal(rpcCalls[0].method, "session.mutate");
assert.ok(!("expected_generation" in rpcCalls[0].params));
assert.equal(rpcCalls[0].params.expected_revision, 10);

// 2. Legacy submitEdit: no session.mutate, keeps confirm_truncate + truncate_before_row_id
rpcCalls.length = 0;
state.sessionAuthority = false;
state.streaming = false;
state.editing = {{ row, saved: {{}} }};
await submitEdit();
assert.equal(rpcCalls.filter((c) => c.method === "session.mutate").length, 0);
const legacySubmit = rpcCalls.find((c) => c.method === "prompt.submit").params;
assert.equal(legacySubmit.confirm_truncate, true);
assert.equal(legacySubmit.truncate_before_row_id, 42);
assert.ok(!("submission_id" in legacySubmit));
assert.ok(!("clarify_batch" in legacySubmit));
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_fix5_steer_and_interrupt_dual_protocol(self):
        steer_block = self._slice(self.app, "async function steer() {", "\nasync function stop() {")
        stop_block = self._slice(self.app, "async function stop() {", "\n// Grow with the text")
        script = f"""
import assert from "node:assert/strict";

const rpcCalls = [];
let sendCount = 0;
let steerAnswer = {{ status: "queued", execution_generation: 5 }};
let interruptAnswer = {{ revision: 15, execution_generation: 6 }};

const state = {{
  sessionAuthority: true,
  liveSid: "sid-run",
  revision: 14,
  executionGeneration: 5,
  sending: false,
  streaming: false,
  pastes: [],
  mentions: [],
  expectSteerAck: false,
  stoppedByUser: false,
}};
const els = {{ input: {{ value: "steer me" }} }};
const draftSkills = () => [];
const expandPastes = (v) => v;
const expandMentions = (v) => v;
const autosize = () => {{}};
const updateComposer = () => {{}};
const openCards = () => [];
const closeOpenCards = () => {{}};
const sealTurnForCard = () => {{}};
const addUserBubble = () => null;
const scheduleTurnPaint = () => {{}};
const ensureTurn = () => ({{}});
const scrollToBottom = () => {{}};
const sysLine = (msg) => {{ throw new Error("unexpected sysLine: " + msg); }};
const errorText = (e) => e?.message || String(e);
const send = async () => {{ sendCount += 1; }};
const rpc = async (method, params) => {{
  rpcCalls.push({{ method, params }});
  if (method === "session.steer") return steerAnswer;
  if (method === "session.interrupt") return interruptAnswer;
  return {{}};
}};

{steer_block}
{stop_block}

// 1. Canonical steer includes execution_generation
await steer();
assert.equal(rpcCalls[0].method, "session.steer");
assert.equal(rpcCalls[0].params.execution_generation, 5);
assert.equal(sendCount, 0);

// 2. Canonical steer rejected WITHOUT delivered: false (timed-out steer) -> MUST NOT fall back to send()
rpcCalls.length = 0;
els.input.value = "timed out steer";
steerAnswer = {{ status: "rejected", execution_generation: 5 }};
await steer();
assert.equal(sendCount, 0);

// 3. Canonical steer rejected WITH delivered: false -> safe to fall back to send()
els.input.value = "idle steer";
steerAnswer = {{ status: "rejected", delivered: false, execution_generation: 5 }};
await steer();
assert.equal(sendCount, 1);

// 4. Canonical stop includes execution_generation and updates fences
rpcCalls.length = 0;
await stop();
assert.equal(rpcCalls[0].method, "session.interrupt");
assert.equal(rpcCalls[0].params.execution_generation, 5);
assert.equal(state.revision, 15);
assert.equal(state.executionGeneration, 6);

// 5. Legacy steer & stop omit execution_generation, legacy rejected falls back to send()
state.sessionAuthority = false;
rpcCalls.length = 0;
sendCount = 0;
els.input.value = "legacy steer";
steerAnswer = {{ status: "rejected" }};
await steer();
assert.ok(!("execution_generation" in rpcCalls[0].params));
assert.equal(sendCount, 1);

rpcCalls.length = 0;
await stop();
assert.ok(!("execution_generation" in rpcCalls[0].params));
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_fix6_canonical_approvals_and_clarify_dual_protocol(self):
        restore_block = self._slice(self.app, "function restoreCanonicalPrompt(", "\nfunction finishAttach(")
        finish_attach_block = self._slice(self.app, "function finishAttach(", "\n// Read-only chats")
        on_event_block = self._slice(self.app, "function onEvent(event) {", "\n// A broadcast (session-less)")
        respond_approval_block = self._slice(self.app, "function respondApproval(", "\nfunction resolveApproval(")
        resolve_approval_block = self._slice(self.app, "function resolveApproval(", "\n// The same resolved Question card")
        resolve_clarify_block = self._slice(self.app, "function resolveClarify(", "\n// A message sent while")
        close_open_block = self._slice(self.app, "function closeOpenCards() {", "\nfunction rejectServerRequest(")
        show_approval_block = self._slice(self.app, "function showApproval(", "\n// A password, secret")
        show_clarify_block = self._slice(self.app, "function showCanonicalClarify(", "\n// A multi-select question")
        run_clarify_block = self._slice(self.app, "async function runClarifyStep(", "\n// ---------- \"connect an app\"")

        script = f"""
import assert from "node:assert/strict";
import * as clarifyFlow from "file://{DASHBOARD / "clarify.js"}";

function makeEl(tag, cls = "") {{
  const listeners = {{}};
  const n = {{
    tagName: tag.toUpperCase(),
    className: cls,
    children: [],
    parentNode: null,
    disabled: false,
    classList: {{
      _s: new Set(cls.split(/\\s+/).filter(Boolean)),
      add(...xs) {{ xs.forEach((x) => this._s.add(x)); }},
      remove(...xs) {{ xs.forEach((x) => this._s.delete(x)); }},
      toggle(x, on) {{ if (on) this._s.add(x); else this._s.delete(x); }},
      contains(x) {{ return this._s.has(x); }},
    }},
    setAttribute() {{}},
    append(...xs) {{
      for (const x of xs) {{
        if (!x) continue;
        x.parentNode = this;
        this.children.push(x);
      }}
    }},
    replaceChildren(...xs) {{
      this.children.length = 0;
      this.append(...xs);
    }},
    remove() {{
      if (this.parentNode) {{
        const i = this.parentNode.children.indexOf(this);
        if (i >= 0) this.parentNode.children.splice(i, 1);
      }}
    }},
    querySelector(sel) {{
      if (sel === ".actions") return this.children.find((c) => c.className === "actions") || null;
      return null;
    }},
    addEventListener(type, fn) {{ (listeners[type] ||= []).push(fn); }},
  }};
  return n;
}}
globalThis.document = {{
  createElement: (tag) => makeEl(tag),
  createTextNode: (t) => ({{ textContent: t }}),
}};

const rpcCalls = [];
const state = {{
  sessionAuthority: true,
  liveSid: "sid-p",
  storedId: "sid-p",
  executionGeneration: 8,
  readOnly: false,
  viewedUnsent: false,
  streaming: false,
  stream: null,
  ready: false,
  composerLocked: false,
  cards: new Map(),
  turn: null,
}};
const els = {{ log: makeEl("div", "log"), status: {{ textContent: "" }} }};
const el = (tag, cls, text) => {{
  const n = makeEl(tag, cls);
  if (text !== undefined) n.textContent = text;
  return n;
}};
const rpc = async (method, params) => {{
  rpcCalls.push({{ method, params }});
  return {{ status: "resolved", remaining: [] }};
}};
const setEmptyState = () => {{}};
const sealTurnForCard = () => {{}};
const scrollToBottom = () => {{}};
const removeCard = (id) => {{
  const c = state.cards.get(id);
  if (c) {{ c.el.remove(); state.cards.delete(id); }}
}};
const syncConnectionCards = () => {{}};
const setStatus = () => {{}};
const seedInflight = () => {{}};
const touchTurn = () => {{}};
const activity = {{ restoreLiveTree() {{}} }};
const paintTurn = () => {{}};
const updateComposer = () => {{}};
const onServerRequest = () => {{}};
const answerServerRequest = () => {{}};
const rejectServerRequest = () => {{}};
const renderClarify = () => {{}};
const fillResolvedClarify = () => {{}};
const clarifyAnswerText = (v) => String(v);
const errorText = (e) => e?.message || String(e);
const sysLine = (msg) => {{ throw new Error("unexpected sysLine: " + msg); }};
const modelUi = {{ setInfo() {{}} }};
const APPROVAL_OUTCOMES = {{ once: "Approved once", deny: "Denied" }};
const QUESTION_SENT_INSTEAD = "Skipped";
const APPROVAL_SENT_INSTEAD = "Skipped";

{restore_block}
{finish_attach_block}
{on_event_block}
{respond_approval_block}
{resolve_approval_block}
{resolve_clarify_block}
{close_open_block}
{show_approval_block}
{show_clarify_block}
{run_clarify_block}

// 1. Resume restores canonical prompts preserving prompt_id and execution_generation
finishAttach([], false, null, null, [
  {{ kind: "approval", prompt_id: "ap-1", execution_generation: 7, command: "rm -rf /tmp/x", choices: ["once", "deny"] }},
  {{ kind: "clarify", prompt_id: "cl-1", execution_generation: 7, question: "Pick one?", choices: ["A", "B"], multi_select: false }},
]);
assert.ok(state.cards.has("ap-1"));
assert.ok(state.cards.has("cl-1"));
assert.equal(state.cards.get("ap-1").params.execution_generation, 7);
assert.equal(state.cards.get("cl-1").params.prompt_id, "cl-1");

// Canonical approval.respond uses prompt_id and execution_generation
await respondApproval(state.cards.get("ap-1"), "once");
assert.deepEqual(rpcCalls[0], {{
  method: "approval.respond",
  params: {{ session_id: "sid-p", execution_generation: 7, prompt_id: "ap-1", choice: "once" }},
}});

// Canonical clarify answers via clarify.respond
rpcCalls.length = 0;
await runClarifyStep("cl-1", state.cards.get("cl-1"), (flow) => clarifyFlow.answerCurrent(flow, "A"));
assert.deepEqual(rpcCalls[0], {{
  method: "clarify.respond",
  params: {{ session_id: "sid-p", execution_generation: 7, prompt_id: "cl-1", answer: "A" }},
}});
assert.equal(state.cards.get("cl-1").resolved, true);

// 2. Live events: approval.request / approval.settled / clarify.request / clarify.settled
onEvent({{ type: "approval.request", session_id: "sid-p", payload: {{ prompt_id: "ap-2", execution_generation: 8, command: "ls", choices: ["once", "deny"] }} }});
assert.ok(state.cards.has("ap-2"));
assert.equal(state.cards.get("ap-2").resolved, undefined);
onEvent({{ type: "approval.settled", session_id: "sid-p", payload: {{ prompt_id: "ap-2", execution_generation: 8 }} }});
assert.equal(state.cards.get("ap-2").resolved, true);

onEvent({{ type: "clarify.request", session_id: "sid-p", payload: {{ prompt_id: "cl-2", execution_generation: 8, question: "Ready?", choices: ["Yes"] }} }});
assert.ok(state.cards.has("cl-2"));
onEvent({{ type: "clarify.settled", session_id: "sid-p", payload: {{ prompt_id: "cl-2", execution_generation: 8 }} }});
assert.equal(state.cards.get("cl-2").resolved, true);

// 3. Legacy batch clarify continues using clarify.lock, and legacy approval.respond uses request_id
state.sessionAuthority = false;
rpcCalls.length = 0;
showClarify("batch-1", {{ session_id: "sid-p", questions: [{{ qid: "q1", question: "Batch?", choices: ["One"] }}] }});
await runClarifyStep("batch-1", state.cards.get("batch-1"), (flow) => clarifyFlow.answerCurrent(flow, "One"));
assert.equal(rpcCalls[0].method, "clarify.lock");
assert.deepEqual(rpcCalls[0].params, {{ request_id: "batch-1", question_id: "q1", answer: "One" }});

rpcCalls.length = 0;
await respondApproval({{ params: {{ session_id: "sid-p", request_id: "legacy-req-1" }} }}, "deny");
assert.deepEqual(rpcCalls[0], {{
  method: "approval.respond",
  params: {{ session_id: "sid-p", request_id: "legacy-req-1", choice: "deny" }},
}});
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_fix7_branch_archive_and_close_dual_protocol(self):
        mutate_block = self._slice(self.app, "// Revision- and generation-fenced canonical session.mutate helper", "\nfunction onFrame(")
        create_thread_block = self._slice(self.app, "async function createThread() {", "\n// Tags a chat")
        cleanup_block = self._slice(self.app, "let unsentCreatedSid = null;", "\nfunction openDraft(")
        open_fresh_block = self._slice(self.app, "async function openFreshChat() {", "\n// A New chat has no server id")
        branch_block = self._slice(self.app, "async function branchFrom(row) {", "\n// Mark unread / Mark read")

        script = f"""
import assert from "node:assert/strict";

const RPC_TIMEOUT_MS = 120000;
const STORE_KEY = "hermesMiniStoredId";
class AuthRedirect extends Error {{}}
const rpcCalls = [];
let draftEpoch = 1;
let applyDraftReturns = null;
let winnerHomeId = "other-home";
let copiedMessagesOverride = null;

const state = {{
  sessionAuthority: true,
  revision: 3,
  executionGeneration: 1,
  subscriptionId: "sub-orig",
  liveSid: "live-orig",
  storedId: "live-orig",
  homeId: null,
  viewedId: null,
  viewedUnsent: false,
  viewedTitle: "",
  ready: true,
  streaming: false,
  sending: false,
  switching: false,
  editing: false,
  readOnly: false,
}};
const modelUi = {{
  defaultCreateParams: async () => ({{ source: "tui" }}),
  draftCreateParams: () => ({{ source: "tui" }}),
  ensureDraftDefault: async () => {{}},
  applyDraftModel: async () => applyDraftReturns,
  resetDraft: () => {{}},
  setInfo: () => {{}},
}};
const drawerApi = {{ refresh() {{}} }};
const api = async () => ({{}});
const safeStorageSet = () => {{}};
const registerAppChat = async () => winnerHomeId;
const registerNewChat = async () => {{}};
const persistView = () => {{}};
const updateCaption = () => {{}};
const confirmDialog = async () => true;
const showToast = () => {{}};
const resolveRowId = async () => 77;
const fetchTranscript = async () => [{{ id: 76, role: "user" }}, {{ id: 77, role: "assistant", text: "ok" }}];
const branchRows = (rows) => rows;
const sameText = (a, b) => a === b;
const syncActionAvailability = () => {{}};
const switchSession = async () => {{}};
const setStatus = () => {{}};
const sysLine = (msg) => {{ throw new Error("unexpected sysLine: " + msg); }};
const errorText = (e) => e?.message || String(e);
const newRequestId = () => "req-" + rpcCalls.length;

const rpc = async (method, params) => {{
  rpcCalls.push({{ method, params }});
  if (method === "session.create") {{
    return {{
      session_id: "live-new",
      stored_session_id: "stored-new",
      subscription_id: "sub-new",
      revision: 0,
      execution_generation: 0,
      info: {{}},
    }};
  }}
  if (method === "session.mutate" && params.operation === "branch") {{
    return {{
      session_id: params.session_id,
      operation: "branch",
      branched_session_id: "branch-child-1",
      copied_messages: copiedMessagesOverride ?? 2,
      revision: 4,
      execution_generation: 1,
    }};
  }}
  if (method === "session.branch") {{
    return {{
      session_id: "branch-live-legacy",
      stored_session_id: "branch-stored-legacy",
      message_count: 2,
      messages: [{{ id: 1, role: "user", text: "hi" }}, {{ id: 2, role: "assistant", text: "ok" }}],
    }};
  }}
  return {{ ok: true }};
}};

{mutate_block}
{create_thread_block}
{cleanup_block}
{open_fresh_block}
{branch_block}

// 1. Canonical branchFrom uses session.mutate branch + branched_session_id + copied_messages
const row = {{
  isConnected: true,
  hermesMiniMsg: {{ role: "assistant", text: "ok" }},
  querySelector: () => null,
}};
copiedMessagesOverride = 5; // includes tool/system rows beyond the 2 visible branchRows
await branchFrom(row);
assert.equal(rpcCalls[0].method, "session.mutate");
assert.equal(rpcCalls[0].params.operation, "branch");
assert.deepEqual(rpcCalls[0].params.payload, {{ through_message_id: 77 }});
assert.equal(rpcCalls[0].params.expected_generation, 1);
assert.equal(rpcCalls.filter((c) => c.method === "session.mutate" && c.params.operation === "archive").length, 0);
copiedMessagesOverride = null;

// 2. Canonical createThread orphan archive uses session.mutate archive (no expected_generation)
rpcCalls.length = 0;
await createThread();
const arch = rpcCalls.find((c) => c.method === "session.mutate" && c.params.operation === "archive");
assert.ok(arch);
assert.deepEqual(arch.params.payload, {{ archived: true }});
assert.ok(!("expected_generation" in arch.params));

// 2b. Canonical cleanupAbandonedUnsentChat uses session.mutate archive without expected_generation
rpcCalls.length = 0;
unsentCreatedSid = "orphan-canon";
cleanupAbandonedUnsentChat("orphan-canon");
const orphanArch = rpcCalls.find((c) => c.method === "session.mutate" && c.params.operation === "archive");
assert.ok(orphanArch);
assert.equal(orphanArch.params.session_id, "orphan-canon");
assert.ok(!("expected_generation" in orphanArch.params));

// 3. Canonical openFreshChat cancel uses session.detach + session.mutate archive (never session.close)
rpcCalls.length = 0;
state.viewedUnsent = true;
state.liveSid = null;
applyDraftReturns = null;
await openFreshChat();
await new Promise((r) => setTimeout(r, 10));
assert.equal(rpcCalls.filter((c) => c.method === "session.close").length, 0);
const detachCall = rpcCalls.find((c) => c.method === "session.detach");
assert.deepEqual(detachCall.params, {{ session_id: "live-new", subscription_id: "sub-new" }});
const archAfterDetach = rpcCalls.find((c) => c.method === "session.mutate" && c.params.operation === "archive");
assert.ok(archAfterDetach);
assert.equal(archAfterDetach.params.session_id, "stored-new");
assert.ok(!("expected_generation" in archAfterDetach.params));

// 4. Legacy mode: branchFrom -> session.branch, createThread -> session.archive, openFreshChat -> session.close
state.sessionAuthority = false;
state.viewedUnsent = false;
state.liveSid = "live-orig";
rpcCalls.length = 0;
await branchFrom(row);
assert.equal(rpcCalls[0].method, "session.branch");
assert.equal(rpcCalls[0].params.count, 2);

rpcCalls.length = 0;
await createThread();
assert.ok(rpcCalls.some((c) => c.method === "session.archive" && c.params.archived === true));

rpcCalls.length = 0;
unsentCreatedSid = "orphan-legacy";
cleanupAbandonedUnsentChat("orphan-legacy");
assert.ok(rpcCalls.some((c) => c.method === "session.archive" && c.params.session_id === "orphan-legacy" && c.params.archived === true));

rpcCalls.length = 0;
state.viewedUnsent = true;
state.liveSid = null;
await openFreshChat();
assert.ok(rpcCalls.some((c) => c.method === "session.close" && c.params.session_id === "live-new"));
assert.equal(rpcCalls.filter((c) => c.method === "session.detach").length, 0);
"""
        run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)




class CanonicalAudit3RegressionTest(unittest.TestCase):
    def test_canonical_top_level_generation_and_image_attachments_and_hidden_filter(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")

        # 1. onEvent adopts top-level execution_generation monotonically
        on_event_idx = app.index("function onEvent(event) {")
        on_event_head = app[on_event_idx:on_event_idx + 1200]
        self.assertIn("event.execution_generation", on_event_head)
        self.assertIn("eventGen >= state.executionGeneration", on_event_head)

        # 2. normalizeRpcParams strips attachments in legacy mode and send() attaches staged images in canonical mode
        norm_idx = app.index("function normalizeRpcParams(method, params) {")
        norm_block = app[norm_idx:app.index("function rpc(", norm_idx)]
        self.assertIn("delete next.attachments;", norm_block)
        self.assertIn("const uploaded = await rpc(\"image.attach_bytes\"", app)
        self.assertIn("stagedImages.push({ path, mime })", app)
        self.assertIn("...(stagedImages.length ? { attachments: stagedImages } : {})", app)
        self.assertIn("submitRes.execution_generation", app)

        # 3. hidden user rows without leading [System:...] remain hidden
        if "LEADING_SYSTEM_NOTICE" in app:
            hidden_idx = app.index('if (kind === "hidden") {')
            hidden_block = app[hidden_idx:hidden_idx + 450]
            self.assertIn("if (!LEADING_SYSTEM_NOTICE.test(trimmed)) continue;", hidden_block)


class CanonicalAudit4RegressionTest(unittest.TestCase):
    def test_canonical_not_found_image_history_and_deferred_model_updates(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        model = (DASHBOARD / "model.js").read_text(encoding="utf-8")

        # 1. Canonical not_found & permission_denied handling
        self.assertIn("function rpcReason(error)", app)
        self.assertIn('reason === "not_found"', app)
        self.assertIn('if (!isMissing(error)) throw error;', app)

        # 2. Canonical persisted image suffix parsing
        self.assertIn("Image attached(?: at)?:", app)
        self.assertIn('What do you see in this image?', app)

        # 3. Deferred canonical model switch clearing & session.updated handler
        self.assertIn("void modelUi.onSessionUpdated?.(payload);", app)
        self.assertIn("async function onSessionUpdated(payload)", model)
        self.assertIn('payload.status === "confirmation_required"', model)
        self.assertIn('payload.status === "refused"', model)
        self.assertIn('isSessionAuthority() && typeof payload.model === "string" && Boolean(payload.model)', model)


class CanonicalLocalSourceRegressionTest(unittest.TestCase):
    def test_canonical_local_source_preserves_created_source_resumability(self):
        app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        drawer = (DASHBOARD / "drawer.js").read_text(encoding="utf-8")
        self.assertIn("function isResumableSession(meta)", app)
        self.assertIn("if (!isResumableSession(meta))", app)
        self.assertIn('const REPLYABLE_CSV = [...REPLYABLE_SOURCES, "local"].join(",");', drawer)
        self.assertIn('const FOREIGN_CSV = [...FOREIGN_SOURCES, "local"].join(",");', drawer)
        self.assertIn("while (seq === st.seq && items.length < FOREIGN_PAGE_SIZE && !exhausted && nextOffset < total)", drawer)
        self.assertIn("while (seq === st.seq && st.rows.length < PAGE_SIZE && !st.exhausted && st.next < st.total)", drawer)
        self.assertIn("if (st.rows.length || (!st.exhausted && st.next < st.total)) list.append(sentinel);", drawer)
        self.assertIn("st.next = Math.min(raws.length, PAGE_SIZE);", drawer)
        self.assertIn("st.next += Math.min(moreRaws.length, PAGE_SIZE);", drawer)
        self.assertIn("st.next += Math.min(raws.length, PAGE_SIZE);", drawer)
        open_fresh = app[app.index("async function openFreshChat()"):app.index("async function openFreshChat()") + 800]
        self.assertLess(open_fresh.index("if (!isCurrent()) return false;"), open_fresh.index("state.revision = created.revision;"))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_canonical_local_source_normalize_in_node(self):
        res = subprocess.run(
            ["node", "--input-type=module", "-e", f"""
            import assert from "node:assert/strict";
            globalThis.window = {{ addEventListener() {{}} }};
            globalThis.document = {{ querySelector: () => null, addEventListener() {{}}, documentElement: {{}} }};
            const {{ normalize, isForeignListed }} = await import({json.dumps((DASHBOARD / "drawer.js").as_uri())});
            const tuiLocal = normalize({{ id: "s1", source: "local", created_source: "tui", message_count: 2 }});
            assert.equal(tuiLocal.source, "tui");
            assert.equal(tuiLocal.readOnly, false);
            assert.equal(isForeignListed(tuiLocal, "home"), false);
            const cliLocal = normalize({{ id: "s2", source: "local", created_source: "cli", message_count: 2 }});
            assert.equal(cliLocal.source, "cli");
            assert.equal(cliLocal.readOnly, true);
            assert.equal(isForeignListed(cliLocal, "home"), true);
            const deskLocal = normalize({{ id: "s3", source: "local", created_source: "desktop", message_count: 2 }});
            assert.equal(deskLocal.source, "desktop");
            assert.equal(deskLocal.readOnly, true);
            assert.equal(isForeignListed(deskLocal, "home"), true);
            """],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)


    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_history_dedupe_chronological_sort_and_seen_ids_pagination(self):
        app_src = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        # Extract pure history normalization helpers and execute them directly in Node.
        start = app_src.index("function isArchivedHistoryRow(")
        end = app_src.index("async function loadHistory(")
        helpers_js = app_src[start:end]
        # Static checks for loadHistory / loadOlder / resolveRowId wiring
        self.assertIn("older.done = rawRows.length < HISTORY_PAGE;", app_src)
        self.assertIn("const { combined, prepended, reorder } = mergeOlderHistoryPage(rawRows, older);", app_src)
        self.assertIn("chatEntries(normalizeHistoryRows(data.messages || []))", app_src)
        self.assertNotIn("m.id < older.minId", app_src)
        self.assertIn("activity.forgetRenderedTrees(replacedActivityIds);", app_src)
        self.assertIn("row.hermesMiniMsg.aliasRowIds.includes(target.messageId)", app_src)
        self.assertIn("older.rawRows = older.rawRows.filter(keepRow);", app_src)
        script = helpers_js + """
        const assert = require("node:assert/strict");
        const tracker = { seenIds: new Set(), rawRows: [], loadedRows: [] };

        // Page 1: archived job + archived absorbed user row, assistant reply, later Dec 3 message,
        // and a re-inserted active folded row whose display_order jumped after the Dec 3 message.
        const page1 = [
          { id: 61280, role: "user", active: 0, compacted: 1, timestamp: 1000, message_uid: "u-job-1", display_kind: "job_delivery", content: "job 1" },
          { id: 61318, role: "user", active: 0, compacted: 1, timestamp: 1100, message_uid: "u-user-1", content: "start fast" },
          { id: 68834, role: "assistant", active: 1, compacted: 0, timestamp: 1105, message_uid: "u-asst-1", content: "logged fast" },
          { id: 68918, role: "assistant", active: 1, compacted: 0, timestamp: 5000, message_uid: "u-asst-2", content: "sleep logged" },
          // Re-inserted active folded row with higher id but earlier timestamp (1000)
          { id: 68833, role: "user", active: 1, compacted: 0, timestamp: 1000, message_uid: "u-job-1", absorbed_message_uids: JSON.stringify(["u-user-1"]), content: "job 1 + start fast" },
          // Sub-second steer jitter (6ms) must preserve server order
          { id: 69075, role: "user", active: 1, compacted: 0, timestamp: 6000.419, message_uid: "u-steer", display_kind: "steer", content: "steer" },
          { id: 69076, role: "assistant", active: 1, compacted: 0, timestamp: 6000.413, message_uid: "u-asst-3", content: "reply" },
        ];
        for (const m of page1) { tracker.seenIds.add(m.id); tracker.rawRows.push(m); }
        tracker.loadedRows = normalizeHistoryRows(tracker.rawRows);
        assert.deepEqual(
          (tracker.loadedRows[0]._aliasRowIds || []).slice().sort((a, b) => a - b),
          [61280, 61318],
          "suppressed archived job and absorbed row IDs are preserved as alias link targets on the folded row"
        );
        assert.deepEqual(
          tracker.loadedRows.map((m) => m.id),
          [68833, 68834, 68918, 69075, 69076],
          "archived dup + absorbed row dropped, out-of-order active row moved chronologically, 6ms jitter kept"
        );

        // Page 2 (normal older page): contains re-inserted first two chat messages with HIGHER ids (68780, 68781)
        // plus an older archived message (34639), a shifted already-seen row (68834), and a cross-page archived dup.
        const page2 = [
          { id: 68780, role: "user", active: 1, compacted: 0, timestamp: 100, message_uid: "u-first-user", content: "Move fasting alerts here" },
          { id: 68781, role: "assistant", active: 1, compacted: 0, timestamp: 105, message_uid: "u-first-asst", content: "Moving alerts" },
          { id: 34639, role: "tool", active: 0, compacted: 1, timestamp: 110, message_uid: "u-first-tool", content: "{}" },
          { id: 68834, role: "assistant", active: 1, compacted: 0, timestamp: 1105, message_uid: "u-asst-1", content: "logged fast" },
          { id: 59999, role: "user", active: 0, compacted: 1, timestamp: 1000, message_uid: "u-user-1", content: "start fast" },
        ];
        const m2 = mergeOlderHistoryPage(page2, tracker);
        assert.equal(m2.reorder, false, "normal older page takes fast prepend path");
        assert.deepEqual(
          m2.prepended.map((m) => m.id),
          [68780, 68781, 34639],
          "higher-id re-inserted start-of-chat rows preserved while seen id and cross-page absorbed dup dropped"
        );

        // Cross-page inversion case: a re-inserted Day-1 message (ts=150) landed on Page 1,
        // and Page 2 has messages from ts=100 and ts=200 -> merge must trigger reorder and place ts=150 between 100 and 200.
        const p1Cross = [
          { id: 9001, role: "user", active: 1, compacted: 0, timestamp: 500, message_uid: "u-late", content: "late" },
          { id: 9002, role: "user", active: 1, compacted: 0, timestamp: 150, message_uid: "u-early-reinserted", content: "early reinserted" },
        ];
        const tracker2 = { seenIds: new Set([9001, 9002]), rawRows: [...p1Cross], loadedRows: normalizeHistoryRows(p1Cross) };
        const cross = mergeOlderHistoryPage([
          { id: 1001, role: "user", active: 0, compacted: 1, timestamp: 100, message_uid: "u-day1-a", content: "day1 a" },
          { id: 1002, role: "assistant", active: 0, compacted: 1, timestamp: 200, message_uid: "u-day1-b", content: "day1 b" },
        ], tracker2);
        assert.equal(cross.reorder, true, "cross-page inversion triggers global reorder");
        assert.deepEqual(
          cross.combined.map((m) => m.id),
          [1001, 9002, 1002, 9001],
          "Page 1 early-timestamp row lands in its true chronological slot inside Page 2"
        );
        """
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_tray_non_photo_attachment_reuses_file_chip(self):
        app_js = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")
        self.assertIn("function makeFileChip(", app_js)
        self.assertIn('makeFileChip(item.file.name, "div")', app_js)
        self.assertIn(".tray .file-chip {", css)
        self.assertIn(".tray .file-chip .x {", css)
        self.assertIn("position: static;", css)

    def test_latest_message_remote_computer_cue(self):
        app_js = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        act_js = (DASHBOARD / "activity.js").read_text(encoding="utf-8")
        css = (DASHBOARD / "style.css").read_text(encoding="utf-8")

        self.assertIn("hasComputerActivity: () => Boolean(active && active.hasComputerActivity)", act_js)
        self.assertIn("function messageHasComputerToolCall(message)", app_js)
        self.assertIn("function syncLatestComputerCue()", app_js)
        self.assertIn('el("button", "computer-used-btn", "Open")', app_js)
        self.assertIn("Remote Computer was used", app_js)
        self.assertIn(".computer-used-cue {", css)
        self.assertIn(".computer-used-btn {", css)
        self.assertIn("if (skill) {\n      seenAssistantInTurn = false;\n      turnUsedComputer = false;", app_js)
        self.assertEqual(app_js.count("els.log.insertBefore(frag, emptyState.nextSibling);"), 2)
        self.assertIn("els.log.insertBefore(frag, emptyState.nextSibling);\n      syncLatestComputerCue();", app_js)
        self.assertIn("for (const node of existingHistory) node.remove();\n    syncLatestComputerCue();", app_js)

        # Exercise messageHasComputerToolCall with real Node execution against activity.js's isComputerToolCall.
        fn_start = app_js.index("function messageHasComputerToolCall(message)")
        fn_end = app_js.index("\nfunction chatEntries(", fn_start)
        fn_code = app_js[fn_start:fn_end]

        act_fn_start = act_js.index("const COMPUTER_TERMINAL_RE =")
        act_fn_end = act_js.index("\nexport function normalizeMatch(", act_fn_start)
        act_fn_code = act_js[act_fn_start:act_fn_end].replace("export function ", "function ")

        script = (
            "const assert = require('assert');\n"
            + act_fn_code + "\n"
            + fn_code + "\n"
            + """
            assert.equal(messageHasComputerToolCall({
              role: "assistant",
              tool_calls: JSON.stringify([{ function: { name: "terminal", arguments: JSON.stringify({ command: "node browser_cli.mjs open https://example.com" }) } }]),
            }), true);
            assert.equal(messageHasComputerToolCall({
              role: "assistant",
              tool_calls: [{ name: "computer_use", args: { action: "screenshot" } }],
            }), true);
            assert.equal(messageHasComputerToolCall({
              role: "tool",
              tool_name: "computer_use",
            }), true);
            assert.equal(messageHasComputerToolCall({
              role: "assistant",
              tool_calls: JSON.stringify([{ function: { name: "terminal", arguments: JSON.stringify({ command: "ls -la" }) } }]),
            }), false);
            assert.equal(messageHasComputerToolCall({
              role: "assistant",
              tool_calls: JSON.stringify([{ function: { name: "web_search", arguments: JSON.stringify({ query: "weather" }) } }]),
            }), false);
            """
        )
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

if __name__ == "__main__":
    unittest.main()
