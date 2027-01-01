// Talks to `quark serve`, the Python agent core, one JSON object per line.
//
// In the desktop app the Rust side spawns the core for this window and relays its lines as
// Tauri events. In a browser the same lines travel over HTTP + Server-Sent Events: either
// served by `quark web` (quark/webui.py, same origin) or, while developing the UI with
// `npm run dev`, by scripts/dev_bridge.py on another port.

import { serverText } from "./i18n.svelte.js";

export const isTauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

// Set by `quark web` in the index.html it serves: {workspace, version, phone}.
export const webBoot = (typeof window !== "undefined" && window.__QUARK_WEB__) || null;

const BRIDGE = webBoot
  ? ""
  : (typeof window !== "undefined" && new URLSearchParams(location.search).get("bridge")) || "http://127.0.0.1:8765";

/** Tells `quark web` the language this page shows, for the notices it sends through ntfy
 * (which can't ask the phone). Only from a page `quark web` served; nothing to wait for. */
export function tellLanguage(lang) {
  if (!webBoot) return;
  fetch("/api/language", { method: "POST", credentials: "same-origin", body: JSON.stringify({ lang }) }).catch(() => {});
}

// A browser page can have several cores (one per conversation that is answering); a desktop
// window has one.
export const manyCores = !isTauri;

// Every core a page (browser tab) starts has its own client id.
const newClient = () =>
  typeof crypto !== "undefined" && crypto.randomUUID
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;

const api = (path, client) => `${BRIDGE}/api/${path}?client=${encodeURIComponent(client)}`;

async function post(url, body) {
  const res = await fetch(url, { method: "POST", body, credentials: "same-origin" });
  if (!res.ok) throw Object.assign(new Error(serverText((await res.text()) || `HTTP ${res.status}`)), { status: res.status });
  return res;
}

// The server no longer has this page's core: `quark web` restarted, or it stopped the core while
// nobody was listening (a phone tab asleep in the background). Nothing sent to it arrived.
const coreGone = (err) => err?.status === 409;

// Requests that answer at once: one whose answer doesn't come in this time is given up, with an
// error the page shows (a message sent comes back to the box), instead of waiting for good. That
// happens when the answer can't reach the page: over HTTP/1.1 a browser keeps at most 6
// connections to a site for all its pages, and with them taken by event streams (other tabs,
// other screens of the app) a new stream or request waits in line.
const QUICK = new Set([
  "send", "history", "info", "sessions", "open_session", "new_session", "approve", "cancel",
  "restore_choice", "set_mode", "set_effort", "set_model", "delete_session", "rename_session", "mark_session",
]);
const REPLY_TIMEOUT = 30_000;
export const NO_ANSWER = "Quark didn't answer in time: the connection to the computer may be busy. Try again.";

// The link for "Open on your phone": it carries a pairing code that works once, for a few
// minutes, and gives the phone a key of its own. Only `quark web` on this computer gives it.
export async function phoneLink() {
  const res = await fetch(api("phone", newClient()), { method: "POST", credentials: "same-origin" });
  if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
  return res.json();
}

// The devices signed in with a key of their own, and taking one back (this computer only).
export async function listDevices() {
  const res = await fetch(`${BRIDGE}/api/devices`, { credentials: "same-origin" });
  if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
  return (await res.json()).devices;
}

export async function revokeDevice(id) {
  await post(`${BRIDGE}/api/devices/revoke`, JSON.stringify({ id }));
}

async function tauriTransport(onLine, onExit, onGone) {
  const { invoke } = await import("@tauri-apps/api/core");
  const { getCurrentWebviewWindow } = await import("@tauri-apps/api/webviewWindow");
  const win = getCurrentWebviewWindow();
  const unlisten = [
    await win.listen("core://line", (e) => onLine(e.payload)),
    await win.listen("core://exit", (e) => onExit(e.payload)),
  ];
  return {
    start: (workspace) => invoke("core_start", { workspace }), // a window's core starts on its own
    attach: () => Promise.reject(new Error("A window has a single core.")),
    send: (line) => invoke("core_send", { line }),
    stop: () => invoke("core_stop"),
    dispose: () => unlisten.forEach((u) => u()),
  };
}

