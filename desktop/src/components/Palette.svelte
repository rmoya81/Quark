<script>
  import { onMount } from "svelte";
  import {
    app, newSession, fork, clone, compact, initGuide, setMode, pickWorkspace, newWindow, loadSetup,
    setTheme, closeWorkspace, refreshHistory, focusComposer, modeList, isMomentum,
  } from "../lib/store.svelte.js";
  import { checkForUpdates } from "../lib/updater.svelte.js";
  import { isTauri, manyCores, webBoot } from "../lib/core.js";
  import Icon from "./Icon.svelte";
  import { t } from "../lib/i18n.svelte.js";

  const isMac = navigator.userAgent.includes("Mac");
  const M = isMac ? "⌘" : "Ctrl+";

  let query = $state("");
  let index = $state(0);
  let input;

  const actions = [
    { get label() { return t("pal.newChat"); }, icon: "plus", keys: `${M}N`, run: () => newSession(), idle: !manyCores },
    { get label() { return t("pal.fork"); }, icon: "branch", run: () => fork(), idle: true },
    { get label() { return t("pal.clone"); }, icon: "copy", run: () => clone(), idle: true },
    { get label() { return t("pal.compact"); }, icon: "compress", run: () => compact(), idle: true },
    { get label() { return t("pal.init"); }, icon: "sparkle", run: () => initGuide(), idle: true },
    { get label() { return t("pal.provider"); }, icon: "bot", run: () => (app.providerPicker = true) },
    { get label() { return t("pal.model"); }, icon: "bot", run: () => (app.modelPicker = true) },
    { get label() { return t("pal.build"); }, icon: "edit", keys: `${M}.`, run: () => setMode("build") },
    { get label() { return t("pal.plan"); }, icon: "eye", keys: `${M}.`, run: () => setMode("plan") },
    ...modeList()
      .filter((m) => isMomentum(m.id))
      .map((m) => ({ get label() { return t("pal.momentum", { name: m.name }); }, icon: "momentum", keys: `${M}.`, run: () => setMode(m.id) })),
    { get label() { return t("pal.open"); }, icon: "folder", keys: `${M}O`, run: pickWorkspace },
    { get label() { return t("pal.window"); }, icon: "window", keys: `${M}⇧N`, run: newWindow },
    { get label() { return t("pal.sidebar"); }, icon: "sidebar", keys: `${M}B`, run: () => (app.sidebar = !app.sidebar) },
    { get label() { return t("pal.settings"); }, icon: "settings", keys: `${M},`, run: loadSetup, idle: true },
    { get label() { return t("pal.dark"); }, icon: "moon", run: () => setTheme("dark") },
    { get label() { return t("pal.light"); }, icon: "sun", run: () => setTheme("light") },
    { get label() { return t("pal.system"); }, icon: "eye", run: () => setTheme("system") },
    { get label() { return t("pal.reload"); }, icon: "refresh", run: refreshHistory },
    ...(isTauri || webBoot ? [{ get label() { return t("pal.updates"); }, icon: "download", run: () => checkForUpdates(true) }] : []),
    ...(webBoot?.phone ? [{ get label() { return t("pal.phone"); }, icon: "phone", run: () => (app.phone = true) }] : []),
    { get label() { return t("pal.close"); }, icon: "x", run: closeWorkspace },
  ];

  let shown = $derived.by(() => {
    const q = query.trim().toLowerCase();
    const custom = (app.info?.commands || []).map((c) => ({
      label: `/${c.name}`, hint: c.description, icon: "command",
      run: () => { app.composer.text = `/${c.name} `; focusComposer(); },
    }));
    const all = [...actions.filter((a) => !(a.idle && app.busy)), ...custom];
    return q ? all.filter((a) => a.label.toLowerCase().includes(q) || a.hint?.toLowerCase().includes(q)) : all;
  });

  $effect(() => {
    void query;
    index = 0;
  });

  onMount(() => input.focus());

  function run(action) {
    app.palette = false;
    action?.run();
  }

  function onKeydown(e) {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      app.palette = false;
      focusComposer();
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      index = (index + 1) % Math.max(1, shown.length);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      index = (index - 1 + shown.length) % Math.max(1, shown.length);
    } else if (e.key === "Enter") {
      e.preventDefault();
      run(shown[index]);
    }
  }
</script>

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="overlay" onclick={() => (app.palette = false)}>
  <div class="palette" onclick={(e) => e.stopPropagation()} role="dialog" tabindex="-1" aria-label={t("side.commands")}>
    <div class="search">
      <Icon name="search" size={16} />
      <input bind:this={input} bind:value={query} placeholder={t("pal.placeholder")} onkeydown={onKeydown} />
    </div>
    <div class="items">
      {#each shown as action, i (action.label)}
        <button class:sel={i === index} onmouseenter={() => (index = i)} onclick={() => run(action)}>
          <Icon name={action.icon} size={15} />
          <span class="label">{action.label}</span>
          {#if action.hint}<span class="hint">{action.hint}</span>{/if}
          {#if action.keys}<kbd>{action.keys}</kbd>{/if}
        </button>
      {:else}
        <p class="none">{t("pal.none")}</p>
      {/each}
    </div>
  </div>
</div>

<style>
  .overlay {
    position: fixed;
    inset: 0;
    z-index: 40;
    background: rgba(0, 0, 0, 0.28);
    display: flex;
    justify-content: center;
    align-items: flex-start;
    padding-top: 14vh;
    animation: fade-up 0.12s var(--ease);
  }
  .palette {
    width: min(560px, 92vw);
    border-radius: var(--r-xl);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    box-shadow: var(--shadow);
    overflow: hidden;
  }
  .search {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 0 16px;
    border-bottom: 1px solid var(--border);
    color: var(--muted);
  }
  .search input {
    flex: 1;
    height: 50px;
    border: 0;
    outline: none;
    background: transparent;
    font-size: var(--fs-body);
    color: var(--text);
  }
  .items {
    max-height: 50vh;
    overflow-y: auto;
    padding: 6px;
  }
  .items button {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 8px 10px;
    border: 0;
    border-radius: var(--radius);
    background: transparent;
    color: var(--text-2);
    text-align: left;
  }
  .items button.sel {
    background: var(--accent-soft);
    color: var(--text);
  }
  .label {
    flex: none;
  }
  .hint {
    flex: 1;
    color: var(--muted);
    font-size: var(--fs-sm);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  kbd {
    margin-left: auto;
  }
  .none {
    color: var(--muted);
    padding: 8px 10px;
    margin: 0;
  }
</style>
