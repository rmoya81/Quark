// App state and the actions that change it. Components read `app` and call the exported
// functions; everything the core reports arrives through the event handlers below.

import { untrack } from "svelte";
import { android, confirmOnPhone, tellAndroid } from "./android.js";
import { core, isTauri, manyCores, webBoot, listTasks, taskAction, taskDiff, NO_ANSWER } from "./core.js";
import { i18n, t, serverText } from "./i18n.svelte.js";

const RECENT_KEY = "quark.recentWorkspaces";
const MAX_RECENT = 8;
const EFFORT_KEY = "quark.effort";
const CHOICE_KEY = "quark.models";
export const EFFORT_LEVELS = [null, "low", "medium", "high"];

export const app = $state({
  focusProfiles: false,
  setupPage: null, // the page Settings opens on ("models"), once
  sent: 0, // counts messages sent from this screen (the chat follows the answer to each)
  screen: "welcome", // welcome | starting | setup | chat | crashed
  workspace: null,
  info: null,
  status: {},
  setup: null,
  timeline: [],
  sessions: [],
  sessionsCurrent: null,
  search: { query: "", results: null }, // the sidebar's search; results: null until the core answers
  queued: [],
  busy: false,
  // Other conversations that kept answering when this one was opened: name -> {state: working |
  // waiting (for a permission) | done | error}. The last two, until they're opened.
  others: {},
  opening: null, // the conversation on its way to the screen, while another core starts for it
  // The conversation this page follows from another page's core (attachTo): the header says so
  // with a quiet icon instead of a notice over the message box.
  sharedWith: null,
  error: null,
  crash: null,
  toast: null,
  dockedToasts: 0, // a phone's chat shows notices in its bottom bar, not over the conversation
  composer: { text: "", images: [], files: [] },
  composerFocus: 0, // bumped to ask the composer to focus itself
  palette: false,
  providerPicker: false,
  phone: false, // the QR that opens Quark on a phone
  panel: null, // the plugin panel open beside the conversation: {plugin, id, title, icon}
  modelPicker: false,
  modelQuery: "", // what the picker's search starts with
  sidebar: true,
  narrow: false, // a phone: the sidebar is a drawer over the chat (see mobile.css)
  touch: false, // the main pointer is a finger
  drawer: false, // whether that drawer is open
  tab: null, // a phone's first screen over the chat (Home.svelte): "home" | "chats", null = the chat
  theme: localStorage.getItem("quark.theme") || "system",
  recent: JSON.parse(localStorage.getItem(RECENT_KEY) || "[]"),
});

let itemSeq = 0;
const nextKey = () => `i${++itemSeq}`;

// ---------------------------------------------------------------------------- helpers

// Narrower than the desktop app's smallest window, or a phone on its side.
const NARROW = "(max-width: 719px), (max-height: 500px) and (pointer: coarse)";

/** Keeps app.narrow/app.touch, and the attributes mobile.css looks at, in step with the screen. */
export function watchScreen() {
  const stop = [["narrow", NARROW], ["touch", "(pointer: coarse)"]].map(([name, query]) => {
    const media = window.matchMedia(query);
    const update = () => {
      app[name] = media.matches;
      document.documentElement.toggleAttribute(`data-${name}`, media.matches);
    };
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  });
  return () => stop.forEach((f) => f());
}

/** `action`: an optional button, {label, run}. */
export function toast(text, tone = "info", action = null) {
  const id = nextKey();
  app.toast = { id, text: serverText(text), tone, action };
  setTimeout(() => {
    if (app.toast?.id === id) app.toast = null;
  }, action ? 9000 : tone === "error" ? 7000 : 3500);
}

async function attempt(promise) {
  try {
    return await promise;
  } catch (err) {
    toast(err.message || String(err), "error");
    return null;
  }
}

export function system(text, tone = "info") {
  app.timeline.push({ key: nextKey(), kind: "system", text: serverText(text), tone });
}

function rememberWorkspace(path) {
  app.recent = [path, ...app.recent.filter((p) => p !== path)].slice(0, MAX_RECENT);
  localStorage.setItem(RECENT_KEY, JSON.stringify(app.recent));
}

export function forgetWorkspace(path) {
  app.recent = app.recent.filter((p) => p !== path);
  localStorage.setItem(RECENT_KEY, JSON.stringify(app.recent));
}

export function setTheme(theme) {
  app.theme = theme;
  localStorage.setItem("quark.theme", theme);
}

export async function confirmAction(message, okLabel = t("common.delete")) {
  if (isTauri) {
    const { ask } = await import("@tauri-apps/plugin-dialog");
    return ask(message, { title: "Quark", kind: "warning", okLabel, cancelLabel: t("common.cancel") });
  }
  return window.confirm(message);
}

// Names Quark makes up by itself (a new chat, the first one, an editor's): for those the list and
// the header show the start of the first message instead, and the name only in the tooltip.
const MADE_UP_NAME = /^(default|chat-\d{12}(-\d+)?|acp-\d{8}-\d{6}-[0-9a-f]+)$/;

export function sessionLabel(name, title) {
  if (!MADE_UP_NAME.test(name || "")) return name;
  return title || t("chat.newConversation"); // "default", "chat-2026…": names nobody chose
}

export function currentSessionLabel() {
  const node = app.sessions.find((s) => s.name === app.sessionsCurrent);
  return sessionLabel(app.sessionsCurrent, node?.title);
}

export function focusComposer() {
  app.composerFocus++;
}

// History messages -> timeline items: each user message, then one assistant item holding
// every assistant/tool message up to the next user message.
export function historyToTimeline(messages) {
  const items = [];
  let turn = null;
  const results = new Map();
  for (const m of messages) if (m.role === "tool") results.set(m.tool_call_id, m);
  for (const m of messages) {
    if (m.role === "user") {
      turn = null;
      items.push({ key: nextKey(), kind: "user", text: m.content, images: m.images || 0, files: m.files || [], at: m.at });
    } else if (m.role === "assistant") {
      if (!turn) {
        turn = { key: nextKey(), kind: "assistant", turn: null, blocks: [], done: true };
        items.push(turn);
      }
      if (m.content) turn.blocks.push({ type: "text", text: m.content });
      if (Array.isArray(m.changed)) turn.changed = m.changed;
      for (const call of m.tool_calls || []) {
        const result = results.get(call.id);
        turn.blocks.push({
          type: "tool",
          call: call.id,
          name: call.name,
          arguments: call.arguments,
          label: describeCall(call.name, call.arguments),
          output: result?.content ?? "",
          error: (result?.content ?? "").startsWith("Error"),
          running: false,
        });
      }
    }
  }
  return items;
}

export function describeCall(name, args = {}) {
  for (const key of ["path", "command", "query", "pattern", "url", "task", "name", "topics"]) {
    let value = args[key];
    if (value) {
      if (Array.isArray(value)) value = value.join(", ");
      const text = String(value).split(/\s+/).join(" ");
      return `${name} ${text.length > 120 ? text.slice(0, 120) + "…" : text}`;
    }
  }
  return name;
}

function applyHistory(result) {
  app.timeline = historyToTimeline(result.messages || []);
  app.sessionsCurrent = result.session;
}

function turnItem(turnId) {
  for (let i = app.timeline.length - 1; i >= 0; i--) {
    const item = app.timeline[i];
    if (item.kind === "assistant" && item.turn === turnId) return item;
  }
  return null;
}

// Deltas arrive many times a second; batch them per animation frame.
const pendingText = new Map();
let frame = 0;
function queueText(turnId, type, text) {
  const key = `${turnId}\u0000${type}`;
  pendingText.set(key, (pendingText.get(key) || "") + text);
  if (!frame) frame = requestAnimationFrame(flushText);
}

function flushText() {
  frame = 0;
  for (const [key, text] of pendingText) {
    const [turnId, type] = key.split("\u0000");
    const item = turnItem(turnId);
    if (!item) continue;
    const last = item.blocks.at(-1);
    if (last && last.type === type) last.text += text;
    else item.blocks.push({ type, text, open: type === "reasoning" });
  }
  pendingText.clear();
}

