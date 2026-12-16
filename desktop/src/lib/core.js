// Talks to `quark serve`, the Python agent core, one JSON object per line.
//
// In the desktop app the Rust side spawns the core for this window and relays its lines as
// Tauri events. In a browser the same lines travel over HTTP + Server-Sent Events: either
// served by `quark web` (quark/webui.py, same origin) or, while developing the UI with
// `npm run dev`, by scripts/dev_bridge.py on another port.

export const isTauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

// Set by `quark web` in the index.html it serves: {workspace, version, phone}.
export const webBoot = (typeof window !== "undefined" && window.__QUARK_WEB__) || null;

const BRIDGE = webBoot
  ? ""
  : (typeof window !== "undefined" && new URLSearchParams(location.search).get("bridge")) || "http://127.0.0.1:8765";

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
  if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
}

// The link for "Open on your phone", with the access token; only `quark web` on this computer gives it.
export async function phoneLink() {
  const res = await fetch(api("phone", newClient()), { method: "POST", credentials: "same-origin" });
  if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
  return res.json();
}

async function tauriTransport(onLine, onExit) {
  const { invoke } = await import("@tauri-apps/api/core");
  const { getCurrentWebviewWindow } = await import("@tauri-apps/api/webviewWindow");
  const win = getCurrentWebviewWindow();
  const unlisten = [
    await win.listen("core://line", (e) => onLine(e.payload)),
    await win.listen("core://exit", (e) => onExit(e.payload)),
  ];
  return {
    start: (workspace) => invoke("core_start", { workspace }),
    send: (line) => invoke("core_send", { line }),
    stop: () => invoke("core_stop"),
    dispose: () => unlisten.forEach((u) => u()),
  };
}

async function bridgeTransport(onLine, onExit) {
  const client = newClient();
  let source = null;
  const close = () => {
    source?.close();
    source = null;
  };
  // Closing the tab stops its core right away (otherwise the server reaps it shortly after).
  const leave = () => navigator.sendBeacon?.(api("stop", client), "");
  if (typeof window !== "undefined") window.addEventListener("pagehide", leave);
  return {
    async start(workspace) {
      close();
      await post(api("start", client), JSON.stringify({ workspace }));
      const current = (source = new EventSource(api("events", client)));
      current.addEventListener("line", (e) => onLine(e.data));
      current.addEventListener("exit", (e) => {
        current.close();
        if (source === current) source = null;
        onExit(JSON.parse(e.data));
      });
    },
    send: (line) => post(api("send", client), line),
    async stop() {
      close();
      await post(api("stop", client), "");
    },
    dispose() {
      close();
      if (typeof window !== "undefined") window.removeEventListener("pagehide", leave);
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
    if (msg.error) waiter.reject(new Error(msg.error.message));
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

  #newLink() {
    return new Link((event, data) => this.#emit(event, data)).connect();
  }

  #emit(event, data) {
    for (const h of this.handlers.get(event) ?? []) h(data);
    for (const h of this.handlers.get("*") ?? []) h(event, data);
  }

  start(workspace) {
    this.link.failPending("The Quark core restarted.");
    return this.link.transport.start(workspace);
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

  request(method, params = {}, link = this.link) {
    const id = nextId++;
    return new Promise((resolve, reject) => {
      link.pending.set(id, { resolve, reject });
      link.transport.send(JSON.stringify({ id, method, params })).catch((err) => {
        link.pending.delete(id);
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

  /** Stops a background core. What was asked to it and not answered stays so: nobody is waiting. */
  drop(link) {
    link.peek = () => {};
    link.pending.clear();
    link.transport.stop().catch(() => {}); // the server also stops it, once nobody listens to it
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
