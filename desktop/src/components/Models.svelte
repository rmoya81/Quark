<script>
  // Settings › Models, › Providers and their pages: how Quark works (one model, worker + expert,
  // or a flow of agents), which model each role uses (chosen from the providers' own lists), the
  // providers, and the flow editor. Everything is saved as soon as it's chosen.
  import { onMount } from "svelte";
  import { app, confirmAction, toast, modelName, providerName, providerShown, serverName } from "../lib/store.svelte.js";
  import { core } from "../lib/core.js";
  import Icon from "./Icon.svelte";
  import { providerLogo } from "../lib/providerLogos.js";
  import { t, serverText } from "../lib/i18n.svelte.js";
  import {
    models, ol, ctx, catalogLogos, loadLogos, loadLogosFor, loadModels, change, loadList, connectionOf, connectionName, stepModel, templates, newDraft, editDraft,
  } from "../lib/models.svelte.js";

  let { page, go } = $props();

  onMount(() => {
    if (!models.data) loadModels();
  });

  let data = $derived(models.data);
  let way = $derived(data?.way ?? "single");

  const WAYS = [
    { id: "single", icon: "bot", tint: "#7c55f5" },
    { id: "duo", icon: "brain", tint: "#2f80ed" },
    { id: "flow", icon: "flow", tint: "#14a37f" },
  ];
  // Provider marks: the same colour for the same provider everywhere.
  const TINTS = { anthropic: "#c46a3c", openai: "#10a37f", ollama: "#5b6472", custom: "#7c55f5", gemini: "#2f80ed",
    openrouter: "#6b5bd6", deepseek: "#3b6cf6", mistral: "#f2994a", groq: "#eb5757", xai: "#333", moonshot: "#444" };
  const tint = (c) => TINTS[c?.label ? "custom" : c?.provider] ?? "#5b6472";
  const initial = (c) => connectionName(c).slice(0, 1).toUpperCase();

  // -- way of working

  async function chooseWay(id) {
    if (id === way && id !== "flow") return;
    if (id === "duo" && !data.roles.worker) {
      // The duo needs a worker first: choose it, and the duo starts when it's chosen.
      models.choosing = { kind: "role", role: "worker", thenWay: "duo" };
      return go("choose");
    }
    if (id === "flow") {
      if (!data.flows.length) return go("templates");
      if (way !== "flow") await change("models.way", { way: "flow", flow: data.flow ?? data.flows[0].name }, t("mdl.savedWay"));
      return;
    }
    await change("models.way", { way: id }, t("mdl.savedWay"));
  }

  async function useFlow(name) {
    if (data.flow === name && way === "flow") return;
    await change("models.way", { way: "flow", flow: name }, t("flow.using", { name }));
  }

  function chooseFor(role) {
    models.choosing = { kind: "role", role };
    go("choose");
  }

  // -- the model chooser

  let query = $state("");
  $effect(() => {
    if (page === "choose" && data) {
      query = "";
      for (const c of data.connections) loadList(c);
    }
  });
  const NOT_CHAT = /(^|[\/_:.-])(embed(ding)?s?|text-embedding|nomic-embed|bge|e5|gte|minilm|mxbai-embed|rerank(er)?|snowflake-arctic-embed)([\/_:.-]|\d|$)/i;

  // What the chooser marks as chosen: the role's model, or the step's.
  let chosen = $derived.by(() => {
    const c = models.choosing;
    if (!c || !data) return null;
    if (c.kind === "role") {
      const r = data.roles[c.role];
      return r ? { conn: connectionOf(r.profile)?.id, model: r.model } : null;
    }
    const step = models.draft?.steps[c.index];
    return step ? { conn: connectionOf(step.profile || "main")?.id, model: stepModel(step) } : null;
  });

  let inUse = $derived.by(() => {
    const ids = new Set();
    if (!data) return ids;
    for (const r of Object.values(data.roles ?? {})) if (r?.model) ids.add(r.model);
    for (const f of data.flows ?? []) for (const s of f.steps ?? []) ids.add(stepModel(s));
    return ids;
  });

  let sections = $derived.by(() => {
    if (!data) return [];
    const q = query.trim().toLowerCase();
    const skip = models.choosing?.kind === "replace" ? models.choosing.conn.id : null;
    return data.connections.filter((c) => c.id !== skip).map((c) => {
      const list = models.lists[c.id] ?? { loading: true, models: [] };
      let rows = list.models.map((m) => m.id).filter((id) => q || !NOT_CHAT.test(id));
      // Models saved for this provider are offered too when the server doesn't list them, but
      // only the ones in use when it does (no leftovers of a provider added twice).
      const listed = !list.loading && !list.error && list.models.length > 0;
      const unlisted = new Set();
      for (const id of c.models)
        if (id && !rows.includes(id) && (!listed || inUse.has(id))) {
          rows.unshift(id);
          if (listed) unlisted.add(id);
        }
      if (q) rows = rows.filter((id) => id.toLowerCase().includes(q) || modelName(id).toLowerCase().includes(q));
      const typed = query.trim();
      const custom = typed && !list.loading && !list.closed && !rows.includes(typed) ? typed : null;
      const facts = Object.fromEntries(list.models.map((m) => [m.id, m]));
      return { c, list, rows: rows.slice(0, 300), custom, unlisted, facts };
    });
  });

  async function pick(c, id) {
    const what = models.choosing;
    if (!what) return;
    if (what.kind === "replace") {
      const gone = what.conn;
      const done = await change(
        "models.connection.remove",
        { profile: gone.id, source: c.id, model: id },
        t("mdl.replaced", { name: connectionName(gone), model: modelName(id) }),
      );
      if (!done) return;
      models.choosing = null;
      models.lists = {};
      return go("providers");
    }
    if (what.kind === "step") {
      const step = models.draft.steps[what.index];
      step.profile = c.id;
      step.model = id;
      models.choosing = null;
      return go("flow");
    }
    const done = await change("models.role", { role: what.role, source: c.id, model: id }, t("mdl.saved", { model: modelName(id) }));
    if (!done) return;
    if (what.thenWay) await change("models.way", { way: what.thenWay });
    // The duo needs its two models: after the worker, the expert if it isn't chosen yet.
    models.choosing = null;
    go("models");
  }


  // -- Ollama's catalog: its cloud models and the ones to download, beyond what's installed

  let pollTimer = null;

  function openOllama(c) {
    if (ol.conn?.id !== c.id) Object.assign(ol, { cloud: null, lib: null, query: "", family: null, tags: null, pulls: {} });
    ol.conn = c;
    ol.signin = null;
    go("ollama");
    loadOllama();
  }
  function loadOllama() {
    if (!ol.conn) return;
    if (ol.tab === "cloud" && !ol.cloud) {
      ol.cloud = { loading: true, models: [] };
      core.request("models.ollama.cloud", { profile: ol.conn.id })
        .then((r) => (ol.cloud = { loading: false, models: r.models || [], error: r.error }))
        .catch((e) => (ol.cloud = { loading: false, models: [], error: e.message }));
    }
    if (ol.tab === "download" && !ol.lib) searchLibrary();
  }
  let searchTimer = null;
  function searchLibrary(page = 1) {
    const query = ol.query.trim();
    const keep = page > 1 ? ol.lib?.models ?? [] : [];
    ol.lib = { loading: true, models: keep, more: false, page, query };
    core.request("models.ollama.library", { profile: ol.conn.id, query, page })
      .then((r) => {
        if (ol.lib?.query !== query) return; // typed on since
        ol.lib = { loading: false, models: [...keep, ...(r.models || [])], more: r.more, page, query, error: r.error };
      })
      .catch((e) => (ol.lib = { loading: false, models: keep, more: false, page, query, error: e.message }));
  }
  function typed() {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => searchLibrary(1), 350);
  }
  function setTab(tab) {
    ol.tab = tab;
    loadOllama();
  }
  function openFamily(m) {
    ol.family = m;
    ol.all = false;
    go("ollamaModel");
    loadTags();
  }
  function loadTags() {
    ol.tags = { loading: true, tags: [] };
    core.request("models.ollama.tags", { profile: ol.conn.id, family: ol.family.family })
      .then((r) => {
        ol.tags = { loading: false, tags: r.tags || [], error: r.error };
        for (const tg of ol.tags.tags) if (tg.pull) ol.pulls[tg.id] = tg.pull;
        watchPulls();
      })
      .catch((e) => (ol.tags = { loading: false, tags: [], error: e.message }));
  }
  // The usual variants (sizes, "latest"): the quantizations and Mac-only builds on request.
  const PLAIN_TAG = /^(latest|e?\d+(\.\d+)?[bm](-a\d+(\.\d+)?b)?)$/i;
  let shownTags = $derived.by(() => {
    let all = (ol.tags?.tags ?? []).filter((tg) => !tg.cloud);
    // "latest" is another variant under a second name: that one is marked as Ollama's pick.
    const latest = all.find((tg) => tg.tag === "latest");
    const same = latest?.digest && all.find((tg) => tg !== latest && tg.digest === latest.digest);
    if (same) {
      all = all.filter((tg) => tg !== latest).map((tg) => (tg === same ? { ...tg, recommended: true, installed: tg.installed || latest.installed } : tg));
    }
    const plain = all.filter((tg) => PLAIN_TAG.test(tg.tag));
    return { rows: ol.all || plain.length === 0 ? all : plain, hidden: all.length - plain.length };
  });
  let cloudTags = $derived((ol.tags?.tags ?? []).filter((tg) => tg.cloud));

  const gb = (tg) => (tg.size ? tg.size.replace(/(\d)\.(\d)/g, (_, a, b) => (app.lang === "en" ? `${a}.${b}` : `${a},${b}`)).replace(/(\d)([KMGT]B)/g, "$1 $2").replace(/ [KMGT]B - /, "–") : "");
  function count(n) {
    if (n == null) return "";
    if (n >= 1e6) return `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)} M`;
    if (n >= 1e3) return `${Math.round(n / 1e3)} k`;
    return String(n);
  }

  async function download(tg) {
    const ok = await confirmAction(t("ol.confirm", { model: tg.id, size: gb(tg) || "?" }), t("ol.download"));
    if (!ok) return;
    try {
      ol.pulls[tg.id] = await core.request("models.ollama.pull", { profile: ol.conn.id, model: tg.id });
      watchPulls();
    } catch (err) {
      toast(serverText(err.message), "error");
    }
  }
  async function cancelPull(tg) {
    try {
      const r = await core.request("models.ollama.cancel", { profile: ol.conn.id, model: tg.id });
      for (const j of r.pulls || []) ol.pulls[j.model] = j;
    } catch {}
  }
  function watchPulls() {
    if (pollTimer) return;
    const running = () => Object.values(ol.pulls).some((j) => j.state === "running");
    if (!running()) return;
    pollTimer = setInterval(async () => {
      if (!ol.conn) return;
      try {
        const r = await core.request("models.ollama.pulls", { profile: ol.conn.id });
        for (const j of r.pulls || []) {
          const before = ol.pulls[j.model]?.state;
          ol.pulls[j.model] = j;
          if (before === "running" && j.state === "done") {
            toast(t("ol.downloaded", { model: j.model }));
            const tg = ol.tags?.tags.find((x) => x.id === j.model);
            if (tg) tg.installed = true;
            delete models.lists[ol.conn.id];
          } else if (before === "running" && j.state === "failed") toast(serverText(j.error || ""), "error");
        }
      } catch {}
      if (!running()) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
    }, 1000);
  }
  $effect(() => () => pollTimer && clearInterval(pollTimer));
  const USAGE = { low: 1, medium: 2, high: 3, "very high": 4, "extra high": 4 };
  const percent = (j) => (j?.total ? Math.floor((100 * j.completed) / j.total) : 0);

  // Chosen from the catalog: for the role or step the chooser was opened for.
  async function useOllama(id, cloud) {
    if (!models.choosing) return toast(t("ol.chooseFromModels"));
    if (cloud) {
      ol.signin = { checking: id };
      let r;
      try {
        r = await core.request("models.ollama.signed_in", { profile: ol.conn.id, model: id });
      } catch (err) {
        r = { ok: false, error: err.message };
      }
      if (!r.ok) {
        ol.signin = { model: id, error: r.error, url: r.signin_url };
        requestAnimationFrame(() => document.querySelector(".signin")?.scrollIntoView({ behavior: "smooth", block: "center" }));
        return;
      }
      ol.signin = null;
    }
    delete models.lists[ol.conn.id];
    await pick(ol.conn, id);
  }


  // -- every provider (models.dev's list): search, then the same form as the others

  const cat = $state({ list: null, query: "", loading: false, error: null });
  let catTimer = null;
  function loadCatalog() {
    const query = cat.query.trim();
    cat.loading = true;
    core.request("models.catalog", { query })
      .then((r) => {
        if (cat.query.trim() !== query) return;
        cat.list = r.providers || [];
        cat.error = r.error || null;
        loadLogos(cat.list.slice(0, 40).map((p) => p.id));
      })
      .catch((e) => (cat.error = e.message))
      .finally(() => (cat.loading = false));
  }
  // A logo is asked for when its row comes into sight.
  function seen(node, id) {
    const watch = new IntersectionObserver((entries) => {
      if (entries.some((x) => x.isIntersecting)) {
        loadLogosFor(id);
        watch.disconnect();
      }
    });
    watch.observe(node);
    return { destroy: () => watch.disconnect() };
  }
  function openCatalog() {
    go("catalog");
    if (!cat.list) loadCatalog();
  }
  function typedCatalog() {
    clearTimeout(catTimer);
    catTimer = setTimeout(loadCatalog, 250);
  }
  // Asked for by name (Rubén, 2027-01-02): shown with the providers Quark has of its own.
  const PINNED = ["ollama-cloud", "lmstudio"];
  let pinned = $state([]);
  $effect(() => {
    if (page === "addProvider" && !pinned.length) {
      core.request("models.catalog", { query: "" })
        .then((r) => {
          const all = r.providers || [];
          pinned = PINNED.map((id) => all.find((p) => p.id === id)).filter(Boolean);
          cat.total = all.length;
          loadLogos(PINNED);
        })
        .catch(() => {});
    }
  });
  function fromCatalog(entry) {
    if (entry.how === "built-in") {
      const p = addable.find((x) => x.name === entry.provider);
      if (p) {
        startAdd(p);
        return go("addProvider");
      }
    }
    add = {
      provider: { name: "custom", catalog: entry, needs_key: entry.needs_key, has_key: false, key_env_var: entry.key_env, description: "" },
      key: "", url: entry.base_url || "", name: entry.name, probe: null, probing: false,
    };
    go("addProvider");
  }
  // 131072 → 128K, 200000 → 200K, 1048576 → 1M: whichever unit the number was made in.
  function tokens(n) {
    if (n >= 1e6) return `${+(n / (n % 1048576 === 0 || n % 1e6 ? 1048576 : 1e6)).toFixed(1)}M`;
    return `${Math.round(n / (n % 1024 === 0 ? 1024 : 1000))}K`;
  }

  // -- context of a role's model

  function openContext(role) {
    ctx.role = role;
    ctx.info = null;
    ctx.error = null;
    ctx.text = "";
    go("context");
    core.request("models.context", { role })
      .then((r) => { if (ctx.role === role) ctx.info = r; })
      .catch((err) => { if (ctx.role === role) ctx.error = err.message; });
  }
  let ctxChoices = $derived.by(() => {
    const i = ctx.info;
    if (!i) return [];
    const list = i.choices.filter((n) => !i.max || n < i.max);
    if (i.current && !list.includes(i.current) && i.current !== i.max) list.push(i.current);
    return list.sort((a, b) => a - b);
  });
  async function setContext(value) {
    const role = ctx.role;
    const done = await change("models.context.set", { role, tokens: value }, (r) => {
      const n = r?.roles?.[role]?.context_window;
      return n ? t("ctx.saved", { n: tokens(n) }) : t("ctx.savedAuto");
    });
    if (done && ctx.info) {
      ctx.info.current = done.roles?.[ctx.role]?.context_window ?? null;
      ctx.text = "";
    }
  }
  function catalogLine(c) {
    if (c.local) return t("cat.local");
    const parts = [t("mdl.nModels", { n: c.models })];
    if (c.free) parts.push(t("cat.free"));
    else if (c.cheapest != null) parts.push(t("cat.from", { price: money(c.cheapest) }));
    return parts.join(" · ");
  }
  const money = (n) => (n == null ? "" : n < 0.01 ? `$${n.toFixed(3)}` : `$${n.toFixed(2)}`).replace(".", app.lang === "en" ? "." : ",");
  let catalogIn = $derived(new Set((data?.connections ?? []).map((c) => c.catalog).filter(Boolean)));


  // -- providers

  $effect(() => {
    if ((page === "providers" || page === "addProvider") && data) for (const c of data.connections) loadList(c);
  });

  async function removeConnection(c) {
    if (c.uses?.length) {
      // In use: first choose what takes its place, then it goes.
      models.choosing = { kind: "replace", conn: c, from: "providers" };
      return go("choose");
    }
    if (!(await confirmAction(t("mdl.confirmRemove", { name: connectionName(c) }), t("mdl.remove")))) return;
    await change("models.connection.remove", { profile: c.id }, t("mdl.removed", { name: connectionName(c) }));
  }

  // Edit a provider in place: its name, address and key. What runs on it keeps running on it.
  function editConnection(c, from = "providers") {
    models.editing = { c, from, url: c.base_url ?? "", key: "", label: connectionName(c), probe: null, probing: false };
    go("editProvider");
  }
  async function testEdit() {
    const e = models.editing;
    e.probing = true;
    try {
      const spec = { provider: e.c.provider, base_url: URL_PROVIDERS.includes(e.c.provider) ? e.url.trim() || null : null };
      e.probe = await core.request("profile.test", e.key.trim() ? { spec, api_key: e.key.trim() } : { spec, profile: e.c.id });
      if (e.probe.base_url && URL_PROVIDERS.includes(e.c.provider)) e.url = e.probe.base_url;
    } catch (err) {
      e.probe = { ok: false, models: [], error: err.message };
    } finally {
      e.probing = false;
    }
  }
  async function saveEdit() {
    const e = models.editing;
    const params = { profile: e.c.id };
    if (URL_PROVIDERS.includes(e.c.provider)) {
      if (!e.url.trim()) return toast(t("setup.needsUrl"), "error");
      if (e.url.trim() !== (e.c.base_url ?? "")) params.base_url = e.url.trim();
    }
    if (e.key.trim()) params.api_key = e.key.trim();
    const label = e.label.trim();
    if (label !== connectionName(e.c)) params.label = label;
    if (Object.keys(params).length === 1) return go(e.from);
    const done = await change("models.connection.edit", params, t("mdl.updated", { name: label || providerName(e.c.provider) }));
    if (!done) return;
    models.lists = {};
    const from = e.from;
    models.editing = null;
    go(from);
  }

  function joinAnd(items) {
    return items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} ${t("mdl.and")} ${items.at(-1)}`;
  }
  function useText(u) {
    return u.kind === "step" ? t("mdl.use.step", { step: u.step, flow: u.flow }) : t(`mdl.use.${u.kind}`);
  }

  function usedBy(c) {
    const uses = [];
    if (!data) return uses;
    const r = data.roles;
    if (way === "single" && c.profiles.includes(r.main?.profile)) uses.push(t("mdl.role.main"));
    if (way === "duo") {
      if (r.worker && c.profiles.includes(r.worker.profile)) uses.push(t("mdl.role.worker"));
      if (r.expert && c.profiles.includes(r.expert.profile)) uses.push(t("mdl.role.expert"));
    }
    if (way === "flow") {
      const flow = data.flows.find((f) => f.name === data.flow);
      if (flow?.steps.some((s) => c.profiles.includes(s.profile || "main"))) uses.push(data.flow);
    }
    return uses;
  }

  // -- adding a provider

  let add = $state({ provider: null, key: "", url: "", name: "", probe: null, probing: false });
  // Leaving the page drops a half-filled form: coming back shows every provider again.
  $effect(() => {
    if (page !== "addProvider" && add.provider) add = { provider: null, key: "", url: "", name: "", probe: null, probing: false };
  });
  let addable = $derived((app.setup?.providers ?? []).filter((p) => !["chatgpt", "bedrock", "vertex"].includes(p.name)));
  const URL_PROVIDERS = ["ollama", "custom", "azure", "cloudflare"];
  const DEFAULT_URL = { ollama: "http://localhost:11434/v1", custom: "http://127.0.0.1:8080/v1" };
  function startAdd(p) {
    add = { provider: p, key: "", url: DEFAULT_URL[p.name] ?? "", name: "", probe: null, probing: false };
  }
  function spec() {
    const c = add.provider.catalog;
    if (c) return { provider: "custom", base_url: add.url.trim() || c.base_url, label: c.name, catalog: c.id };
    return { provider: add.provider.name, base_url: URL_PROVIDERS.includes(add.provider.name) ? add.url.trim() || null : null };
  }
  async function testAdd() {
    add.probing = true;
    try {
      add.probe = await core.request("profile.test", { spec: spec(), api_key: add.key.trim() || null });
      if (add.probe.base_url) add.url = add.probe.base_url;
    } catch (err) {
      add.probe = { ok: false, models: [], error: err.message };
    } finally {
      add.probing = false;
    }
  }
  async function saveAdd() {
    const p = add.provider;
    if (p.needs_key && !add.key.trim() && !p.has_key) return toast(t("mdl.needsKey"), "error");
    if (URL_PROVIDERS.includes(p.name) && !add.url.trim() && !p.catalog) return toast(t("setup.needsUrl"), "error");
    const result = await change(
      "models.connection.add",
      { spec: { ...spec(), name: add.name.trim() || (p.name === "custom" ? serverName(add.url, true).toLowerCase().replace(/[^a-z0-9_.-]/g, "-") : p.name) }, api_key: add.key.trim() || null },
      (r) => t(r.existed ? "mdl.alreadyThere" : "mdl.added", { name: p.catalog?.name ?? providerName(p.name) }),
    );
    if (!result) return;
    models.lists = {};
    add = { provider: null, key: "", url: "", name: "", probe: null, probing: false };
    go(models.choosing ? "choose" : "providers");
  }

  // -- flows

  function startTemplate(tpl) {
    newDraft(tpl);
    go("flow");
  }
  function moveStep(i, by) {
    const steps = models.draft.steps;
    const [step] = steps.splice(i, 1);
    steps.splice(i + by, 0, step);
  }
  function addStep() {
    models.draft.steps.push({ name: t("flow.step", { n: models.draft.steps.length + 1 }), does: "", edits: false, profile: "main" });
  }
  function chooseStepModel(i) {
    models.choosing = { kind: "step", index: i };
    go("choose");
  }
  async function saveDraft(activate) {
    const d = models.draft;
    const steps = d.steps.map((s) => ({ name: s.name, does: s.does, edits: s.edits, profile: s.profile || "main", model: s.model || null }));
    const result = await change("models.flow.save", { name: d.name, steps, previous: d.previous, activate }, activate ? t("flow.using", { name: d.name }) : t("flow.saved", { name: d.name }));
    if (!result) return;
    models.draft = null;
    go("models");
  }
  async function removeDraft() {
    const d = models.draft;
    if (!(await confirmAction(t("flow.confirmDelete", { name: d.previous })))) return;
    const result = await change("models.flow.remove", { name: d.previous }, (r) =>
      r.back_to ? t("flow.deletedBack", { name: d.previous, way: t(`mdl.way.${r.back_to}`) }) : t("flow.deleted", { name: d.previous }),
    );
    if (!result) return;
    models.draft = null;
    go("models");
  }
  const chain = (flow) => flow.steps.map((s) => s.name).join(" → ");
</script>

{#snippet mark(provider, letter, tintColor, size = "", cat = null)}
  <!-- The provider's own logo where its brand terms allow it (a provider added from the list of
       every provider: the logo models.dev shows), a server for a local server, else its initial
       on its colour. -->
  {@const logo = (cat && catalogLogos[cat]) || providerLogo(provider)}
  <span class="mark {size}" class:logo={!!logo} style="--tint: {tintColor}" aria-hidden="true">
    {#if logo}
      <img src={logo} alt="" />
    {:else if provider === "custom" && !cat}
      <Icon name="server" size={size === "small" ? 16 : 22} stroke={2} />
    {:else}
      {letter}
    {/if}
  </span>
{/snippet}

{#snippet roleRow(role, icon, tintColor)}
  {@const r = data.roles[role]}
  <button type="button" class="row" onclick={() => chooseFor(role)} disabled={models.saving}>
    <span class="tile" style="--tint: {tintColor}"><Icon name={icon} size={16} stroke={2} /></span>
    <span class="text">
      <span class="label muted">{t(`mdl.role.${role}`)} · {t(`mdl.roleText.${role}`)}</span>
      {#if r}
        <b class="mname">{modelName(r.model)}</b><small>{connectionName(connectionOf(r.profile))}</small>
      {:else}
        <b class="mname missing">{t("mdl.choose")}</b>
      {/if}
    </span>
    <span class="chev"><Icon name="chevron" size={15} /></span>
  </button>
{/snippet}

{#snippet ctxRow(role)}
  {@const r = data.roles[role]}
  {#if r}
    <button type="button" class="row sub" onclick={() => openContext(role)} disabled={models.saving}>
      <span class="tile" style="--tint: #8a8f98"><Icon name="gauge" size={15} stroke={2} /></span>
      <span class="label">{t("ctx.row")}</span>
      <span class="value">{r.context_window ? tokens(r.context_window) : t("ctx.auto")}</span>
      <span class="chev"><Icon name="chevron" size={15} /></span>
    </button>
  {/if}
{/snippet}

{#if !data}
  <p class="hint">{models.error ? serverText(models.error) : t("common.loading")}</p>
{:else if page === "models"}
  <h2>{t("mdl.howWorks")}</h2>
  <div class="ways" role="radiogroup" aria-label={t("mdl.howWorks")}>
    {#each WAYS as w (w.id)}
      <button type="button" class="way" class:on={way === w.id} role="radio" aria-checked={way === w.id}
        onclick={() => chooseWay(w.id)} disabled={models.saving}>
        <span class="tile big" style="--tint: {w.tint}"><Icon name={w.icon} size={20} stroke={2} /></span>
        <span class="wtitle">{t(`mdl.way.${w.id}`)}</span>
        <span class="wtext">{t(`mdl.wayText.${w.id}`)}</span>
        <span class="radio" aria-hidden="true">{#if way === w.id}<Icon name="check" size={14} stroke={3} />{/if}</span>
      </button>
    {/each}
  </div>

  {#if way === "single"}
    <h2>{t("mdl.inUse")}</h2>
    <div class="group">{@render roleRow("main", "bot", "#7c55f5")}{@render ctxRow("main")}</div>
  {:else if way === "duo"}
    <h2>{t("mdl.inUse")}</h2>
    <div class="group">
      {@render roleRow("worker", "bot", "#14a37f")}
      {@render ctxRow("worker")}
      {@render roleRow("expert", "brain", "#2f80ed")}
      {@render ctxRow("expert")}
    </div>
    <p class="foot">{t("mdl.duoFoot")}</p>
  {:else}
    <h2>{t("flow.yours")}</h2>
    <div class="group">
      {#each data.flows as f (f.name)}
        <div class="row flowrow">
          <button type="button" class="use" role="radio" aria-checked={data.flow === f.name} onclick={() => useFlow(f.name)} disabled={models.saving}>
            <span class="radio small" class:on={data.flow === f.name}>{#if data.flow === f.name}<Icon name="check" size={12} stroke={3} />{/if}</span>
            <span class="text">
              <span class="label">{f.name}</span>
              <small>{chain(f)}</small>
            </span>
          </button>
          <button type="button" class="icon-btn" aria-label={t("flow.edit", { name: f.name })} title={t("common.edit")} onclick={() => { editDraft(f); go("flow"); }}>
            <Icon name="edit" size={16} />
          </button>
        </div>
      {/each}
      <button type="button" class="row add" onclick={() => go("templates")}>
        <span class="tile" style="--tint: var(--accent)"><Icon name="plus" size={16} stroke={2.2} /></span>
        <span class="label">{t("flow.new")}</span>
      </button>
    </div>
    <p class="foot">{t("flow.foot")}</p>
  {/if}

  <h2>{t("mdl.providers")}</h2>
  <div class="group">
    <button type="button" class="row" onclick={() => go("providers")}>
      <span class="stack">
        {#each data.connections.slice(0, 4) as c (c.id)}{@render mark(c.provider, initial(c), tint(c), "", c.catalog)}{/each}
      </span>
      <span class="label">{data.connections.map(connectionName).join(", ")}</span>
      <span class="chev"><Icon name="chevron" size={15} /></span>
    </button>
  </div>

{:else if page === "context"}
  {@const i = ctx.info}
  {#if ctx.error}
    <p class="hint">{serverText(ctx.error)}</p>
  {:else if !i}
    <p class="hint">{t("common.loading")}</p>
  {:else}
    <div class="ctxhead">
      <b class="mname">{modelName(i.model)}</b>
      {#if i.max}
        <span>{t("ctx.max", { n: tokens(i.max), exact: i.max.toLocaleString() })} <small>{t(`ctx.from.${i.source === "models.dev" ? "catalog" : i.source}`)}</small></span>
      {:else}
        <span class="note">{t("ctx.noMax")}</span>
      {/if}
    </div>
    {#if i.locked}<p class="foot warn">{t("ctx.locked")}</p>{/if}
    <h2>{t("ctx.size")}</h2>
    <div class="group" role="radiogroup" aria-label={t("ctx.size")}>
      <button type="button" class="row" role="radio" aria-checked={!i.current} onclick={() => i.current && setContext(null)} disabled={models.saving || i.locked}>
        <span class="radio small" class:on={!i.current}>{#if !i.current}<Icon name="check" size={12} stroke={3} />{/if}</span>
        <span class="text"><span class="label">{t("ctx.auto")}</span><small>{t("ctx.autoText")}</small></span>
      </button>
      {#if i.max}
        <button type="button" class="row" role="radio" aria-checked={i.current === i.max} onclick={() => i.current !== i.max && setContext(i.max)} disabled={models.saving || i.locked}>
          <span class="radio small" class:on={i.current === i.max}>{#if i.current === i.max}<Icon name="check" size={12} stroke={3} />{/if}</span>
          <span class="text"><span class="label">{t("ctx.useMax")}</span><small>{t("ctx.tokens", { n: i.max.toLocaleString() })}</small></span>
        </button>
      {/if}
      {#each ctxChoices as n (n)}
        <button type="button" class="row" role="radio" aria-checked={i.current === n} onclick={() => i.current !== n && setContext(n)} disabled={models.saving || i.locked}>
          <span class="radio small" class:on={i.current === n}>{#if i.current === n}<Icon name="check" size={12} stroke={3} />{/if}</span>
          <span class="text"><span class="label">{tokens(n)}</span><small>{t("ctx.tokens", { n: n.toLocaleString() })}</small></span>
        </button>
      {/each}
    </div>
    <h2>{t("ctx.own")}</h2>
    <form class="ctxown" onsubmit={(e) => { e.preventDefault(); if (ctx.text.trim()) setContext(ctx.text.trim()); }}>
      <input type="text" inputmode="text" autocomplete="off" spellcheck="false" bind:value={ctx.text}
        placeholder={i.max ? t("ctx.ownHintMax", { n: tokens(i.max) }) : t("ctx.ownHint")} aria-label={t("ctx.own")} disabled={i.locked} />
      <button type="submit" class="btn primary" disabled={models.saving || i.locked || !ctx.text.trim()}>{t("common.save")}</button>
    </form>
    {#if i.ollama}
      <p class="foot">{i.loaded ? t("ctx.ollamaLoaded", { n: tokens(i.loaded) }) : t("ctx.ollama")}</p>
    {:else}
      <p class="foot">{t("ctx.foot")}</p>
    {/if}
  {/if}

{:else if page === "choose"}
  {#if models.choosing?.kind === "replace"}
    {@const gone = models.choosing.conn}
    <div class="replace">
      {@render mark(gone.provider, initial(gone), tint(gone), "", gone.catalog)}
      <p>
        {#if sections.length}
          {t("mdl.replaceLead", { name: connectionName(gone), uses: joinAnd(gone.uses.map(useText)) })}
        {:else}
          {t("mdl.onlyOne", { name: connectionName(gone) })}
        {/if}
      </p>
    </div>
    <button type="button" class="btn wide cancel" onclick={() => ((models.choosing = null), go("providers"))}>{t("mdl.keepIt", { name: connectionName(gone) })}</button>
  {/if}
  {#if !(models.choosing?.kind === "replace" && !sections.length)}
  <div class="searchbar">
    <div class="search">
      <Icon name="search" size={16} />
      <input bind:value={query} placeholder={t("mdl.search")} aria-label={t("mdl.search")} spellcheck="false" autocomplete="off" />
    </div>
  </div>
  {/if}
  {#if chosen?.model && !query.trim()}
    {@const cc = data.connections.find((x) => x.id === chosen.conn)}
    <h2 class="sect"><span>{t("mdl.inUseNow")}</span></h2>
    <div class="group">
      <button type="button" class="row choice on" onclick={() => cc && pick(cc, chosen.model)} disabled={models.saving || !cc}>
        {#if cc}{@render mark(cc.provider, initial(cc), tint(cc), "small", cc.catalog)}{/if}
        <span class="text"><span class="label">{modelName(chosen.model)}</span><small>{cc ? connectionName(cc) : ""}{#if modelName(chosen.model) !== chosen.model}{" · "}<span class="mono">{chosen.model}</span>{/if}</small></span>
        <span class="tick"><Icon name="check" size={18} stroke={2.4} /></span>
      </button>
    </div>
  {/if}
  {#each sections as s (s.c.id)}
    <h2 class="sect">
      {@render mark(s.c.provider, initial(s.c), tint(s.c), "small", s.c.catalog)}
      <span>{connectionName(s.c)}</span>
      <span class="count">
        {#if s.list.loading}{t("common.loading")}{:else if s.list.error}{t("mdl.noAnswer")}{:else}{t("mdl.nModels", { n: s.list.models.length })}{/if}
      </span>
    </h2>
    <div class="group">
      {#each s.rows as id (id)}
        {@const on = chosen?.conn === s.c.id && chosen?.model === id}
        {@const f = s.facts[id]}
        <button type="button" class="row choice" class:on onclick={() => pick(s.c, id)} disabled={models.saving}>
          <span class="text"><span class="label">{modelName(id)}</span>{#if modelName(id) !== id}<small class="mono">{id}</small>{/if}{#if f && (f.price_in != null || f.context_window)}<small class="facts">{#if f.price_in != null}<span>{f.price_in === 0 && !f.price_out ? t("cat.free") : t("mdl.price", { in: money(f.price_in), out: money(f.price_out ?? 0) })}</span>{/if}{#if f.context_window}<span>{t("ol.context", { n: tokens(f.context_window) })}</span>{/if}{#if f.tools === false}<span class="note">{t("ol.noTools")}</span>{/if}</small>{/if}{#if s.unlisted.has(id)}<small class="note">{t("mp.unlisted")}</small>{/if}</span>
          <span class="tick">{#if on}<Icon name="check" size={18} stroke={2.4} />{/if}</span>
        </button>
      {/each}
      {#if s.custom}
        <button type="button" class="row choice" onclick={() => pick(s.c, s.custom)}>
          <span class="text"><span class="label">{t("mdl.useTyped", { model: s.custom })}</span><small>{t("mdl.useTypedText")}</small></span>
        </button>
      {/if}
      {#if !s.rows.length && !s.custom && !s.list.loading}
        <p class="empty">{s.list.error ? serverText(s.list.error) : query.trim() ? t("mdl.noMatch") : t("mdl.noList")}</p>
      {/if}
      {#if s.c.provider === "ollama" && models.choosing?.kind !== "replace"}
        <button type="button" class="row add more" onclick={() => openOllama(s.c)}>
          <span class="text"><span class="label">{t("ol.more")}</span><small>{t("ol.moreText")}</small></span>
          <span class="chev"><Icon name="chevron" size={18} /></span>
        </button>
      {/if}
    </div>
  {/each}
  <button type="button" class="btn ghost wide" onclick={() => go("addProvider")}><Icon name="plus" size={16} /> {t("mdl.addProvider")}</button>

{:else if page === "ollama" && ol.conn}
  <div class="seg" role="tablist" aria-label={t("ol.more")}>
    <button type="button" role="tab" aria-selected={ol.tab === "cloud"} class:on={ol.tab === "cloud"} onclick={() => setTab("cloud")}><Icon name="cloud" size={16} /> {t("ol.cloud")}</button>
    <button type="button" role="tab" aria-selected={ol.tab === "download"} class:on={ol.tab === "download"} onclick={() => setTab("download")}><Icon name="download" size={16} /> {t("ol.toDownload")}</button>
  </div>
  {#if ol.tab === "cloud"}
    <p class="foot top">{t("ol.cloudLead")}</p>
    {#if ol.signin?.error}
      <div class="replace signin">
        <p>{serverText(ol.signin.error)}</p>
        {#if ol.signin.url}<a class="btn primary wide" href={ol.signin.url} target="_blank" rel="noopener noreferrer">{t("ol.signIn")}</a>{/if}
        <button type="button" class="btn ghost wide" onclick={() => useOllama(ol.signin.model, true)}>{t("ol.tryAgain")}</button>
      </div>
    {/if}
    <div class="group">
      {#if !ol.cloud || ol.cloud.loading}
        <p class="empty">{t("common.loading")}</p>
      {:else if ol.cloud.error}
        <p class="empty">{serverText(ol.cloud.error)}</p>
      {:else}
        {#each ol.cloud.models as m (m.id)}
          {@const on = chosen?.conn === ol.conn.id && chosen?.model === m.id}
          <button type="button" class="row choice" class:on onclick={() => useOllama(m.id, true)} disabled={models.saving || !!ol.signin?.checking || !m.tools}>
            <span class="text">
              <span class="label">{modelName(m.id)}{#if m.installed}<span class="tag">{t("ol.added")}</span>{/if}</span>
              {#if m.description}<small class="desc">{m.description}</small>{/if}
              <small class="facts">{#if m.usage}<span class="cost" title={t(`ol.usage.${m.usage}`)}>{#each [1, 2, 3, 4] as n}<b class:off={n > USAGE[m.usage]}>$</b>{/each}</span>{/if}{#if m.context}<span>{t("ol.context", { n: m.context })}</span>{/if}{#if m.images}<span>{t("ol.images")}</span>{/if}{#if !m.tools}<span>{t("ol.noTools")}</span>{/if}<span class="mono">{m.id}</span></small>
            </span>
            <span class="tick">{#if ol.signin?.checking === m.id}…{:else if on}<Icon name="check" size={18} stroke={2.4} />{/if}</span>
          </button>
        {/each}
      {/if}
    </div>
  {:else}
    <div class="searchbar">
      <div class="search">
        <Icon name="search" size={16} />
        <input bind:value={ol.query} oninput={typed} placeholder={t("ol.search")} aria-label={t("ol.search")} spellcheck="false" autocomplete="off" />
      </div>
    </div>
    <p class="foot top">{t("ol.downloadLead")}</p>
    <div class="group">
      {#each ol.lib?.models ?? [] as m (m.family)}
        <button type="button" class="row" onclick={() => openFamily(m)}>
          <span class="text">
            <span class="label">{m.family}{#if m.installed}<span class="tag">{t("ol.installed")}</span>{/if}</span>
            {#if m.description}<small class="desc">{m.description}</small>{/if}
            <small class="facts">{#each m.sizes as z}<span class="chip">{z}</span>{/each}{#if m.downloads}<span>{t("ol.downloads", { n: count(m.downloads) })}</span>{/if}</small>
          </span>
          <span class="chev"><Icon name="chevron" size={18} /></span>
        </button>
      {/each}
      {#if ol.lib?.loading}
        <p class="empty">{t("common.loading")}</p>
      {:else if ol.lib?.error}
        <p class="empty">{serverText(ol.lib.error)}</p>
      {:else if ol.lib && !ol.lib.models.length}
        <p class="empty">{t("mdl.noMatch")}</p>
      {/if}
    </div>
    {#if ol.lib?.more && !ol.lib.loading}
      <button type="button" class="btn ghost wide" onclick={() => searchLibrary(ol.lib.page + 1)}>{t("ol.moreResults")}</button>
    {/if}
  {/if}
  <p class="foot">{t("ol.source")} <a href="https://ollama.com/search" target="_blank" rel="noopener noreferrer">ollama.com</a></p>

{:else if page === "ollamaModel" && ol.family}
  {@const f = ol.family}
  {#if f.description}<p class="foot top">{f.description}</p>{/if}
  <h2 class="sect"><span>{t("ol.variants")}</span></h2>
  <div class="group">
    {#if !ol.tags || ol.tags.loading}
      <p class="empty">{t("common.loading")}</p>
    {:else if ol.tags.error}
      <p class="empty">{serverText(ol.tags.error)}</p>
    {:else}
      {#each shownTags.rows as tg (tg.id)}
        {@const job = ol.pulls[tg.id]}
        {@const on = chosen?.conn === ol.conn.id && (chosen?.model === tg.id || (tg.tag === "latest" && chosen?.model === f.family))}
        <div class="row variant" class:on>
          <span class="text">
            <span class="label"><b>{tg.tag}</b>{#if tg.recommended}<span class="tag">{t("ol.recommended")}</span>{/if}{#if tg.installed || job?.state === "done"}<span class="tag">{t("ol.installed")}</span>{/if}</span>
            <small class="facts">{#if tg.size}<span>{gb(tg)}</span>{/if}{#if tg.context}<span>{t("ol.context", { n: tg.context })}</span>{/if}{#if tg.images}<span>{t("ol.images")}</span>{/if}</small>
            {#if job?.state === "running"}
              <div class="dlbar" role="progressbar" aria-valuenow={percent(job)} aria-valuemin="0" aria-valuemax="100"><div class="fill" style:width="{percent(job)}%"></div></div>
              <small>{job.total ? t("ol.progress", { n: percent(job) }) : t("ol.preparing")}</small>
            {:else if job?.state === "failed"}
              <small class="note">{serverText(job.error || "")}</small>
            {/if}
          </span>
          {#if tg.installed || job?.state === "done"}
            <button type="button" class="btn small" class:primary={!on} onclick={() => useOllama(tg.id, false)} disabled={models.saving || on}>{on ? t("ol.inUse") : t("ol.use")}</button>
          {:else if job?.state === "running"}
            <button type="button" class="btn small ghost" onclick={() => cancelPull(tg)}>{t("common.cancel")}</button>
          {:else}
            <button type="button" class="btn small" onclick={() => download(tg)}><Icon name="download" size={15} /> {t("ol.download")}</button>
          {/if}
        </div>
      {/each}
      {#if !shownTags.rows.length}<p class="empty">{t("ol.noVariants")}</p>{/if}
    {/if}
  </div>
  {#if shownTags.hidden > 0 && !ol.all}
    <button type="button" class="btn ghost wide" onclick={() => (ol.all = true)}>{t("ol.allVariants", { n: shownTags.hidden })}</button>
  {/if}
  {#if cloudTags.length}
    <h2 class="sect"><span>{t("ol.alsoCloud")}</span></h2>
    <div class="group">
      {#each cloudTags as tg (tg.id)}
        <button type="button" class="row" onclick={() => useOllama(tg.id, true)} disabled={models.saving}>
          <span class="text"><span class="label">{tg.id}</span><small>{t("ol.noSpace")}</small></span>
          <span class="chev"><Icon name="cloud" size={18} /></span>
        </button>
      {/each}
    </div>
    {#if ol.signin?.error}
      <div class="replace signin">
        <p>{serverText(ol.signin.error)}</p>
        {#if ol.signin.url}<a class="btn primary wide" href={ol.signin.url} target="_blank" rel="noopener noreferrer">{t("ol.signIn")}</a>{/if}
      </div>
    {/if}
  {/if}
  <p class="foot">{t("ol.downloadWhere")} <a href={`https://ollama.com/library/${f.family}`} target="_blank" rel="noopener noreferrer">ollama.com/library/{f.family}</a></p>