// ---------------------------------------------------------------------------- core events

// `?session=NAME` (the link /web gives in Telegram): opened once the core is up. It stays in the
// address, so a reload comes back to it, until another session or folder is opened.
let linked = isTauri ? null : new URLSearchParams(location.search).get("session");

// A page that starts afresh (Android remade the app's screen while it was in the background, the
// app was opened again after Back, the phone's browser reloaded a tab it had put to sleep, or
// just a reload) comes back to the conversation it showed, as an app does, instead of "default"
// (where every core starts, and so likely open on another device too). Kept per browser or app,
// and only once it has a message: an empty one isn't saved anywhere yet.
const LAST_KEY = "quark.lastConversation";
let quietLink = false; // the remembered one may have been deleted since: no error for that

function rememberLast() {
  if (isTauri || !app.workspace || !app.sessionsCurrent || !app.timeline.length) return;
  localStorage.setItem(LAST_KEY, JSON.stringify({ workspace: app.workspace, session: app.sessionsCurrent }));
}

if (!isTauri) {
  $effect.root(() => {
    $effect(rememberLast);
  });
}

function lastConversation(workspace = app.workspace) {
  const last = isTauri ? null : readJson(LAST_KEY);
  return last?.workspace === workspace && typeof last.session === "string" ? last.session : null;
}

// The conversation this page asked its new core to start on (see Core.start): once the core is
// ready on it, there's nothing left to open.
let startedOn = null;

/** What a core started for `workspace` now should start on: the conversation of the address, or
    the one this page (this browser, the phone app) showed last. */
function startOptions(workspace) {
  const session = linked || lastConversation(workspace);
  startedOn = session;
  return session ? { session } : {};
}

// Opening a conversation on this page's own core (the ready handler's, a tap in the list): while
// one is on its way, a `session_shared` about the one the core had before is old news.
let openingHere = 0;
async function openHere(method, params, link = core.link) {
  openingHere++;
  try {
    return await core.request(method, params, link);
  } finally {
    openingHere--;
  }
}

function forgetLink() {
  linked = null;
  const url = new URL(location.href);
  if (isTauri || !url.searchParams.has("session")) return;
  url.searchParams.delete("session");
  history.replaceState(history.state, "", url);
}

// The models in use (provider or duo, and each one's model) live in the core, and every page load
// starts a new one: the last choice is kept here and given back to it. It's the core's own
// `choice`, tied to the settings it was made under: if those change, they win.
let keepChoice = false; // not until the one from last time is back

async function restoreChoice() {
  keepChoice = false;
  const saved = readJson(CHOICE_KEY);
  if (saved) {
    const result = await core.request("restore_choice", { choice: saved }).catch(() => null);
    if (result) app.status = result.status;
  }
  keepChoice = true;
  rememberChoice(app.status);
}

function rememberChoice(status) {
  if (keepChoice && status?.choice) localStorage.setItem(CHOICE_KEY, JSON.stringify(status.choice));
}

function readJson(key) {
  try {
    return JSON.parse(localStorage.getItem(key));
  } catch {
    return null;
  }
}

// The browser's Back closes what's open over the chat (Settings, the model picker, the palette,
// the sidebar on a phone) instead of leaving Quark: one history entry is there while something is.
let leaving = false; // our own history.back() is on its way
let settle = 0;

export const layerOpen = () =>
  (app.narrow && app.screen === "chat" && !app.tab) || // a phone's chat: Back goes to the first screen
  (app.narrow && !!app.panel) ||
  app.phone || app.providerPicker || app.modelPicker || app.palette || (app.narrow && app.drawer) || (app.screen === "setup" && !!app.info?.ready);

function closeTopLayer() {
  if (app.narrow && app.panel) app.panel = null;
  else if (app.phone) app.phone = false;
  else if (app.providerPicker) app.providerPicker = false;
  else if (app.modelPicker) app.modelPicker = false;
  else if (app.palette) app.palette = false;
  else if (app.narrow && app.drawer) app.drawer = false;
  else if (app.screen === "setup") closeSetup();
  else if (app.narrow && !app.tab) app.tab = "home";
}

/** On a phone, from the first screen (Home.svelte) to the conversation. */
export function openChat() {
  app.tab = null;
  app.drawer = false;
}

/** Call it when layerOpen() changes. */
export function syncBack(open) {
  if (isTauri || leaving) return;
  clearTimeout(settle);
  if (open && !history.state?.quarkLayer) history.pushState({ quarkLayer: true }, "");
  else if (!open && history.state?.quarkLayer) {
    // Wait: one layer often gives way to another (sidebar -> Settings).
    settle = setTimeout(() => {
      leaving = true;
      history.back();
    }, 250);
  }
}

if (!isTauri && typeof window !== "undefined") {
  window.addEventListener("popstate", () => {
    const session = new URLSearchParams(location.search).get("session");
    if (session && !linked && session !== app.sessionsCurrent) forgetLink();
    const ours = leaving;
    leaving = false;
    if (!ours && !history.state?.quarkLayer && layerOpen()) closeTopLayer();
    syncBack(layerOpen());
  });
}

export function closeSetup() {
  app.screen = "chat";
  focusComposer();
}

// What the "ready" handler started (opening the conversation of the address): revive waits for it.
let afterReady = Promise.resolve();

async function openLinked() {
  const name = linked;
  const quiet = quietLink;
  linked = null;
  quietLink = false;
  let result = null;
  if (quiet) {
    // Deleted or renamed since (here or on another screen): stay where the core started.
    const saved = await core.request("sessions").catch(() => null);
    if (!saved?.nodes?.some((node) => node.name === name)) {
      localStorage.removeItem(LAST_KEY);
      return refreshHistory();
    }
  }
  try {
    result = await openHere("open_session", { name });
  } catch (err) {
    if (err?.code === "owned" && (await attachTo(err.core, name))) return;
    if (err?.code !== "owned" && !quiet) toast(err.message || String(err), "error");
    return refreshHistory();
  }
  applyHistory(result);
  if (!result.messages?.length && !quiet) toast(t("store.noMessages", { name }));
}

core.on("ready", (info) => {
  app.info = info;
  app.opening = null;
  if (app.panel && !info.panels?.some((p) => p.plugin === app.panel.plugin && p.id === app.panel.id)) app.panel = null;
  if (info.untrusted_plugins?.length) {
    toast(t("plugins.untrusted", { names: info.untrusted_plugins.join(", ") }), "error");
  }
  if (!info.ready) {
    app.error = info.error;
    loadSetup();
    return;
  }
  app.error = null;
  app.status = info.status || {};
  app.screen = "chat";
  restoreChoice();
  const asked = startedOn;
  startedOn = null;
  if (asked && asked === app.status.session) {
    // It started right on the conversation it was asked for: nothing more to open.
    if (linked === asked) linked = null;
    quietLink = false;
  } else if (!linked) {
    const last = lastConversation();
    if (last && last !== app.status.session) {
      linked = last;
      quietLink = true;
    }
  }
  if (linked) afterReady = openLinked();
  else if (isParked(app.status.session)) comeBack(app.status.session); // restarted on that one
  else refreshHistory();
  refreshSessions();
  focusComposer();
  // The effort picked last time (saved per browser/app), unless set on the command line.
  const effort = localStorage.getItem(EFFORT_KEY);
  if (effort && !app.status.effort) setEffort(effort, false);
});

core.on("status", (status) => {
  app.status = status;
  rememberChoice(status);
  app.busy = !!status.busy;
});

core.on("queued", ({ turn, text, mode, files }) => {
  app.queued.push({ turn, text, mode, files: files || [] });
});

core.on("turn_start", ({ turn, text, mode, files }) => {
  app.queued = app.queued.filter((q) => q.turn !== turn);
  app.busy = true;
  app.timeline.push({ key: nextKey(), kind: "user", text, mode, turn, files: files || [], at: Date.now() });
  app.timeline.push({ key: nextKey(), kind: "assistant", turn, mode, blocks: [], done: false });
});

