#!/usr/bin/env node
/**
 * mini-browser — Core Mini harness-agnostic Chrome browser driver.
 *
 * Drives Mini's isolated Google Chrome (default CDP :9223) as structured text
 * so ANY CLI harness plugged into Mini can browse, click, type, and take
 * screenshots without touching Vesper's browser or fighting the user for control.
 *
 * Dependency-free: Node 22+/26+ global fetch + global WebSocket only.
 */

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

function resolveDataDir() {
  const env = (process.env.HERMES_MINI_DATA_DIR || "").trim();
  if (env) return env;
  const hermesHome = (process.env.HERMES_HOME || "").trim() || path.join(os.homedir(), ".hermes");
  return path.join(hermesHome, "data", "hermes-mini");
}

const DATA_DIR = resolveDataDir();
const COMPUTER_DIR = path.join(DATA_DIR, "computer");
const LEASE_FILE = path.join(COMPUTER_DIR, "lease.json");
const STATE_FILE = path.join(COMPUTER_DIR, "browser-state.json");
const SHOT_DIR = path.join(COMPUTER_DIR, "shots");
const CDP_PORT = process.env.HERMES_MINI_COMPUTER_CDP_PORT || "9224";
const CDP_BASE = `http://127.0.0.1:${CDP_PORT}`;
const PLUGIN_DIR = path.dirname(fileURLToPath(import.meta.url));
const MAX_SNAP_LINES = 260;

const MUTATING_CMDS = new Set([
  "new",
  "close",
  "open",
  "use",
  "click",
  "type",
  "press",
  "scroll",
  "select",
  "back",
  "reload",
  "eval",
]);

const HELP = `mini-browser — Mini's built-in Chrome browser driver (CDP :${CDP_PORT})

TABS
  mini-browser tabs                  list open tabs (* = active)
  mini-browser use <n|id>            switch active tab
  mini-browser new <url>             open new tab, wait for load, snap
  mini-browser open <url>            navigate active tab, wait for load, snap
  mini-browser close [n|id]          close tab (default: active)

READ
  mini-browser snap [--all]          interactive elements with refs (e1..eN)
  mini-browser text [--max N]        page visible text (default 8000 chars)
  mini-browser wait <text> [--timeout S]  wait until page text contains <text>
  mini-browser shot [path]           save PNG screenshot and print its path
  mini-browser eval '<js>'           evaluate JS expression in active tab

ACT (respects Mini's takeover lock)
  mini-browser click <ref|text>      click element center, then snap
  mini-browser type <ref> <text> [--clear] [--enter]  focus & type text, snap
  mini-browser press <key>           press key (Enter, Tab, Escape, Backspace, ArrowDown, etc.)
  mini-browser scroll <up|down> [px] scroll viewport (default 700px), snap
  mini-browser select <ref> <label>  choose <select> option by visible text
  mini-browser back | reload         navigate back or reload, snap
  mini-browser status                show Mini Computer + lease status`;

function readLease() {
  try {
    return JSON.parse(fs.readFileSync(LEASE_FILE, "utf8"));
  } catch {
    return { holder: "agent" };
  }
}

function assertAgentControl(cmd) {
  if (!MUTATING_CMDS.has(cmd)) return;
  const lease = readLease();
  if (lease && lease.holder === "human") {
    console.error("Human holds Mini Computer control right now — wait until they tap Hand Back.");
    process.exit(2);
  }
}

function loadState() {
  try {
    return JSON.parse(fs.readFileSync(STATE_FILE, "utf8"));
  } catch {
    return {};
  }
}

function saveState(st) {
  fs.mkdirSync(COMPUTER_DIR, { recursive: true });
  fs.writeFileSync(STATE_FILE, JSON.stringify(st, null, 2));
}

