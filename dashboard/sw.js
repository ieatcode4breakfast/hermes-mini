// Hermes Mini service worker: caches the app shell (same-scope static files only). Everything else,
// including /api/, /auth/, /login and the WebSocket, is never intercepted.
//
// The core shell is required: if any file in CORE is missing the whole install fails loudly, which is
// correct because those files are the app. The computer viewer and its noVNC runtime are OPTIONAL_CORE:
// each is precached on its own, and a failure there is ignored, so a desktop module that is absent can
// never fail the app install. They are fetched on demand the first time the viewer opens anyway.
const CACHE = "hermes-mini-v169";
const NETWORK_TIMEOUT_MS = 1200;
const SCOPE_PATH = new URL("./", self.location.href).pathname;
// The app is served at /dashboard-plugins/hermes-mini/ but its API lives at /api/plugins/hermes-mini/
// (any reverse-proxy prefix in front of both is preserved). Same split app.js makes for PREFIX.
const API_BASE = (() => {
  const marker = "/dashboard-plugins/hermes-mini/";
  const at = SCOPE_PATH.indexOf(marker);
  return `${at > 0 ? SCOPE_PATH.slice(0, at) : ""}/api/plugins/hermes-mini/`;
})();
const CORE = [
  "index.html",
  "style.css",
  "app.js",
  "jobtext.js",
  "message-policy.js",
  "identity.js",
  "drawer.js",
  "confirm.js",
  "todo.js",
  "schedules.js",
  "bookmarks.js",
  "activity.js",
  "search.js",
  "clarify.js",
  "dictation-text.js",
  "connections.js",
  "prompts.js",
  "inbox.js",
  "toast.js",
  "md.js",
  "media-path.js",
  "model.js",
  "approvals.js",
  "modal.js",
  "model-name.js",
  "identity-edit.js",
  "share-target.js",
  "slash.js",
  "pwa.json",
  "favicon-64.png",
  "avatar-placeholder.png",
  "icon-192.png",
  "vendor/marked.esm.js",
  "vendor/purify.es.mjs",
  "vendor/highlight/core.min.js",
  "vendor/highlight/languages/bash.min.js",
  "vendor/highlight/languages/shell.min.js",
  "vendor/highlight/languages/python.min.js",
  "vendor/highlight/languages/javascript.min.js",
  "vendor/highlight/languages/json.min.js",
];
// Optional assets and secondary highlight languages. Each file is precached individually so one
// transient failure never aborts core installation, while still warming the cache when online.
const OPTIONAL_CORE = [
  "badge-96.png",
  "icon-512.png",
  "icon-maskable-512.png",
  "vendor/highlight/languages/typescript.min.js",
  "vendor/highlight/languages/yaml.min.js",
  "vendor/highlight/languages/sql.min.js",
  "vendor/highlight/languages/xml.min.js",
  "vendor/highlight/languages/css.min.js",
  "vendor/highlight/languages/diff.min.js",
  "vendor/highlight/languages/markdown.min.js",
  "vendor/highlight/languages/go.min.js",
  "vendor/highlight/languages/rust.min.js",
  "computer/screen.css",
  "computer/screen.js",
  "computer/inline-stream.js",
  "computer/trackpad.js",
  "computer/markup.js",
  "computer/vendor/novnc/core/base64.js",
  "computer/vendor/novnc/core/crypto/aes.js",
  "computer/vendor/novnc/core/crypto/bigint.js",
  "computer/vendor/novnc/core/crypto/crypto.js",
  "computer/vendor/novnc/core/crypto/des.js",
  "computer/vendor/novnc/core/crypto/dh.js",
  "computer/vendor/novnc/core/crypto/md5.js",
  "computer/vendor/novnc/core/crypto/rsa.js",
  "computer/vendor/novnc/core/decoders/copyrect.js",
  "computer/vendor/novnc/core/decoders/h264.js",
  "computer/vendor/novnc/core/decoders/hextile.js",
  "computer/vendor/novnc/core/decoders/jpeg.js",
  "computer/vendor/novnc/core/decoders/raw.js",
  "computer/vendor/novnc/core/decoders/rre.js",
  "computer/vendor/novnc/core/decoders/tight.js",
  "computer/vendor/novnc/core/decoders/tightpng.js",
  "computer/vendor/novnc/core/decoders/zlib.js",
  "computer/vendor/novnc/core/decoders/zrle.js",
  "computer/vendor/novnc/core/deflator.js",
  "computer/vendor/novnc/core/display.js",
  "computer/vendor/novnc/core/encodings.js",
  "computer/vendor/novnc/core/inflator.js",
  "computer/vendor/novnc/core/input/domkeytable.js",
  "computer/vendor/novnc/core/input/fixedkeys.js",
  "computer/vendor/novnc/core/input/gesturehandler.js",
  "computer/vendor/novnc/core/input/keyboard.js",
  "computer/vendor/novnc/core/input/keysym.js",
  "computer/vendor/novnc/core/input/keysymdef.js",
  "computer/vendor/novnc/core/input/util.js",
  "computer/vendor/novnc/core/input/vkeys.js",
  "computer/vendor/novnc/core/input/xtscancodes.js",
  "computer/vendor/novnc/core/ra2.js",
  "computer/vendor/novnc/core/rfb.js",
  "computer/vendor/novnc/core/util/browser.js",
  "computer/vendor/novnc/core/util/cursor.js",
  "computer/vendor/novnc/core/util/element.js",
  "computer/vendor/novnc/core/util/events.js",
  "computer/vendor/novnc/core/util/eventtarget.js",
  "computer/vendor/novnc/core/util/int.js",
  "computer/vendor/novnc/core/util/logging.js",
  "computer/vendor/novnc/core/util/strings.js",
  "computer/vendor/novnc/core/websock.js",
  "computer/vendor/novnc/vendor/pako/lib/utils/common.js",
  "computer/vendor/novnc/vendor/pako/lib/zlib/adler32.js",
  "computer/vendor/novnc/vendor/pako/lib/zlib/constants.js",
  "computer/vendor/novnc/vendor/pako/lib/zlib/crc32.js",
  "computer/vendor/novnc/vendor/pako/lib/zlib/deflate.js",
  "computer/vendor/novnc/vendor/pako/lib/zlib/gzheader.js",
  "computer/vendor/novnc/vendor/pako/lib/zlib/inffast.js",
  "computer/vendor/novnc/vendor/pako/lib/zlib/inflate.js",
  "computer/vendor/novnc/vendor/pako/lib/zlib/inftrees.js",
  "computer/vendor/novnc/vendor/pako/lib/zlib/messages.js",
  "computer/vendor/novnc/vendor/pako/lib/zlib/trees.js",
  "computer/vendor/novnc/vendor/pako/lib/zlib/zstream.js",
];
const SHELL_SET = new Set([...CORE, ...OPTIONAL_CORE]);