core.on("delta", ({ turn, text }) => queueText(turn, "text", text));
core.on("reasoning", ({ turn, text }) => queueText(turn, "reasoning", text));

core.on("tool_start", ({ turn, call, name, arguments: args, label }) => {
  flushText();
  const item = turnItem(turn);
  if (!item) return;
  for (const b of item.blocks) if (b.type === "reasoning") b.open = false;
  item.blocks.push({ type: "tool", call, name, arguments: args, label, output: null, error: false, running: true });
});

core.on("tool_end", ({ turn, call, output, error }) => {
  const item = turnItem(turn);
  const block = item?.blocks.find((b) => b.type === "tool" && b.call === call);
  if (block) Object.assign(block, { output, error, running: false });
});

// An approval belongs to the tool call that's waiting on it (tool_start comes first); if
// there's none (e.g. an MCP server at start-up), it's shown on its own.
core.on("approval_request", ({ id, question, detail, expires_in, rule, spoken }) => {
  const expires = expires_in ? Date.now() + expires_in * 1000 : null;
  // spoken: the command read aloud when it may be answered by voice (quark/speech.py), else null.
  const approval = { type: "approval", id, question, detail, state: "pending", expires, note: null, rule: rule || null, spoken: spoken || null };
  const item = app.timeline.findLast((i) => i.kind === "assistant" && !i.done);
  const tool = item?.blocks.findLast((b) => b.type === "tool" && b.running);
  if (tool) tool.approval = approval;
  else if (item) item.blocks.push(approval);
  else app.timeline.push({ key: nextKey(), kind: "assistant", turn: null, blocks: [approval], done: false });
  if (isTauri) import("@tauri-apps/api/window").then(({ getCurrentWindow }) => getCurrentWindow().requestUserAttention?.(2)).catch(() => {});
});

core.on("approval_done", ({ id, approved, note, rule }) => {
  for (const item of app.timeline) {
    if (item.kind !== "assistant") continue;
    for (const b of item.blocks) {
      const approval = b.type === "approval" ? b : b.approval;
      if (approval?.id !== id) continue;
      approval.state = approved ? "approved" : "denied";
      approval.note = note || null;
      approval.savedRule = rule || null;
    }
  }
});

core.on("turn_end", ({ turn, text, error, cancelled, changed }) => {
  flushText();
  const item = turnItem(turn);
  if (!item) return;
  item.done = true;
  if (Array.isArray(changed)) item.changed = changed; // files the turn added or changed (Downloads)
  item.cancelled = !!cancelled;
  for (const b of item.blocks) if (b.type === "reasoning") b.open = false;
  if (error) {
    item.error = error;
  } else if (text) {
    // The final answer can come before a last tool call (Momentum runs its check after the
    // model's answer, then adds its report): show only what the text before that call lacks.
    const last = item.blocks.at(-1);
    const before = item.blocks.slice(0, last?.type === "text" ? -1 : undefined).findLast((b) => b.type === "text");
    const said = before?.text?.trimEnd();
    const rest = said && item.blocks.at(-1) !== before && text.startsWith(said) ? text.slice(said.length).trim() : text;
    if (last?.type === "text") last.text = rest || text;
    else if (rest) item.blocks.push({ type: "text", text: rest });
  }
  refreshSessions();
  notifyIfHidden(error ? t("store.hitError") : t("store.finished"), error || text || "");
});

core.on("notice", ({ text }) => system(text));

core.on("job_start", ({ job, kind }) => {
  app.busy = true;
  const label = kind === "compact" ? t("store.compacting") : t("store.investigating");
  app.timeline.push({ key: nextKey(), kind: "assistant", turn: job, blocks: [], done: false, job: kind, label });
});

core.on("job_end", ({ job, text, error, history }) => {
  if (history) app.timeline = historyToTimeline(history);
  const item = turnItem(job);
  if (item) {
    item.done = true;
    if (error) item.error = error;
    else item.blocks.push({ type: "text", text });
  } else {
    system(error || text, error ? "error" : "info");
  }
});

core.on("session_changed", ({ session }) => {
  if (session !== new URLSearchParams(location.search).get("session")) forgetLink();
  app.sessionsCurrent = session;
  refreshSessions();
});

// Another front end (Telegram, the TUI) wrote to this session: show its messages.
core.on("session_updated", async ({ notice } = {}) => {
  if (!app.busy) await refreshHistory();
  refreshSessions();
  if (notice) system(notice); // after the history, which would wipe it
});

core.on("abandoned_summary", () => refreshSessions());

// This page's core opened a conversation another page's core already has (at start, say): follow
// that one instead (see attachTo).
core.on("session_shared", ({ core: coreId, session }) => {
  // Not when this page is already opening another one on this core (the address's, the one it
  // had on screen, a tap in the list): it's about the conversation the core is leaving.
  if (!app.busy && !openingHere && !linked) attachTo(coreId, session);
});

// Back after a long time away: more happened than the server keeps. Read it all again.
core.on("resync", () => {
  refreshHistory();
  refreshSessions();
});

// The server lost this page's core (`quark web` restarted, or it stopped the core of a tab asleep
// in the background): start one again on the same conversation, without losing what's on screen.
core.revive = async () => {
  if (!app.workspace || app.screen !== "chat") throw new Error(t("store.noCore"));
  const session = app.sessionsCurrent || app.status.session;
  const ready = new Promise((resolve) => {
    const off = core.on("ready", (info) => {
      off();
      resolve(info);
    });
  });
  // It starts right on the same conversation: a new one nothing was written to yet too (it isn't
  // saved, so it's asked for as `fresh`), rather than on "default", which may be what another
  // screen has open, and whose `session_shared` would take this page there.
  if (session && app.timeline.length) linked = session; // if it was deleted meanwhile: opened, empty
  startedOn = session || null;
  await core.start(app.workspace, session ? { session, fresh: !app.timeline.length } : {});
  const info = await ready;
  if (!info.ready) throw new Error(info.error || t("store.notSetUp"));
  await afterReady;
};

core.on("exit", (info) => {
  if (app.screen === "welcome") return;
  app.busy = false;
  app.crash = info?.stderr || info?.message || t("store.coreStopped");
  app.screen = "crashed";
});

async function notifyIfHidden(title, body) {
  if (!document.hidden) return;
  try {
    if (Notification.permission === "default") await Notification.requestPermission();
    if (Notification.permission === "granted") new Notification(title, { body: body.slice(0, 160) });
  } catch {
    /* notifications are a nicety */
  }
}

// ---------------------------------------------------------------------------- several at once

// A core has one conversation open and can't change it in the middle of a reply. So, in a browser,
// opening another conversation then starts a second core for it, and the one that is answering goes
// to the background ("parked") with what was on screen. Coming back to it shows that again and
// replays what it said meanwhile: the reply goes on, and can be stopped or given a permission.
// When a parked one finishes, its core stops: the conversation is in its file, like any other.

// How many may answer at once: `quark web --max-answering` (3 by default). Each core holds a
// connection, and browsers allow 6 per site over HTTP/1.1 (all tabs together), so there it's at
// most 4; over HTTP/2 (`tailscale serve`'s https) there's no such limit.
function maxAnswering() {
  const wanted = Math.max(1, Number(webBoot?.maxAnswering) || 3);
  const protocol = globalThis.performance?.getEntriesByType?.("navigation")?.[0]?.nextHopProtocol || "";
  return /^(h2|h3)/.test(protocol) ? wanted : Math.min(wanted, 4);
}
const MAX_PARKED = maxAnswering() - 1;
const parked = []; // {name, link, view, error, notices}
const leftovers = new Map(); // name -> what a finished one has to say that isn't in its file

const isParked = (name) => parked.some((p) => p.name === name);

/** Whether it's answering in the background: it can be opened, but not renamed or deleted. */
export const answeringElsewhere = (name) => ["working", "waiting"].includes(app.others[name]?.state);

/** Whether another conversation can be opened now. */
export const canLeave = () => !app.opening && (manyCores || !app.busy);