// How long (ms) in the background after which the page reopens its stream when it's shown again.
const STALE_AFTER = 20_000;

async function bridgeTransport(onLine, onExit, onGone) {
  const client = newClient();
  let source = null;
  let lastId = null; // number of the last event this page got
  let hiddenAt = 0; // when the page went to the background
  const close = () => {
    source?.close();
    source = null;
    lastId = null;
  };
  // Closing the tab stops its core right away (otherwise the server reaps it shortly after).
  const leave = () => navigator.sendBeacon?.(api("stop", client), "");
  // Whether the page is on screen: the server pushes a notice to the phone (when set up) only
  // if no page that shows this core is. A beacon still goes out as the page is hidden.
  const report = () => {
    const visible = document.visibilityState === "visible";
    const body = JSON.stringify({ visible });
    if (!navigator.sendBeacon?.(api("visible", client), body)) post(api("visible", client), body).catch(() => {});
    if (!visible) {
      hiddenAt = Date.now();
    } else if (hiddenAt && Date.now() - hiddenAt > STALE_AFTER && source && lastId != null) {
      // Back after a while in the background: iOS may have cut the connection without the
      // stream noticing, so it's opened again from the last event it got.
      source.close();
      listen(lastId);
    }
    if (visible) hiddenAt = 0;
  };
  // Back from the browser's back/forward cache: `leave` stopped this page's core when it went
  // there, so the page starts again instead of showing a conversation that no longer moves.
  const restored = (event) => event.persisted && location.reload();
  if (typeof window !== "undefined") {
    window.addEventListener("pagehide", leave);
    window.addEventListener("pageshow", restored);
    document.addEventListener("visibilitychange", report);
  }
  // The core's output. EventSource reconnects by itself after a dropped connection (a phone
  // that slept, a network change), sending the number of the last event it got, and the server
  // sends what was missed (quark/webui.py).
  const listen = (since = null) => {
    const url = api("events", client) + (since == null ? "" : `&since=${since}`);
    const current = (source = new EventSource(url));
    current.addEventListener("line", (e) => {
      if (e.lastEventId) lastId = e.lastEventId;
      onLine(e.data);
    });
    // A dropped stream reconnects by itself; one the server refuses (404: it has no core for this
    // page any more) is closed for good. Still signed in? Then it's that.
    current.addEventListener("error", () => {
      if (current.readyState !== EventSource.CLOSED || source !== current) return;
      source = null;
      fetch(`${BRIDGE}/api/me`, { credentials: "same-origin" })
        .then((res) => res.ok && onGone())
        .catch(() => {});
    });
    current.addEventListener("exit", (e) => {
      current.close();
      if (source === current) source = null;
      onExit(JSON.parse(e.data));
    });
  };
  return {
    // `session`: the conversation the core starts on, if it's saved (or `fresh`: a new one that
    // isn't yet), instead of "default". Starting right there, not opening it after, means the
    // core never holds another conversation on the way (which another screen may have open).
    async start(workspace, { session = null, fresh = false } = {}) {
      close();
      await post(api("start", client), JSON.stringify({ workspace, ...(session ? { session, fresh } : {}) }));
      // From the core's first event: without `since` the stream starts at what the core has said
      // by the time it connects, and a stream that connects late (Android's WebView while the
      // screen is being remade, a slow phone) missed "ready", leaving "Starting Quark…" for good.
      listen(0);
      if (document.visibilityState !== "visible") report();
    },
    /** Closes the event stream for now (it keeps where it was): a browser has few connections
     * to one site over HTTP/1.1 (6, for all its pages), and following another core opens one
     * more. `resume` opens it again from the last event it got. */
    pause() {
      source?.close();
      source = null;
    },
    resume() {
      if (!source) listen(lastId ?? 0);
    },
    /** Follows another page's core (the one that has a conversation open). */
    async attach(coreId) {
      close();
      const attached = await (await post(api("attach", client), JSON.stringify({ core: coreId }))).json();
      listen(attached.since);
      if (document.visibilityState !== "visible") report();
      return attached;
    },
    send: (line) => post(api("send", client), line),
    /** Where to download a file of this core's folder from (GET /api/file). */
    fileUrl: (path) => `${api("file", client)}&path=${encodeURIComponent(path)}`,
    // Without `force` a core that's working goes on (and is stopped once it's done) if this was
    // the last page on it; with it, it stops now (still not if another page follows it).
    async stop(force = false) {
      close();
      await post(api("stop", client) + (force ? "&force=1" : ""), "");
    },
    dispose() {
      close();
      if (typeof window !== "undefined") {
        window.removeEventListener("pagehide", leave);
        window.removeEventListener("pageshow", restored);
        document.removeEventListener("visibilitychange", report);
      }
    },
  };
}

