<script>
  import { app, saveSetup, closeSetup, closeWorkspace, baseName, providerName, modelName } from "../lib/store.svelte.js";
  import Logo from "./Logo.svelte";
  import Icon from "./Icon.svelte";
  import Profiles from "./Profiles.svelte";
  import Permissions from "./Permissions.svelte";
  import { t, i18n, LANGUAGES, setLanguage, serverText } from "../lib/i18n.svelte.js";

  const setup = app.setup ?? { providers: [] };
  // The first-time screen only before Quark ever ran; opened from the chat it is Settings,
  // even when the model comes from --model flags and nothing was saved.
  const firstRun = !setup.configured && !app.info?.ready;
  let allProviders = $state(firstRun);


  // What the computer started Quark with (--provider/--model/--base-url). The form shows that,
  // so it never says "Anthropic" while Quark runs something else; the note says it in words.
  const started = setup.flags ?? {};
  function serverName(url) {
    try {
      const u = new URL(url);
      if (u.port === "11434" || u.hostname.includes("ollama")) return "Ollama";
      // An address on the computer itself says nothing to a person: call it what it is.
      if (/^(localhost|127\.|\[::1\]$|0\.0\.0\.0$)/.test(u.hostname)) return t("setup.localServer");
      return u.hostname.replace(/^(www|api)\./, "");
    } catch {
      return url;
    }
  }
  const startedWith = $derived(started.base_url ? serverName(started.base_url) : started.provider ? providerName(started.provider) : "");
  const fixed = $derived(
    started.model
      ? startedWith
        ? t("setup.fixedModel", { model: modelName(started.model), provider: startedWith })
        : t("setup.fixedModelOnly", { model: modelName(started.model) })
      : startedWith ? t("setup.fixedServer", { provider: startedWith }) : "",
  );
  let provider = $state(started.provider || setup.provider || "anthropic");
  let model = $state(started.model || setup.model || "");
  let apiKey = $state("");
  let showKey = $state(false);
  let baseUrl = $state(started.base_url || setup.base_url || "");
  let toolMode = $state(setup.tool_mode || "progressive");
  let shellMode = $state(setup.shell_mode || "ask");
  let saving = $state(false);
  let error = $state(app.info?.ready ? null : app.error);

  let current = $derived(setup.providers.find((p) => p.name === provider));
  let modelPlaceholder = $derived(current?.default_model || t("setup.modelName"));

  function choose(name) {
    if (name !== provider) model = "";
    provider = name;
    apiKey = "";
  }

  async function save(event) {
    event.preventDefault();
    saving = true;
    error = null;
    try {
      await saveSetup({
        provider,
        model: model.trim() || current?.default_model,
        api_key: apiKey.trim(),
        base_url:
          provider === "ollama"
            ? baseUrl.trim() || "http://localhost:11434/v1"
            : provider === "custom" || provider === "azure"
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

<div class="setup" data-tauri-drag-region>
  {#if app.info?.ready}
    <div class="topbar" data-tauri-drag-region>
      <button type="button" class="btn" onclick={closeSetup}><span class="back"><Icon name="chevron" size={15} /></span> {t("setup.backToChat")}</button>
    </div>
  {/if}
  <form class="panel" onsubmit={save}>
    <header>
      <Logo size={36} />
      <div>
        <h1>{firstRun ? t("setup.welcome") : t("side.settings")}</h1>
        <p>
          {firstRun
            ? t("setup.welcomeText")
            : t("setup.appliesAll", { name: baseName(app.workspace) })}
        </p>
      </div>
    </header>

    <section>
      <h2>{t("setup.language")}</h2>
      <!-- The three languages by their own names; the one in use is marked, the system's to begin with. -->
      <div class="segmented" role="radiogroup" aria-label={t("setup.language")}>
        {#each LANGUAGES as [code, name] (code)}
          <button type="button" role="radio" class:active={i18n.lang === code} aria-checked={i18n.lang === code}
            onclick={() => setLanguage(code)}>{name}</button>
        {/each}
      </div>
    </section>

    <section>
      <h2>{t("setup.provider")}</h2>
      {#if fixed}
        <!-- Started with --provider/--model on the computer: say it in words, not as flags. -->
        <p class="note"><Icon name="info" size={15} /><span>{fixed}</span></p>
      {/if}
      <div class="providers">
        {#each setup.providers.filter((p) => allProviders || p.name === provider) as p (p.name)}
          <button type="button" class="provider" class:active={p.name === provider} onclick={() => choose(p.name)}
            title={serverText(p.description)}>
            <span class="pname">{providerName(p.name)}</span>
            {#if p.has_key}<span class="dot" title={t("setup.keyFound")}></span>{/if}
          </button>
        {/each}
        <!-- On the same line as the chosen one: "Anthropic  [Change provider]". -->
        {#if !allProviders}
          <button type="button" class="btn more" onclick={() => (allProviders = true)}>{t("setup.changeProvider")}</button>
        {/if}
      </div>
      {#if current}<p class="hint">{serverText(current.description)}</p>{/if}
    </section>

    <section class="fields">
      {#if current?.needs_key}
        <label>
          <span class="label"><Icon name="key" size={14} /> {t("setup.apiKey")}</span>
          <div class="input-wrap">
            <input
              type={showKey ? "text" : "password"}
              bind:value={apiKey}
              placeholder={current.has_key ? t("setup.keySet", { name: current.key_env_var }) : current.key_env_var}
              autocomplete="off"
              spellcheck="false"
            />
            <button type="button" class="icon-btn" onclick={() => (showKey = !showKey)} title={showKey ? t("setup.hide") : t("setup.show")}>
              <Icon name={showKey ? "eyeoff" : "eye"} size={15} />
            </button>
          </div>
        </label>
      {/if}
      {#if provider === "ollama" || provider === "custom" || provider === "azure"}
        <label>
          <span class="label">{provider === "ollama" ? t("setup.ollamaUrl") : t("setup.endpointUrl")}</span>
          <input bind:value={baseUrl} placeholder="http://localhost:11434/v1" spellcheck="false" />
        </label>
      {/if}
      <label>
        <span class="label">{t("setup.model")}</span>
        <input bind:value={model} placeholder={modelPlaceholder} spellcheck="false" />
      </label>
    </section>

    <section class="two">
      <fieldset>
        <legend>{t("setup.tools")}</legend>
        {#each TOOL_MODES as m (m.id)}
          <label class="radio" class:active={toolMode === m.id}>
            <input type="radio" name="tool" value={m.id} bind:group={toolMode} />
            <span><b>{t(m.label)}</b><small>{t(m.text)}</small></span>
          </label>
        {/each}
      </fieldset>
      <fieldset>
        <legend>{t("setup.shellCommands")}</legend>
        {#each SHELL_MODES as m (m.id)}
          <label class="radio" class:active={shellMode === m.id}>
            <input type="radio" name="shell" value={m.id} bind:group={shellMode} />
            <span><b>{t(m.label)}</b><small>{t(m.text)}</small></span>
          </label>
        {/each}
      </fieldset>
    </section>

    {#if error}
      <div class="error selectable"><Icon name="alert" size={15} /> {error}</div>
    {/if}

    <footer>
      <button type="button" class="btn ghost" onclick={() => (app.info?.ready ? closeSetup() : closeWorkspace())}>
        {app.info?.ready ? t("common.cancel") : t("common.back")}
      </button>
      <button type="submit" class="btn primary" disabled={saving}>
        {saving ? t("setup.starting") : firstRun ? t("setup.start") : t("common.save")}
      </button>
    </footer>
  </form>
  {#if app.info?.ready}
    <Profiles />
    <Permissions />
    <section class="panel about">
      <h2>{t("setup.about")}</h2>
      <p class="about-line"><Logo size={18} tile /> <b>{t("setup.version", { version: app.info?.version ?? "" })}</b></p>
      <p class="hint">{t("setup.aboutText")}</p>
    </section>
  {/if}
</div>

<style>
  .setup {
    height: 100%;
    overflow: auto;
    display: grid;
    place-items: center;
    padding: 32px 16px;
    row-gap: 18px;
    align-content: start;
    background: var(--bg);
  }
  .topbar {
    position: sticky;
    top: 0;
    z-index: 5;
    width: min(680px, 100%);
    display: flex;
  }
  .topbar .btn {
    box-shadow: var(--shadow);
    background: var(--bg-elev);
  }
  .back {
    display: inline-flex;
    transform: rotate(180deg);
  }
  /* A plain sentence with an icon, in the help size: what the computer started Quark with. */
  .note {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    margin: 0 0 10px;
    padding: 10px 12px;
    border-radius: var(--radius);
    background: var(--surface);
    font-size: var(--fs-sm);
    color: var(--text-2);
  }
  .note :global(svg) {
    flex-shrink: 0;
    margin-top: 2px;
    color: var(--muted);
  }
  /* Three languages, one control: the one in use is filled. */
  .segmented {
    display: inline-flex;
    padding: 3px;
    gap: 2px;
    border-radius: var(--radius);
    background: var(--surface);
    border: 1px solid var(--border);
  }
  .segmented button {
    height: 32px;
    padding: 0 14px;
    border: 0;
    border-radius: var(--r-sm);
    background: none;
    color: var(--text-2);
    font-weight: var(--fw-medium);
  }
  .segmented button.active {
    background: var(--bg-elev);
    color: var(--text);
    box-shadow: 0 1px 2px rgb(0 0 0 / 0.18);
  }
  .panel {
    width: min(680px, 100%);
    background: var(--bg-elev);
    border: 1px solid var(--border);
    border-radius: var(--r-xl);
    box-shadow: var(--shadow);
    padding: 28px;
    animation: fade-up 0.35s var(--ease);
  }
  header {
    display: flex;
    gap: 14px;
    align-items: center;
    margin-bottom: 22px;
  }
  /* Roles, the same in Profiles and Permissions: page title, card title (h2 there), section
     title, field label, help. */
  h1 {
    margin: 0;
    font-size: var(--fs-2xl);
    font-weight: var(--fw-strong);
  }
  header p {
    margin: 2px 0 0;
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  section {
    margin-bottom: 20px;
  }
  h2,
  legend {
    font-size: var(--fs-md);
    color: var(--text);
    font-weight: var(--fw-strong);
    margin: 0 0 8px;
    padding: 0;
  }
  .providers {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(118px, 1fr));
    gap: 6px;
  }
  .provider {
    position: relative;
    height: 36px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--surface);
    font-weight: var(--fw-medium);
    transition: border-color 0.15s, background 0.15s;
  }
  .provider:hover {
    border-color: var(--border-strong);
  }
  .provider.active {
    border-color: var(--accent);
    background: var(--accent-soft);
    color: var(--text);
  }
  .dot {
    position: absolute;
    top: 7px;
    right: 7px;
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--ok);
  }
  .more {
    grid-column: span 2;
    justify-self: start;
    height: 100%;
    color: var(--muted);
  }
  .about h2 {
    margin: 0 0 8px;
    font-size: var(--fs-lg);
  }
  .about-line {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 0;
  }
  .hint {
    margin: 8px 2px 0;
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  .fields {
    display: grid;
    gap: 12px;
  }
  .fields label {
    display: grid;
    gap: 6px;
  }
  .label {
    display: flex;
    align-items: center;
    gap: 6px;
    font-weight: var(--fw-medium);
    font-size: var(--fs-sm);
  }
  input:not([type="radio"]) {
    height: 38px;
    width: 100%;
    padding: 0 12px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--surface);
    outline: none;
    font-size: var(--fs-sm);
  }
  input:focus {
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-soft);
  }
  .input-wrap {
    position: relative;
  }
  .input-wrap input {
    padding-right: 40px;
  }
  .input-wrap .icon-btn {
    position: absolute;
    right: 4px;
    top: 4px;
  }
  .two {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 16px;
  }
  fieldset {
    border: 0;
    padding: 0;
    margin: 0;
    display: grid;
    gap: 6px;
  }
  .radio {
    display: flex;
    gap: 10px;
    align-items: flex-start;
    padding: 10px 10px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--surface);
    cursor: pointer;
  }
  .radio.active {
    border-color: var(--accent);
    background: var(--accent-soft);
  }
  .radio input {
    margin: 4px 0 0;
    accent-color: var(--accent);
  }
  .radio span {
    display: grid;
  }
  .radio b {
    font-weight: var(--fw-medium);
  }
  .radio small {
    color: var(--muted);
    font-size: var(--fs-sm);
    line-height: 1.4;
  }
  .error {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    padding: 10px 12px;
    border-radius: var(--radius);
    color: var(--danger);
    background: color-mix(in srgb, var(--danger) 10%, transparent);
    margin-bottom: 16px;
    font-size: var(--fs-sm);
  }
  footer {
    display: flex;
    justify-content: space-between;
  }
  @media (max-width: 620px) {
    .two {
      grid-template-columns: 1fr;
    }
  }
</style>