function showView(view) {
  Object.assign(app, view);
  if (view.sessionsCurrent !== new URLSearchParams(location.search).get("session")) forgetLink();
  // A search on its way was asked to the other core.
  searchSeq++;
  searchAsked = -1;
  searchAgain = false;
}

/** Puts `link` on screen with `view`. The reply in progress, if any, goes on in the background. */
function swapTo(link, view) {
  flushText();
  if (app.busy) {
    const { timeline, queued, busy, status, info, sessionsCurrent: name } = app;
    const p = { name, view: { timeline, queued, busy, status, info, sessionsCurrent: name }, error: null, notices: [] };
    const item = timeline.findLast((i) => i.kind === "assistant" && !i.done);
    const waiting = item?.blocks.some((b) => (b.type === "approval" ? b : b.approval)?.state === "pending");
    p.link = core.show(link, (event, data) => heard(p, event, data));
    parked.push(p);
    app.others[name] = { state: waiting ? "waiting" : "working" };
  } else {
    core.show(link);
  }
  delete app.others[view.sessionsCurrent];
  showView(view);
}

/** Something happened in a parked conversation. */
function heard(p, event, data) {
  if (event === "approval_request") {
    app.others[p.name] = { state: "waiting" };
    toast(t("store.needsPermission", { name: p.name }));
    notifyIfHidden(t("store.needsPermissionTitle"), p.name);
  } else if (event === "approval_done") {
    app.others[p.name] = { state: "working" };
  } else if (event === "session_changed" && data.session !== p.name) {
    // Renamed from another front end.
    delete app.others[p.name];
    p.name = p.view.sessionsCurrent = data.session;
    app.others[p.name] = { state: "working" };
    refreshSessions();
  } else if (event === "turn_end" || event === "job_end") {
    p.error = data.error || null;
    p.text = data.text || "";
  } else if (event === "notice") {
    p.notices.push(data.text);
  } else if (event === "exit") {
    p.error = data.stderr || data.message || t("store.coreStopped");
    parkedEnded(p);
  } else if (event === "status" && !data.busy) {
    parkedEnded(p);
  }
}

function parkedEnded(p) {
  parked.splice(parked.indexOf(p), 1);
  core.drop(p.link);
  app.others[p.name] = { state: p.error ? "error" : "done" };
  leftovers.set(p.name, p);
  const title = p.error ? t("store.nameError", { name: p.name }) : t("store.nameFinished", { name: p.name });
  toast(title, p.error ? "error" : "info");
  notifyIfHidden(title, p.error || p.text || "");
  refreshSessions();
}

/** Shows a parked conversation again, where it is now. */
function comeBack(name) {
  const p = parked.find((p) => p.name === name);
  parked.splice(parked.indexOf(p), 1);
  swapTo(p.link, p.view);
  core.catchUp();
  refreshSessions();
}

/** Opens a conversation (`method`: open_session or new_session) while another one is answering. */
async function openBeside(method, name) {
  if (parked.length >= MAX_PARKED) {
    toast(t("store.tooMany", { n: MAX_PARKED + 1 }), "error");
    return false;
  }
  app.opening = name;
  let link = null;
  try {
    const { workspace } = app;
    const started = await core.startAnother(workspace);
    link = started.link;
    const ask = (what, params) => core.request(what, params, link);
    // The same models, effort and mode as here: in plan mode, the new one mustn't change files.
    const { choice, effort, mode } = app.status;
    if (choice) await ask("restore_choice", { choice }).catch(() => null);
    if (effort) await ask("set_effort", { effort }).catch(() => null);
    if (mode) await ask("set_mode", { mode });
    let result;
    try {
      result = await ask(method, { name });
    } catch (err) {
      if (err?.code !== "owned") throw err;
      core.drop(link);
      link = null;
      app.opening = null;
      // Awaited here: `finally` below would otherwise clear `app.opening` while attachTo is
      // still on its way, and it would give up without a word (the tap did nothing).
      return await attachTo(err.core, name);
    }
    const info = await ask("info");
    await core.settled();
    if (app.workspace !== workspace || app.opening !== name) throw null; // gone to another folder
    swapTo(link, {
      timeline: historyToTimeline(result.messages || []),
      queued: [], busy: false, status: info.status, info, sessionsCurrent: result.session,
    });
    core.forgetHeld();
    refreshSessions();
    return true;
  } catch (err) {
    if (link) core.drop(link);
    if (err) toast(err.message || String(err), "error");
    return false;
  } finally {
    if (app.opening === name) app.opening = null;
  }
}

/** Follows the core another page (another device) has `name` open in, instead of opening it
    here too: two cores on one conversation would overwrite each other's messages. Both pages
    then show the same conversation live, and what either sends goes to the same queue. */
async function attachTo(coreId, name) {
  if (!manyCores || app.opening) return false;
  app.opening = name;
  let link = null;
  // This page's own core isn't answering: its stream closes first, so following the other one
  // takes no extra connection (see `pause` in core.js). It's dropped once the other is on screen,
  // or listened to again if that fails.
  // Its answers on their way first: they come on that stream, and would be lost with it.
  if (!app.busy) await core.settled();
  const paused = !app.busy ? core.link : null;
  paused?.transport.pause?.();
  try {
    const { workspace } = app;
    const started = await core.attachAnother(coreId);
    link = started.link;
    const { busy } = started.attached;
    const ask = (what, params) => core.request(what, params, link);
    const info = await ask("info");
    const result = await ask("history");
    let messages = result.messages || [];
    if (busy) {
      // The task in progress is replayed from its start (catchUp below): leave it out here.
      const last = messages.findLastIndex((m) => m.role === "user");
      if (last >= 0) messages = messages.slice(0, last);
    }
    await core.settled();
    if (app.workspace !== workspace || app.opening !== name) throw null;
    swapTo(link, {
      timeline: historyToTimeline(messages),
      queued: [], busy: false, status: info.status, info, sessionsCurrent: result.session,
    });
    core.catchUp();
    refreshSessions();
    app.sharedWith = result.session;
    return true;
  } catch (err) {
    if (paused && core.link === paused) paused.transport.resume?.();
    if (link) core.drop(link);
    if (err) toast(err.message || String(err), "error");
    return false;
  } finally {
    if (app.opening === name) app.opening = null;
  }
}

/** Stops the ones in the background, asking first. False: the user would rather not. */
async function endParked(what) {
  if (parked.length) {
    const names = parked.map((p) => `“${p.name}”`).join(t("common.and"));
    if (!(await confirmAction(t("store.stillAnswering", { names, what }), t("common.continue")))) return false;
  }
  for (const p of parked.splice(0)) core.drop(p.link, true);
  app.others = {};
  leftovers.clear();
  return true;
}

/** What a conversation that finished in the background said and isn't in its file. */
function showLeftovers(name) {
  delete app.others[name];
  const p = leftovers.get(name);
  leftovers.delete(name);
  for (const notice of p?.notices ?? []) system(notice);
  if (p?.error) system(p.error, "error");
}

// ---------------------------------------------------------------------------- actions

export async function openWorkspace(path) {
  if (!path) return;
  if (path !== app.workspace && !(await endParked(t("store.openingFolder")))) return;
  app.opening = null;
  if (app.workspace && app.workspace !== path) forgetLink(); // its session belongs to the link's folder
  app.workspace = path;
  app.screen = "starting";
  app.timeline = [];
  app.queued = [];
  app.sessions = [];
  setSearch("");
  app.crash = null;
  rememberWorkspace(path);
  rememberFolder(path);
  document.title = `${baseName(path)} — Quark`;
  try {
    await core.start(path, startOptions(path));
  } catch (err) {
    app.crash = err.message || String(err);
    app.screen = "crashed";
  }
}

// The folder this browser (or the phone app) chose in quark web, when it isn't the one quark web
// serves: a page that starts afresh (a reload, Android remaking the app's screen) opens it again,
// instead of the served one, whose list doesn't have this folder's conversations.
const FOLDER_KEY = "quark.lastFolder";

