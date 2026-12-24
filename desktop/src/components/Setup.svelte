<script>
  import { app, saveSetup, closeSetup, closeWorkspace, baseName } from "../lib/store.svelte.js";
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
  const flags = Object.entries(setup.flags ?? {}).map(([k, v]) => `--${k.replace("_", "-")} ${v}`).join(" ");

  let provider = $state(setup.provider || "anthropic");
  let model = $state(setup.model || "");
  let apiKey = $state("");
  let showKey = $state(false);
  let baseUrl = $state(setup.base_url || "");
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

  const LABELS = {
    anthropic: "Anthropic", openai: "OpenAI", ollama: "Ollama", gemini: "Gemini", openrouter: "OpenRouter",
    mistral: "Mistral", groq: "Groq", xai: "xAI", deepseek: "DeepSeek", fireworks: "Fireworks",
    together: "Together", cerebras: "Cerebras", huggingface: "Hugging Face", moonshot: "Moonshot", chatgpt: "ChatGPT",
    custom: t("setup.custom"), azure: "Azure", bedrock: "Bedrock", vertex: "Vertex", cloudflare: "Cloudflare",
  };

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
      <div class="providers languages" role="radiogroup" aria-label={t("setup.language")}>
        {#each LANGUAGES as [code, name] (code)}
          <button type="button" role="radio" class="provider" class:active={i18n.choice === code} aria-checked={i18n.choice === code}
            onclick={() => setLanguage(code)}><span class="pname">{name ?? t("setup.languageAuto")}</span></button>
        {/each}
      </div>
    </section>

    <section>
      <h2>{t("setup.provider")}</h2>
      {#if flags}
        <p class="flags"><Icon name="alert" size={15} />
          <span>{t("setup.flags1")} <code>{flags}</code>{t("setup.flags2")}</span></p>
      {/if}
      <div class="providers">
        {#each setup.providers.filter((p) => allProviders || p.name === provider) as p (p.name)}
          <button type="button" class="provider" class:active={p.name === provider} onclick={() => choose(p.name)}
            title={serverText(p.description)}>
            <span class="pname">{LABELS[p.name] ?? p.name}</span>
            {#if p.has_key}<span class="dot" title={t("setup.keyFound")}></span>{/if}
          </button>
        {/each}
      </div>
      {#if !allProviders}
        <button type="button" class="btn more" onclick={() => (allProviders = true)}>{t("setup.changeProvider")}</button>
      {/if}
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
    background:
      radial-gradient(1000px 500px at 50% -20%, color-mix(in srgb, var(--accent) 14%, transparent), transparent 60%),
      var(--bg);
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
  .flags {
    display: flex;
    gap: 8px;
    margin: 0 0 10px;
    padding: 10px 12px;
    border-radius: 10px;
    border: 1px solid var(--border);
    font-size: 13px;
    color: var(--text-2);
  }
  .flags code {
    overflow-wrap: anywhere;
  }
  .panel {
    width: min(680px, 100%);
    background: var(--bg-elev);
    border: 1px solid var(--border);
    border-radius: 18px;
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
  h1 {
    margin: 0;
    font-size: 20px;
    font-weight: 680;
    letter-spacing: -0.01em;
  }
  header p {
    margin: 2px 0 0;
    color: var(--muted);
  }
  section {
    margin-bottom: 20px;
  }
  h2,
  legend {
    font-size: 13px;
    color: var(--muted);
    font-weight: 600;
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
    border-radius: 9px;
    border: 1px solid var(--border);
    background: var(--surface);
    font-weight: 520;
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
    margin-top: 10px;
  }
  .about h2 {
    margin: 0 0 8px;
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
    font-size: 13px;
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
    font-weight: 550;
    font-size: 13px;
  }
  input:not([type="radio"]) {
    height: 38px;
    width: 100%;
    padding: 0 12px;
    border-radius: 9px;
    border: 1px solid var(--border);
    background: var(--surface);
    outline: none;
    font-family: var(--mono);
    font-size: 13px;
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
    padding: 9px 10px;
    border-radius: 10px;
    border: 1px solid var(--border);
    background: var(--surface);
    cursor: pointer;
  }
  .radio.active {
    border-color: var(--accent);
    background: var(--accent-soft);
  }
  .radio input {
    margin: 3px 0 0;
    accent-color: var(--accent);
  }
  .radio span {
    display: grid;
  }
  .radio small {
    color: var(--muted);
    font-size: 12px;
    line-height: 1.4;
  }
  .error {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    padding: 10px 12px;
    border-radius: 10px;
    color: var(--danger);
    background: color-mix(in srgb, var(--danger) 10%, transparent);
    margin-bottom: 16px;
    font-size: 13px;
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
