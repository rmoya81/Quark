// The interface's words in English, Spanish and Catalan. Each language is one JSON file in
// src/i18n/: "key": "text", where {name} is filled in from t()'s second argument. A key whose
// text depends on a number has one entry per plural form: "key_one", "key_other" (and t() is
// given {n}). A text missing in a language falls back to English, so a new screen never breaks
// before it's translated. tests/test_i18n.py checks that the three files have the same keys and
// the same {placeholders}, and that components don't show English text without t().
//
// The language follows the system (the phone, the browser or the desktop) unless one is chosen
// in Settings; the choice is kept in this browser (localStorage "quark.lang").

import en from "../i18n/en.json";
import es from "../i18n/es.json";
import ca from "../i18n/ca.json";
import SERVER from "../i18n/server.json";

const DICTS = { en, es, ca };
// Each in its own name. There is no "system" entry: the one in use starts as the system's,
// and picking the system's own language again means "follow the system" (see setLanguage).
export const LANGUAGES = [
  ["es", "Español"],
  ["ca", "Català"],
  ["en", "English"],
];
const KEY = "quark.lang";

function systemLanguage() {
  const wanted = (typeof navigator !== "undefined" && (navigator.languages?.length ? navigator.languages : [navigator.language])) || [];
  for (const tag of wanted) {
    const base = String(tag || "").toLowerCase().split("-")[0];
    if (DICTS[base]) return base;
  }
  return "en";
}

function stored() {
  try {
    const value = localStorage.getItem(KEY);
    return value && DICTS[value] ? value : "auto";
  } catch {
    return "auto";
  }
}

export const i18n = $state({ choice: stored(), lang: "en" });
i18n.lang = i18n.choice === "auto" ? systemLanguage() : i18n.choice;
if (typeof document !== "undefined") document.documentElement.lang = i18n.lang;

/** "auto", or the system's own language, follows the system (again). */
export function setLanguage(choice) {
  i18n.choice = DICTS[choice] && choice !== systemLanguage() ? choice : "auto";
  try {
    localStorage.setItem(KEY, i18n.choice);
  } catch {
    // private mode: the choice lasts until the page reloads
  }
  i18n.lang = i18n.choice === "auto" ? systemLanguage() : i18n.choice;
  document.documentElement.lang = i18n.lang;
}

const plurals = {};
function pluralForm(lang, n) {
  plurals[lang] ||= new Intl.PluralRules(lang);
  return plurals[lang].select(n);
}

function lookup(lang, key, params) {
  const dict = DICTS[lang];
  if (params && typeof params.n === "number") {
    const form = dict[`${key}_${pluralForm(lang, params.n)}`] ?? dict[`${key}_other`];
    if (form != null) return form;
  }
  return dict[key];
}

/** The text of `key` in the interface's language, with {placeholders} filled from `params`. */
export function t(key, params) {
  let text = lookup(i18n.lang, key, params) ?? lookup("en", key, params);
  if (text == null) {
    if (import.meta.env?.DEV) console.warn(`i18n: no text for "${key}"`);
    return key;
  }
  if (params) text = text.replace(/\{(\w+)\}/g, (all, name) => (params[name] != null ? String(params[name]) : all));
  return text;
}

/** A number the way the interface's language writes it (1.234 / 1,234). */
export function num(n, options) {
  return new Intl.NumberFormat(i18n.lang, options).format(n);
}

/** A tool's name for people ("Run a command" for run_shell); unknown tools (MCP) keep theirs. */
export function toolName(name) {
  const key = `toolname.${name}`;
  return en[key] != null ? t(key) : name;
}

// The line Momentum adds under its final answer (quark/momentum.py report()):
// "— Momentum: 2/3 requirements proven · check `pytest` passed · 4 steps, 1m 05s · stopped: …".
// (Lines saved by earlier versions say "criteria met".)
const MOMENTUM_LINE = /(^|\n)— ([^:\n]+): ([^\n]*)$/;
const STOP_REASONS = {
  "no file was changed": "momentum.stop.noChange",
  "the check still fails": "momentum.stop.checkFails",
  "the time limit": "momentum.stop.time",
  "no progress after a change of approach": "momentum.stop.noProgress",
};