function rememberFolder(path) {
  if (isTauri || !webBoot) return;
  if (path === webBoot.workspace) localStorage.removeItem(FOLDER_KEY);
  else localStorage.setItem(FOLDER_KEY, path);
}

export async function closeWorkspace() {
  if (!(await endParked(t("store.closingFolder")))) return;
  app.opening = null;
  setSearch(""); // first: a search still on its way fails when the core stops, and isn't an error
  await attempt(core.stop());
  app.workspace = null;
  app.screen = "welcome";
  document.title = "Quark";
}

export async function pickWorkspace() {
  if (isTauri) {
    const { open } = await import("@tauri-apps/plugin-dialog");
    const path = await open({ directory: true, multiple: false, title: t("store.openFolder") });
    if (path) await openWorkspace(path);
  } else {
    const path = prompt(t("store.folderPrompt"), app.workspace || webBoot?.workspace || "");
    if (path) await openWorkspace(path);
  }
}

export async function newWindow() {
  if (!isTauri) {
    const url = new URL(location.href);
    url.searchParams.delete("session");
    return window.open(url, "_blank");
  }
  const { invoke } = await import("@tauri-apps/api/core");
  await attempt(invoke("new_window"));
}

export async function loadSetup() {
  app.setup = await attempt(core.request("setup.get"));
  app.screen = "setup";
}

export async function saveSetup(values) {
  const choice = localStorage.getItem(CHOICE_KEY);
  localStorage.removeItem(CHOICE_KEY); // what's saved now is what should be used
  try {
    const info = await core.request("setup.save", values); // errors shown by the form
    app.info = info;
    return info;
  } catch (err) {
    if (choice) localStorage.setItem(CHOICE_KEY, choice);
    throw err;
  }
}

export async function refreshHistory() {
  const result = await attempt(core.request("history"));
  if (result) applyHistory(result);
}

// ------------------------------------------------------------------ background tasks
// Momentum on its own branch and working copy, run by `quark web` (quark/tasks.py). Only in a
// page `quark web` served: the desktop app has no such server.
export const tasks = $state({ list: [], available: false, background: false, detail: null, diff: null, busy: false, viewing: null, target: null });
let tasksTimer = 0;

export async function refreshTasks() {
  if (!webBoot) return;
  try {
    const data = await listTasks();
    tasks.list = data.tasks || [];
    tasks.available = !!data.available;
    tasks.target = data.target || null;
    if (tasks.detail) tasks.detail = tasks.list.find((x) => x.name === tasks.detail.name) || null;
  } catch {
    // quark web restarting: the next round tries again
  }
  clearTimeout(tasksTimer);
  // Often while one is working, so its state and the Merge button show up soon.
  const working = tasks.list.some((x) => x.status === "queued" || x.status === "running");
  tasksTimer = setTimeout(refreshTasks, working ? 4000 : 30000);
}

/** Starts `text` as a background task. True when it started. */
export async function startTask(text) {
  try {
    const { task, note } = await taskAction("start", { text });
    toast(t("tasks.started", { name: task }));
    if (note) toast(note, "error"); // replaces the line above: this one matters more
    tasks.background = false;
    await refreshTasks();
    return true;
  } catch (err) {
    toast(err.message || String(err), "error");
    return false;
  }
}

/** Follows a working task live (its permissions get answered there), or shows a finished one. */
export async function openTask(task) {
  if ((task.status === "running" || task.status === "queued") && !task.core) {
    await refreshTasks(); // its conversation may have just started
    task = tasks.list.find((x) => x.name === task.name) || task;
  }
  if (task.core && (await attachTo(task.core, task.session))) {
    tasks.detail = null;
    tasks.viewing = task.name; // this page now follows the task's own working copy
    app.sharedWith = null;
    return;
  }
  tasks.detail = task;
  tasks.diff = null;
  if (task.status === "done") {
    try {
      tasks.diff = await taskDiff(task.name);
    } catch (err) {
      tasks.diff = { diff: "", error: err.message };
    }
  }
}

/** Back from following a task to this folder's own conversations. */
export async function leaveTask() {
  if (!tasks.viewing) return;
  tasks.viewing = null;
  const { workspace } = app;
  app.workspace = null; // so openWorkspace starts this folder's core again
  await openWorkspace(workspace);
}

/** Where Merge puts a task's work, said before it happens: folder, branch, and how. */
export function mergeQuestion(name) {
  const task = tasks.list.find((x) => x.name === name);
  const target = tasks.target || {};
  return t(task?.uncommitted ? "tasks.mergeConfirmUncommitted" : "tasks.mergeConfirm", {
    name,
    n: task?.files?.length ?? 0,
    folder: target.folder || "?",
    branch: target.branch || t("tasks.noBranch"),
  });
}

export async function runTaskAction(name, action, text = "") {
  if ((action === "merge" || action === "discard") && tasks.viewing === name) await leaveTask();
  if (action === "discard" && !(await confirmAction(t("tasks.discardConfirm", { name }), t("tasks.discard")))) return;
  if (action === "merge" && !(await confirmAction(mergeQuestion(name), t("tasks.merge")))) return;
  tasks.busy = true;
  try {
    const result = await taskAction(action, { name, text });
    if (result.message) toast(result.message);
    if (action === "merge" || action === "discard") tasks.detail = null;
  } catch (err) {
    toast(err.message || String(err), "error");
  } finally {
    tasks.busy = false;
    await refreshTasks();
  }
}

export async function refreshSessions(searchToo = true) {
  const { link } = core;
  const result = await core.request("sessions").catch(() => null);
  if (result && link === core.link) {
    app.sessions = result.nodes;
    app.sessionsCurrent = result.current;
    if (searchToo && app.search.query.trim()) runSearch(); // what matches may have changed
  }
}

// Conversations started or renamed on another screen (the phone, another tab, Telegram) show up
// in the list here too: looked at again when the page comes back on screen, when the phone's
// list is opened, and every little while while it's on screen. Its own core's events aren't
// enough: nothing tells this page about another core's new conversation.
const LIST_EVERY = 15_000;
function listStale() {
  return app.screen === "chat" && !!app.workspace && !app.opening && document.visibilityState === "visible";
}
if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", () => listStale() && refreshSessions());
  setInterval(() => listStale() && refreshSessions(false), LIST_EVERY);
  $effect.root(() => {
    $effect(() => {
      if (app.narrow && app.drawer) untrack(() => listStale() && refreshSessions());
    });
  });
}

// Only the answer to the latest search counts: typing again makes the ones on their way stale
// (and the core drops them when the new one arrives).
let searchSeq = 0;
let searchTimer = 0;
let searchAsked = -1; // the seq whose answer is on its way
let searchAgain = false;

export function setSearch(query) {
  app.search.query = query;
  searchSeq++;
  clearTimeout(searchTimer);
  if (query.trim()) searchTimer = setTimeout(runSearch, 200);
  else app.search.results = null;
}

async function runSearch() {
  const seq = searchSeq;
  if (searchAsked === seq) {
    searchAgain = true; // asking now would restart it, and it might never finish
    return;
  }
  searchAsked = seq;
  searchAgain = false;
  const result = await core.request("search", { query: app.search.query }).catch((err) => {
    if (seq === searchSeq) toast(err.message || String(err), "error");
  });
  if (seq !== searchSeq) return;
  searchAsked = -1;
  // "superseded": the core dropped it for a newer one; that answer isn't "no matches".
  if (result?.superseded) searchAgain = true;
  else app.search.results = result?.results ?? [];
  if (searchAgain) runSearch();
}

export async function send(text, images = [], files = []) {
  text = text.trim();
  if (!text && !images.length && !files.length) return false;
  // The page may still be moving to another screen's core for this conversation (as it
  // starts): sent now, the message would go to the core it is leaving, and its answer would
  // never be seen. It waits for the move; if that takes too long the text goes back to the box.
  if (app.opening && !(await openingDone())) {
    toast(NO_ANSWER, "error");
    return false;
  }
  if (text.startsWith("/") && !images.length && !files.length) return runSlash(text);
  app.sent++;
  const result = await attempt(
    core.request("send", {
      text,
      mode: app.status.mode,
      images: images.map(({ name, media_type, data }) => ({ name, media_type, data })),
      files: files.map(({ name, media_type, data }) => ({ name, media_type, data })),
    }),
  );
  return !!result;
}