async function ensureChromeReady() {
  try {
    const r = await fetch(`${CDP_BASE}/json/version`, { signal: AbortSignal.timeout(1500) });
    if (r.ok) return;
  } catch {}
  try {
    const py = process.env.HERMES_MINI_PYTHON || "python3";
    execFileSync(py, [path.join(PLUGIN_DIR, "computer_runtime.py"), "ensure"], {
      timeout: 25000,
      stdio: ["ignore", "pipe", "pipe"],
    });
  } catch (err) {
    const detail = (err && err.stderr ? String(err.stderr).trim() : "") || (err && err.message) || String(err);
    throw new Error(`Hermes Mini Chrome is not running and could not be started: ${detail}`);
  }
  const deadline = Date.now() + 12000;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`${CDP_BASE}/json/version`, { signal: AbortSignal.timeout(1000) });
      if (r.ok) return;
    } catch {}
    await new Promise((res) => setTimeout(res, 250));
  }
  throw new Error(`Timed out waiting for Mini Chrome on CDP :${CDP_PORT}`);
}

async function listPages() {
  const r = await fetch(`${CDP_BASE}/json/list`, { signal: AbortSignal.timeout(5000) });
  if (!r.ok) throw new Error(`CDP list failed: ${r.status}`);
  const all = await r.json();
  return all.filter((t) => t.type === "page" && t.webSocketDebuggerUrl);
}

async function pickTab(pages, explicitTarget) {
  if (!pages.length) throw new Error("No open browser tabs.");
  if (explicitTarget) {
    const idx = Number(explicitTarget);
    if (Number.isInteger(idx) && idx >= 1 && idx <= pages.length) return pages[idx - 1];
    const byId = pages.find((p) => p.id === explicitTarget || p.id.startsWith(explicitTarget));
    if (byId) return byId;
    throw new Error(`Tab not found: ${explicitTarget}`);
  }
  const st = loadState();
  if (st.activeId) {
    const found = pages.find((p) => p.id === st.activeId);
    if (found) return found;
  }
  return pages[0];
}

function connectCDP(wsUrl) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    let seq = 1;
    const pending = new Map();
    const timer = setTimeout(() => {
      try { ws.close(); } catch {}
      reject(new Error("CDP WebSocket connect timeout"));
    }, 8000);

    ws.addEventListener("open", () => {
      clearTimeout(timer);
      resolve({
        send(method, params = {}) {
          const id = seq++;
          return new Promise((res, rej) => {
            const t = setTimeout(() => {
              pending.delete(id);
              rej(new Error(`CDP timeout: ${method}`));
            }, 15000);
            pending.set(id, { res, rej, t });
            ws.send(JSON.stringify({ id, method, params }));
          });
        },
        close() {
          for (const { rej, t } of pending.values()) {
            clearTimeout(t);
            rej(new Error("CDP closed"));
          }
          pending.clear();
          try { ws.close(); } catch {}
        },
      });
    });

    ws.addEventListener("message", (ev) => {
      let msg;
      try {
        msg = JSON.parse(typeof ev.data === "string" ? ev.data : Buffer.from(ev.data).toString("utf8"));
      } catch {
        return;
      }
      if (msg.id && pending.has(msg.id)) {
        const { res, rej, t } = pending.get(msg.id);
        pending.delete(msg.id);
        clearTimeout(t);
        if (msg.error) rej(new Error(msg.error.message || JSON.stringify(msg.error)));
        else res(msg.result || {});
      }
    });

    ws.addEventListener("error", (err) => {
      clearTimeout(timer);
      reject(new Error(`CDP WebSocket error: ${err.message || "connection failed"}`));
    });
  });
}

async function evalJS(cdp, expression) {
  const res = await cdp.send("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (res.exceptionDetails) {
    throw new Error(res.exceptionDetails.text || "JS evaluation error");
  }
  return res.result ? res.result.value : undefined;
}