{:else if page === "catalog"}
  <div class="searchbar">
    <div class="search">
      <Icon name="search" size={16} />
      <input bind:value={cat.query} oninput={typedCatalog} placeholder={t("cat.search")} aria-label={t("cat.search")} spellcheck="false" autocomplete="off" />
    </div>
  </div>
  <p class="foot top">{t("cat.lead")}</p>
  <div class="group">
    {#each cat.list ?? [] as e (e.id)}
      <button type="button" class="row" onclick={() => fromCatalog(e)} use:seen={e.id}>
        {@render mark(e.provider, e.name.slice(0, 1), TINTS[e.provider] ?? "#5b6472", "small", e.id)}
        <span class="text">
          <span class="label">{e.name}{#if catalogIn.has(e.id) || (e.how === "built-in" && data.connections.some((x) => x.provider === e.provider))}<span class="tag">{t("cat.added")}</span>{/if}</span>
          <small>{catalogLine(e)}</small>
        </span>
        <span class="chev"><Icon name="chevron" size={18} /></span>
      </button>
    {/each}
    {#if cat.loading && !cat.list}
      <p class="empty">{t("common.loading")}</p>
    {:else if cat.error}
      <p class="empty">{serverText(cat.error)}</p>
    {:else if cat.list && !cat.list.length}
      <p class="empty">{t("mdl.noMatch")}</p>
    {/if}
  </div>
  <p class="foot">{t("cat.source")} <a href="https://models.dev" target="_blank" rel="noopener noreferrer">models.dev</a></p>

{:else if page === "providers"}
  <div class="group">
    {#each data.connections as c (c.id)}
      {@const list = models.lists[c.id]}
      {@const uses = usedBy(c)}
      <div class="row prov">
        {@render mark(c.provider, initial(c), tint(c), "", c.catalog)}
        <span class="text">
          <span class="label">{connectionName(c)}
            {#each uses as u}<span class="tag">{u}</span>{/each}
          </span>
          <small>
            <span class="state" class:ok={list && !list.loading && !list.error} class:bad={list?.error}></span>
            {#if !list || list.loading}{t("mdl.checking")}{:else if list.error}{t("mdl.noAnswer")}{:else}{t("mdl.nModels", { n: list.models.length })}{/if}
            {#if c.base_url && c.provider !== "ollama"} · {serverName(c.base_url)}{/if}
          </small>
        </span>
        <button type="button" class="icon-btn" title={t("mdl.edit")} aria-label={t("mdl.editNamed", { name: connectionName(c) })}
          onclick={() => editConnection(c)} disabled={models.saving}><Icon name="edit" size={16} /></button>
        <button type="button" class="icon-btn" title={t("mdl.remove")} aria-label={t("mdl.removeNamed", { name: connectionName(c) })}
          onclick={() => removeConnection(c)} disabled={models.saving}><Icon name="trash" size={16} /></button>
      </div>
    {/each}
  </div>
  <p class="foot">{t("mdl.providersFoot")}</p>
  <button type="button" class="btn primary wide" onclick={() => go("addProvider")}><Icon name="plus" size={16} stroke={2.2} /> {t("mdl.addProvider")}</button>

{:else if page === "addProvider"}
  {#if !add.provider}
    <!-- The providers in use, big, on top (tap one to see or change its connection); then every
         provider as a logo, to add one more (another Ollama or local server too). -->
    {@const conns = data.connections ?? []}
    {@const shown = conns.length > 4 ? conns.slice(0, 3) : conns}
    {#if conns.length}
      <h3 class="addsect">{t("mdl.connectedNow")}</h3>
      <div class="linked">
        {#each shown as c (c.id)}
          {@const list = models.lists[c.id]}
          <button type="button" class="linked-card" onclick={() => editConnection(c, "addProvider")}>
            {@render mark(c.provider, initial(c), tint(c), "", c.catalog)}
            <span class="pname">{connectionName(c)}</span>
            <small><span class="state" class:ok={list && !list.loading && !list.error} class:bad={list?.error}></span>
              {#if !list || list.loading}{t("mdl.checking")}{:else if list.error}{t("mdl.noAnswer")}{:else}{t("mdl.nModels", { n: list.models.length })}{/if}</small>
            <span class="in-use"><Icon name="check" size={13} stroke={2.6} /></span>
          </button>
        {/each}
        {#if conns.length > 4}
          <button type="button" class="linked-card more" onclick={() => go("providers")}>
            <span class="pname">{t("mdl.nMore", { n: conns.length - 3 })}</span>
            <small>{t("mdl.seeAll")}</small>
          </button>
        {/if}
      </div>
      <h3 class="addsect">{t("mdl.addAnother")}</h3>
    {/if}
    <div class="logos">
      {#each addable as p (p.name)}
        {@const on = conns.some((c) => c.provider === p.name)}
        <button type="button" class="logo-tile" onclick={() => startAdd(p)} aria-label={on ? t("mdl.addAnotherNamed", { name: providerName(p.name) }) : providerName(p.name)}>
          <span class="logo-wrap">{@render mark(p.name, providerName(p.name).slice(0, 1), TINTS[p.name] ?? "#5b6472")}
            {#if on}<span class="in-use small"><Icon name="check" size={11} stroke={2.8} /></span>{/if}</span>
          <span class="tname">{providerName(p.name)}</span>
        </button>
      {/each}
      {#each pinned as e (e.id)}
        <button type="button" class="logo-tile" onclick={() => fromCatalog(e)} aria-label={e.name}>
          <span class="logo-wrap">{@render mark("custom", e.name.slice(0, 1), "#5b6472", "", e.id)}
            {#if catalogIn.has(e.id)}<span class="in-use small"><Icon name="check" size={11} stroke={2.8} /></span>{/if}</span>
          <span class="tname">{e.name}</span>
        </button>
      {/each}
    </div>
    <button type="button" class="row add allprov" onclick={openCatalog}>
      <span class="mark"><Icon name="search" size={20} /></span>
      <span class="text"><span class="label">{t("cat.all", { n: cat.total ?? "" })}</span><small>{t("cat.allText")}</small></span>
      <span class="chev"><Icon name="chevron" size={18} /></span>
    </button>
  {:else}
    {@const p = add.provider}
    {@const c = p.catalog}
    <div class="chosen">
      {@render mark(p.name, (c?.name ?? providerName(p.name)).slice(0, 1), TINTS[p.name] ?? "#5b6472", "", c?.id)}
      <span class="text"><b>{c?.name ?? providerName(p.name)}</b><small>{c ? catalogLine(c) : serverText(p.description)}</small></span>
      <button type="button" class="linkish" onclick={() => (add.provider = null)}>{t("mdl.other")}</button>
    </div>
    <div class="fields">
      {#if URL_PROVIDERS.includes(p.name) && (!c || c.local)}
        <label>
          <span class="flabel">{p.name === "custom" ? t("setup.serverUrl") : p.name === "ollama" ? t("setup.ollamaUrl") : t("setup.endpointUrl")}</span>
          <input bind:value={add.url} inputmode="url" spellcheck="false" autocomplete="off" placeholder={DEFAULT_URL[p.name] ?? "https://"} />
        </label>
      {/if}
      {#if p.name === "custom" && !c}
        <label>
          <span class="flabel">{t("mdl.serverName")}</span>
          <input bind:value={add.name} spellcheck="false" autocomplete="off" placeholder="strata" />
        </label>
      {/if}
      {#if p.needs_key}
        <label>
          <span class="flabel">{t("setup.apiKey")}</span>
          <input type="password" bind:value={add.key} autocomplete="off" spellcheck="false"
            placeholder={p.has_key ? t("setup.keySet", { name: p.key_env_var }) : p.key_env_var} />
        </label>
        {#if c?.doc}<a class="keylink" href={c.doc} target="_blank" rel="noopener noreferrer"><Icon name="external" size={14} /> {t("cat.docs", { name: c.name })}</a>{/if}
      {/if}
      <button type="button" class="btn-test" onclick={testAdd} disabled={add.probing}><Icon name="refresh" size={14} /> {add.probing ? t("setup.testing") : t("prof.test")}</button>
      {#if add.probe}
        <p class="probe" class:bad={!add.probe.ok}>
          <Icon name={add.probe.ok ? "check" : "alert"} size={15} />
          <span>{add.probe.ok ? (add.probe.models.length ? t("prof.working", { n: add.probe.models.length }) : t("prof.workingNoList")) : serverText(add.probe.error)}</span>
        </p>
        {#if add.probe.note}<p class="hint">{serverText(add.probe.note)}</p>{/if}
      {/if}
    </div>
    <button type="button" class="btn primary wide" onclick={saveAdd} disabled={models.saving}>{t("mdl.addIt")}</button>
  {/if}

{:else if page === "editProvider" && models.editing}
  {@const e = models.editing}
  {@const c = e.c}
  <div class="chosen">
    {@render mark(c.provider, initial(c), tint(c), "", c.catalog)}
    <span class="text"><b>{connectionName(c)}</b><small>{[providerShown(c.provider, null), ...usedBy(c)].join(" · ")}</small></span>
  </div>
  <div class="fields">
    <label>
      <span class="flabel">{t("mdl.providerName")}</span>
      <input bind:value={e.label} spellcheck="false" autocomplete="off" maxlength="40" placeholder={providerShown(c.provider, c.base_url)} />
    </label>
    {#if URL_PROVIDERS.includes(c.provider)}
      <label>
        <span class="flabel">{c.provider === "custom" ? t("setup.serverUrl") : c.provider === "ollama" ? t("setup.ollamaUrl") : t("setup.endpointUrl")}</span>
        <input bind:value={e.url} inputmode="url" spellcheck="false" autocomplete="off" placeholder={DEFAULT_URL[c.provider] ?? "https://"} />
      </label>
    {/if}
    {#if c.needs_key || c.has_key}
      <label>
        <span class="flabel">{t("setup.apiKey")}</span>
        <input type="password" bind:value={e.key} autocomplete="off" spellcheck="false"
          placeholder={c.has_key ? t("mdl.keyKept") : t("mdl.keyMissing")} />
      </label>
    {/if}
    <button type="button" class="btn-test" onclick={testEdit} disabled={e.probing}><Icon name="refresh" size={14} /> {e.probing ? t("setup.testing") : t("prof.test")}</button>
    {#if e.probe}
      <p class="probe" class:bad={!e.probe.ok}>
        <Icon name={e.probe.ok ? "check" : "alert"} size={15} />
        <span>{e.probe.ok ? (e.probe.models.length ? t("prof.working", { n: e.probe.models.length }) : t("prof.workingNoList")) : serverText(e.probe.error)}</span>
      </p>
    {/if}
  </div>
  <p class="foot">{t("mdl.editFoot")}</p>
  <button type="button" class="btn primary wide" onclick={saveEdit} disabled={models.saving}>{t("common.save")}</button>

{:else if page === "templates"}
  <p class="lead">{t("flow.intro")}</p>
  <div class="group">
    {#each templates() as tpl (tpl.id)}
      <button type="button" class="row" onclick={() => startTemplate(tpl)}>
        <span class="tile" style="--tint: #14a37f"><Icon name={tpl.id === "empty" ? "plus" : "flow"} size={16} stroke={2} /></span>
        <span class="text"><span class="label">{tpl.name}</span><small>{tpl.steps.map((s) => s.name).join(" → ")}</small></span>
        <span class="chev"><Icon name="chevron" size={15} /></span>
      </button>
    {/each}
  </div>

{:else if page === "flow" && models.draft}
  {@const d = models.draft}
  <div class="fields">
    <label>
      <span class="flabel">{t("flow.name")}</span>
      <input bind:value={d.name} maxlength="40" spellcheck="false" />
    </label>
  </div>
  <ol class="steps">
    {#each d.steps as step, i (i)}
      <li class="step">
        <span class="num">{i + 1}</span>
        <div class="card">
          <div class="head">
            <input class="sname" bind:value={step.name} maxlength="40" aria-label={t("flow.stepName")} />
            <span class="moves">
              <button type="button" class="icon-btn" disabled={i === 0} aria-label={t("flow.up")} title={t("flow.up")} onclick={() => moveStep(i, -1)}><Icon name="up" size={16} /></button>
              <button type="button" class="icon-btn" disabled={i === d.steps.length - 1} aria-label={t("flow.down")} title={t("flow.down")} onclick={() => moveStep(i, 1)}><Icon name="down" size={16} /></button>
              <button type="button" class="icon-btn" disabled={d.steps.length === 1} aria-label={t("flow.removeStep")} title={t("flow.removeStep")} onclick={() => d.steps.splice(i, 1)}><Icon name="trash" size={16} /></button>
            </span>
          </div>
          <button type="button" class="modelchip" onclick={() => chooseStepModel(i)}>
            <Icon name="bot" size={15} /><span>{modelName(stepModel(step))}</span><small>{connectionName(connectionOf(step.profile || "main"))}</small><Icon name="down" size={14} />
          </button>
          <textarea bind:value={step.does} rows="3" placeholder={t("flow.doesPlaceholder")} aria-label={t("flow.does")}></textarea>
          <label class="switch">
            <input type="checkbox" bind:checked={step.edits} />
            <span class="track"><span class="knob"></span></span>
            <span>{t("flow.edits")}</span>
          </label>
        </div>
      </li>
    {/each}
  </ol>
  {#if d.steps.length < 8}
    <button type="button" class="btn ghost wide" onclick={addStep}><Icon name="plus" size={16} /> {t("flow.addStep")}</button>
  {/if}
  <div class="actions">
    <button type="button" class="btn" onclick={() => saveDraft(false)} disabled={models.saving || !d.name.trim()}>{t("common.save")}</button>
    <button type="button" class="btn primary" onclick={() => saveDraft(true)} disabled={models.saving || !d.name.trim()}>{t("flow.saveUse")}</button>
  </div>
  {#if !d.isNew}
    <button type="button" class="btn danger wide" onclick={removeDraft} disabled={models.saving}><Icon name="trash" size={16} /> {t("flow.delete")}</button>
  {/if}
{/if}

<style>
  h2 {
    margin: 22px 14px 6px;
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    color: var(--muted);
  }
  h2.sect {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  h2 .count {
    margin-left: auto;
    font-weight: normal;
  }
  .lead,
  .hint {
    margin: 4px 4px 0;
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  .foot {
    margin: 8px 14px 0;
    color: var(--muted);
    font-size: var(--fs-sm);
    line-height: 1.45;
  }
  /* The three ways of working: big tappable cards, the chosen one lit. */
  .ways {
    display: grid;
    gap: 8px;
  }
  .way {
    position: relative;
    display: grid;
    grid-template-columns: auto 1fr auto;
    grid-template-rows: auto auto;
    column-gap: 12px;
    align-items: center;
    width: 100%;
    padding: 14px;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--bg-elev);
    color: var(--text);
    text-align: left;
    transition: border-color 0.15s var(--ease), background 0.15s var(--ease);
  }
  .way .tile {
    grid-row: 1 / 3;
  }
  .wtitle {
    font-size: var(--fs-md);
    font-weight: var(--fw-strong);
  }
  .wtext {
    grid-column: 2;
    color: var(--muted);
    font-size: var(--fs-sm);
    line-height: 1.4;
  }
  .way .radio {
    grid-column: 3;
    grid-row: 1 / 3;
  }
  .way.on {
    border-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 10%, var(--bg-elev));
  }
  .radio {
    display: grid;
    place-items: center;
    width: 22px;
    height: 22px;
    border-radius: 50%;
    border: 2px solid var(--border);
    color: #fff;
  }
  .way.on .radio,
  .radio.on {
    border-color: var(--accent);
    background: var(--accent);
  }
  .radio.small {
    flex: none;
    width: 20px;
    height: 20px;
  }
  .group {
    background: var(--bg-elev);
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    overflow: hidden;
  }
  .row {
    display: flex;
    align-items: center;
    gap: 12px;
    width: 100%;
    min-height: 52px;
    padding: 8px 14px;
    border: 0;
    border-top: 1px solid var(--border);
    background: none;
    color: var(--text);
    font-size: var(--fs-md);
    text-align: left;
  }
  .row:first-child {
    border-top: 0;
  }
  button.row:hover,
  .row .use:hover {
    background: var(--surface);
  }
  .row .text {
    flex: 1;
    min-width: 0;
    display: grid;
    gap: 2px;
  }
  .row small {
    color: var(--muted);
    font-size: var(--fs-sm);
    line-height: 1.35;
    overflow-wrap: anywhere;
  }
  .row .label {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
  }
  .row.add .label {
    color: var(--accent-fg);
    font-weight: var(--fw-medium);
  }
  .tile,
  .mark {
    flex: none;
    display: grid;
    place-items: center;
    width: 42px;
    height: 42px;
    border-radius: var(--radius);
    background: var(--tint);
    color: #fff;
    font-weight: var(--fw-strong);
    font-size: var(--fs-lg);
  }
  .tile.big {
    width: 40px;
    height: 40px;
    border-radius: var(--radius);
  }
  .row .note {
    color: var(--warn, var(--muted));
    font-size: var(--fs-xs);
  }
  .replace {
    display: flex;
    gap: 12px;
    align-items: flex-start;
    margin: 4px 0 14px;
    padding: 12px 14px;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg, 14px);
    background: var(--bg-elev);
  }
  .cancel {
    margin: -4px 0 12px;
  }
  .replace p {
    margin: 0;
    font-size: var(--fs-md);
    line-height: 1.45;
  }
  /* A logo sits on white, as the brands' kits show it (none allows putting it on a colour); a
     one-colour mark stays black. The same in the light and the dark theme. */
  .mark.logo {
    background: #fff;
    box-shadow: inset 0 0 0 1px rgb(0 0 0 / 0.08);
    color: #0d0d0d;
  }
  .mark img {
    width: 62%;
    height: 62%;
  }
  .mark.small {
    width: 28px;
    height: 28px;
    font-size: var(--fs-sm);
    border-radius: 8px;
  }
  .stack {
    display: flex;
  }
  .stack .mark {
    width: 32px;
    height: 32px;
    margin-left: -6px;
    border: 2px solid var(--bg-elev);
    border-radius: 50%;
    font-size: var(--fs-sm);
  }
  .stack .mark:first-child {
    margin-left: 0;
  }
  .row > .label {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    display: block;
  }
  .row .label.muted {
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  .mname {
    font-weight: var(--fw-medium);
    font-size: var(--fs-md);
    overflow-wrap: anywhere;
  }
  .mname.missing {
    color: var(--accent-fg);
  }
  .search input:not([type="checkbox"]) {
    border: 0;
    box-shadow: none;
    padding: 0;
    background: none;
  }
  .pick {
    display: grid;
    justify-items: end;
    min-width: 0;
    max-width: 50%;
    text-align: right;
  }
  .pick b {
    font-weight: var(--fw-medium);
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .pick .missing {
    color: var(--accent-fg);
  }
  .chev {
    display: inline-flex;
    color: var(--muted);
  }
  .tick {
    width: 20px;
    color: var(--accent-fg);
  }
  .choice.on {
    background: color-mix(in srgb, var(--accent) 8%, transparent);
  }
  .mono {
    font-family: var(--mono, monospace);
    font-size: var(--fs-xs) !important;
  }
  .flowrow {
    padding: 0 6px 0 0;
  }
  .flowrow .use {
    flex: 1;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 12px;
    min-height: 56px;
    padding: 8px 8px 8px 14px;
    border: 0;
    background: none;
    color: var(--text);
    text-align: left;
    font-size: var(--fs-md);
  }
  .tag {
    font-size: var(--fs-xs);
    padding: 1px 8px;
    border-radius: var(--r-full);
    border: 1px solid var(--accent);
    color: var(--accent-fg);
  }
  .state {
    display: inline-block;
    width: 7px;
    height: 7px;
    margin-right: 4px;
    border-radius: 50%;
    background: var(--muted);
    vertical-align: middle;
  }
  .state.ok {
    background: var(--ok);
  }
  .state.bad {
    background: var(--danger);
  }
  .empty {
    margin: 0;
    padding: 12px 14px;
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  /* The search box stays in sight; its strip hides the rows passing under it. */
  .searchbar {
    position: sticky;
    top: calc(52px + env(safe-area-inset-top, 0px));
    z-index: 2;
    margin: 0 -16px;
    padding: 4px 16px 8px;
    background: var(--surface);
  }
  .search {
    display: flex;
    align-items: center;
    gap: 8px;
    height: 46px;
    margin-top: 4px;
    padding: 0 14px;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--bg-elev);
    color: var(--muted);
  }
  .search input {
    flex: 1;
    min-width: 0;
    text-overflow: ellipsis;
    height: 100%;
    border: 0;
    background: none;
    outline: none;
    color: var(--text);
    font-size: var(--fs-md);
  }
  .wide {
    width: 100%;
    height: 46px;
    margin-top: 16px;
    justify-content: center;
    gap: 6px;
  }
  .addsect {
    margin: 18px 4px 8px;
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    color: var(--muted);
  }
  .addsect:first-child {
    margin-top: 4px;
  }
  .linked {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
  }
  .linked-card {
    position: relative;
    display: grid;
    justify-items: start;
    align-content: start;
    gap: 4px;
    min-width: 0;
    padding: 14px;
    border: 0;
    border-radius: 24px;
    background: var(--m-primary-container, var(--accent-soft));
    color: var(--m-on-primary-container, var(--text));
    text-align: left;
  }
  .linked-card .mark {
    width: 56px;
    height: 56px;
    border-radius: 16px;
    margin-bottom: 6px;
  }
  .linked-card .pname {
    max-width: 100%;
    font-size: var(--fs-lg);
    font-weight: var(--fw-medium);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .linked-card small {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: var(--fs-sm);
    opacity: 0.85;
  }
  .linked-card .in-use {
    top: 12px;
    right: 12px;
    bottom: auto;
  }
  .linked-card.more {
    align-content: center;
    justify-items: center;
    text-align: center;
  }
  .logos {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 14px 4px;
  }
  .logo-tile {
    display: grid;
    justify-items: center;
    align-content: start;
    gap: 6px;
    min-width: 0;
    padding: 4px 0;
    border: 0;
    border-radius: var(--radius);
    background: none;
    color: var(--text);
  }
  .logo-tile .mark {
    width: 60px;
    height: 60px;
    border-radius: 16px;
    font-size: var(--fs-2xl);
  }
  .tname {
    max-width: 100%;
    font-size: var(--fs-xs);
    text-align: center;
    line-height: 1.2;
    overflow-wrap: anywhere;
  }
  .logo-wrap {
    position: relative;
    display: inline-grid;
  }
  .in-use {
    position: absolute;
    right: -5px;
    bottom: -5px;
    width: 22px;
    height: 22px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    background: var(--accent);
    color: #fff;
    border: 2px solid var(--bg);
  }
  .in-use.small {
    width: 20px;
    height: 20px;
  }
  .chosen {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 14px;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--bg-elev);
  }
  .chosen .text {
    flex: 1;
    display: grid;
    gap: 2px;
    min-width: 0;
  }
  .chosen small {
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  .linkish {
    border: 0;
    background: none;
    color: var(--accent-fg);
    font-weight: var(--fw-medium);
    padding: 8px;
  }
  /* Context of a role's model */
  .row .value {
    color: var(--muted);
    font-size: var(--fs-sm);
    font-variant-numeric: tabular-nums;
  }
  .row.sub {
    min-height: 44px;
  }
  .ctxhead {
    display: grid;
    gap: 4px;
    margin: 4px 4px 0;
    font-size: var(--fs-sm);
    color: var(--text-2);
  }
  .ctxhead small {
    color: var(--muted);
  }
  .ctxown {
    display: flex;
    gap: 8px;
  }
  .ctxown input {
    flex: 1;
    height: 44px;
  }
  .ctxown .btn {
    flex: none;
  }
  .foot.warn {
    color: var(--warn, #b7791f);
  }
  .fields {
    display: grid;
    gap: 14px;
    margin-top: 16px;
  }
  .fields label {
    display: grid;
    gap: 6px;
  }
  .flabel {
    margin-left: 4px;
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    color: var(--text-2);
  }
  input:not([type="checkbox"]),
  textarea {
    width: 100%;
    padding: 0 14px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    color: var(--text);
    outline: none;
    font-size: var(--fs-md);
  }
  .fields input {
    height: 44px;
  }
  textarea {
    padding: 10px 12px;
    resize: vertical;
    font: inherit;
    font-size: var(--fs-sm);
    line-height: 1.45;
    background: var(--surface);
  }
  input:focus,
  textarea:focus {
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-soft);
  }
  .btn-test {
    justify-self: start;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 40px;
    padding: 0 14px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    color: var(--text);
    font-weight: var(--fw-medium);
  }
  .probe {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    margin: 0 4px;
    color: var(--ok);
    font-size: var(--fs-sm);
  }
  .probe.bad {
    color: var(--danger);
  }
  /* The flow editor: numbered steps on a line, one card each. */
  .steps {
    list-style: none;
    margin: 18px 0 0;
    padding: 0;
    display: grid;
    gap: 12px;
  }
  .step {
    position: relative;
    display: grid;
    grid-template-columns: 30px 1fr;
    gap: 10px;
  }
  .step:not(:last-child)::before {
    content: "";
    position: absolute;
    left: 14px;
    top: 34px;
    bottom: -12px;
    width: 2px;
    background: color-mix(in srgb, var(--accent) 35%, transparent);
  }
  .num {
    display: grid;
    place-items: center;
    width: 30px;
    height: 30px;
    margin-top: 10px;
    border-radius: 50%;
    background: var(--accent);
    color: #fff;
    font-weight: var(--fw-strong);
    font-size: var(--fs-sm);
  }
  .card {
    display: grid;
    gap: 10px;
    padding: 12px;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--bg-elev);
  }
  .head {
    display: flex;
    align-items: center;
    gap: 4px;
  }
  .sname {
    flex: 1;
    min-width: 0;
    height: 40px;
    padding: 0 8px !important;
    border-color: transparent !important;
    background: none !important;
    font-weight: var(--fw-strong);
  }
  .sname:focus {
    border-color: var(--accent) !important;
  }
  .moves {
    display: flex;
  }
  .modelchip {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 44px;
    padding: 0 12px;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--surface);
    color: var(--text);
    text-align: left;
  }
  .modelchip span {
    font-weight: var(--fw-medium);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .modelchip small {
    flex: 1;
    color: var(--muted);
    font-size: var(--fs-sm);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .switch {
    display: flex;
    align-items: center;
    gap: 10px;
    min-height: 36px;
    font-size: var(--fs-sm);
    color: var(--text-2);
    cursor: pointer;
  }
  .switch input {
    position: absolute;
    opacity: 0;
    pointer-events: none;
  }
  .track {
    position: relative;
    flex: none;
    width: 40px;
    height: 24px;
    border-radius: 12px;
    background: var(--surface-2, var(--border));
    transition: background 0.15s var(--ease);
  }
  .knob {
    position: absolute;
    top: 3px;
    left: 3px;
    width: 18px;
    height: 18px;
    border-radius: 50%;
    background: #fff;
    box-shadow: 0 1px 2px rgb(0 0 0 / 0.3);
    transition: transform 0.15s var(--ease);
  }
  .switch input:checked + .track {
    background: var(--accent);
  }
  .switch input:checked + .track .knob {
    transform: translateX(16px);
  }
  .switch input:focus-visible + .track {
    box-shadow: 0 0 0 3px var(--accent-soft);
  }
  .actions {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
    margin-top: 18px;
  }
  .actions .btn {
    height: 46px;
    justify-content: center;
  }
  .btn.danger {
    color: var(--danger);
    background: none;
    border: 0;
  }
  /* Ollama's catalog */
  .seg {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 4px;
    padding: 4px;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--bg-elev);
  }
  .seg button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    min-height: 42px;
    border: 0;
    border-radius: var(--radius);
    background: none;
    color: var(--muted);
    font-size: var(--fs-md);
    font-weight: var(--fw-medium);
  }
  .seg button.on {
    background: var(--accent);
    color: #fff;
  }
  .foot.top {
    margin: 12px 4px 10px;
  }
  .row .desc {
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .row .facts {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 10px;
    align-items: center;
  }
  .chip {
    display: inline-block;
    padding: 0 7px;
    border-radius: var(--r-full);
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--text);
    font-size: var(--fs-xs);
    line-height: 1.6;
  }
  .row.variant.on {
    background: color-mix(in srgb, var(--accent) 8%, transparent);
  }
  .btn.small {
    flex: none;
    min-height: 38px;
    padding: 0 14px;
    gap: 6px;
  }
  .dlbar {
    display: block;
    width: 100%;
    height: 6px;
    margin-top: 6px;
    border-radius: 3px;
    background: color-mix(in srgb, var(--text) 14%, transparent);
    overflow: hidden;
  }
  .dlbar .fill {
    display: block;
    height: 6px;
    background: var(--accent);
    transition: width 0.4s var(--ease);
  }
  .cost b {
    font-weight: var(--fw-strong);
    color: var(--text);
  }
  .cost b.off {
    color: var(--border);
  }
  .signin {
    flex-direction: column;
    align-items: stretch;
  }
  .signin .btn {
    text-align: center;
    text-decoration: none;
  }
  .allprov {
    margin-top: 14px;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--bg-elev);
  }
  .allprov .mark {
    background: var(--surface);
    color: var(--accent-fg);
  }
  .keylink {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: var(--fs-sm);
    color: var(--accent-fg);
  }
</style>
