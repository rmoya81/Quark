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

// Every page (browser tab) gets its own core, like every desktop window does.
const CLIENT =
  typeof crypto !== "undefined" && crypto.randomUUID
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;

const api = (path) => `${BRIDGE}/api/${path}?client=${encodeURIComponent(CLIENT)}`;

async function post(path, body) {
  const res = await fetch(api(path), { method: "POST", body, credentials: "same-origin" });
  if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
}

// The link for "Open on your phone", with the access token; only `quark web` on this computer gives it.
export async function phoneLink() {
  const res = await fetch(api("phone"), { method: "POST", credentials: "same-origin" });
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
  let source = null;
  const close = () => {
    source?.close();
    source = null;
  };
  if (typeof window !== "undefined") {
    // Closing the tab stops its core right away (otherwise the server reaps it shortly after).
    window.addEventListener("pagehide", () => navigator.sendBeacon?.(api("stop"), ""));
  }
  return {
    async start(workspace) {
      close();
      await post("start", JSON.stringify({ workspace }));
      const current = (source = new EventSource(api("events")));
      current.addEventListener("line", (e) => onLine(e.data));
      current.addEventListener("exit", (e) => {
        current.close();
        if (source === current) source = null;
        onExit(JSON.parse(e.data));
      });
    },
    send: (line) => post("send", line),
    async stop() {
      close();
      await post("stop", "");
    },
    dispose: close,
  };
}

export class Core {
  constructor() {
    this.nextId = 1;
    this.pending = new Map();
    this.handlers = new Map();
    this.transport = null;
  }

  async connect() {
    const make = isTauri ? tauriTransport : bridgeTransport;
    this.transport = await make(
      (line) => this.#receive(line),
      (info) => this.#exited(info),
    );
  }

  start(workspace) {
    this.#failPending("The Quark core restarted.");
    return this.transport.start(workspace);
  }

  stop() {
    this.#failPending("The Quark core stopped.");
    return this.transport?.stop();
  }

  on(event, handler) {
    if (!this.handlers.has(event)) this.handlers.set(event, new Set());
    this.handlers.get(event).add(handler);
    return () => this.handlers.get(event).delete(handler);
  }

  request(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.transport.send(JSON.stringify({ id, method, params })).catch((err) => {
        this.pending.delete(id);
        reject(err);
      });
    });
  }

  #receive(line) {
    let msg;
    try {
      msg = JSON.parse(line);
    } catch {
      return;
    }
    if (msg.event) {
      for (const h of this.handlers.get(msg.event) ?? []) h(msg.data ?? {});
      for (const h of this.handlers.get("*") ?? []) h(msg.event, msg.data ?? {});
      return;
    }
    const waiter = this.pending.get(msg.id);
    if (!waiter) return;
    this.pending.delete(msg.id);
    if (msg.error) waiter.reject(new Error(msg.error.message));
    else waiter.resolve(msg.result);
  }

  #exited(info) {
    this.#failPending("The Quark core stopped.");
    for (const h of this.handlers.get("exit") ?? []) h(info ?? {});
  }

  #failPending(reason) {
    for (const { reject } of this.pending.values()) reject(new Error(reason));
    this.pending.clear();
  }
}

export const core = new Core();