export async function cancel() {
  const result = await attempt(core.request("cancel"));
  if (result?.dropped) app.queued = [];
}

// always: allow this kind of request (every shell command, one MCP tool...) for the rest of this
// conversation, until Quark restarts.
// `note` with a refusal: what to do instead, which the model gets with it.
export async function approve(id, approved, always = false, note = null, rule = null) {
  // In the Android app, allowing may need the phone's fingerprint first (lib/android.js).
  if (approved && !(await confirmOnPhone())) return null;
  const params = { id, approved, always };
  if (note) params.note = note;
  if (rule) params.rule = rule;
  return await attempt(core.request("approve", params));
}

// Permission rules for this project (quark/permissions.py): Settings > Permission rules.
export async function listPermissions() {
  return await core.request("permissions");
}

export async function addPermission(kind, rule, everywhere = false) {
  return await core.request("permissions.add", { kind, rule, everywhere });
}

export async function removePermission(rule) {
  return await core.request("permissions.remove", { rule });
}

export async function trustPermissions(accept) {
  return await core.request("permissions.trust", { accept });
}

export async function setMode(mode) {
  const status = await attempt(core.request("set_mode", { mode }));
  if (status) app.status = status;
}

export async function setEffort(effort, remember = true) {
  const result = await attempt(core.request("set_effort", { effort }));
  if (!result) return;
  app.status = result.status;
  if (remember) {
    if (effort) localStorage.setItem(EFFORT_KEY, effort);
    else localStorage.removeItem(EFFORT_KEY);
  }
}

export function cycleEffort() {
  const index = EFFORT_LEVELS.indexOf(app.status.effort ?? null);
  return setEffort(EFFORT_LEVELS[(index + 1) % EFFORT_LEVELS.length]);
}

// The modes in switching order, as the core names them (Momentum's name lives in momentum.py).
// Older cores don't send them: Build and Plan.
const DEFAULT_MODES = [{ id: "build", name: "Build" }, { id: "plan", name: "Plan" }];
export const MODE_HINTS = {
  build: () => t("mode.buildHint"),
  plan: () => t("mode.planHint"),
};
export const modeList = () => app.info?.modes ?? DEFAULT_MODES;
export const modeName = (id) => {
  const name = modeList().find((m) => m.id === id)?.name ?? id;
  const key = id === "build" || id === "plan" ? `mode.${id}` : isMomentum(id) ? "mode.momentum" : null;
  return key ? t(key, { name }) : name;
};
// The third mode works on its own until the task is done and its check passes.
export const isMomentum = (id) => !!id && id !== "build" && id !== "plan";
export const modeIcon = (id) => (id === "plan" ? "eye" : isMomentum(id) ? "momentum" : "edit");
export const modeHint = (id) =>
  MODE_HINTS[id]?.() ?? t("mode.momentumHint", { name: modeName(id) });

export function toggleMode() {
  const modes = modeList();
  const index = modes.findIndex((m) => m.id === app.status.mode);
  return setMode(modes[(index + 1) % modes.length].id);
}

export const listProfiles = () => core.request("profiles");

export const listModels = (profile) => core.request("models", { profile });

/** Every turn goes to this profile, or to the duo (null). */
export async function setProvider(name) {
  const result = await attempt(
    name ? core.request("profile.use", { name }) : core.request("builtin", { name: "duo", argument: "on" })
  );
  if (!result) return false;
  if (result.text?.startsWith("Error")) {
    toast(result.text, "error");
    return false;
  }
  return true;
}

export async function openProfiles() {
  app.providerPicker = false;
  app.setupPage = "models";
  await loadSetup();
}

export async function setModel(model, profile = null) {
  const result = await attempt(core.request("set_model", { model, profile }));
  if (result) {
    app.status = result.status;
    system(result.message);
  }
}

/** Waits (a few seconds at most) for the conversation being opened to be on screen: a tap in the
    list meanwhile (often the page is still following another screen's core as it starts) waits
    for it instead of doing nothing. */
async function openingDone() {
  const until = Date.now() + 8000;
  while (app.opening && Date.now() < until) await new Promise((resolve) => setTimeout(resolve, 100));
  return !app.opening;
}

export async function openSession(name) {
  if (name === app.sessionsCurrent) return;
  if (app.opening && !(await openingDone())) return;
  if (name === app.sessionsCurrent) return;
  await core.settled();
  if (isParked(name)) comeBack(name);
  else if (app.busy && manyCores) {
    if (!(await openBeside("open_session", name))) return;
  } else {
    let result = null;
    try {
      result = await core.request("open_session", { name });
    } catch (err) {
      if (err?.code === "owned") {
        if (!(await attachTo(err.core, name))) return;
      } else if (err?.code === "shared") {
        if (!(await openBeside("open_session", name))) return; // this one stays on the other screen
      } else {
        toast(err.message || String(err), "error");
        return;
      }
    }
    if (result) applyHistory(result);
  }
  showLeftovers(name);
}

export async function newSession(name = null) {
  if (app.opening) return false;
  if (!name) name = uniqueName(`chat-${new Date().toISOString().slice(0, 16).replace(/[-:T]/g, "")}`);
  if (app.busy && manyCores) {
    if (!(await openBeside("new_session", name))) return false;
  } else {
    let result = null;
    try {
      result = await core.request("new_session", { name });
    } catch (err) {
      if (err?.code !== "shared") {
        toast(err.message || String(err), "error");
        return false;
      }
      if (!(await openBeside("new_session", name))) return false; // this one stays on the other screen
    }
    if (result) applyHistory(result);
  }
  focusComposer();
  return true;
}

function uniqueName(base) {
  const taken = new Set([app.sessionsCurrent, ...Object.keys(app.others), ...app.sessions.map((s) => s.name)]);
  if (!taken.has(base)) return base;
  let n = 2;
  while (taken.has(`${base}-${n}`)) n++;
  return `${base}-${n}`;
}

export async function deleteSession(name) {
  if (name === app.sessionsCurrent) {
    // The core doesn't delete the session it has open: move to the latest other one, or a new chat.
    const next = app.sessions
      .filter((s) => s.name !== name && s.mark !== "archived")
      .sort((a, b) => b.mtime - a.mtime)[0];
    await (next ? openSession(next.name) : newSession());
    if (app.sessionsCurrent === name) return; // couldn't switch; the error is already on screen
  }
  const result = await attempt(core.request("delete_session", { name }));
  if (!result) return;
  app.sessions = result.nodes;
  delete app.others[name];
  leftovers.delete(name);
}

/** mark: "pinned", "archived" or null for neither. */
export async function markSession(name, mark) {
  const result = await attempt(core.request("mark_session", { name, mark }));
  if (result) app.sessions = result.nodes;
}

export async function renameSession(name, newName) {
  newName = (newName || "").trim();
  if (!newName || newName === name) return true;
  const result = await attempt(core.request("rename_session", { name, new_name: newName }));
  if (!result) return false;
  app.sessions = result.nodes;
  app.sessionsCurrent = result.current;
  delete app.others[name];
  leftovers.delete(name);
  return true;
}

export async function fork(argument = "") {
  const result = await attempt(core.request("fork", { argument }));
  if (result) {
    applyHistory(result);
    toast(t("store.forked", { name: result.session }));
  }
}

export async function clone(argument = "") {
  const result = await attempt(core.request("clone", { argument }));
  if (result) {
    applyHistory(result);
    toast(t("store.cloned", { name: result.session }));
  }
}

export async function rewind(back, keepFiles = false) {
  const result = await attempt(core.request("rewind", { back, keep_files: keepFiles }));
  if (result) {
    applyHistory(result);
    const text = result.abandoned ? t("store.rewoundKept", { n: back, name: result.abandoned }) : t("store.rewound", { n: back });
    system(result.files ? `${text} ${result.files}` : text);
  }
}

