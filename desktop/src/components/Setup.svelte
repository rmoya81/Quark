<script>
  import { app, saveSetup, closeSetup, closeWorkspace, baseName, providerName, providerShown, serverName, modelName, setTheme } from "../lib/store.svelte.js";
  import Logo from "./Logo.svelte";
  import Icon from "./Icon.svelte";
  import Models from "./Models.svelte";
  import { models, ol, loadModels, connectionName } from "../lib/models.svelte.js";
  import Permissions from "./Permissions.svelte";
  import { core } from "../lib/core.js";
  import { t, i18n, LANGUAGES, setLanguage, serverText } from "../lib/i18n.svelte.js";

  const setup = app.setup ?? { providers: [] };
  // The first-time screen only before Quark ever ran; opened from the chat it is Settings,
  // even when the model comes from --model flags and nothing was saved.
  const firstRun = !setup.configured && !app.info?.ready;
  let allProviders = $state(firstRun);


  // What the computer started Quark with (--provider/--model/--base-url). The form shows that,
  // so it never says "Anthropic" while Quark runs something else; the note says it in words.
  const started = setup.flags ?? {};
  const startedWith = $derived(started.base_url ? serverName(started.base_url) : started.provider ? providerName(started.provider) : "");
  const startedShort = $derived(started.base_url ? serverName(started.base_url, true) : startedWith);
  const fixed = $derived(
    started.model
      ? startedWith
        ? t("setup.fixedModel", { model: modelName(started.model), provider: startedWith })
        : t("setup.fixedModelOnly", { model: modelName(started.model) })
      : startedWith ? t("setup.fixedServer", { provider: startedWith }) : "",
  );
  let provider = $state(started.provider || setup.provider || "anthropic");
  let model = $state(started.model || setup.model || "");
  const savedProvider = started.provider || setup.provider || "anthropic";
  let apiKey = $state("");
  let showKey = $state(false);
  // Every provider keeps its own name in the list ("openai" pointed at Ollama's address is still
  // OpenAI, so Ollama never shows up twice). The address it was given is kept and shown instead.
  const URL_PROVIDERS = ["ollama", "custom", "azure", "cloudflare"];
  // The address that goes with the provider in use: the one Quark was started with, else the saved one.
  const savedUrl = started.base_url || (setup.provider === savedProvider ? setup.base_url : null) || "";
  const redirected = (name) => name === savedProvider && savedUrl && !URL_PROVIDERS.includes(name);
  const takesUrl = (name) => URL_PROVIDERS.includes(name) || redirected(name);
  let baseUrl = $state(savedUrl);
  let toolMode = $state(setup.tool_mode || "progressive");
  let shellMode = $state(setup.shell_mode || "ask");
  let saving = $state(false);
  // A question of Quark's waits in the chat (a command or an edit to allow).
  let waitingAnswer = $derived(
    app.busy && app.timeline.some((i) => i.kind === "assistant" && !i.done && i.blocks?.some((b) => (b.type === "approval" ? b : b.approval)?.state === "pending")),
  );
  // On a first run the failed start (no key yet) is expected: nothing to alarm anyone about.
  let error = $state(app.info?.ready || firstRun ? null : app.error);

  let current = $derived(setup.providers.find((p) => p.name === provider));
  let modelPlaceholder = $derived(current?.default_model || t("setup.modelName"));

  function choose(name) {
    if (name !== provider) {
      model = name === savedProvider ? started.model || setup.model || "" : "";
      baseUrl = name === savedProvider ? savedUrl : "";
      probe = null;
    }
    provider = name;
    apiKey = "";
  }

  // "Test the connection" for a server at an address: lists its models and, from WSL, finds a
  // server that runs on Windows (the answer then carries the address that works).
  let probe = $state(null);
  let probing = $state(false);
  async function test() {
    probing = true;
    try {
      probe = await core.request("profile.test", {
        spec: { provider, base_url: baseUrl.trim() || null, model: model.trim() || null },
        api_key: apiKey.trim() || null,
      });
      if (probe.base_url) baseUrl = probe.base_url;
      if (probe.ok && probe.models.length === 1 && !model.trim()) model = probe.models[0].id;
    } catch (err) {
      probe = { ok: false, models: [], error: err.message };
    } finally {
      probing = false;
    }
  }

  // Calm Settings: one short page of grouped rows; each row opens its own page. The first run
  // goes straight to the model, which is the one thing Quark can't start without.
  let page = $state(firstRun ? "model" : app.setupPage || "home");
  app.setupPage = null;
  if (!firstRun) loadModels();
  const TITLES = { model: "setup.model", provider: "setup.provider", tools: "setup.tools", shell: "setup.shellCommands", lang: "setup.language",
    theme: "setup.theme", perms: "perm.title", about: "setup.about", models: "mdl.title", providers: "mdl.providers",
    addProvider: "mdl.addProvider", editProvider: "mdl.editProvider", templates: "flow.new", flow: "flow.title", ollama: "ol.more", catalog: "cat.title", context: "ctx.title" };
  // Settings › Models has pages of its own; Back goes to the one it came from.
  const MODEL_PAGES = ["models", "providers", "choose", "addProvider", "editProvider", "templates", "flow", "ollama", "ollamaModel", "catalog", "context"];
  function parentOf(name) {
    if (name === "choose") return models.choosing?.kind === "step" ? "flow" : models.choosing?.from || "models";
    if (name === "addProvider") return models.choosing ? "choose" : "providers";
    if (name === "editProvider") return models.editing?.from || "providers";
    if (name === "templates" || name === "flow" || name === "context") return "models";
    if (name === "ollama") return models.choosing ? "choose" : "providers";
    if (name === "ollamaModel") return "ollama";
    if (name === "catalog") return "addProvider";
    return "home";
  }
  // The back button shows its word only when the whole word fits; a cut word («Prove…») reads
  // worse than the arrow alone, which keeps its name for screen readers.
  function wholeLabel(node) {
    const check = () => {
      const label = node.querySelector(".blabel");
      if (!label) return;
      node.classList.remove("arrow-only");
      if (label.scrollWidth > label.clientWidth + 1) node.classList.add("arrow-only");
    };
    const watch = new ResizeObserver(check);
    watch.observe(node.parentElement);
    queueMicrotask(check);
    return { update: () => queueMicrotask(check), destroy: () => watch.disconnect() };
  }

  function backLabel(name) {
    const to = parentOf(name);
    return { choose: "mdl.back", flow: "flow.title", providers: "mdl.providers", ollama: "ol.toDownload", addProvider: "mdl.addProvider" }[to] ?? "mdl.title";
  }
  function back() {
    if (!MODEL_PAGES.includes(page)) return cancel();
    const to = parentOf(page);
    if (page === "choose") models.choosing = null;
    if (page === "flow") models.draft = null;
    open(to);
  }
  function pageTitle() {
    if (page === "choose") {
      const c = models.choosing;
      if (c?.kind === "step") return models.draft?.steps[c.index]?.name || t("flow.step", { n: c.index + 1 });
      if (c?.kind === "replace") return t("mdl.removeNamed", { name: connectionName(c.conn) });
      return c ? t(`mdl.role.${c.role}`) : t("setup.model");
    }
    if (page === "flow") return models.draft?.isNew ? t("flow.new") : t("flow.title");
    if (page === "ollamaModel") return ol.family?.family || "Ollama";
    return t(TITLES[page]);
  }
  // What the Models row says: the one model, "Worker + expert", or the flow in use.
  let modelsValue = $derived.by(() => {
    const d = models.data;
    if (!d) return modelName(started.model || model || current?.default_model || "");
    if (d.way === "flow") return d.flow;
    if (d.way === "duo") return t("mdl.way.duo");
    return modelName(d.roles.main?.model ?? "");
  });
  const THEMES = ["system", "light", "dark"];
  let languageName = $derived(LANGUAGES.find(([code]) => code === i18n.lang)?.[1] ?? i18n.lang);
  function cancel() {
    provider = savedProvider;
    model = started.model || setup.model || "";
    baseUrl = savedUrl;
    probe = null;
    apiKey = "";
    toolMode = setup.tool_mode || "progressive";
    shellMode = setup.shell_mode || "ask";
    error = null;
    open("home");
  }
  function open(name) {
    page = name;
    document.querySelector(".setup")?.scrollTo(0, 0);
  }

  async function save(event) {
    event?.preventDefault();
    if ((provider === "custom" || provider === "cloudflare") && !baseUrl.trim()) {
      error = t("setup.needsUrl");
      open("provider");
      return;
    }
    saving = true;
    error = null;
    try {
      await saveSetup({
        provider,
        model: model.trim() || current?.default_model,
        api_key: apiKey.trim(),
        // The address stays with its provider: saving the model never drops "openai"'s address.
        base_url:
          provider === "ollama"
            ? baseUrl.trim() || "http://localhost:11434/v1"
            : takesUrl(provider)
              ? baseUrl.trim() || null
              : null,
        tool_mode: toolMode,
        shell_mode: shellMode,
      });
    } catch (err) {
      error = err.message;
    } finally {
      saving = false;
    }
  }


  const TOOL_MODES = [
    { id: "progressive", label: "setup.tools.progressive", text: "setup.tools.progressiveText" },
    { id: "default", label: "setup.tools.default", text: "setup.tools.defaultText" },
    { id: "minimal", label: "setup.tools.minimal", text: "setup.tools.minimalText" },
  ];
  const SHELL_MODES = [
    { id: "ask", label: "setup.shell.ask", text: "setup.shell.askText" },
    { id: "auto", label: "setup.shell.auto", text: "setup.shell.autoText" },
    { id: "off", label: "setup.shell.off", text: "setup.shell.offText" },
  ];
