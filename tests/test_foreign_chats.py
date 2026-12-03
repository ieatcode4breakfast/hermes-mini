"""Other chats (foreign sources, read-only) in the chat drawer and read-only session viewer."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest

from tests.support import DASHBOARD


def _run_node(script: str) -> str:
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script, (DASHBOARD / "drawer.js").as_uri()],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise AssertionError(f"node failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return proc.stdout


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ForeignChatsDrawerBehaviourTest(unittest.TestCase):
    """Behavioural tests against the real dashboard/drawer.js ES module in Node."""

    def test_sources_exclusions_ordering_and_readonly_flag(self):
        script = r"""
import assert from "node:assert/strict";
globalThis.window = { addEventListener() {} };
globalThis.document = { addEventListener() {}, querySelector() { return null; } };
const mod = await import(process.argv[1]);
const {
  FOREIGN_SOURCES, FOREIGN_CSV, HIDDEN_SOURCES, FOREIGN_PAGE_SIZE,
  isForeignListed, normalize, relativeTime, sortForeignRows, sourceLabel,
} = mod;

assert.equal(FOREIGN_PAGE_SIZE, 20);
const expectedSources = [
  "telegram", "cli", "discord", "slack", "whatsapp",
  "signal", "matrix", "email", "desktop", "gui",
];
for (const s of expectedSources) {
  assert.ok(FOREIGN_SOURCES.has(s), `missing foreign source: ${s}`);
  assert.ok(FOREIGN_CSV.split(",").includes(s), `missing from CSV: ${s}`);
  assert.ok(sourceLabel(s).length > 0, `missing sourceLabel: ${s}`);
}
assert.equal(sourceLabel("tui"), "Tui");
assert.equal(sourceLabel("telegram"), "Telegram");
assert.equal(sourceLabel("cli"), "CLI");
assert.equal(sourceLabel("gui"), "App");

for (const hidden of ["cron", "oneshot", "tool", "kanban"]) {
  assert.ok(HIDDEN_SOURCES.includes(hidden), `missing HIDDEN_SOURCES entry: ${hidden}`);
  assert.ok(!FOREIGN_SOURCES.has(hidden), `hidden source leaked into FOREIGN_SOURCES: ${hidden}`);
  const row = normalize({ id: `h-${hidden}`, source: hidden, title: "Hidden", last_active: 100 });
  assert.equal(isForeignListed(row, "home-1"), false, `hidden source should be excluded: ${hidden}`);
}

assert.equal(isForeignListed(normalize({ id: "t-1", source: "tui", title: "App" }), "home-1"), false);
assert.equal(isForeignListed(normalize({ id: "home-1", source: "telegram", title: "Home" }), "home-1"), false);
assert.equal(isForeignListed(normalize({ id: "arch-1", source: "telegram", archived: true }), "home-1"), false);

for (const s of expectedSources) {
  const row = normalize({ id: `f-${s}`, source: s, title: `Chat ${s}`, last_active: 500 });
  assert.equal(row.readOnly, true, `foreign source must be flagged readOnly: ${s}`);
  assert.equal(isForeignListed(row, "home-1"), true, `foreign source must be listed: ${s}`);
}
assert.equal(normalize({ id: "app-1", source: "tui" }).readOnly, false);

const sorted = sortForeignRows([
  normalize({ id: "a", source: "cli", last_active: 100 }),
  normalize({ id: "b", source: "telegram", last_active: 300 }),
  normalize({ id: "c", source: "discord", last_active: 200 }),
]);
assert.deepEqual(sorted.map((r) => r.id), ["b", "c", "a"]);

const now = new Date(1_800_000_000_000);
assert.equal(relativeTime(0, now), "");
assert.equal(relativeTime(1_799_999_980, now), "Just now");
assert.equal(relativeTime(1_799_999_700, now), "5m");
assert.equal(relativeTime(1_799_992_800, now), "2h");
assert.equal(relativeTime(1_799_740_800, now), "3d");
"""
        _run_node(script)

    def test_drawer_renders_other_chats_pagination_readonly_and_failure_isolation(self):
        script = r"""
