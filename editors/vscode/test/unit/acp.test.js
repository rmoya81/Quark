// node --test test/unit/ : the protocol layer against a fake agent process.
"use strict";

const test = require("node:test");
const assert = require("node:assert");
const { EventEmitter } = require("node:events");
const { PassThrough } = require("node:stream");
const { AcpConnection, AcpError, sliceLines } = require("../../acp");

function fakeChild() {
  const child = new EventEmitter();
  child.stdin = new PassThrough();
  child.stdout = new PassThrough();
  child.stderr = new PassThrough();
  child.kill = () => child.emit("exit", null);
  child.sent = [];
  let buffer = "";
  child.stdin.setEncoding("utf8");
  child.stdin.on("data", (d) => {
    buffer += d;
    let i;
    while ((i = buffer.indexOf("\n")) >= 0) {
      child.sent.push(JSON.parse(buffer.slice(0, i)));
      buffer = buffer.slice(i + 1);
      child.emit("sent");
    }
  });
  child.say = (message) => child.stdout.write(JSON.stringify({ jsonrpc: "2.0", ...message }) + "\n");
  return child;
}

const nextSent = (child) => new Promise((resolve) => child.once("sent", () => resolve(child.sent[child.sent.length - 1])));

test("requests get their answers, also when split across chunks", async () => {
  const child = fakeChild();
  const conn = new AcpConnection(child);
  const sent = nextSent(child);
  const answer = conn.request("initialize", { protocolVersion: 1 });
  const message = await sent;
  assert.equal(message.method, "initialize");
  assert.equal(message.jsonrpc, "2.0");
  const line = JSON.stringify({ jsonrpc: "2.0", id: message.id, result: { protocolVersion: 1 } }) + "\n";
  child.stdout.write(line.slice(0, 10));
  child.stdout.write(line.slice(10));
  assert.deepEqual(await answer, { protocolVersion: 1 });
});

test("errors become AcpError with the agent's code", async () => {
  const child = fakeChild();
  const conn = new AcpConnection(child);
  const sent = nextSent(child);
  const answer = conn.request("session/new", {});
  const message = await sent;
  child.say({ id: message.id, error: { code: -32000, message: "Run quark init" } });
  await assert.rejects(answer, (err) => err instanceof AcpError && err.code === -32000 && /quark init/.test(err.message));
});

test("agent requests are answered by handlers, unknown ones with method not found", async () => {
  const child = fakeChild();
  const conn = new AcpConnection(child);
  conn.onRequest("fs/read_text_file", async (params) => ({ content: `text of ${params.path}` }));
  conn.onRequest("fs/write_text_file", async () => {
    throw new AcpError(-32002, "nope");
  });
  let sent = nextSent(child);
  child.say({ id: 7, method: "fs/read_text_file", params: { path: "/a" } });
  assert.deepEqual(await sent, { jsonrpc: "2.0", id: 7, result: { content: "text of /a" } });
  sent = nextSent(child);
  child.say({ id: 8, method: "fs/write_text_file", params: {} });
  assert.deepEqual((await sent).error, { code: -32002, message: "nope" });
  sent = nextSent(child);
  child.say({ id: "x", method: "terminal/create", params: {} });
  assert.equal((await sent).error.code, -32601);
  conn.dispose();
});

test("notifications reach handlers; junk lines and stderr go to the log", async () => {
  const child = fakeChild();
  const lines = [];
  const conn = new AcpConnection(child, (line) => lines.push(line));
  const got = new Promise((resolve) => conn.onNotification("session/update", resolve));
  child.stdout.write("not json\n");
  child.stderr.write("warming up\n");
  child.say({ method: "session/update", params: { sessionId: "s", update: { sessionUpdate: "usage_update" } } });
  assert.equal((await got).sessionId, "s");
  assert.ok(lines.some((l) => l.startsWith("Not a protocol message")));
  await new Promise((r) => setImmediate(r));
  assert.ok(lines.includes("warming up"));
});

test("pending requests fail when the agent exits", async () => {
  const child = fakeChild();
  const conn = new AcpConnection(child);
  let exited = null;
  conn.onExit((code) => (exited = code));
  const answer = conn.request("session/prompt", {});
  child.emit("exit", 3);
  await assert.rejects(answer, /code 3/);
  assert.equal(exited, 3);
  assert.equal(conn.alive, false);
  await assert.rejects(conn.request("x", {}), /isn't running/);
});

test("sliceLines follows fs/read_text_file's line and limit", () => {
  const text = "a\nb\nc\nd";
  assert.equal(sliceLines(text), text);
  assert.equal(sliceLines(text, 2), "b\nc\nd");
  assert.equal(sliceLines(text, 2, 2), "b\nc");
  assert.equal(sliceLines(text, null, 1), "a");
});