function requestFor(name) {
  // cache: "reload" bypasses the browser's HTTP cache, so a new version never precaches yesterday's files.
  return new Request(new URL(name, self.location.href).href, { cache: "reload" });
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then(async (cache) => {
        // Core: all-or-nothing.
        await cache.addAll(CORE.map(requestFor));
        // Optional: each file on its own, failures ignored.
        await Promise.all(
          OPTIONAL_CORE.map((name) => cache.add(requestFor(name)).catch(() => undefined)),
        );
      })
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((key) => key.startsWith("hermes-mini-v") && key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

// Android's share sheet (pwa.json share_target) posts here. The share is kept in its own cache (share-target.js reads
// it: SHARE_CACHE, the "__share/" keys and the meta fields must match) and the app opens with ?shared=1 to take it.
// A new share replaces one never picked up. At most 10 files, the composer's own limit. Nothing goes to the server.
const SHARE_PATH = `${SCOPE_PATH}share-target`;
const SHARE_CACHE = "hermes-mini-share";
const SHARE_MAX_FILES = 10;

async function receiveShare(request) {
  try {
    const form = await request.formData();
    const cache = await caches.open(SHARE_CACHE);
    await Promise.all((await cache.keys()).map((key) => cache.delete(key)));
    const keyFor = (name) => new URL(`${SCOPE_PATH}__share/${name}`, self.location.origin).href;
    const field = (name) => {
      const value = form.get(name);
      return typeof value === "string" ? value : "";
    };
    const meta = { at: Date.now(), title: field("title"), text: field("text"), url: field("url"), files: [] };
    const files = form.getAll("files").filter((file) => file && typeof file === "object" && typeof file.size === "number");
    for (const [i, file] of files.slice(0, SHARE_MAX_FILES).entries()) {
      const key = keyFor(i);
      await cache.put(key, new Response(file, { headers: { "content-type": file.type || "application/octet-stream" } }));
      meta.files.push({ key, name: file.name || `shared-${i + 1}`, type: file.type || "", lastModified: file.lastModified || meta.at });
    }
    await cache.put(keyFor("meta"), new Response(JSON.stringify(meta), { headers: { "content-type": "application/json" } }));
  } catch {
    // An unreadable share still opens the app; there is just nothing to take.
  }
  return Response.redirect(new URL(`${SCOPE_PATH}index.html?shared=1`, self.location.origin).href, 303);
}

function isImmutableAsset(name) {
  return name.startsWith("vendor/")
    || name.startsWith("computer/vendor/")
    || /\.(?:png|svg|ico|webp|woff2?|ttf|otf)$/i.test(name)
    || name === "pwa.json";
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.method === "POST" && url.pathname === SHARE_PATH) {
    event.respondWith(receiveShare(request));
    return;
  }
  if (request.method !== "GET") return;
  let name;
  if (url.pathname.startsWith(SCOPE_PATH)) name = url.pathname.slice(SCOPE_PATH.length) || "index.html";
  else return;
  if (!SHELL_SET.has(name)) return; // not a shell file: let the browser go to the network

  // Cache-first for immutable third-party vendor files, icons, and fonts (versioned via CACHE).
  if (isImmutableAsset(name)) {
    event.respondWith(
      caches.open(CACHE).then(async (cache) => {
        const hit = await cache.match(request);
        if (hit) return hit;
        const response = await fetch(request);
        if (response.ok) cache.put(request, response.clone());
        return response;
      }),
    );
    return;
  }

  // Network-first for own HTML/JS/CSS with a short fallback timeout to cache on slow mobile links.
  event.respondWith(
    caches.open(CACHE).then((cache) => {
      const network = fetch(request, { cache: "no-cache" }).then((response) => {
        if (response.ok) cache.put(request, response.clone());
        return response;
      });
      const fallback = () => cache.match(request, name === "index.html" ? { ignoreSearch: true } : undefined).then((hit) => hit || network);
      const timeout = new Promise((resolve) => setTimeout(resolve, NETWORK_TIMEOUT_MS)).then(fallback);
      return Promise.race([network.catch(fallback), timeout]);
    }),
  );
});