</script>

{#snippet row(icon, tint, label, value, to)}
  <button type="button" class="row" onclick={() => open(to)}>
    <span class="tile" style="--tint: {tint}"><Icon name={icon} size={15} stroke={2} /></span>
    <span class="label">{label}</span>
    {#if value}<span class="value">{value}</span>{/if}
    <span class="chev"><Icon name="chevron" size={15} /></span>
  </button>
{/snippet}

{#snippet choices(list, chosen, pick)}
  <div class="group" role="radiogroup">
    {#each list as m (m.id)}
      <button type="button" class="row choice" role="radio" aria-checked={chosen === m.id} onclick={() => pick(m.id)}>
        <span class="text"><span class="label">{m.label}</span>{#if m.text}<small>{m.text}</small>{/if}</span>
        <span class="tick">{#if chosen === m.id}<Icon name="check" size={18} stroke={2.4} />{/if}</span>
      </button>
    {/each}
  </div>
{/snippet}

<div class="setup" data-tauri-drag-region>
  <div class="bar" data-tauri-drag-region>
    {#if MODEL_PAGES.includes(page) && parentOf(page) !== "home"}
      <span class="left"><button type="button" class="back" use:wholeLabel={page} onclick={back} aria-label={t(backLabel(page))}><span class="flip"><Icon name="chevron" size={20} /></span><span class="blabel">{t(backLabel(page))}</span></button></span>
    {:else if page !== "home" && !firstRun}
      <span class="left"><button type="button" class="back" use:wholeLabel={page} onclick={back} aria-label={t("side.settings")}><span class="flip"><Icon name="chevron" size={20} /></span><span class="blabel">{t("side.settings")}</span></button></span>
    {:else if app.info?.ready}
      <span class="left"><button type="button" class="back" use:wholeLabel={page} onclick={closeSetup} aria-label={t("setup.chat")}><span class="flip"><Icon name="chevron" size={20} /></span><span class="blabel">{t("setup.chat")}</span></button></span>
    {:else}
      <span></span>
    {/if}
    <b class="title">{page === "home" ? t("side.settings") : firstRun ? t("setup.welcome") : pageTitle()}</b>
    <span></span>
  </div>

  <div class="page">
    {#if app.busy && !firstRun}
      <!-- Settings can be looked at while Quark answers; what restarts the agent waits. -->
      <div class="busy" role="status">
        <span class="text">{waitingAnswer ? t("setup.busyWaiting") : t("setup.busy")}</span>
        <button type="button" class="btn" onclick={closeSetup}>{waitingAnswer ? t("chat.answer") : t("setup.chat")}</button>
      </div>
    {/if}
    {#if page === "home"}
      <p class="lead">{t("setup.appliesAll", { name: baseName(app.workspace) })}</p>

      <h2>{t("setup.groupModel")}</h2>
      <div class="group">
        {@render row(models.data?.way === "flow" ? "flow" : models.data?.way === "duo" ? "brain" : "bot", "#7c55f5", t("mdl.title"), modelsValue, "models")}
        {@render row("globe", "#2f80ed", t("mdl.providers"), models.data ? models.data.connections.map(connectionName).join(", ") : startedShort || providerShown(provider, baseUrl), "providers")}
      </div>

      <h2>{t("setup.groupSafety")}</h2>
      <div class="group">
        {@render row("sparkle", "#f2994a", t("setup.tools"), t(TOOL_MODES.find((m) => m.id === toolMode)?.label ?? ""), "tools")}
        {@render row("terminal", "#eb5757", t("setup.shellCommands"), t(SHELL_MODES.find((m) => m.id === shellMode)?.label ?? ""), "shell")}
        {@render row("shield", "#5b6472", t("perm.title"), "", "perms")}
      </div>

      <h2>{t("setup.groupGeneral")}</h2>
      <div class="group">
        {@render row("message", "#2f80ed", t("setup.language"), languageName, "lang")}
        {@render row(app.theme === "light" ? "sun" : app.theme === "dark" ? "moon" : "monitor", "#9b51e0", t("setup.theme"), t(`setup.themes.${app.theme}`), "theme")}
      </div>

      <div class="group lone">
        {@render row("info", "#5b6472", t("setup.aboutQuark"), app.info?.version ?? "", "about")}
      </div>

    {:else if page === "model" || page === "provider"}
      <!-- First run: both on one page (Quark can't start without them). Settings: Model shows only
           the model, Provider only the provider with its key and address. -->
      {@const showProvider = firstRun || page === "provider"}
      {@const showModel = firstRun || page === "model"}
      <form onsubmit={save}>
        {#if firstRun}
          <div class="welcome"><Logo size={40} /><p>{t("setup.welcomeText")}</p></div>
          <div class="segmented" role="radiogroup" aria-label={t("setup.language")}>
            {#each LANGUAGES as [code, name] (code)}
              <button type="button" role="radio" class:active={i18n.lang === code} aria-checked={i18n.lang === code}
                onclick={() => setLanguage(code)}>{name}</button>
            {/each}
          </div>
        {/if}
        {#if firstRun && fixed}
          <p class="note"><Icon name="info" size={15} /><span>{fixed}</span></p>
        {/if}
        {#if showProvider}
        {#if firstRun}<h2>{t("setup.provider")}</h2>{/if}
        <div class="providers">
          {#each setup.providers.filter((p) => allProviders || p.name === provider) as p (p.name)}
            <button type="button" class="provider" class:active={p.name === provider} onclick={() => choose(p.name)}
              title={serverText(p.description)}>
              <span class="pname">{providerName(p.name)}</span>
              {#if p.has_key}<span class="dot" title={t("setup.keyFound")}></span>{/if}
            </button>
          {/each}
          {#if !allProviders}
            <button type="button" class="more" onclick={() => (allProviders = true)}>{t("setup.changeProvider")}</button>
          {/if}
        </div>
        {#if current}<p class="hint">{redirected(provider) ? t("setup.pointsAt", { provider: providerName(provider), server: serverName(savedUrl, true) }) : serverText(current.description)}</p>{/if}

        <div class="fields">
          {#if current?.needs_key}
            <label>
              <span class="flabel">{t("setup.apiKey")}</span>
              <div class="input-wrap">
                <input type={showKey ? "text" : "password"} bind:value={apiKey}
                  placeholder={current.has_key ? t("setup.keySet", { name: current.key_env_var }) : current.key_env_var}
                  autocomplete="off" spellcheck="false" />
                <button type="button" class="icon-btn" onclick={() => (showKey = !showKey)} title={showKey ? t("setup.hide") : t("setup.show")}>
                  <Icon name={showKey ? "eyeoff" : "eye"} size={15} />
                </button>
              </div>
            </label>
          {/if}
          {#if takesUrl(provider)}
            <label>
              <span class="flabel">{provider === "ollama" ? t("setup.ollamaUrl") : provider === "custom" ? t("setup.serverUrl") : t("setup.endpointUrl")}</span>
              <input bind:value={baseUrl} spellcheck="false" inputmode="url" autocomplete="off"
                placeholder={provider === "custom" ? "http://127.0.0.1:8080/v1" : provider === "ollama" ? "http://localhost:11434/v1" : ""} />
            </label>
          {/if}
          {#if provider === "custom" || provider === "ollama"}
            <div class="test">
              <button type="button" class="btn-test" onclick={test} disabled={probing || (provider === "custom" && !baseUrl.trim())}>
                <Icon name="refresh" size={14} /> {probing ? t("setup.testing") : t("prof.test")}
              </button>
              {#if probe}
                <p class="probe" class:bad={!probe.ok}>
                  <Icon name={probe.ok ? "check" : "alert"} size={15} />
                  <span>{probe.ok ? (probe.models.length ? t("prof.working", { n: probe.models.length }) : t("prof.workingNoList")) : serverText(probe.error)}</span>
                </p>
                {#if probe.note}<p class="hint">{serverText(probe.note)}</p>{/if}
                {#if probe.ok && probe.models.length}
                  <div class="models" role="radiogroup" aria-label={t("setup.model")}>
                    {#each probe.models.slice(0, 30) as m (m.id)}
                      <button type="button" role="radio" class="mchip" class:active={model === m.id} aria-checked={model === m.id}
                        onclick={() => (model = m.id)}>{m.id}</button>
                    {/each}
                  </div>
                {/if}
              {/if}
            </div>
          {/if}
          {#if !firstRun && provider !== savedProvider && !model.trim()}<p class="hint">{t("setup.providerResetsModel")}</p>{/if}
        </div>
        {/if}
        {#if showModel}
        <div class="fields">
          <label>
            <span class="flabel">{t("setup.model")}</span>
            <input bind:value={model} placeholder={modelPlaceholder} spellcheck="false" />
          </label>
        </div>
        {/if}
        {@render actions()}
      </form>

    {:else if page === "tools"}
      {@render choices(TOOL_MODES.map((m) => ({ id: m.id, label: t(m.label), text: t(m.text) })), toolMode, (id) => (toolMode = id))}
      {@render actions()}

    {:else if page === "shell"}
      {@render choices(SHELL_MODES.map((m) => ({ id: m.id, label: t(m.label), text: t(m.text) })), shellMode, (id) => (shellMode = id))}
      {@render actions()}

    {:else if page === "lang"}
      {@render choices(LANGUAGES.map(([code, name]) => ({ id: code, label: name })), i18n.lang, (code) => setLanguage(code))}
      <p class="foot">{t("setup.languageFoot")}</p>

    {:else if page === "theme"}
      {@render choices(THEMES.map((id) => ({ id, label: t(`setup.themes.${id}`) })), app.theme, (id) => setTheme(id))}

    {:else if MODEL_PAGES.includes(page)}
      <Models {page} go={open} />

    {:else if page === "perms"}
      <div class="embedded"><Permissions /></div>

    {:else if page === "about"}
      <div class="about">
        <Logo size={56} tile />
        <b>{t("setup.version", { version: app.info?.version ?? "" })}</b>
        <p>{t("setup.aboutText")}</p>
      </div>
    {/if}
  </div>
</div>

{#snippet actions()}
  {#if error}
    <div class="error selectable"><Icon name="alert" size={15} /> {serverText(error)}</div>
  {/if}
  <div class="actions">
    <button type="button" class="btn ghost" onclick={() => (firstRun ? closeWorkspace() : cancel())}>
      {firstRun ? t("common.back") : t("common.cancel")}
    </button>
    <button type="button" class="btn primary" disabled={saving || (app.busy && !firstRun)} onclick={save}>
      {saving ? t("setup.starting") : firstRun ? t("setup.start") : t("common.save")}
    </button>
  </div>
  {#if !firstRun}<p class="foot">{app.busy ? t("setup.saveBusy") : t("setup.saveFoot")}</p>{/if}
{/snippet}

<style>
  /* Calm: one column, grouped rows on cards, the page's own grey around them. Same roles as
     everywhere: page title, group label, row, help. */
  .setup {
    height: 100%;
    overflow: auto;
    background: var(--surface);
  }
  .bar {
    position: sticky;
    top: 0;
    z-index: 5;
    display: grid;
    /* The title stays centred; the back button gives way to it: its word is cut, or only the
       arrow is left when there is no room (long titles, large text on a phone). */
    grid-template-columns: minmax(48px, 1fr) minmax(0, auto) minmax(0, 1fr);
    gap: 4px;
    align-items: center;
    height: 52px;
    padding: 0 8px;
    background: color-mix(in srgb, var(--surface) 88%, transparent);
    backdrop-filter: blur(12px);
  }
  .title {
    font-size: var(--fs-lg);
    font-weight: var(--fw-strong);
    text-align: center;
    white-space: nowrap;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .left {
    min-width: 0;
    container-type: inline-size;
  }
  .blabel {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  @container (max-width: 96px) {
    .blabel {
      display: none;
    }
  }
  .back:global(.arrow-only) .blabel {
    display: none;
  }
  .back {
    justify-self: start;
    display: inline-flex;
    align-items: center;
    gap: 2px;
    height: 40px;
    padding: 0 8px 0 2px;
    border: 0;
    border-radius: var(--radius);
    background: none;
    color: var(--accent-fg);
    font-size: var(--fs-md);
    font-weight: var(--fw-medium);
    min-width: 44px;
    max-width: 100%;
    overflow: hidden;
    white-space: nowrap;
  }
  .flip {
    display: inline-flex;
    transform: rotate(180deg);
  }
  .page {
    width: min(620px, 100%);
    margin: 0 auto;
    padding: 4px 16px 40px;
    animation: fade-up 0.25s var(--ease);
  }
  .lead {
    margin: 4px 4px 0;
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  h2 {
    margin: 22px 14px 6px;
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    color: var(--muted);
  }
  .group {
    background: var(--bg-elev);
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    overflow: hidden;
  }
  .group.lone {
    margin-top: 22px;
  }
  .row {
    display: flex;
    align-items: center;
    gap: 12px;
    width: 100%;
    min-height: 48px;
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
  .row:hover {
    background: var(--surface);
  }
  .tile {
    flex: none;
    display: grid;
    place-items: center;
    width: 28px;
    height: 28px;
    border-radius: var(--r-sm);
    background: var(--tint);
    color: #fff;
  }
  .row .label {
    flex: 1 0 auto;
    white-space: nowrap;
  }
  .value {
    margin-left: 12px;
    color: var(--muted);
    font-size: var(--fs-md);
    min-width: 0;
    max-width: 55%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .chev {
    display: inline-flex;
    color: var(--muted);
  }
  .choice .text {
    flex: 1;
    display: grid;
    gap: 2px;
  }
  .choice small {
    color: var(--muted);
    font-size: var(--fs-sm);
    line-height: 1.4;
  }
  .tick {
    width: 20px;
    color: var(--accent-fg);
  }
  .busy {
    display: flex;
    align-items: center;
    gap: 10px;
    margin: 4px 0 12px;
    padding: 10px 12px;
    border: 1px solid color-mix(in srgb, var(--warn) 55%, var(--border));
    border-radius: var(--radius-lg);
    background: color-mix(in srgb, var(--warn) 12%, var(--bg-elev));
    font-size: var(--fs-sm);
    line-height: 1.4;
  }
  .busy .text {
    flex: 1;
    min-width: 0;
  }
  .busy .btn {
    flex: none;
  }
  .foot {
    margin: 8px 14px 0;
    color: var(--muted);
    font-size: var(--fs-sm);
    line-height: 1.45;
  }
  .welcome {
    display: grid;
    justify-items: center;
    gap: 10px;
    margin: 8px 0 18px;
    text-align: center;
    color: var(--text-2);
  }
  .welcome p {
    margin: 0;
  }
  .segmented {
    display: flex;
    padding: 3px;
    gap: 2px;
    border-radius: var(--radius);
    background: var(--surface-2);
  }
  .segmented button {
    flex: 1;
    height: 36px;
    border: 0;
    border-radius: var(--r-sm);
    background: none;
    color: var(--text-2);
    font-weight: var(--fw-medium);
  }
  .segmented button.active {
    background: var(--bg-elev);
    color: var(--text);
    box-shadow: 0 1px 2px rgb(0 0 0 / 0.15);
  }
  .note {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    margin: 12px 0 0;
    padding: 12px 14px;
    border-radius: var(--radius-lg);
    background: var(--bg-elev);
    border: 1px solid var(--border);
    font-size: var(--fs-sm);
    color: var(--text-2);
  }
  .note :global(svg) {
    flex-shrink: 0;
    margin-top: 2px;
    color: var(--accent-fg);
  }
  .providers {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .provider,
  .more {
    position: relative;
    height: 38px;
    padding: 0 14px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    color: var(--text);
    font-weight: var(--fw-medium);
  }
  .provider.active {
    border-color: var(--accent);
    background: var(--accent-soft);
  }
  .more {
    border: 0;
    background: none;
    color: var(--accent-fg);
  }
  .dot {
    position: absolute;
    top: 6px;
    right: 6px;
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--ok);
  }
  .test {
    display: grid;
    gap: 8px;
    justify-items: start;
  }
  .btn-test,
  .mchip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 38px;
    padding: 0 14px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    color: var(--text);
    font-weight: var(--fw-medium);
  }
  .btn-test:disabled {
    opacity: 0.5;
  }
  .mchip {
    min-height: 34px;
    font-family: var(--font-mono, monospace);
    font-size: var(--fs-sm);
    font-weight: normal;
    overflow-wrap: anywhere;
    text-align: left;
  }
  .mchip.active {
    border-color: var(--accent);
    background: var(--accent-soft);
  }
  .models {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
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
    color: var(--danger, var(--err, #d33));
  }
  .probe :global(svg) {
    flex: none;
    margin-top: 2px;
  }
  .hint {
    margin: 8px 4px 0;
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  .fields {
    display: grid;
    gap: 14px;
    margin-top: 18px;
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
  input {
    height: 44px;
    width: 100%;
    padding: 0 14px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    outline: none;
    font-size: var(--fs-md);
  }
  input:focus {
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-soft);
  }
  .input-wrap {
    position: relative;
  }
  .input-wrap input {
    padding-right: 44px;
  }
  .input-wrap .icon-btn {
    position: absolute;
    right: 6px;
    top: 6px;
  }
  .actions {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
    margin-top: 22px;
  }
  .actions .btn {
    height: 44px;
    justify-content: center;
  }
  .error {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    margin-top: 16px;
    padding: 10px 12px;
    border-radius: var(--radius);
    color: var(--danger);
    background: color-mix(in srgb, var(--danger) 10%, transparent);
    font-size: var(--fs-sm);
  }
  .about {
    display: grid;
    justify-items: center;
    gap: 10px;
    margin-top: 30px;
    text-align: center;
  }
  .about b {
    font-size: var(--fs-lg);
    font-weight: var(--fw-strong);
  }
  .about p {
    margin: 0;
    max-width: 380px;
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  /* Profiles and Permissions inside their own page: no card around them, no second title. */
  .embedded :global(.panel) {
    width: 100%;
    border: 0;
    box-shadow: none;
    background: none;
    padding: 8px 4px;
  }
  .embedded :global(.panel > header h2) {
    display: none;
  }
</style>
