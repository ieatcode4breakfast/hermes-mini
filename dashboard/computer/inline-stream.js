// Inline watch-only computer stream: compact live noVNC preview mounted inside an active
// activity card when the agent uses the computer. Never requests control or touches the lease.

const RPC_SHORT_MS = 15000;

const PREFIX = (() => {
  if (typeof location === "undefined" || !location.pathname) return "";
  const at = location.pathname.indexOf("/dashboard-plugins/");
  return at > 0 ? location.pathname.slice(0, at) : "";
})();

function displayUrl(ticket, path) {
  const proto = typeof location !== "undefined" && location.protocol === "https:" ? "wss:" : "ws:";
  const host = typeof location !== "undefined" && location.host ? location.host : "localhost";
  const raw = String(path || "/api/plugins/hermes-mini/computer/ws");
  const withSlash = raw.startsWith("/") ? raw : `/${raw}`;
  const url = new URL(`${proto}//${host}${PREFIX}${withSlash}`);
  url.searchParams.set("display_ticket", ticket);
  return url.toString();
}

function pluginNameFromPath(path) {
  const raw = String(path || "/api/plugins/hermes-mini/computer/ws");
  const match = raw.match(/^\/?api\/plugins\/([^/?#]+)\//);
  return match ? decodeURIComponent(match[1]) : null;
}

function appBackground() {
  if (typeof getComputedStyle !== "function" || typeof document === "undefined") return "#000000";
  return getComputedStyle(document.documentElement).getPropertyValue("--bg").trim() || "#000000";
}

export function createInlineStream(deps = {}) {
  let active = false;
  let generation = 0;
  let container = null;
  let rfb = null;
  let socket = null;
  let viewerId = null;
  let viewerEpoch = -1;
  let ratioObserver = null;
  const timers = new Set();

  function agentLabel() {
    const raw = typeof deps.agentName === "function" ? deps.agentName() : deps.agentName;
    return String(raw || "Hermes").trim() || "Hermes";
  }

  function clearAllTimers() {
    for (const id of timers) clearTimeout(id);
    timers.clear();
  }

  function teardownViewer() {
    clearAllTimers();
    if (ratioObserver) {
      try { ratioObserver.disconnect(); } catch { /* ignore */ }
      ratioObserver = null;
    }
    const ws = socket;
    const client = rfb;
    socket = null;
    rfb = null;
    if (ws) {
      try {
        if (ws.readyState === 0 || ws.readyState === 1) ws.close(1000, "inline viewer closed");
      } catch {
        /* ignore */
      }
    }
    if (client) {
      try {
        client.disconnect();
      } catch {
        /* ignore */
      }
    }
    if (ws) {
      try {
        if (ws.readyState === 0 || ws.readyState === 1) ws.close();
      } catch {
        /* ignore */
      }
    }
  }

  function destroy() {
    generation += 1;
    active = false;
    teardownViewer();
    if (container) {
      container.textContent = "";
      container.hidden = true;
      container = null;
    }
  }

  async function mount(containerEl) {
    if (!containerEl) return;
    if (active && container === containerEl) return;
    if (active) destroy();

    const gen = ++generation;
    active = true;
    container = containerEl;

    try {
      const conn = (deps.getConnection && deps.getConnection()) || { ready: true, epoch: 0 };
      if (!conn.ready || typeof deps.rpc !== "function") {
        if (gen === generation) destroy();
        return;
      }

      const status = await deps.rpc("display.status", {}, RPC_SHORT_MS);
      if (!active || gen !== generation) return;
      if (!status || status.supported === false || status.installed === false || !status.running) {
        destroy();
        return;
      }

      const rfbMod = deps.importRfb
        ? await deps.importRfb()
        : await import("./vendor/novnc/core/rfb.js");
      const RFB = rfbMod && (rfbMod.default || rfbMod);
      if (!active || gen !== generation || typeof RFB !== "function") {
        if (gen === generation) destroy();
        return;
      }

      const currentConn = (deps.getConnection && deps.getConnection()) || { ready: true, epoch: 0 };
      if (!currentConn.ready) {
        destroy();
        return;
      }
      if (viewerId && viewerEpoch !== currentConn.epoch) {
        viewerId = null;
      }

      const observe = await deps.rpc(
        "display.observe",
        viewerId ? { viewer_id: viewerId } : {},
        RPC_SHORT_MS,
      );
      if (!active || gen !== generation) return;
      if (!observe || !observe.ticket) {
        destroy();
        return;
      }

      viewerId = observe.viewer_id || viewerId;
      viewerEpoch = currentConn.epoch;

      const doc = containerEl.ownerDocument || document;
      const root = doc.createElement("div");
      root.className = "activity-inline-screen";
      root.dataset.inlineStream = "true";

      const bar = doc.createElement("div");
      bar.className = "activity-inline-screen-bar";
      const dot = doc.createElement("span");
      dot.className = "activity-inline-screen-dot";
      dot.setAttribute("aria-hidden", "true");
      const name = agentLabel();
      const title = doc.createElement("span");
      title.className = "activity-inline-screen-title";
      title.textContent = "Remote Computer";
      const hint = doc.createElement("span");
      hint.className = "activity-inline-screen-hint";
      hint.textContent = "Tap to open";
      bar.append(dot, title, hint);

      const stage = doc.createElement("div");
      stage.className = "activity-inline-screen-stage";
      const hostEl = doc.createElement("div");
      hostEl.className = "activity-inline-screen-host";
      const tapBtn = doc.createElement("button");
      tapBtn.type = "button";
      tapBtn.className = "activity-inline-screen-tap";
      tapBtn.setAttribute("aria-label", "Open Remote Computer");
      tapBtn.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        destroy();
        deps.onOpenFull?.();
      });
      stage.append(hostEl, tapBtn);
      root.append(bar, stage);

      containerEl.textContent = "";
      containerEl.append(root);
      containerEl.hidden = false;

      let protocols;
      const pluginName = pluginNameFromPath(observe.path);
      if (pluginName && typeof deps.mintPluginSocketTicket === "function") {
        const pluginTicket = await deps.mintPluginSocketTicket(pluginName);
        if (!active || gen !== generation) return;
        if (pluginTicket) {
          protocols = ["hermes-plugin-v1", `hermes-plugin-ticket.${pluginTicket}`];
        }
      }

      const wsFactory = deps.createWebSocket || ((url, protos) => (protos ? new WebSocket(url, protos) : new WebSocket(url)));
      const ws = protocols
        ? wsFactory(displayUrl(observe.ticket, observe.path), protocols)
        : wsFactory(displayUrl(observe.ticket, observe.path));
      ws.binaryType = "arraybuffer";
      socket = ws;

      const client = new RFB(hostEl, ws, { shared: true });
      rfb = client;
      client.viewOnly = true;
      client.scaleViewport = true;
      client.clipViewport = false;
      client.dragViewport = false;
      client.resizeSession = false;
      client.focusOnClick = false;
      client.background = appBackground();
      client.qualityLevel = 7;
      client.compressionLevel = 2;

      const syncCanvasRatio = () => {
        if (!active || gen !== generation) return false;
        const canvas = hostEl.querySelector ? hostEl.querySelector("canvas") : null;
        if (canvas && canvas.width > 0 && canvas.height > 0) {
          const ratio = canvas.width / canvas.height;
          if (Number.isFinite(ratio) && ratio > 0.3 && ratio < 4) {
            root.style.setProperty("--inline-screen-ratio", String(ratio));
            return true;
          }
        }
        return false;
      };
      client.addEventListener("connect", () => {
        syncCanvasRatio();
        const t = setTimeout(syncCanvasRatio, 150);
        timers.add(t);
      });
      client.addEventListener("desktopname", () => { syncCanvasRatio(); });
      if (typeof MutationObserver === "function") {
        ratioObserver = new MutationObserver(() => { syncCanvasRatio(); });
        ratioObserver.observe(hostEl, { childList: true, subtree: true, attributes: true, attributeFilter: ["width", "height"] });
      }
      client.addEventListener("disconnect", () => {
        if (active && gen === generation) destroy();
      });
    } catch {
      if (gen === generation) destroy();
    }
  }

  return {
    mount,
    destroy,
    isActive: () => active,
  };
}