// The connection to one core process. While `peek` is set the core is in the background: its
// events are kept in `held`, for when the page comes back to it, and `peek` is told about each.
class Link {
  constructor(events) {
    this.pending = new Map();
    this.held = [];
    this.peek = null;
    this.events = events;
    this.transport = null;
  }

  async connect() {
    const make = isTauri ? tauriTransport : bridgeTransport;
    this.transport = await make(
      (line) => this.#receive(line),
      (info) => {
        this.failPending("The Quark core stopped.");
        this.#event("exit", info ?? {});
      },
      () => this.onGone?.(this),
    );
    return this;
  }

  #receive(line) {
    let msg;
    try {
      msg = JSON.parse(line);
    } catch {
      return;
    }
    if (msg.event) return this.#event(msg.event, msg.data ?? {});
    const waiter = this.pending.get(msg.id);
    if (!waiter) return;
    this.pending.delete(msg.id);
    if (msg.error) waiter.reject(Object.assign(new Error(serverText(msg.error.message)), { code: msg.error.code, core: msg.error.core }));
    else waiter.resolve(msg.result);
  }

  #event(event, data) {
    if (!this.peek) return this.events(event, data);
    this.held.push([event, data]);
    this.peek(event, data);
  }

  failPending(reason) {
    for (const { reject } of this.pending.values()) reject(new Error(reason));
    this.pending.clear();
  }
}

let nextId = 1;

export class Core {
  constructor() {
    this.handlers = new Map();
    this.link = null; // the core on screen
  }

  async connect() {
    this.link = await this.#newLink();
  }

  // Set by the page (store.svelte.js): starts a core again for the conversation on screen, when
  // the server lost the one it had. Requests that found no core are sent again once it's back.
  revive = null;
  #reviving = null;

  #revive() {
    this.#reviving ??= Promise.resolve()
      .then(() => this.revive())
      .finally(() => (this.#reviving = null));
    return this.#reviving;
  }

  #newLink() {
    const link = new Link((event, data) => this.#emit(event, data));
    link.onGone = (gone) => {
      if (gone === this.link && this.revive) this.#revive().catch(() => {});
    };
    return link.connect();
  }

  #emit(event, data) {
    for (const h of this.handlers.get(event) ?? []) h(data);
    for (const h of this.handlers.get("*") ?? []) h(event, data);
  }

  start(workspace, options = {}) {
    this.link.failPending("The Quark core restarted.");
    return this.link.transport.start(workspace, options);
  }

  /** The link that downloads `path` (a file Quark wrote) from the folder of the conversation
   * on screen, or null where there is none to give (the desktop app's window has no server). */
  fileUrl(path) {
    return this.link?.transport.fileUrl?.(path) ?? null;
  }

  stop() {
    this.link?.failPending("The Quark core stopped.");
    return this.link?.transport.stop();
  }

  on(event, handler) {
    if (!this.handlers.has(event)) this.handlers.set(event, new Set());
    this.handlers.get(event).add(handler);
    return () => this.handlers.get(event).delete(handler);
  }

