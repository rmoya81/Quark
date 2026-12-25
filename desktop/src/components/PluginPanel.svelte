<script>
  // A plugin's panel (quark/plugins.py, Panel) beside the conversation, in its sandboxed frame.
  // What the frame may ask for, and why it can't do more, is in lib/panels.js.
  import { onMount } from "svelte";
  import { app, focusComposer, toast } from "../lib/store.svelte.js";
  import { core } from "../lib/core.js";
  import { frameUrl, hostPanel, themeCss, currentTheme } from "../lib/panels.js";
  import Icon from "./Icon.svelte";
  import { t } from "../lib/i18n.svelte.js";

  let { panel } = $props(); // {plugin, id, title}
  let frame = $state();
  let error = $state(null);
  let host = null;
  const src = frameUrl();

  function write(text) {
    if (app.composer.text.trim()) {
      toast(t("panel.emptyFirst", { name: panel.title }));
      return;
    }
    app.composer.text = text;
    if (app.narrow) app.panel = null;
    focusComposer();
  }

  // `sure`: the user clicked in the panel just now. Otherwise they say whether to write it.
  function suggest(text, sure) {
    if (sure) {
      write(text);
      if (app.composer.text === text) toast(t("panel.wrote", { name: panel.title }));
      return;
    }
    const preview = text.length > 90 ? `${text.slice(0, 90)}…` : text;
    toast(t("panel.wants", { name: panel.title, text: preview }), "info", { label: t("panel.writeIt"), run: () => write(text) });
  }

  async function load(again = false) {
    error = null;
    try {
      const { html } = await core.request("panel_page", { plugin: panel.plugin, panel: panel.id });
      host?.load(html);
      if (again) frame.src = src; // a fresh frame, which asks for the page again
    } catch (err) {
      error = err.message || String(err);
    }
  }

  onMount(() => {
    if (!src) return;
    host = hostPanel(frame, {
      plugin: panel.plugin,
      panel: panel.id,
      request: (method, params) => core.request(method, params),
      suggest,
    });
    load();
    const offs = [
      core.on("turn_end", () => host.send("turn_end", {})),
      core.on("panel_push", ({ plugin, panel: id, data }) => {
        if (plugin === panel.plugin && id === panel.id) host.send("push", data);
      }),
    ];
    return () => {
      offs.forEach((off) => off());
      host.stop();
    };
  });

  // The app's theme changed: tell the page, after the app's own styles have switched.
  $effect(() => {
    void app.theme;
    requestAnimationFrame(() => host?.send("theme", { theme: currentTheme(), css: themeCss() }));
  });
</script>

<section class="panel" aria-label={t("panel.label", { name: panel.title })}>
  <header>
    <Icon name="panel" size={16} />
    <div class="titles">
      <span class="title">{panel.title}</span>
      <span class="from" title={t("panel.isolatedTitle")}>{t("panel.from", { name: panel.plugin })}</span>
    </div>
    <button class="icon-btn" title={t("panel.reload")} aria-label={t("panel.reload")} onclick={() => load(true)}><Icon name="refresh" /></button>
    <button class="icon-btn" title={t("panel.close")} aria-label={t("panel.close")} onclick={() => (app.panel = null)}><Icon name="x" /></button>
  </header>
  {#if !src}
    <p class="note">{t("panel.where")}</p>
  {:else}
    {#if error}<p class="note error">{error}</p>{/if}
    <iframe
      bind:this={frame}
      title={panel.title}
      {src}
      sandbox="allow-scripts"
      referrerpolicy="no-referrer"
      allow=""
    ></iframe>
  {/if}
</section>

<style>
  .panel {
    display: flex;
    flex-direction: column;
    min-width: 0;
    height: 100%;
    border-left: 1px solid var(--border);
    background: var(--bg);
  }
  header {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 10px 10px 10px 14px;
    border-bottom: 1px solid var(--border);
    padding-top: calc(10px + var(--titlebar-h));
  }
  .titles {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
  }
  .title {
    font-weight: var(--fw-strong);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .from {
    font-size: var(--fs-xs);
    color: var(--muted);
  }
  iframe {
    flex: 1;
    width: 100%;
    border: 0;
    background: var(--bg);
  }
  .note {
    margin: 16px;
    color: var(--muted);
  }
  .note.error {
    color: var(--danger);
  }
  :global(.shell.narrow-panel) .panel {
    border-left: 0;
  }
</style>
