// Plugin panels (quark/plugins.py, Panel): a plugin's own page, shown beside the conversation.
//
// The page runs in a frame that is sandboxed twice: by the iframe's `sandbox` attribute and by
// the CSP the frame is served with (panel-frame.html). Its origin is its own, so it can't read
// this page, the sign-in cookie, the phone's key or anything in storage; it has no network, so it
// can't reach Quark's API or send anything anywhere; it can't open windows or move this page.
// What it can do is ask this page, by message, for the few things below, and this page decides:
//
//   call     run one of that panel's own actions (never another plugin's, never a Quark method)
//   suggest  put text in the message box if it's empty, while the user is using the panel; when
//            that's unclear, the user is asked first (never send it: only the user does)
//
// Everything else a page could post is ignored.
import { isTauri, webBoot } from "./core.js";

export const MAX_ARGS = 64 * 1024;
export const MAX_SUGGESTION = 4000;
export const MAX_PENDING = 8;
export const CALLS_PER_MINUTE = 240;

/** Where the frame comes from: quark web serves it; the desktop app has its own scheme for it. */
export function frameUrl() {
  if (isTauri) {
    return navigator.userAgent.includes("Windows") ? "http://quarkpanel.localhost/" : "quarkpanel://localhost/";
  }
  return webBoot ? "/panel-frame.html" : null;
}

const THEME_VARS = [
  "--bg", "--bg-elev", "--panel", "--surface", "--surface-2", "--border", "--border-strong", "--text",
  "--text-2", "--muted", "--faint", "--accent", "--accent-strong", "--accent-soft", "--accent-text",
  "--ok", "--warn", "--danger", "--code-bg", "--font", "--mono", "--radius",
];

/** The app's colours and fonts, as CSS for the panel's page (it can't read ours). */
export function themeCss() {
  const style = getComputedStyle(document.documentElement);
  const vars = THEME_VARS.map((v) => `${v}:${style.getPropertyValue(v).trim().replace(/[<>;{}]/g, "")};`).join("");
  const scheme = document.documentElement.dataset.theme === "light" ? "light" : "dark";
  return (
    `:root{${vars}--fg:var(--text);color-scheme:${scheme}}` +
    "html,body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 var(--font)}"
  );
}

export const currentTheme = () => (document.documentElement.dataset.theme === "light" ? "light" : "dark");

// Runs first in the panel's page: `window.quark`, the only way out of the frame.
function bridge(theme) {
  return `(() => {
  const P = parent; let n = 0; const waiting = new Map(); const on = {};
  const style = document.createElement("style"); style.id = "quark-theme";
  style.textContent = ${JSON.stringify(themeCss())};
  document.documentElement.dataset.theme = ${JSON.stringify(theme)};
  (document.head || document.documentElement).appendChild(style);
  const api = { theme: ${JSON.stringify(theme)},
    call(action, args = {}) {
      return new Promise((ok, fail) => { const id = ++n; waiting.set(id, [ok, fail]);
        P.postMessage({ quarkPanel: 1, kind: "call", id, action: String(action), args }, "*"); });
    },
    on(name, fn) { (on[name] ||= []).push(fn); },
    suggest(text) { P.postMessage({ quarkPanel: 1, kind: "suggest", text: String(text) }, "*"); },
  };
  addEventListener("message", (e) => {
    const m = e.data; if (e.source !== P || !m || m.quarkPanel !== 1) return;
    if (m.kind === "result") { const w = waiting.get(m.id); if (!w) return; waiting.delete(m.id);
      if (m.error) w[1](new Error(m.error)); else w[0](m.result); }
    else if (m.kind === "event") {
      if (m.name === "theme") { api.theme = m.data.theme; document.documentElement.dataset.theme = m.data.theme; style.textContent = m.data.css; }
      for (const fn of on[m.name] || []) { try { fn(m.data); } catch (err) { console.error(err); } }
    }
  });
  window.quark = Object.freeze(api);
})();`;
}

/** The page the frame shows: the bridge, then the plugin's page as it wrote it. */
export function panelDocument(html) {
  const theme = currentTheme();
  const head = `<script>${bridge(theme).replace(/<\/script/gi, "<\\/script")}</script>`;
  // Before the plugin's own markup, so `window.quark` exists when its scripts run.
  return /^\s*<!doctype[^>]*>/i.test(html) ? html.replace(/^\s*<!doctype[^>]*>/i, (d) => d + head) : head + html;
}