  request(method, params = {}, link = this.link, retried = false) {
    const id = nextId++;
    return new Promise((resolve, reject) => {
      let timer = 0;
      const entry = {
        resolve: (value) => (clearTimeout(timer), resolve(value)),
        reject: (err) => (clearTimeout(timer), reject(err)),
      };
      link.pending.set(id, entry);
      if (QUICK.has(method)) {
        timer = setTimeout(() => {
          if (link.pending.get(id) !== entry) return; // answered, or given up already
          link.pending.delete(id);
          reject(new Error(serverText(NO_ANSWER)));
        }, REPLY_TIMEOUT);
      }
      link.transport.send(JSON.stringify({ id, method, params })).catch((err) => {
        link.pending.delete(id);
        // The core is gone and the server took nothing: start it again and send it there, once.
        if (coreGone(err) && !retried && link === this.link && this.revive) {
          this.#revive().then(
            () => this.request(method, params, this.link, true).then(resolve, reject),
            (again) => reject(again || err),
          );
          return;
        }
        reject(err);
      });
    });
  }

  // -- several cores at once (browser only) ------------------------------------------------

  /** Starts another core in the background. Resolves with it and the `info` it got ready with. */
  async startAnother(workspace) {
    const link = await this.#newLink();
    try {
      const info = await new Promise((resolve, reject) => {
        link.peek = (event, data) => {
          if (event === "ready") resolve(data);
          else if (event === "exit") reject(new Error(data.stderr || data.message || "The Quark core stopped unexpectedly."));
        };
        link.transport.start(workspace).catch(reject);
      });
      if (!info.ready) throw new Error(info.error || "Quark isn't set up yet.");
      return { link, info };
    } catch (err) {
      this.drop(link);
      throw err;
    }
  }

  /** Follows a core another page started (it has the conversation this page wants). Its events
      are held, like a background core's, until `show` and `catchUp`. */
  async attachAnother(coreId) {
    const link = await this.#newLink();
    link.peek = () => {};
    try {
      const attached = await link.transport.attach(coreId);
      return { link, attached };
    } catch (err) {
      this.drop(link);
      throw err;
    }
  }

  /** Puts `link` on screen. The one that was there goes to the background if `peek` is given (see
      Link), or stops. Follow it with `catchUp()` once the page shows that conversation. */
  show(link, peek = null) {
    const before = this.link;
    this.link = link;
    if (peek) before.peek = peek;
    else this.drop(before);
    return before;
  }

  /** Replays what the core on screen said while it was in the background. */
  catchUp() {
    const held = this.link.held.splice(0);
    this.link.peek = null;
    for (const [event, data] of held) this.#emit(event, data);
  }

  /** For a core that was just started: the page already shows where it is. */
  forgetHeld() {
    this.link.held = [];
    this.link.peek = null;
  }

  /** Lets go of a core. What was asked to it and not answered stays so: nobody is waiting.
      `force`: stop its reply too (the user agreed to); otherwise a working core finishes first. */
  drop(link, force = false) {
    link.peek = () => {};
    link.pending.clear();
    link.transport.stop(force).catch(() => {}); // the server also stops it, once nobody listens to it
    link.transport.dispose();
  }

  /** Waits (not long) for the answers on their way, so that they don't land on another chat. */
  settled() {
    const { pending } = this.link;
    return new Promise((resolve) => {
      const limit = Date.now() + 1500;
      const check = () => (pending.size && Date.now() < limit ? setTimeout(check, 30) : resolve());
      check();
    });
  }
}

export const core = new Core();

// Background tasks (quark/tasks.py WebTasks): Momentum on its own branch, run by `quark web`.
export async function listTasks() {
  const res = await fetch(`${BRIDGE}/api/tasks`, { credentials: "same-origin" });
  if (!res.ok) throw new Error(serverText((await res.text()) || `HTTP ${res.status}`));
  return res.json();
}

export async function taskDiff(name) {
  const res = await fetch(`${BRIDGE}/api/tasks/diff?name=${encodeURIComponent(name)}`, { credentials: "same-origin" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(serverText(data.error || `HTTP ${res.status}`));
  return data;
}

/** action: start ({text, name?}), stop, resume ({text?}), merge, discard. */
export async function taskAction(action, body) {
  const res = await fetch(`${BRIDGE}/api/tasks/${action}`, {
    method: "POST", credentials: "same-origin", body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(serverText(data.error || `HTTP ${res.status}`));
  return data;
}