function momentumPart(part) {
  let m;
  if ((m = /^(\d+)\/(\d+) criteria met$/.exec(part))) return t("momentum.criteria", { done: m[1], n: Number(m[2]) });
  if ((m = /^(\d+)\/(\d+) requirements proven$/.exec(part))) return t("momentum.proven", { done: m[1], n: Number(m[2]) });
  if ((m = /^check (`[^`]*`) (passed|failed|not run)$/.exec(part)))
    return t(`momentum.check.${m[2].replace(" ", "")}`, { check: m[1] });
  if (part === "blocked") return t("momentum.blocked");
  if ((m = /^(\d+) steps?, (?:(\d+)m )?(\d+)s$/.exec(part))) {
    const time = m[2] ? t("momentum.minutes", { m: m[2], s: m[3] }) : t("momentum.seconds", { s: m[3] });
    return t("momentum.steps", { n: Number(m[1]), time });
  }
  if ((m = /^stopped: (.*)$/.exec(part))) {
    const open = /^criteria (.+) still open$/.exec(m[1])?.[1];
    const unproven = /^requirements (.+) without proof$/.exec(m[1])?.[1];
    const key = STOP_REASONS[m[1]] || (open ? "momentum.stop.open" : unproven ? "momentum.stop.unproven" : null);
    // "the step limit (120)", "48 steps without progress": the rows of server.json.
    return t("momentum.stopped", { reason: key ? t(key, { criteria: open ?? unproven }) : serverText(m[1], { lines: false }) });
  }
  return part;
}

/** Text of an answer with Momentum's closing line in the interface's language. */
// The lines Quark itself writes when it ends a turn before the model finished ("Stopped at the
// step limit (120) before the work was finished.", "[stopped by the user]"): only these, so
// the model's own text around them stays as it was written. Their rows are in server.json.
const STOP_LINE = /^(?:Stopped[ :].*|Reached the maximum number of tool iterations.*|\[stopped by the user\])$/;

function stopLines(text) {
  if (!/Stopped|Reached the maximum|\[stopped by/.test(text)) return text;
  return text
    .split("\n")
    .map((line) => (STOP_LINE.test(line) ? serverText(line, { lines: false }) : line))
    .join("\n");
}

export function localizeMomentum(text) {
  if (i18n.lang === "en" || !text) return text;
  text = stopLines(text);
  if (!text.includes("— ")) return text;
  return text.replace(MOMENTUM_LINE, (all, start, name, rest) =>
    `${start}— ${name}: ${rest.split(" · ").map(momentumPart).join(" · ")}`);
}

// The questions of the core's permission requests (approval_question in quark/tools and
// friends), which arrive in English.
const QUESTIONS = {
  "Run shell command?": "question.shell",
  "Change this file?": "question.edit",
  "Spawn a side agent?": "question.spawn",
  "Call MCP tool?": "question.mcp",
  "Load skill?": "question.skill",
  "Load plugins?": "question.plugins",
  "A hook asks before running": "question.hook",
  "Install this language server for your user?": "question.lsp",
};

/** A permission question in the interface's language. */
export function question(text) {
  if (!text) return text;
  if (QUESTIONS[text]) return t(QUESTIONS[text]);
  const path = /^Let this command write to (.+)\?$/.exec(text);
  return path ? t("question.writePath", { path: path[1] }) : text;
}

// Texts that Quark itself writes in English (errors, notices, command results): the same
// for the terminal and Telegram, translated here for the screen. server.json holds
// [English, Spanish, Catalan] with {1}, {2}... for the parts that change.
const SERVER_COLUMN = { es: 1, ca: 2 };
let serverTemplates = null;

function compileServer() {
  serverTemplates = SERVER.map((row) => {
    const names = [];
    const pattern = row[0]
      .split(/(\{\d+\})/)
      .map((part) => {
        const slot = /^\{(\d+)\}$/.exec(part);
        if (slot) {
          names.push(slot[1]);
          return "([\\s\\S]*?)";
        }
        return part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      })
      .join("");
    return { re: new RegExp(`^${pattern}$`), names, row, fixed: row[0].replace(/\{\d+\}/g, "").length };
  });
  serverTemplates.sort((a, b) => b.fixed - a.fixed); // the most specific first
}

function serverMatch(text, column, depth) {
  for (const template of serverTemplates) {
    const found = template.re.exec(text);
    if (!found) continue;
    const parts = {};
    template.names.forEach((name, i) => {
      const part = found[i + 1];
      parts[name] = depth < 2 ? serverMatch(part, column, depth + 1) ?? part : part;
    });
    return template.row[column].replace(/\{(\d+)\}/g, (_, name) => parts[name] ?? "");
  }
  return null;
}

/** A text from Quark in the interface's language. `lines`: also translate it line by line
 * when the whole doesn't match (results of commands); off for a program's output. */
export function serverText(text, { lines = true } = {}) {
  const column = SERVER_COLUMN[i18n.lang];
  if (!column || typeof text !== "string" || !text.trim()) return text;
  if (!serverTemplates) compileServer();
  const whole = serverMatch(text, column, 0);
  if (whole !== null || !lines || !text.includes("\n")) return whole ?? text;
  return text
    .split("\n")
    .map((line) => serverMatch(line, column, 0) ?? line)
    .join("\n");
}
