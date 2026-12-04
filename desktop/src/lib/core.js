// Talks to `quark serve`, the Python agent core, one JSON object per line.
//
// In the desktop app the Rust side spawns the core for this window and relays its lines as
// Tauri events. In a plain browser (`npm run dev` plus scripts/dev_bridge.py) the same lines
// travel over HTTP + Server-Sent Events, so the UI can be developed and screenshot without
// building the native shell.

export const isTauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

const BRIDGE = (typeof window !== "undefined" && new URLSearchParams(location.search).get("bridge")) || "http://127.0.0.1:8765";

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
  return {
    async start(workspace) {
      source?.close();
      await fetch(`${BRIDGE}/start`, { method: "POST", body: JSON.stringify({ workspace }) });
      source = new EventSource(`${BRIDGE}/events`);
      source.addEventListener("line", (e) => onLine(e.data));
      source.addEventListener("exit", (e) => onExit(JSON.parse(e.data)));
    },
    send: (line) => fetch(`${BRIDGE}/send`, { method: "POST", body: line }),
    async stop() {
      source?.close();
      await fetch(`${BRIDGE}/stop`, { method: "POST" });
    },
    dispose: () => source?.close(),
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