// The user's last click or key press in this page itself (not in a frame).
let lastOwnInput = 0;
if (typeof window !== "undefined") {
  for (const type of ["pointerdown", "keydown"]) {
    window.addEventListener(type, (e) => e.isTrusted && (lastOwnInput = Date.now()), true);
  }
}

// Whether the user is acting in the panel right now: "yes", "maybe" or "no". A click or key press
// in a frame also counts for the page around it (the browser's "user activation"), but none of
// this page's own listeners hear it. So "yes" is activation now, focus in the frame and no click
// or key of our own in the last seconds. With one of ours just before, the activation may be ours
// (opening the panel, say) while the page took the focus by itself (WebKit lets it): "maybe", and
// the user is asked. With no activation at all the panel is acting alone: "no".
function usingPanelOf(frame) {
  const activation = navigator.userActivation;
  if (!activation?.isActive || document.activeElement !== frame || !document.hasFocus()) return "no";
  return Date.now() - lastOwnInput > 5000 ? "yes" : "maybe";
}

/**
 * Keeps one frame's messages in check. `frame` is the iframe element; `request(method, params)`
 * asks the core; `suggest(text)` fills the message box. Returns {load(html), send(name, data), stop()}.
 */
export function hostPanel(frame, { plugin, panel, request, suggest, onError }) {
  let html = null;
  let pending = 0;
  let stamps = [];
  let lastSuggest = 0;

  const usingPanel = () => usingPanelOf(frame);
  const post = (message) => frame.contentWindow?.postMessage({ quarkPanel: 1, ...message }, "*");

  async function onMessage(e) {
    if (e.source !== frame.contentWindow) return; // only this panel's own frame
    const m = e.data;
    if (!m || typeof m !== "object" || m.quarkPanel !== 1) return;
    if (m.kind === "ready") {
      if (html !== null) post({ kind: "load", html: panelDocument(html) });
    } else if (m.kind === "call") {
      if (!Number.isSafeInteger(m.id)) return;
      const fail = (error) => post({ kind: "result", id: m.id, error });
      if (typeof m.action !== "string" || !m.action || m.action.length > 64) return fail("Bad action name.");
      let size;
      try {
        size = JSON.stringify(m.args ?? {}).length;
      } catch {
        return fail("The arguments must be plain JSON.");
      }
      if (m.args != null && (typeof m.args !== "object" || Array.isArray(m.args))) return fail("The arguments must be an object.");
      if (size > MAX_ARGS) return fail(`The arguments are too large (at most ${MAX_ARGS} bytes).`);
      const now = Date.now();
      stamps = stamps.filter((t) => now - t < 60_000);
      if (pending >= MAX_PENDING || stamps.length >= CALLS_PER_MINUTE) return fail("Too many calls; wait a moment.");
      stamps.push(now);
      pending++;
      try {
        // The plugin and panel are this frame's, whatever the message says.
        const answer = await request("panel_call", { plugin, panel, action: m.action, args: m.args ?? {} });
        post({ kind: "result", id: m.id, result: answer.result });
      } catch (err) {
        fail(String(err?.message || err));
      } finally {
        pending--;
      }
    } else if (m.kind === "suggest") {
      const now = Date.now();
      if (typeof m.text !== "string" || !m.text.trim() || now - lastSuggest < 1000) return;
      // Only right after the user clicked or typed in the panel: a page can't write in the
      // message box on its own as it opens, or while the user is doing something else.
      const using = usingPanel();
      if (using === "no") return;
      lastSuggest = now;
      suggest(m.text.slice(0, MAX_SUGGESTION), using === "yes");
    }
  }

  window.addEventListener("message", onMessage);
  return {
    load(page) {
      html = page;
      // The frame may already be waiting (it said "ready" before the page arrived).
      post({ kind: "load", html: panelDocument(page) });
    },
    send(name, data) {
      post({ kind: "event", name, data });
    },
    stop() {
      window.removeEventListener("message", onMessage);
    },
    onError,
  };
}