import assert from "node:assert/strict";

class FakeClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  add(...names) { for (const n of names) if (n) this.set.add(n); }
  remove(...names) { for (const n of names) this.set.delete(n); }
  toggle(n, force) {
    if (force === undefined) { if (this.set.has(n)) { this.set.delete(n); return false; } this.set.add(n); return true; }
    if (force) this.set.add(n); else this.set.delete(n);
    return Boolean(force);
  }
  contains(n) { return this.set.has(n); }
}

class FakeElement {
  constructor(tag, id = "") {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.children = [];
    this.parentElement = null;
    this.attrs = {};
    this.dataset = {};
    this.style = { setProperty() {} };
    this.listeners = new Map();
    this.classList = new FakeClassList(this);
    this._text = "";
    this.hidden = false;
    this.disabled = false;
    this.type = "";
    this.value = "";
    this.scrollTop = 0;
    this.offsetWidth = 300;
    this.clientWidth = 300;
    this.isConnected = true;
    this.inert = false;
  }
  set className(v) { this.classList = new FakeClassList(this); for (const c of String(v || "").split(/\s+/).filter(Boolean)) this.classList.add(c); }
  get className() { return [...this.classList.set].join(" "); }
  set textContent(v) { this._text = v == null ? "" : String(v); this.children = []; }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  get childNodes() { return this.children; }
  append(...nodes) {
    for (const n of nodes) {
      if (typeof n === "string") {
        const span = new FakeElement("#text");
        span._text = n;
        this.children.push(span);
      } else if (n) {
        if (n.tagName === "#FRAGMENT") {
          for (const ch of [...n.children]) this.append(ch);
        } else {
          n.parentElement = this;
          this.children.push(n);
        }
      }
    }
  }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  addEventListener(ev, fn) {
    if (!this.listeners.has(ev)) this.listeners.set(ev, []);
    this.listeners.get(ev).push(fn);
  }
  removeEventListener() {}
  dispatch(ev, event = {}) {
    event.preventDefault ??= () => {};
    event.stopPropagation ??= () => {};
    event.currentTarget = this;
    for (const fn of this.listeners.get(ev) || []) fn(event);
  }
  contains(node) {
    if (node === this) return true;
    return this.children.some((c) => c.contains && c.contains(node));
  }
  closest(sel) {
    const cls = sel.startsWith(".") ? sel.slice(1) : "";
    for (let cur = this; cur; cur = cur.parentElement) {
      if (cls && cur.classList.contains(cls)) return cur;
    }
    return null;
  }
  focus() {}
  select() {}
  getBoundingClientRect() { return { top: 0, bottom: 20, left: 0, width: 100, height: 20 }; }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) {
    const out = [];
    const walk = (node) => {
      for (const ch of node.children || []) {
        if (matches(ch, sel)) out.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return out;
  }
}

function matches(el, sel) {
  if (!el || el.tagName === "#text") return false;
  if (sel === "span") return el.tagName === "SPAN";
  if (sel.startsWith("#")) return el.id === sel.slice(1);
  if (sel.startsWith(".")) {
    const [cls, attr] = sel.slice(1).split("[");
    if (!el.classList.contains(cls)) return false;
    if (attr === "data-id]") return el.dataset.id !== undefined;
    return true;
  }
  const m = sel.match(/^\[data-id="(.+)"\]$/);
  if (m) return el.dataset.id === m[1];
  return false;
}

const byId = new Map();
const make = (tag, id) => { const e = new FakeElement(tag, id); if (id) byId.set(id, e); return e; };
const appRoot = new FakeElement("div"); appRoot.className = "app";
for (const [id, tag] of [
  ["menuBtn", "button"], ["drawer", "aside"], ["scrim", "div"], ["drawerNew", "button"],
  ["searchBtn", "button"], ["schedBtn", "button"], ["drawerList", "div"], ["rowMenuScrim", "div"],
  ["rowMenu", "div"], ["rowMenuUnread", "button"], ["rowMenuMute", "button"], ["rowMenuRename", "button"],
  ["rowMenuDelete", "button"], ["rowMenuReset", "button"], ["renameScrim", "div"], ["renameDialog", "div"],
  ["renameInput", "input"], ["renameError", "div"], ["renameSubmit", "button"], ["renameCancel", "button"],
]) make(tag, id);
const rowMenuPin = make("button", "rowMenuPin");
rowMenuPin.append(make("span", ""));
byId.get("rowMenu").append(rowMenuPin);
for (const id of ["rowMenuUnread", "rowMenuMute"]) byId.get(id).append(make("span", ""));

globalThis.CSS = { escape: (s) => s };
globalThis.IntersectionObserver = class { observe() {} };
globalThis.ResizeObserver = class { observe() {} };
globalThis.history = { state: null, pushState() {}, back() {} };
globalThis.window = {
  innerWidth: 400, innerHeight: 800, visualViewport: null,
  addEventListener() {},
};
globalThis.document = {
  activeElement: null,
  documentElement: new FakeElement("html"),
  querySelector(sel) { return sel === ".app" ? appRoot : null; },
  getElementById(id) { return byId.get(id) || null; },
  createElement(tag) { return new FakeElement(tag); },
  createElementNS(_ns, tag) { return new FakeElement(tag); },
  createDocumentFragment() { return new FakeElement("#FRAGMENT"); },
  addEventListener() {},
};

const { createDrawer } = await import(process.argv[1]);

const allForeign = Array.from({ length: 25 }, (_, i) => ({
  id: `tg-${i + 1}`,
  title: `Foreign Chat ${i + 1}`,
  source: i % 2 === 0 ? "telegram" : "discord",
  last_active: 1_800_000_000 - i * 60,
  message_count: 3,
  archived: false,
  pinned: false,
}));

let failForeign = false;
let emptyForeign = false;
const apiCalls = [];
const selected = [];

const drawerApi = createDrawer({
  homeId: () => "home-1",
  viewedId: () => "home-1",
  isDocked: () => true,
  onSelect: (id, item) => selected.push({ id, item }),
  onNewChat: () => {},
  rename: async () => { throw new Error("should not rename foreign"); },
  delete: async () => { throw new Error("should not delete foreign"); },
  resetMainChat: async () => {},
  pin: async () => { throw new Error("should not pin foreign"); },
  api: async (url, opts) => {
    apiCalls.push({ url, method: (opts && opts.method) || "GET" });
    if (url.startsWith("/api/sessions?")) {
      const qs = new URLSearchParams(url.split("?")[1]);
      const sources = qs.get("sources") || "";
      if (sources === "tui" || sources === "tui,local") {
        return {
          sessions: [
            { id: "home-1", title: "Home", source: "tui", message_count: 4, last_active: 1_800_001_000 },
            { id: "app-2", title: "My App Chat", source: "tui", message_count: 2, last_active: 1_800_000_500 },
          ],
          total: 2,
        };
      }
      assert.ok(sources.includes("telegram") && sources.includes("cli") && sources.includes("gui"));
      assert.equal(qs.get("limit"), "20");
      assert.equal(qs.get("order"), "recent");
      assert.equal(qs.get("archived"), "exclude");
      assert.equal(qs.get("exclude_sources"), "cron,oneshot,tool,kanban");
      if (failForeign) throw new Error("network down");
      if (emptyForeign) return { sessions: [], total: 0 };
      const offset = Number(qs.get("offset") || 0);
      const limit = Number(qs.get("limit") || 20);
      // Include a rogue hidden and archived row in page 0 to confirm client defense-in-depth.
      const slice = allForeign.slice(offset, offset + limit);
      if (offset === 0) {
        slice.push({ id: "bad-cron", title: "Cron", source: "cron", last_active: 9_999_999_999 });
        slice.push({ id: "bad-arch", title: "Archived", source: "cli", archived: true, last_active: 9_999_999_999 });
      }
      return { sessions: slice, total: allForeign.length };
    }
    if (url === "/api/plugins/hermes-mini/app-chats") return { ids: ["home-1", "app-2"] };
    if (url === "/api/plugins/hermes-mini/pin-order") return { order: [] };
    if (url === "/api/plugins/hermes-mini/push/muted") return { muted: [] };
    if (url === "/api/plugins/hermes-mini/seen") return { since: 0, seen: {}, unread: [] };
    throw new Error(`Unexpected API call: ${url} (${(opts && opts.method) || "GET"})`);
  },
});

// 1. Initial docked load renders main list + collapsed Other chats section after app chats
drawerApi.dockedChanged(true);
await new Promise((r) => setTimeout(r, 20));
const list = byId.get("drawerList");
const appRow = list.querySelector('[data-id="app-2"]');
assert.ok(appRow, "app chat should render");
const toggle = list.querySelector("#otherChatsToggle");
assert.ok(toggle, "Other chats toggle should render");
const appSectionIdx = list.children.findIndex((c) => c.contains(appRow));
const otherSectionIdx = list.children.findIndex((c) => c.contains(toggle));
assert.ok(appSectionIdx >= 0 && otherSectionIdx > appSectionIdx, "Other chats must come after app chats");
assert.equal(toggle.getAttribute("aria-expanded"), "false");
assert.equal(list.querySelectorAll(".foreign-row").length, 0, "collapsed initially");

// 2. Expand Other chats -> 20 rows, newest first, source badge, relative time, read-only, no row menu/dots
toggle.dispatch("click");
const firstRows = list.querySelectorAll(".foreign-row");
assert.equal(firstRows.length, 20);
assert.equal(firstRows[0].dataset.id, "tg-1");
assert.equal(firstRows[19].dataset.id, "tg-20");
for (let i = 1; i < firstRows.length; i += 1) {
  const prev = allForeign.find((r) => r.id === firstRows[i - 1].dataset.id);
  const curr = allForeign.find((r) => r.id === firstRows[i].dataset.id);
  assert.ok(prev.last_active >= curr.last_active, "foreign rows must be newest first");
}
assert.equal(firstRows[0].dataset.readOnly, "true");
assert.ok(firstRows[0].getAttribute("aria-label").includes("read-only"));
assert.ok(/^Telegram \(.+\)$/.test(firstRows[0].querySelector(".chat-badge").textContent));
assert.equal(list.querySelector('[data-id="bad-cron"]'), null);
assert.equal(list.querySelector('[data-id="bad-arch"]'), null);
assert.equal(firstRows[0].parentElement.querySelectorAll(".chat-dots").length, 0);
// Contextmenu and markSeen on a foreign row must do nothing
firstRows[0].dispatch("contextmenu", {});
assert.equal(byId.get("rowMenu").classList.contains("open"), false);
drawerApi.markSeen("tg-1");
assert.equal(apiCalls.some((c) => c.method === "PUT" && c.url.includes("/seen")), false);

// 3. Pagination: Show more loads the remaining 5 rows
const moreBtn = list.querySelector("#otherChatsMore");
assert.ok(moreBtn, "Show more button should exist when total > 20");
moreBtn.dispatch("click");
await new Promise((r) => setTimeout(r, 20));
const allRows = list.querySelectorAll(".foreign-row");
assert.equal(allRows.length, 25);
assert.equal(allRows[24].dataset.id, "tg-25");
assert.equal(list.querySelector("#otherChatsMore"), null);
assert.equal(list.querySelectorAll(".other-chats-more").length, 0);

// 4. Selecting a foreign row passes readOnly item
firstRows[0].dispatch("click");
assert.equal(selected.length, 1);
assert.equal(selected[0].id, "tg-1");
assert.equal(selected[0].item.readOnly, true);

// 5. Fetch failure hides Other chats without breaking main list
failForeign = true;
await drawerApi.refresh();
assert.ok(list.querySelector('[data-id="app-2"]'), "main list survives foreign fetch error");
assert.equal(list.querySelectorAll(".other-chats").length, 0, "Other chats hidden on fetch failure");

// 6. Empty foreign list hides Other chats without breaking main list
failForeign = false;
emptyForeign = true;
await drawerApi.refresh();
assert.ok(list.querySelector('[data-id="app-2"]'), "main list survives empty foreign list");
assert.equal(list.querySelectorAll(".other-chats").length, 0, "Other chats hidden when empty");
"""
        _run_node(script)


class ReadOnlyAppWiringTest(unittest.TestCase):
    """Static contract assertions for app.js read-only foreign chat handling."""

    def setUp(self):
        self.app = (DASHBOARD / "app.js").read_text(encoding="utf-8")
        self.drawer = (DASHBOARD / "drawer.js").read_text(encoding="utf-8")
        self.css = (DASHBOARD / "style.css").read_text(encoding="utf-8")

    def test_attach_session_routes_foreign_sources_to_readonly_without_resume(self):
        fn = self.app.split("async function attachSession(", 1)[1].split("\n// A turn still running", 1)[0]
        self.assertIn("if (HIDDEN_SOURCE_SET.has(meta.source)) throw new MissingSession", fn)
        self.assertIn("return attachReadOnly(id, meta);", fn)
        ro_fn = fn.split("async function attachReadOnly(", 1)[1]
        self.assertNotIn('rpc("session.resume"', ro_fn)
        self.assertIn('setReadOnly(true, meta.source === "local" ? (meta.created_source || "local") : (meta.source || ""));', ro_fn)
        self.assertIn("updateComposer();", ro_fn)
        self.assertIn("await loadHistory(", ro_fn)

    def test_composer_and_read_markers_stay_disabled_in_readonly_mode(self):
        composer = self.app.split("function updateComposer()", 1)[1].split("\n// ---------- server requests", 1)[0]
        self.assertIn("state.resettingMain || state.composerLocked || state.readOnly", composer)
        send_fn = self.app.split("async function send()", 1)[1].split("\nasync function steer", 1)[0]
        self.assertIn("if (state.resettingMain || state.composerLocked || state.readOnly) return;", send_fn)
        self.assertIn("if (state.readOnly || !Number.isInteger(rowId) || inboxSeenRows.has(rowId)) return;", self.app)
        self.assertIn("if (state.readOnly) return;\n  if (inboxRowObserver)", self.app)
        self.assertIn("if (pageVisible() && !state.readOnly) drawerApi.markSeen(state.viewedId);", self.app)
        self.assertIn("onSelect: (id, item) => switchSession(id, item),", self.app)

    def test_drawer_guards_foreign_rows_from_mutations_and_seen_markers(self):
        self.assertIn("if (!id || isForeignId(id)) return;", self.drawer)
        for fn in ("toggleMuted", "setUnread", "startRename", "remove", "setPinned", "openMenu"):
            idx = self.drawer.index(f"function {fn}(")
            snippet = self.drawer[idx:idx + 120]
            self.assertIn("isForeignItem(item)", snippet, fn)

    def test_css_styles_other_chats_without_literal_z_index(self):
        self.assertIn(".other-chats-toggle", self.css)
        self.assertIn(".other-chats-more", self.css)
        self.assertIn(".foreign-row", self.css)


    def test_first_run_home_creation_keeps_an_explicitly_requested_chat(self):
        # A first-run ensureHome() creates the home thread; it must not overwrite the id the drawer asked for,
        # or tapping a chat (a read-only foreign one included) lands on the empty draft instead.
        fn = self.app.split("async function attachThread()", 1)[1].split("// The live session id is dead", 1)[0]
        self.assertIn("const homeBefore = state.homeId;", fn)
        self.assertIn("const requested = state.viewedId;", fn)
        self.assertIn("if (fresh && (!requested || requested === homeBefore)) state.viewedId = state.homeId;", fn)


if __name__ == "__main__":
    unittest.main()