// Push arrives even when no tab is open. If the app is visibly focused it already shows the approval card,
// question or reply, so the notification is skipped to avoid announcing what the person is looking at.
self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = { body: event.data ? event.data.text() : "" };
  }
  const title = data.title || "Hermes Mini";
  const kind = data.kind || "";
  const tag = data.tag || "hermes-mini";
  // Older servers sent a "dismiss" push when a chat was read; notifications are no longer retracted, so it is ignored.
  if (kind === "dismiss") return;
  event.waitUntil(
    (async () => {
      const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      // A scheduled job's result (bridge.py): an open app pulls it into the chat straight away.
      if (kind === "job") for (const client of windows) client.postMessage({ type: "hermes-mini-job" });
      if (windows.some((client) => client.visibilityState === "visible" && client.focused)) return;
      await self.registration.showNotification(title, {
        body: data.body || "",
        tag,
        renotify: true,
        // icon: the payload's icon when one is sent, else the app portrait. badge: the status-bar glyph,
        // which Android paints white from the alpha channel only.
        icon: data.icon || "icon-192.png",
        badge: "badge-96.png?v=2",
        data: {
          session_id: data.session_id || "",
          kind,
          session_key: data.session_key || "",
          // What the tap should open on: the stored row id (a job result), else the reply's opening.
          message_id: data.message_id === undefined ? null : data.message_id,
          match: data.match || "",
          ts: data.ts || 0,
        },
        actions:
          kind === "approval"
            ? [
                { action: "approve", title: "Approve" },
                { action: "deny", title: "Deny" },
              ]
            : [],
      });
    })(),
  );
});

self.addEventListener("notificationclick", (event) => {
  const notification = event.notification;
  const data = notification.data || {};
  notification.close();

  // Approve/Deny answer the pending approval exactly like the in-app card; there is nothing to open.
  if (event.action === "approve" || event.action === "deny") {
    event.waitUntil(
      fetch(`${API_BASE}push/approval`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_key: data.session_key || "",
          choice: event.action === "approve" ? "once" : "deny",
        }),
      }).catch(() => {}),
    );
    return;
  }

  // A tap elsewhere opens (or focuses) that chat, on the message the notification was about when the push
  // carried a target (a job's row id, a reply's opening).
  event.waitUntil(
    (async () => {
      const target = {};
      if (data.message_id !== null && data.message_id !== undefined && data.message_id !== "") target.message_id = data.message_id;
      if (data.match) target.match = data.match;
      if (data.ts) target.ts = data.ts;
      const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      const client = windows.find((win) => win.visibilityState === "visible" && win.focused) || windows[0];
      if (client) {
        await client.focus();
        client.postMessage({ type: "hermes-mini-open-session", session_id: data.session_id || "", ...target });
        return;
      }
      const hash = new URLSearchParams();
      if (data.session_id) hash.set("session", data.session_id);
      if (target.message_id !== undefined) hash.set("msg", String(target.message_id));
      if (target.match) hash.set("match", target.match);
      if (target.ts) hash.set("ts", String(target.ts));
      const suffix = hash.toString() ? `#${hash}` : "";
      await self.clients.openWindow(new URL(`index.html${suffix}`, self.location.href).href);
    })(),
  );
});