const SNAP_SCRIPT = `(function(showAll) {
  const norm = (s) => String(s || "").replace(/\\s+/g, " ").trim();
  const isVis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const cs = getComputedStyle(el);
    if (cs.visibility === "hidden" || cs.display === "none" || cs.opacity === "0") return false;
    if (!showAll && (r.bottom < 0 || r.top > window.innerHeight * 2.5)) return false;
    return true;
  };
  const sel = 'a[href],button,input,textarea,select,[role="button"],[role="link"],[role="tab"],[role="menuitem"],[role="checkbox"],[role="switch"],[contenteditable="true"]';
  const els = Array.from(document.querySelectorAll(sel)).filter(isVis);
  const refs = [];
  let idx = 1;
  for (const el of els) {
    const ref = "e" + (idx++);
    el.setAttribute("data-mini-ref", ref);
    const r = el.getBoundingClientRect();
    const tag = el.tagName.toLowerCase();
    const type = el.getAttribute("type") || "";
    const role = el.getAttribute("role") || (tag === "a" ? "link" : tag === "button" ? "button" : tag);
    const label = norm(
      el.getAttribute("aria-label") ||
      el.getAttribute("placeholder") ||
      el.innerText ||
      (type === "password" ? "" : el.value) ||
      el.getAttribute("title") ||
      el.getAttribute("name") ||
      ""
    ).slice(0, 90);
    const extra = tag === "a" && el.href ? " -> " + el.href.slice(0, 90) : (tag === "input" && el.value && type !== "password" ? " value=" + JSON.stringify(el.value.slice(0, 40)) : "");
    refs.push({
      ref,
      role: type ? role + ":" + type : role,
      label,
      extra,
      x: Math.round(r.left + r.width / 2),
      y: Math.round(r.top + r.height / 2),
    });
  }
  return { title: document.title || "", url: location.href, refs };
})`;

async function doSnap(cdp, showAll = false) {
  const data = await evalJS(cdp, `${SNAP_SCRIPT}(${showAll ? "true" : "false"})`);
  const st = loadState();
  st.refs = {};
  for (const item of data.refs || []) {
    st.refs[item.ref] = { x: item.x, y: item.y, label: item.label };
  }
  saveState(st);
  const out = [`${data.title || "(untitled)"} — ${data.url}`];
  const list = (data.refs || []).slice(0, MAX_SNAP_LINES);
  for (const item of list) {
    out.push(`  [${item.ref}] (${item.role}) ${item.label || "(no label)"}${item.extra}`);
  }
  if ((data.refs || []).length > MAX_SNAP_LINES) {
    out.push(`  ... (${data.refs.length - MAX_SNAP_LINES} more elements; use --all or scroll)`);
  }
  console.log(out.join("\n"));
}

async function focusTab(cdp, tabId) {
  const lease = readLease();
  if (lease && lease.holder === "human") return;
  await fetch(`${CDP_BASE}/json/activate/${tabId}`).catch(() => {});
  if (cdp) {
    await cdp.send("Page.bringToFront").catch(() => {});
  }
}

async function followNewTabIfOpened(beforeIds, currentCdp, currentTab) {
  const afterPages = await listPages().catch(() => []);
  const opened = afterPages.find((p) => !beforeIds.has(p.id));
  if (!opened) return { cdp: currentCdp, tab: currentTab, switched: false };
  const st = loadState();
  st.activeId = opened.id;
  saveState(st);
  const newCdp = await connectCDP(opened.webSocketDebuggerUrl);
  await focusTab(newCdp, opened.id);
  await waitForLoad(newCdp);
  try { currentCdp.close(); } catch {}
  return { cdp: newCdp, tab: opened, switched: true };
}

async function waitForLoad(cdp, timeoutMs = 10000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const ready = await evalJS(cdp, "document.readyState").catch(() => "");
    if (ready === "complete" || ready === "interactive") {
      await new Promise((r) => setTimeout(r, 400));
      return;
    }
    await new Promise((r) => setTimeout(r, 200));
  }
}