// Undoes the last turn: its messages and (unless keepFiles) the file changes it made.
export async function undo(keepFiles = false) {
  const result = await attempt(core.request("undo", { keep_files: keepFiles }));
  if (result) {
    applyHistory(result);
    const text = result.abandoned ? t("store.undoneKept", { name: result.abandoned }) : t("store.undone");
    system(result.files ? `${text} ${result.files}` : text);
  }
}

// `ordinal` counts user messages from the end (1 = the last one).
export async function editFrom(ordinal) {
  const result = await attempt(core.request("edit_from", { ordinal }));
  if (result) {
    applyHistory(result);
    if (result.files) toast(result.files);
    app.composer.text = result.text;
    focusComposer();
  }
}

export async function forkFrom(ordinal) {
  const result = await attempt(core.request("fork_from", { ordinal }));
  if (result) {
    applyHistory(result);
    app.composer.text = result.text;
    toast(t("store.newBranch", { name: result.session }));
    focusComposer();
  }
}

export async function compact(focus = "") {
  await attempt(core.request("compact", { focus }));
}

export async function initGuide(focus = "") {
  await attempt(core.request("init", { focus }));
}

export async function mentions(fragment, refresh = false) {
  const result = await core.request("mentions", { fragment, refresh }).catch(() => null);
  return result?.matches ?? [];
}

export const BUILTIN_COMMANDS = [
  { name: "new", get description() { return t("cmd.new"); }, hint: "[name]" },
  { name: "fork", get description() { return t("cmd.fork"); }, hint: "[name] [messages-back]" },
  { name: "clone", get description() { return t("cmd.clone"); }, hint: "[name]" },
  { name: "rewind", get description() { return t("cmd.rewind"); }, hint: "N [--keep-files]" },
  { name: "undo", get description() { return t("cmd.undo"); }, hint: "[--keep-files]" },
  { name: "compact", get description() { return t("cmd.compact"); }, hint: "[focus]" },
  { name: "diff", get description() { return t("cmd.diff"); } },
  { name: "share", get description() { return t("cmd.share"); }, hint: "[only]" },
  { name: "export", get description() { return t("cmd.export"); }, hint: "[html|md|json]" },
  { name: "mcp", get description() { return t("cmd.mcp"); } },
  { name: "model", get description() { return t("cmd.model"); } },
  { name: "plan", get description() { return t("cmd.plan"); } },
  { name: "build", get description() { return t("cmd.build"); } },
  { name: "init", get description() { return t("cmd.init"); }, hint: "[focus]" },
  { name: "read-dir", get description() { return t("cmd.read-dir"); }, hint: "[add|remove PATH]" },
  { name: "rename", get description() { return t("cmd.rename"); }, hint: "NEW-NAME" },
  { name: "context", get description() { return t("cmd.context"); }, hint: "[TOKENS | compact TOKENS]" },
  { name: "memory", get description() { return t("cmd.memory"); }, hint: "[add [--user] TEXT | forget P1 | move P1 | clear project|user]" },
  { name: "hooks", get description() { return t("cmd.hooks"); }, hint: "[trust | untrust]" },
  { name: "provider", get description() { return t("cmd.provider"); }, hint: "[PROFILE | add | test | remove]" },
  { name: "profiles", get description() { return t("cmd.profiles"); } },
  { name: "duo", get description() { return t("cmd.duo"); }, hint: "[on|off|worker P|expert P|review on|off]" },
  { name: "expert", get description() { return t("cmd.expert"); }, hint: "MESSAGE" },
  { name: "worker", get description() { return t("cmd.worker"); }, hint: "MESSAGE" },
  { name: "equipo", get description() { return t("cmd.equipo"); }, hint: "[TASK | init]" },
];

