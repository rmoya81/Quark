<script>
  import { onMount } from "svelte";
  import { app, toast, confirmAction, providerName, providerShown, modelName } from "../lib/store.svelte.js";
  import { core } from "../lib/core.js";
  import Icon from "./Icon.svelte";
  import { t } from "../lib/i18n.svelte.js";

  let data = $state(null); // the server's `profiles` answer
  let form = $state(null); // the profile being added or edited
  let probe = $state(null); // last connection test: { ok, models, error }
  let busy = $state(false);
  // main's address: the one Quark was started with, or the saved one for the same provider.
  let mainUrl = $derived(app.setup?.flags?.base_url || (app.setup?.provider === data?.main?.provider ? app.setup?.base_url : null));
  let duoWorker = $state("");
  let duoExpert = $state("main");
  let section;

  async function load() {
    try {
      data = await core.request("profiles");
      duoWorker = data.duo.worker || "";
      duoExpert = data.duo.expert || "main";
    } catch (err) {
      toast(err.message, "error");
    }
  }

  onMount(async () => {
    await load();
    if (app.focusProfiles) {
      app.focusProfiles = false;
      section?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  });

  function preset(provider) {
    return data?.presets.find((p) => p.provider === provider);
  }

  function startAdd() {
    const first = data.presets[0];
    form = { previous: null, name: "", provider: first.provider, base_url: first.base_url || "", model: "", context_window: "", api_key: "", has_key: false };
    probe = null;
  }

  function startEdit(p) {
    form = {
      previous: p.name, name: p.name, provider: p.provider, base_url: p.base_url || "", model: p.model || "",
      context_window: p.context_window || "", api_key: "", has_key: p.has_key,
    };
    probe = null;
  }

  // "main" is the provider Quark starts with: its settings live at the top of the config,
  // so the form starts from what is saved there (a flag may override some of them for this run).
  function startEditMain() {
    const m = data.main, saved = m.saved || {};
    form = {
      previous: "main", name: "main", main: true, provider: saved.provider || m.provider, base_url: saved.base_url || "",
      model: saved.model || m.model || "", context_window: m.context_window || saved.context_window || "", api_key: "", has_key: m.has_key,
    };
    probe = null;
  }

  // 32768 → 32, 128000 → 128: the way the chips and model pages write them.
  function shortTokens(c) {
    return c % 1000 === 0 ? c / 1000 : Math.round(c / 1024);
  }

  function choosePreset(provider) {
    form.provider = provider;
    form.base_url = preset(provider)?.base_url || "";
    form.model = "";
    probe = null;
  }

  function spec() {
    return {
      provider: form.provider,
      base_url: form.base_url.trim() || null,
      model: form.model.trim() || null,
      context_window: form.context_window ? Number(form.context_window) : null,
    };
  }

  async function test() {
    busy = true;
    try {
      probe = await core.request("profile.test", { spec: spec(), api_key: form.api_key.trim() || null });
      if (probe.base_url) form.base_url = probe.base_url;
      if (probe.ok && probe.models.length && !form.model) {
        const local = probe.models.length === 1 ? probe.models[0] : null;
        if (local) pickModel(local.id);
      }
      if (probe.ok && !form.name) form.name = suggestName();
    } catch (err) {
      probe = { ok: false, models: [], error: err.message };
    } finally {
      busy = false;
    }
  }

  function pickModel(id) {
    form.model = id;
    const info = probe?.models.find((m) => m.id === id);
    if (info?.context_window && !form.context_window) form.context_window = info.context_window;
  }

  function suggestName() {
    const taken = new Set(data.profiles.map((p) => p.name));
    const local = form.provider === "custom" && /\/\/(localhost|127\.|0\.0\.0\.0)/.test(form.base_url);
    let base = local ? "local" : (form.model || form.provider).split("/").pop().split(":")[0].replace(/[^A-Za-z0-9_.-]/g, "-").slice(0, 30);
    let name = base, n = 2;
    while (taken.has(name) || name === "main") name = `${base}-${n++}`;
    return name;
  }

  async function save(event) {
    event.preventDefault();
    busy = true;
    try {
      data = await core.request("profile.save", {
        name: form.name.trim() || suggestName(),
        spec: spec(),
        api_key: form.api_key.trim() || null,
        previous: form.previous,
      });
      toast(form.main ? t("prof.mainSaved") : t("prof.saved", { name: form.name.trim() || suggestName() }));
      form = null;
    } catch (err) {
      toast(err.message, "error");
    } finally {
      busy = false;
    }
  }

  async function remove(p) {
    if (!(await confirmAction(t("prof.confirmDelete", { name: p.name })))) return;
    try {
      data = await core.request("profile.remove", { name: p.name });
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function use(name) {
    try {
      const result = await core.request("profile.use", { name });
      data = result;
      toast(result.message);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function applyDuo(enabled = true) {
    busy = true;
    try {
      const result = await core.request("duo.set", { worker: enabled ? duoWorker || null : null, expert: duoExpert, enabled });
      data = result;
      duoWorker = data.duo.worker || "";
      toast(enabled && duoWorker ? t("prof.duoOnToast", { worker: duoWorker, expert: duoExpert }) : t("prof.duoOff"));
    } catch (err) {
      toast(err.message, "error");
    } finally {
      busy = false;
    }
  }
</script>

<div class="panel" bind:this={section}>
  <header>
    <div>
      <h2>{t("prof.title")}</h2>
      <p>{t("prof.intro1")} <code>/provider</code>{t("prof.intro2")}</p>
    </div>
    {#if !form}
      <button type="button" class="btn primary" onclick={startAdd} disabled={!data}><Icon name="plus" size={15} /> {t("prof.add")}</button>
    {/if}
  </header>

  {#if !data}
    <p class="hint">{t("common.loading")}</p>
  {:else}
    {#if form}
      <form class="editor" onsubmit={save}>
        <h3>{form.previous ? t("prof.edit", { name: form.previous }) : t("prof.new")}</h3>
        {#if form.main}
          <p class="hint">{t("prof.mainHint")}</p>
          {#if data.main.locked?.length}<p class="hint warn">{t("prof.mainLocked", { what: data.main.locked.map((k) => t(`prof.field.${k}`)).join(", ") })}</p>{/if}
        {/if}
        <div class="presets">
          {#each data.presets as p (p.provider)}
            <button type="button" class="chip" class:active={form.provider === p.provider} onclick={() => choosePreset(p.provider)} title={p.label}>
              {p.label.split(" (")[0]}
            </button>
          {/each}
        </div>
        <p class="hint">{preset(form.provider)?.label ?? form.provider}</p>
        <div class="grid">
          {#if form.provider === "custom" || form.provider === "ollama" || preset(form.provider)?.base_url || form.base_url}
            <label class="wide">
              <span class="label">{t("prof.serverUrl")}</span>
              <input bind:value={form.base_url} placeholder="http://127.0.0.1:8080/v1" spellcheck="false" />
            </label>
          {/if}
          {#if preset(form.provider)?.key}
            <label class="wide">
              <span class="label"><Icon name="key" size={14} /> {t("setup.apiKey")}</span>
              <input type="password" bind:value={form.api_key} autocomplete="off" spellcheck="false"
                placeholder={form.has_key ? t("prof.keySaved") : t("prof.keyWhere")} />
            </label>
          {/if}
          <label class="wide">
            <span class="label">{t("setup.model")}</span>
            <input bind:value={form.model} placeholder={t("prof.modelPlaceholder")} spellcheck="false" list="profile-models" />
            <datalist id="profile-models">
              {#each probe?.models ?? [] as m (m.id)}<option value={m.id}></option>{/each}
            </datalist>
          </label>
          <label>
            <span class="label">{t("prof.context")}</span>
            <input type="number" min="2000" step="1" bind:value={form.context_window} placeholder={t("prof.contextPlaceholder")} />
          </label>
          {#if !form.main}
            <label>
              <span class="label">{t("prof.name")}</span>
              <input bind:value={form.name} placeholder={suggestName()} spellcheck="false" />
            </label>
          {/if}
        </div>
        <div class="choices">
          {#each data.context_choices as c (c)}
            <button type="button" class="chip small" class:active={Number(form.context_window) === c} onclick={() => (form.context_window = c)}>
              {shortTokens(c)}k
            </button>
          {/each}
        </div>
        {#if probe}
          <div class="probe" class:bad={!probe.ok}>
            <Icon name={probe.ok ? "check" : "alert"} size={15} />
            {#if probe.ok}
              {probe.models.length ? t("prof.working", { n: probe.models.length }) : t("prof.workingNoList")}
            {:else}
              {probe.error}
            {/if}
          </div>
          {#if probe.note}<p class="hint">{probe.note}</p>{/if}
          {#if probe.ok && probe.models.length > 1}
            <div class="models">
              {#each probe.models.slice(0, 30) as m (m.id)}
                <button type="button" class="chip small" class:active={form.model === m.id} onclick={() => pickModel(m.id)}>{m.id}</button>
              {/each}
            </div>
          {/if}
        {/if}
        <footer>
          <button type="button" class="btn ghost" onclick={() => (form = null)}>{t("common.cancel")}</button>
          <span class="spacer"></span>
          <button type="button" class="btn" onclick={test} disabled={busy}><Icon name="refresh" size={14} /> {t("prof.test")}</button>
          <button type="submit" class="btn primary" disabled={busy}>{t("prof.save")}</button>
        </footer>
      </form>
    {/if}

    <div class="list">
      <div class="row main">
        <div class="who">
          <span class="nm"><b>main</b>
            {#if data.duo.active && data.duo.expert === "main"}<span class="tag expert">{t("prof.role.expert")}</span>{/if}
            {#if data.current === "main" && !data.duo.active}<span class="tag on">{t("prof.inUse")}</span>{/if}
          </span>
          <small title={t("prof.howStarted")}>{providerShown(data.main.provider, mainUrl)} · {modelName(data.main.model)}{#if data.main.context_window}{" · "}{t("prof.ctxShort", { n: shortTokens(data.main.context_window) })}{/if}</small>
        </div>
        <div class="acts">
          {#if data.current !== "main" || data.duo.active}<button type="button" class="btn small" onclick={() => use("main")}>{t("prof.use")}</button>{/if}
          <button type="button" class="icon-btn" title={t("common.edit")} aria-label={t("prof.edit", { name: "main" })} onclick={startEditMain}><Icon name="edit" size={15} /></button>
        </div>
      </div>
      {#each data.profiles as p (p.name)}
        <div class="row">
          <div class="who">
            <span class="nm"><b>{p.name}</b>
              {#if p.role}<span class="tag {p.role}">{t(`prof.role.${p.role}`)}</span>{/if}
              {#if p.current && !data.duo.active}<span class="tag on">{t("prof.inUse")}</span>{/if}
            </span>
            <small title={p.base_url || ""}>{providerShown(p.provider, p.base_url)} · {p.model ? modelName(p.model) : t("prof.defaultModel")}</small>
          </div>
          <div class="acts">
            {#if !p.current || data.duo.active}<button type="button" class="btn small" onclick={() => use(p.name)}>{t("prof.use")}</button>{/if}
            <button type="button" class="icon-btn" title={t("common.edit")} aria-label={t("common.edit")} onclick={() => startEdit(p)}><Icon name="edit" size={15} /></button>
            <button type="button" class="icon-btn" title={t("common.delete")} aria-label={t("common.delete")} onclick={() => remove(p)}><Icon name="trash" size={15} /></button>
          </div>
        </div>
      {/each}
      {#if !data.profiles.length}<p class="hint">{t("prof.none")}</p>{/if}
    </div>

    <section class="duo">
      <h3>{t("prof.duoTitle")}</h3>
      <p class="hint">
        {t("prof.duoText1")} <code>/expert</code> {t("prof.duoText2")}
      </p>
      <!-- Choices as rows, not the phone's own pop-up list: one line each, the model under it. -->
      <h4>{t("prof.worker")}</h4>
      <div class="pick" role="radiogroup" aria-label={t("prof.worker")}>
        <button type="button" class="opt" role="radio" aria-checked={duoWorker === ""} onclick={() => (duoWorker = "")}>
          <span><b>{t("prof.nobody")}</b><small>{t("prof.duoOff")}</small></span>{#if duoWorker === ""}<Icon name="check" size={18} stroke={2.4} />{/if}
        </button>
        {#each data.profiles as p (p.name)}
          <button type="button" class="opt" role="radio" aria-checked={duoWorker === p.name} onclick={() => (duoWorker = p.name)}>
            <span><b>{p.name}</b><small>{p.model ? modelName(p.model) : providerName(p.provider)}</small></span>{#if duoWorker === p.name}<Icon name="check" size={18} stroke={2.4} />{/if}
          </button>
        {/each}
      </div>
      <h4>{t("prof.expert")}</h4>
      <div class="pick" role="radiogroup" aria-label={t("prof.expert")}>
        <button type="button" class="opt" role="radio" aria-checked={duoExpert === "main"} onclick={() => (duoExpert = "main")}>
          <span><b>main</b><small>{modelName(data.main.model)}</small></span>{#if duoExpert === "main"}<Icon name="check" size={18} stroke={2.4} />{/if}
        </button>
        {#each data.profiles as p (p.name)}
          <button type="button" class="opt" role="radio" aria-checked={duoExpert === p.name} onclick={() => (duoExpert = p.name)}>
            <span><b>{p.name}</b><small>{p.model ? modelName(p.model) : providerName(p.provider)}</small></span>{#if duoExpert === p.name}<Icon name="check" size={18} stroke={2.4} />{/if}
          </button>
        {/each}
      </div>
      <footer>
        <span class="state">{data.duo.active ? t("prof.duoOn") : t("prof.duoOff")}</span>
        <span class="spacer"></span>
        {#if data.duo.active}<button type="button" class="btn ghost" onclick={() => applyDuo(false)} disabled={busy}>{t("prof.turnOff")}</button>{/if}
        <button type="button" class="btn primary" onclick={() => applyDuo(true)} disabled={busy || !duoWorker}>{t("prof.saveApply")}</button>
      </footer>
    </section>
  {/if}
</div>

<style>
  .panel {
    width: min(680px, 100%);
    background: var(--bg-elev);
    border: 1px solid var(--border);
    border-radius: var(--r-xl);
    box-shadow: var(--shadow);
    padding: 24px 28px;
    scroll-margin-top: 20px;
  }
  header {
    display: flex;
    gap: 14px;
    align-items: flex-start;
    justify-content: space-between;
    margin-bottom: 16px;
  }
  header .btn {
    white-space: nowrap;
    flex-shrink: 0;
  }
  /* Same roles as the rest of Settings: card title, section title, help. */
  h2 {
    margin: 0;
    font-size: var(--fs-lg);
    font-weight: var(--fw-strong);
  }
  header p,
  .hint {
    margin: 4px 0 0;
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  h3 {
    font-size: var(--fs-md);
    font-weight: var(--fw-strong);
    margin: 0 0 6px;
  }
  .editor {
    border: 1px solid var(--accent);
    border-radius: var(--radius-lg);
    padding: 16px;
    margin-bottom: 16px;
    background: var(--surface);
  }
  .presets,
  .choices,
  .models {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .choices,
  .models {
    margin-top: 8px;
  }
  .chip {
    height: 30px;
    padding: 0 10px;
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    font-size: var(--fs-sm);
  }
  .chip.small {
    height: 26px;
    font-size: var(--fs-xs);
  }
  .chip.active {
    border-color: var(--accent);
    background: var(--accent-soft);
  }
  .grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
    margin-top: 12px;
  }
  .grid label {
    display: grid;
    gap: 6px;
  }
  .wide {
    grid-column: 1 / -1;
  }
  .label {
    display: flex;
    gap: 6px;
    align-items: center;
    font-weight: var(--fw-medium);
    font-size: var(--fs-sm);
  }
  input,
  select {
    height: 36px;
    width: 100%;
    padding: 0 10px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    font-size: var(--fs-sm);
    color: var(--text);
    outline: none;
  }
  input:focus,
  select:focus {
    border-color: var(--accent);
  }
  .probe {
    display: flex;
    overflow-wrap: anywhere;
    gap: 8px;
    align-items: center;
    margin-top: 12px;
    padding: 8px 10px;
    border-radius: var(--radius);
    font-size: var(--fs-sm);
    color: var(--ok);
    background: color-mix(in srgb, var(--ok) 10%, transparent);
  }
  .probe.bad {
    color: var(--danger);
    background: color-mix(in srgb, var(--danger) 10%, transparent);
  }
  footer {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    margin-top: 14px;
  }
  /* The duo's state on its own line when the buttons need the width. */
  .duo footer .state {
    flex: 1 0 100%;
  }
  .duo footer .spacer {
    display: none;
  }
  .duo footer .btn {
    flex: 1;
  }
  .spacer {
    flex: 1;
  }
  .list {
    display: grid;
    gap: 6px;
    margin-bottom: 20px;
  }
  /* Name, tags and buttons on the first line; provider and model on the whole second line, so a
     long model name is read whole instead of cut. */
  .row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    column-gap: 10px;
    row-gap: 2px;
    padding: 10px 12px;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--surface);
  }
  .who {
    display: contents;
  }
  .nm {
    grid-column: 1;
    grid-row: 1;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 4px 8px;
    min-width: 0;
  }
  .acts {
    grid-column: 2;
    grid-row: 1;
  }
  .who small {
    grid-column: 1 / -1;
    grid-row: 2;
    color: var(--muted);
    font-size: var(--fs-sm);
    overflow-wrap: anywhere;
  }
  .tags,
  .acts {
    display: flex;
    gap: 6px;
    align-items: center;
  }
  .tag {
    font-size: var(--fs-xs);
    padding: 2px 8px;
    border-radius: var(--r-full);
    border: 1px solid var(--border);
    color: var(--muted);
  }
  .tag.worker {
    color: var(--ok);
    border-color: var(--ok);
  }
  .tag.expert,
  .tag.on {
    color: var(--accent-fg);
    border-color: var(--accent);
  }
  .btn.small {
    height: 28px;
    padding: 0 10px;
    font-size: var(--fs-xs);
  }
  .state {
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  code {
    font-family: var(--mono);
    font-size: var(--fs-xs);
  }
  h4 {
    margin: 14px 4px 6px;
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    color: var(--muted);
  }
  .pick {
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--bg-elev);
    overflow: hidden;
  }
  .opt {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    min-height: 48px;
    padding: 8px 14px;
    border: 0;
    border-top: 1px solid var(--border);
    background: none;
    color: var(--accent-fg);
    text-align: left;
  }
  .opt:first-child {
    border-top: 0;
  }
  .opt span {
    flex: 1;
    min-width: 0;
    display: grid;
  }
  .opt b {
    font-weight: var(--fw-medium);
    color: var(--text);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .opt small {
    color: var(--muted);
    font-size: var(--fs-sm);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  /* The intro takes the whole width; the Add button goes under it when there's no room. */
  header {
    flex-wrap: wrap;
  }
  header > div {
    flex: 1 1 260px;
  }
  @media (max-width: 620px) {
    .grid {
      grid-template-columns: 1fr;
    }
  }
</style>