async function animateAgentCursor(cdp, x, y, { click = true } = {}) {
  try {
    await evalJS(
      cdp,
      `(function(tx, ty, doClick) {
        const root = document.documentElement || document.body;
        if (!root) return;
        let style = document.getElementById("__mini_agent_cursor_style__");
        if (!style) {
          style = document.createElement("style");
          style.id = "__mini_agent_cursor_style__";
          style.textContent =
            "@keyframes __miniRipple{0%{transform:translate(-50%,-50%) scale(0.25);opacity:0.95}100%{transform:translate(-50%,-50%) scale(2.2);opacity:0}}";
          (document.head || root).appendChild(style);
        }
        let cur = document.getElementById("__mini_agent_cursor__");
        if (!cur) {
          cur = document.createElement("div");
          cur.id = "__mini_agent_cursor__";
          cur.style.cssText =
            "position:fixed;left:0;top:0;width:26px;height:26px;pointer-events:none;z-index:2147483647;" +
            "will-change:transform,opacity;transition:transform 280ms cubic-bezier(0.22,1,0.36,1),opacity 260ms ease;" +
            "filter:drop-shadow(0 2px 4px rgba(0,0,0,0.45));opacity:0;";
          const ns = "http://www.w3.org/2000/svg";
          const svg = document.createElementNS(ns, "svg");
          svg.setAttribute("width", "26");
          svg.setAttribute("height", "26");
          svg.setAttribute("viewBox", "0 0 24 24");
          const path = document.createElementNS(ns, "path");
          path.setAttribute("d", "M4 2.5L4 19.5L8.6 15.1L12.1 21.5L14.8 20.1L11.3 13.8L17.8 13.8Z");
          path.setAttribute("fill", "#ffffff");
          path.setAttribute("stroke", "#111827");
          path.setAttribute("stroke-width", "1.8");
          path.setAttribute("stroke-linejoin", "round");
          svg.appendChild(path);
          cur.appendChild(svg);
          root.appendChild(cur);
          const prev = window.__miniAgentCursorPos || {
            x: Math.round(window.innerWidth * 0.5),
            y: Math.round(window.innerHeight * 0.55),
          };
          cur.style.transition = "none";
          cur.style.transform = "translate3d(" + prev.x + "px," + prev.y + "px,0)";
          void cur.offsetWidth;
          cur.style.transition = "transform 280ms cubic-bezier(0.22,1,0.36,1),opacity 260ms ease";
        }
        if (window.__miniAgentCursorFadeTimer) {
          clearTimeout(window.__miniAgentCursorFadeTimer);
        }
        cur.style.opacity = "1";
        cur.style.transform = "translate3d(" + tx + "px," + ty + "px,0)";
        window.__miniAgentCursorPos = { x: tx, y: ty };
        if (doClick) {
          setTimeout(() => {
            try {
              cur.style.transform = "translate3d(" + tx + "px," + ty + "px,0) scale(0.84)";
              setTimeout(() => {
                cur.style.transform = "translate3d(" + tx + "px," + ty + "px,0) scale(1)";
              }, 110);
              const ring = document.createElement("div");
              ring.style.cssText =
                "position:fixed;left:" + tx + "px;top:" + ty + "px;width:24px;height:24px;border-radius:50%;" +
                "border:2.5px solid rgba(59,130,246,0.92);background:rgba(59,130,246,0.22);" +
                "pointer-events:none;z-index:2147483646;animation:__miniRipple 420ms cubic-bezier(0.16,1,0.3,1) forwards;";
              root.appendChild(ring);
              setTimeout(() => ring.remove(), 460);
            } catch {}
          }, 270);
        }
        window.__miniAgentCursorFadeTimer = setTimeout(() => {
          try { cur.style.opacity = "0"; } catch {}
        }, 6000);
      })(${Math.round(x)}, ${Math.round(y)}, ${Boolean(click)})`
    );
    await new Promise((r) => setTimeout(r, click ? 310 : 280));
  } catch {
    // Visual cursor is best-effort; never block real browser actions.
  }
}