// Hands a file to the person: the phone's share sheet inside the Android app or in a phone's
// browser that can share files, a "Save as" in the desktop app, else a download. Returns how it
// went: "shared", "saved", "downloaded", or null when the person called it off.
async function deliverFile(filename, mime, content) {
  if (android) {
    tellAndroid("share-file", { name: filename, mime, text: content });
    return "shared";
  }
  if (app.touch && typeof navigator !== "undefined" && navigator.canShare) {
    const file = new File([content], filename, { type: mime });
    if (navigator.canShare({ files: [file] })) {
      try {
        await navigator.share({ files: [file], title: filename });
        return "shared";
      } catch (err) {
        if (err?.name === "AbortError") return null; // closed the share sheet
        // not allowed here (no recent tap, say): a download still works
      }
    }
  }
  const url = URL.createObjectURL(new Blob([content], { type: mime }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return "downloaded";
}

// "/share only" (solo, només) and --no-tools: what each side said, without the tools.
const ONLY_WORDS = ["only", "solo", "només", "nomes", "--no-tools", "--sin-herramientas", "--sense-eines"];
const EXTENSIONS = { html: ["html", "htm"], md: ["md"], json: ["json"] };

// /export [html|md|json] and /share (html): a conversation, the open one unless `name` says
// another, as a file. html and md come with keys, tokens and private addresses hidden, in the
// interface's language; with tools false, only what each side said goes in.
export async function exportChat(format, name = null, { tools = true } = {}) {
  if (!["html", "md", "json"].includes(format)) {
    toast(t("store.usageExport"), "error");
    return false;
  }
  const params = { format, lang: i18n.lang, tools };
  if (name) params.name = name;
  let how;
  let result;
  if (isTauri) {
    // The desktop app's webview doesn't download: ask where, and the core (on this same
    // computer) writes the file there.
    const { save } = await import("@tauri-apps/plugin-dialog");
    const suggested = `${name || app.sessionsCurrent || "quark"}.${format}`;
    const path = await save({ defaultPath: suggested, filters: [{ name: format.toUpperCase(), extensions: EXTENSIONS[format] }] }).catch(() => null);
    if (!path) return false;
    result = await attempt(core.request("export", { ...params, path }));
    if (!result) return false;
    how = "saved";
  } else {
    result = await attempt(core.request("export", params));
    if (!result) return false;
    how = await deliverFile(result.filename, result.mime, result.content);
    if (!how) return false;
  }
  const what = t(`store.${how}`, { name: result.path || result.filename });
  if (name && name !== app.sessionsCurrent) toast(`${what} ${serverText(result.note || "")}`.trim());
  else system(`${what} ${result.note || ""}`.trim());
  return true;
}

async function builtin(name, argument) {
  const result = await attempt(core.request("builtin", { name, argument }));
  if (!result) return false;
  app.status = result.status;
  system(result.text, result.text.startsWith("Error") ? "error" : "info");
  if (name === "rename") refreshSessions();
  return true;
}

export async function runSlash(text) {
  const [head, ...rest] = text.slice(1).split(" ");
  const command = head.toLowerCase();
  const argument = rest.join(" ").trim();
  switch (command) {
    case "new":
      return newSession(argument.split(/\s+/)[0] || null);
    case "profiles":
      await openProfiles();
      return true;
    case "equipo":
    case "team":
      if (argument && !["init", "roles"].includes(argument.toLowerCase())) {
        return !!(await attempt(core.request("send", { text: `/equipo ${argument}`, mode: app.status.mode })));
      }
      return builtin(command, argument);
    case "rename":
    case "context":
    case "memory":
    case "hooks":
    case "provider":
    case "duo":
    case "diff":
    case "mcp":
      return builtin(command, argument);
    case "export":
    case "share": {
      const words = argument.split(/\s+/).filter(Boolean);
      const only = words.filter((w) => ONLY_WORDS.includes(w.toLowerCase()));
      const rest = words.filter((w) => !only.includes(w));
      return exportChat(rest[0] || (command === "share" ? "html" : "md"), null, { tools: !only.length });
    }
    case "expert":
    case "worker":
      if (!argument) {
        toast(t("store.usageMessage", { command }), "error");
        return false;
      }
      return !!(await attempt(core.request("send", { text: `/${command} ${argument}`, mode: app.status.mode })));
    case "fork":
      await fork(argument);
      return true;
    case "clone":
      await clone(argument);
      return true;
    case "rewind": {
      const words = argument.split(/\s+/).filter(Boolean);
      const keepFiles = words.includes("--keep-files");
      const back = parseInt(words.find((w) => w !== "--keep-files") ?? "", 10);
      if (!(back > 0)) {
        toast(t("store.usageRewind"), "error");
        return false;
      }
      await rewind(back, keepFiles);
      return true;
    }
    case "undo":
      await undo(argument.split(/\s+/).includes("--keep-files"));
      return true;
    case "compact":
      await compact(argument);
      return true;
    case "init":
      await initGuide(argument);
      return true;
    case "model":
      if (argument && !app.status.duo) await setModel(argument);
      else {
        app.modelQuery = argument; // with the duo on, pick which of the two it's for
        app.modelPicker = true;
      }
      return true;
    case "plan":
    case "build":
      await setMode(command);
      return true;
    case "tree":
      app.sidebar = app.drawer = true;
      return true;
    case "read-dir": {
      const result = await attempt(core.request("read_dir", { argument }));
      if (result) system(result.text);
      return true;
    }
    default: {
      const custom = app.info?.commands?.find((c) => c.name.toLowerCase() === command);
      if (custom) return !!(await attempt(core.request("command", { name: custom.name, argument })));
      toast(t("store.unknownCommand", { command }), "error");
      return false;
    }
  }
}

export function baseName(path) {
  return (path || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop() || path;
}

// Folder names that say nothing about the project: "este proyecto" reads better than them.
const PLAIN_FOLDERS = /^(ws|proj|project|projects|src|code|app|work|workspace|repo|tmp|temp|home|test|dev|[a-z]?)$/i;

// Words in model ids that are names, written as their makers write them.
const MODEL_WORDS = {
  glm: "GLM", gpt: "GPT", qwen: "Qwen", llama: "Llama", claude: "Claude", gemini: "Gemini", gemma: "Gemma",
  mistral: "Mistral", mixtral: "Mixtral", deepseek: "DeepSeek", kimi: "Kimi", grok: "Grok", phi: "Phi",
  codestral: "Codestral", devstral: "Devstral", coder: "Coder", oss: "OSS", vl: "VL", moe: "MoE",
};

/** "glm-5.3-flash:cloud" -> "GLM 5.3 Flash · cloud": the id is for machines, the chip for people.
 * The id stays in the chip's title. */
const PROVIDER_NAMES = {
  anthropic: "Anthropic", openai: "OpenAI", ollama: "Ollama", gemini: "Gemini", openrouter: "OpenRouter",
  mistral: "Mistral", groq: "Groq", xai: "xAI", deepseek: "DeepSeek", fireworks: "Fireworks",
  together: "Together", cerebras: "Cerebras", huggingface: "Hugging Face", moonshot: "Moonshot", chatgpt: "ChatGPT",
  azure: "Azure", bedrock: "Bedrock", vertex: "Vertex", cloudflare: "Cloudflare",
};

/** A provider's id as people write it: "openrouter" -> "OpenRouter", "custom" -> "Servidor local". */
export function providerName(id) {
  if (!id) return "";
  if (id === "custom") return t("setup.custom");
  return PROVIDER_NAMES[id] || id[0].toUpperCase() + id.slice(1);
}

/** Who really serves the model when an address stands in for the provider ("openai" pointed at
 *  Ollama is Ollama): the name people know, "this computer" for a server of its own, else the host. */
export function serverName(url, short = false) {
  try {
    const u = new URL(url);
    if (u.port === "11434" || u.hostname.includes("ollama")) return "Ollama";
    if (/^(localhost|127\.|\[::1\]$|0\.0\.0\.0$)/.test(u.hostname)) return short ? t("setup.thisComputer") : t("setup.localServer");
    return u.hostname.replace(/^(www|api)\./, "");
  } catch {
    return url;
  }
}

/** A provider as people see it: by the address it really talks to when it has one of its own. */
export function providerShown(id, baseUrl) {
  return baseUrl && !["ollama", "azure"].includes(id) ? serverName(baseUrl, true) : providerName(id);
}

/** A profile's name as a label: "ollama" -> "Ollama", "strata" -> "Strata" (the name itself is kept). */
export function profileLabel(name) {
  return name ? name[0].toUpperCase() + name.slice(1) : "";
}

export function modelName(id) {
  if (!id) return "";
  let [base, tag] = String(id).split(":");
  base = base.split("/").pop(); // "anthropic/claude-…" on OpenRouter
  const words = base.split(/[-_]+/).filter(Boolean).map((w) => {
    const lower = w.toLowerCase();
    if (MODEL_WORDS[lower]) return MODEL_WORDS[lower];
    if (/^\d+(\.\d+)?[bkm]$/i.test(w)) return w.toUpperCase(); // 7b -> 7B
    if (/^\d/.test(w)) return w; // versions and dates as they are
    return w[0].toUpperCase() + w.slice(1);
  });
  const where = tag && tag !== "latest" ? (tag === "cloud" ? t("model.cloud") : tag) : "";
  // "claude-sonnet-5-5" -> "Claude Sonnet 5.5": short numbers in a row are one version.
  const name = words.join(" ").replace(/(?<=(?:^|\s)\d{1,2}) (?=\d{1,2}(?:\s|$))/g, ".");
  return name + (where ? ` · ${where}` : "");
}

/** The project's name for a sentence: "mi-web" -> "mi web", "proj" -> "este proyecto". */
export function projectName(path) {
  const name = baseName(path) || "";
  if (PLAIN_FOLDERS.test(name) || /^[\d._-]+$/.test(name)) return t("chat.thisProject");
  return name.replace(/[-_]+/g, " ").trim();
}

/** Where this window is: the computer's name (only in `quark web`) and the project's folder. */
export function whereLabel() {
  return [webBoot?.computer, baseName(app.workspace)].filter(Boolean).join(" · ");
}

const DRAFT_KEY = "quark.draft";

/** Pull down to reload (quark web on a phone): comes back to this folder and session, with the
    message being written. False, saying why, if it would lose something. */
export function reloadPage() {
  // A reply in progress goes on in the server (quark/webui.py keeps a working core) and the page,
  // reloaded on the same conversation, follows it again. Not in the desktop app: there the
  // window's core goes with it.
  if (app.opening || (isTauri && (app.busy || parked.length))) {
    toast(t("store.waitReload"));
    return false;
  }
  if (app.composer.images.length || app.composer.files.length) {
    toast(t("store.attachmentsReload"));
    return false;
  }
  const url = new URL(location.href);
  if (app.workspace && app.workspace !== webBoot?.workspace) url.searchParams.set("workspace", app.workspace);
  else url.searchParams.delete("workspace");
  if (app.timeline.length && app.sessionsCurrent) url.searchParams.set("session", app.sessionsCurrent);
  history.replaceState(history.state, "", url);
  if (app.composer.text) sessionStorage.setItem(DRAFT_KEY, app.composer.text);
  location.reload();
  return true;
}

export async function startCore() {
  const draft = isTauri ? null : sessionStorage.getItem(DRAFT_KEY);
  if (draft) {
    sessionStorage.removeItem(DRAFT_KEY);
    app.composer.text = draft;
  }
  await core.connect();
  if (isTauri) {
    const { invoke } = await import("@tauri-apps/api/core");
    const initial = await invoke("initial_workspace").catch(() => null);
    if (initial) return openWorkspace(initial);
  } else {
    const given = new URLSearchParams(location.search).get("workspace");
    const chosen = !given && webBoot ? localStorage.getItem(FOLDER_KEY) : null;
    const ws = given || chosen || webBoot?.workspace;
    if (!ws) return;
    await openWorkspace(ws);
    if (chosen && app.screen === "crashed" && webBoot?.workspace) {
      // That folder is gone (or no longer allowed): the one quark web serves, then.
      localStorage.removeItem(FOLDER_KEY);
      app.workspace = null;
      return openWorkspace(webBoot.workspace);
    }
  }
}
