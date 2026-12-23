// A minimal Agent Client Protocol client: JSON-RPC 2.0, one message per line, over a child
// process's stdin/stdout. No VS Code imports here, so it can be tested with plain Node.

"use strict";

class AcpError extends Error {
  constructor(code, message, data) {
    super(message);
    this.code = code;
    this.data = data;
  }
}

class AcpConnection {
  /**
   * @param child a spawned process with piped stdio
   * @param log called with each stderr line and protocol problem
   */
  constructor(child, log = () => {}) {
    this.child = child;
    this.log = log;
    this.nextId = 1;
    this.pending = new Map();
    this.requestHandlers = new Map();
    this.notificationHandlers = new Map();
    this.exitHandlers = [];
    this.alive = true;
    this.buffer = "";
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (data) => this.receive(data));
    child.stderr.setEncoding("utf8");
    let errBuffer = "";
    child.stderr.on("data", (data) => {
      errBuffer += data;
      const lines = errBuffer.split("\n");
      errBuffer = lines.pop();
      for (const line of lines) if (line.trim()) log(line);
    });
    child.stdin.on("error", () => {});
    let exited = false;
    const exit = (code, error) => {
      if (exited) return;
      exited = true;
      this.alive = false;
      for (const { reject } of this.pending.values()) {
        reject(new AcpError(-32603, error ? error.message : `Quark exited (code ${code})`));
      }
      this.pending.clear();
      for (const handler of this.exitHandlers) handler(code, error);
    };
    child.on("error", (error) => exit(null, error));
    child.on("exit", (code) => exit(code, null));
  }

  onRequest(method, handler) {
    this.requestHandlers.set(method, handler);
  }

  onNotification(method, handler) {
    this.notificationHandlers.set(method, handler);
  }

  onExit(handler) {
    this.exitHandlers.push(handler);
  }

  send(message) {
    if (!this.alive) return;
    this.child.stdin.write(JSON.stringify({ jsonrpc: "2.0", ...message }) + "\n");
  }

  request(method, params) {
    if (!this.alive) return Promise.reject(new AcpError(-32603, "Quark isn't running"));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.send({ id, method, params });
    });
  }

  notify(method, params) {
    this.send({ method, params });
  }

  receive(data) {
    this.buffer += data;
    let index;
    while ((index = this.buffer.indexOf("\n")) >= 0) {
      const line = this.buffer.slice(0, index).trim();
      this.buffer = this.buffer.slice(index + 1);
      if (!line) continue;
      let message;
      try {
        message = JSON.parse(line);
      } catch {
        this.log(`Not a protocol message: ${line.slice(0, 200)}`);
        continue;
      }
      this.dispatch(message);
    }
  }

  dispatch(message) {
    if (message.method && message.id !== undefined && message.id !== null) {
      this.handleRequest(message);
    } else if (message.method) {
      const handler = this.notificationHandlers.get(message.method);
      if (handler) {
        try {
          handler(message.params || {});
        } catch (err) {
          this.log(`Error handling ${message.method}: ${err.message}`);
        }
      }
    } else if (message.id !== undefined) {
      const waiting = this.pending.get(message.id);
      if (!waiting) return;
      this.pending.delete(message.id);
      if (message.error) {
        waiting.reject(new AcpError(message.error.code, message.error.message, message.error.data));
      } else {
        waiting.resolve(message.result);
      }
    }
  }

  async handleRequest(message) {
    const handler = this.requestHandlers.get(message.method);
    if (!handler) {
      this.send({ id: message.id, error: { code: -32601, message: `Method not found: ${message.method}` } });
      return;
    }
    try {
      const result = await handler(message.params || {});
      this.send({ id: message.id, result: result === undefined ? null : result });
    } catch (err) {
      const code = err instanceof AcpError ? err.code : -32603;
      this.send({ id: message.id, error: { code, message: String(err.message || err) } });
    }
  }

  dispose() {
    if (!this.alive) return;
    this.alive = false;
    try {
      this.child.stdin.end();
    } catch {
      // already closed
    }
    const child = this.child;
    const timer = setTimeout(() => child.kill(), 2000);
    child.once("exit", () => clearTimeout(timer));
  }
}

/** Lines `line` (1-based) to `line + limit - 1` of text, as fs/read_text_file asks for. */
function sliceLines(text, line, limit) {
  if (!line && !limit) return text;
  const lines = text.split("\n");
  const start = Math.max(0, (line || 1) - 1);
  const end = limit ? start + limit : lines.length;
  return lines.slice(start, end).join("\n");
}

module.exports = { AcpConnection, AcpError, sliceLines };