async function resolveElementCenter(cdp, target) {
  const needsScroll = await evalJS(
    cdp,
    `(function(q) {
      let el = document.querySelector('[data-mini-ref="' + CSS.escape(q) + '"]');
      if (!el) {
        const lower = q.toLowerCase();
        const cands = Array.from(document.querySelectorAll('a,button,input,textarea,select,[role="button"],[role="link"]'));
        el = cands.find((c) => (c.innerText || c.getAttribute("aria-label") || c.getAttribute("placeholder") || "").toLowerCase().includes(lower));
      }
      if (!el) return { missing: true };
      const r = el.getBoundingClientRect();
      const inView = r.top >= 40 && r.bottom <= window.innerHeight - 40 && r.left >= 0 && r.right <= window.innerWidth;
      if (!inView) {
        el.scrollIntoView({ behavior: "smooth", block: "center", inline: "center" });
        return { missing: false, scrolled: true };
      }
      return { missing: false, scrolled: false, x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
    })(${JSON.stringify(target)})`
  );
  if (needsScroll && !needsScroll.missing) {
    if (!needsScroll.scrolled && typeof needsScroll.x === "number") {
      return { x: needsScroll.x, y: needsScroll.y };
    }
    await new Promise((r) => setTimeout(r, 340));
    const after = await evalJS(
      cdp,
      `(function(q) {
        let el = document.querySelector('[data-mini-ref="' + CSS.escape(q) + '"]');
        if (!el) {
          const lower = q.toLowerCase();
          const cands = Array.from(document.querySelectorAll('a,button,input,textarea,select,[role="button"],[role="link"]'));
          el = cands.find((c) => (c.innerText || c.getAttribute("aria-label") || c.getAttribute("placeholder") || "").toLowerCase().includes(lower));
        }
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
      })(${JSON.stringify(target)})`
    );
    if (after) return after;
  }
  const st = loadState();
  if (st.refs && st.refs[target]) return st.refs[target];
  throw new Error(`Element not found: ${target}. Run 'mini-browser snap' first.`);
}

