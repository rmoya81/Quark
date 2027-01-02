// Settings › Models and › Providers: what the core's `models.setup` says (way of working, who
// runs each role, the providers and the flows) and the requests that change it. Every change is
// saved on the computer at once, and the core answers with the new state.
import { app, toast, listModels, providerShown, modelName } from "./store.svelte.js";
import { core } from "./core.js";
import { t, serverText } from "./i18n.svelte.js";

const CHOICE_KEY = "quark.models";

export const models = $state({
  data: null, // the `models.setup` answer
  error: null,
  saving: false,
  lists: {}, // connection id -> { loading, models, error, closed, current }
  // What the model chooser is for: { kind: "role", role } or { kind: "step", index }
  choosing: null,
  // The flow being edited: { previous, name, steps: [...], isNew }
  draft: null,
  // The provider being edited: { c, url, key, label, probe, probing }
  editing: null,
});

// Ollama's catalog (Settings › Models › More Ollama models): the Ollama it is for, the open tab,
// what ollama.com listed, the model whose variants are shown, and the downloads being followed.
export const ol = $state({ conn: null, tab: "cloud", cloud: null, lib: null, query: "", family: null, tags: null, all: false, signin: null, pulls: {} });

// Logos of providers from models.dev's list, by its id (data: URLs, or null when it has none).
export const catalogLogos = $state({});
// Settings › Models › Context: the role being set, and what its model takes.
export const ctx = $state({ role: null, info: null, error: null, text: "" });
const askedLogos = new Set();
let logoQueue = [];
let logoTimer = null;

export function loadLogos(ids) {
  const wanted = ids.filter((id) => id && !askedLogos.has(id));
  if (!wanted.length) return;
  for (const id of wanted) askedLogos.add(id);
  core
    .request("models.catalog.logos", { ids: wanted })
    .then((r) => Object.assign(catalogLogos, r.logos || {}))
    .catch(() => wanted.forEach((id) => askedLogos.delete(id)));
}

/** One more logo, asked for together with the others that come into sight at the same time. */
export function loadLogosFor(id) {
  logoQueue.push(id);
  clearTimeout(logoTimer);
  logoTimer = setTimeout(() => {
    const ids = logoQueue;
    logoQueue = [];
    loadLogos(ids);
  }, 60);
}

export async function loadModels() {
  try {
    models.data = await core.request("models.setup");
    loadLogos(models.data.connections.map((c) => c.catalog).filter(Boolean));
    models.error = null;
  } catch (err) {
    models.error = err.message;
  }
  return models.data;
}

/** A change: saved by the core, then the page shows what it answers. */
export async function change(method, params, done) {
  models.saving = true;
  try {
    const result = await core.request(method, params);
    // What the chat picked for this page is older than what was just saved: forget it.
    try {
      localStorage.removeItem(CHOICE_KEY);
    } catch {}
    models.data = result;
    if (result?.connections) loadLogos(result.connections.map((c) => c.catalog).filter(Boolean));
    if (typeof done === "function") done = done(result);
    if (done) toast(done);
    return result;
  } catch (err) {
    toast(serverText(err.message), "error");
    return null;
  } finally {
    models.saving = false;
  }
}

/** The models a provider lists, asked once per visit to the chooser. */
export function loadList(connection, force = false) {
  const id = connection.id;
  if (models.lists[id] && !force && !models.lists[id].error) return;
  models.lists[id] = { loading: true, models: [], error: null };
  listModels(id)
    .then((r) => (models.lists[id] = { loading: false, models: r.models || [], error: r.error || null, closed: r.closed, current: r.current }))
    .catch((err) => (models.lists[id] = { loading: false, models: [], error: err.message }));
}

export function connectionOf(profile) {
  return models.data?.connections.find((c) => c.profiles.includes(profile)) ?? null;
}

/** "Ollama", "Strata" (a local server by the name it was saved under), "api.example.com". */
export function connectionName(c) {
  if (!c) return "";
  if (c.label) return c.label[0].toUpperCase() + c.label.slice(1);
  return providerShown(c.provider, c.base_url);
}

export function roleModel(role) {
  return role ? modelName(role.model) : "";
}

/** The model a flow step runs: its own, else the one of its profile. */
export function stepModel(step) {
  if (step.model) return step.model;
  const profile = step.profile || "main";
  if (profile === "main") return models.data?.roles.main?.model ?? "";
  const c = connectionOf(profile);
  return c?.models[0] ?? "";
}

// Ready-made flows, in the person's language (the steps' jobs are what the models read).
export function templates() {
  const step = (key, edits) => ({ name: t(`flow.tpl.${key}`), does: t(`flow.tpl.${key}Does`), edits, profile: "main" });
  return [
    { id: "plan", name: t("flow.tpl.planName"), steps: [step("planner", false), step("maker", true), step("reviewer", false)] },
    { id: "review", name: t("flow.tpl.reviewName"), steps: [step("maker", true), step("reviewer", false)] },
    { id: "research", name: t("flow.tpl.researchName"), steps: [step("researcher", false), step("writer", false)] },
    { id: "empty", name: t("flow.tpl.emptyName"), steps: [step("maker", true)] },
  ];
}

export function newDraft(template) {
  const taken = new Set((models.data?.flows ?? []).map((f) => f.name));
  let name = template.id === "empty" ? t("flow.myFlow") : template.name;
  for (let n = 2; taken.has(name); n++) name = `${template.id === "empty" ? t("flow.myFlow") : template.name} ${n}`;
  models.draft = { previous: null, isNew: true, name, steps: template.steps.map((s) => ({ ...s })) };
}

export function editDraft(flow) {
  models.draft = { previous: flow.name, isNew: false, name: flow.name, steps: flow.steps.map((s) => ({ ...s })) };
}

export { app };