async function main() {
  const args = process.argv.slice(2);
  let explicitTab = null;
  const clean = [];
  for (let i = 0; i < args.length; i++) {
    if ((args[i] === "-t" || args[i] === "--tab") && args[i + 1]) {
      explicitTab = args[++i];
    } else {
      clean.push(args[i]);
    }
  }

  const cmd = clean[0] || "help";
  if (cmd === "help" || cmd === "-h" || cmd === "--help") {
    console.log(HELP);
    return;
  }

  if (cmd === "status") {
    const lease = readLease();
    let cdpUp = false;
    try {
      const r = await fetch(`${CDP_BASE}/json/version`, { signal: AbortSignal.timeout(1000) });
      cdpUp = r.ok;
    } catch {}
    console.log(JSON.stringify({ cdp_port: Number(CDP_PORT), running: cdpUp, lease }, null, 2));
    return;
  }

  assertAgentControl(cmd);
  await ensureChromeReady();

  if (cmd === "tabs") {
    const pages = await listPages();
    const st = loadState();
    pages.forEach((p, idx) => {
      const mark = p.id === st.activeId || (!st.activeId && idx === 0) ? "*" : " ";
      console.log(`${mark} ${idx + 1}. ${p.title || "(untitled)"} — ${p.url}`);
    });
    return;
  }

  if (cmd === "new") {
    const url = clean[1] || "about:blank";
    const r = await fetch(`${CDP_BASE}/json/new?${encodeURIComponent(url)}`, {
      method: "PUT",
      signal: AbortSignal.timeout(8000),
    });
    const tab = await r.json();
    const st = loadState();
    st.activeId = tab.id;
    saveState(st);
    const cdp = await connectCDP(tab.webSocketDebuggerUrl);
    try {
      await focusTab(cdp, tab.id);
      await waitForLoad(cdp);
      await doSnap(cdp);
    } finally {
      cdp.close();
    }
    return;
  }

  const pages = await listPages();
  const tab = await pickTab(pages, explicitTab);

  if (cmd === "use") {
    const chosen = await pickTab(pages, clean[1]);
    const cdpUse = await connectCDP(chosen.webSocketDebuggerUrl);
    try {
      await focusTab(cdpUse, chosen.id);
    } finally {
      cdpUse.close();
    }
    const st = loadState();
    st.activeId = chosen.id;
    saveState(st);
    console.log(`Active tab: ${chosen.title || "(untitled)"} — ${chosen.url}`);
    return;
  }

  if (cmd === "close") {
    const chosen = clean[1] ? await pickTab(pages, clean[1]) : tab;
    await fetch(`${CDP_BASE}/json/close/${chosen.id}`);
    console.log(`Closed: ${chosen.title || chosen.url}`);
    return;
  }

  const st = loadState();
  st.activeId = tab.id;
  saveState(st);

  let cdp = await connectCDP(tab.webSocketDebuggerUrl);
  let activeTab = tab;
  try {
    await focusTab(cdp, activeTab.id);
    if (cmd === "open") {
      const url = clean[1];
      if (!url) throw new Error("Usage: mini-browser open <url>");
      const targetUrl = /^[a-z]+:\/\//i.test(url) ? url : `https://${url}`;
      await cdp.send("Page.navigate", { url: targetUrl });
      await waitForLoad(cdp);
      await doSnap(cdp);
    } else if (cmd === "snap") {
      await doSnap(cdp, clean.includes("--all"));
    } else if (cmd === "text") {
      const maxIdx = clean.indexOf("--max");
      const maxChars = maxIdx !== -1 && clean[maxIdx + 1] ? Number(clean[maxIdx + 1]) : 8000;
      const txt = await evalJS(cdp, "document.body ? document.body.innerText.replace(/\\s+/g, ' ').trim() : ''");
      console.log(String(txt || "").slice(0, maxChars));
    } else if (cmd === "wait") {
      const needle = clean[1];
      if (!needle) throw new Error("Usage: mini-browser wait <text> [--timeout S]");
      const tIdx = clean.indexOf("--timeout");
      const timeoutS = tIdx !== -1 && clean[tIdx + 1] ? Number(clean[tIdx + 1]) : 15;
      const deadline = Date.now() + timeoutS * 1000;
      while (Date.now() < deadline) {
        const txt = String((await evalJS(cdp, "document.body ? document.body.innerText : ''")) || "");
        if (txt.toLowerCase().includes(needle.toLowerCase())) {
          console.log(`Matched: ${needle}`);
          return;
        }
        await new Promise((r) => setTimeout(r, 350));
      }
      throw new Error(`Timed out waiting for text: ${needle}`);
    } else if (cmd === "eval") {
      const expr = clean.slice(1).join(" ");
      const val = await evalJS(cdp, expr);
      console.log(typeof val === "string" ? val : JSON.stringify(val, null, 2));
    } else if (cmd === "click") {
      const target = clean.slice(1).join(" ");
      if (!target) throw new Error("Usage: mini-browser click <ref|text>");
      const beforeIds = new Set(pages.map((pg) => pg.id));
      const pt = await resolveElementCenter(cdp, target);
      await animateAgentCursor(cdp, pt.x, pt.y, { click: true });
      assertAgentControl(cmd);
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: pt.x, y: pt.y });
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: pt.x, y: pt.y, button: "left", clickCount: 1 });
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: pt.x, y: pt.y, button: "left", clickCount: 1 });
      await new Promise((r) => setTimeout(r, 550));
      const followed = await followNewTabIfOpened(beforeIds, cdp, activeTab);
      cdp = followed.cdp;
      activeTab = followed.tab;
      await doSnap(cdp);
    } else if (cmd === "type") {
      const ref = clean[1];
      const doClear = clean.includes("--clear");
      const doEnter = clean.includes("--enter");
      const textParts = clean.slice(2).filter((x) => x !== "--clear" && x !== "--enter");
      const text = textParts.join(" ");
      if (!ref) throw new Error("Usage: mini-browser type <ref> <text> [--clear] [--enter]");
      const pt = await resolveElementCenter(cdp, ref);
      await animateAgentCursor(cdp, pt.x, pt.y, { click: true });
      assertAgentControl(cmd);
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: pt.x, y: pt.y });
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: pt.x, y: pt.y, button: "left", clickCount: 1 });
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: pt.x, y: pt.y, button: "left", clickCount: 1 });
      if (doClear) {
        await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "a", code: "KeyA", modifiers: 2 });
        await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "a", code: "KeyA", modifiers: 2 });
        await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Backspace", code: "Backspace" });
        await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Backspace", code: "Backspace" });
      }
      if (text) {
        await cdp.send("Input.insertText", { text });
      }
      if (doEnter) {
        await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 });
        await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 });
      }
      await new Promise((r) => setTimeout(r, 400));
      await doSnap(cdp);
    } else if (cmd === "press") {
      const key = clean[1] || "Enter";
      assertAgentControl(cmd);
      await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key });
      await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key });
      await new Promise((r) => setTimeout(r, 350));
      await doSnap(cdp);
    } else if (cmd === "scroll") {
      const dir = (clean[1] || "down").toLowerCase();
      const px = Number(clean[2] || 700);
      const deltaY = dir === "up" ? -Math.abs(px) : Math.abs(px);
      const steps = 4;
      for (let s = 0; s < steps; s++) {
        assertAgentControl(cmd);
        await cdp.send("Input.dispatchMouseEvent", { type: "mouseWheel", x: 720, y: 450, deltaX: 0, deltaY: Math.round(deltaY / steps) });
        await new Promise((r) => setTimeout(r, 55));
      }
      await new Promise((r) => setTimeout(r, 180));
      await doSnap(cdp);
    } else if (cmd === "select") {
      const ref = clean[1];
      const option = clean.slice(2).join(" ");
      await evalJS(
        cdp,
        `(function(r, opt) {
          const el = document.querySelector('[data-mini-ref="' + CSS.escape(r) + '"]');
          if (!el) throw new Error("Select not found");
          const match = Array.from(el.options || []).find((o) => o.text.toLowerCase().includes(opt.toLowerCase()) || o.value === opt);
          if (!match) throw new Error("Option not found: " + opt);
          el.value = match.value;
          el.dispatchEvent(new Event("change", { bubbles: true }));
        })(${JSON.stringify(ref)}, ${JSON.stringify(option)})`
      );
      await new Promise((r) => setTimeout(r, 300));
      await doSnap(cdp);
    } else if (cmd === "back") {
      await evalJS(cdp, "history.back()");
      await new Promise((r) => setTimeout(r, 600));
      await doSnap(cdp);
    } else if (cmd === "reload") {
      await cdp.send("Page.reload", {});
      await waitForLoad(cdp);
      await doSnap(cdp);
    } else if (cmd === "shot") {
      fs.mkdirSync(SHOT_DIR, { recursive: true });
      const outPath = clean[1] || path.join(SHOT_DIR, `shot-${Date.now()}.png`);
      const res = await cdp.send("Page.captureScreenshot", { format: "png" });
      fs.writeFileSync(outPath, Buffer.from(res.data, "base64"));
      console.log(outPath);
    } else {
      throw new Error(`Unknown command: ${cmd}\n\n${HELP}`);
    }
  } finally {
    cdp.close();
  }
}

main().catch((err) => {
  console.error(err.message || String(err));
  process.exit(1);
});
