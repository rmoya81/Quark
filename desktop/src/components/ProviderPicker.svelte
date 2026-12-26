<script>
  import { onMount } from "svelte";
  import { app, listProfiles, setProvider, openProfiles, focusComposer, profileLabel } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";
  import { under } from "../lib/under.js";
  import { t } from "../lib/i18n.svelte.js";

  let info = $state(null); // the core's `profiles` answer
  let error = $state(null);
  let switching = $state(false);
  let menu;

  onMount(async () => {
    menu.focus();
    try {
      info = await listProfiles();
    } catch (err) {
      error = err.message;
    }
  });

  let providers = $derived.by(() => {
    if (!info) return [];
    const duo = app.status.duo;
    const current = duo ? null : app.status.profile || "main";
    const out = [{ name: "main", text: `${info.main.provider} · ${info.main.model}` }];
    for (const p of info.profiles) out.push({ name: p.name, text: `${p.provider} · ${p.model_now}` });
    for (const p of out) p.on = p.name === current;
    if (info.duo.worker) {
      const [worker, expert] = duo ? [duo.worker, duo.expert] : [info.duo.worker, info.duo.expert];
      out.unshift({ name: null, label: t("pp.duo"), text: t("pp.duoText", { worker, expert }), on: !!duo });
    }
    return out;
  });

  function close() {
    app.providerPicker = false;
    focusComposer();
  }

  async function choose(provider) {
    if (switching) return;
    switching = true;
    const done = provider.on || (await setProvider(provider.name));
    switching = false;
    if (done) close(); // otherwise the error is on screen: another one can be picked
  }

  function onKeydown(e) {
    if (e.key === "Escape") {
      e.preventDefault();
      close();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const items = [...menu.querySelectorAll("button:not(:disabled)")];
      const at = items.indexOf(document.activeElement);
      const next = e.key === "ArrowDown" ? at + 1 : at < 0 ? items.length - 1 : at - 1;
      items[(next + items.length) % items.length]?.focus();
    }
  }
</script>

<svelte:window onkeydown={onKeydown} />

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="overlay" onclick={close}>
  <div class="picker" bind:this={menu} onclick={(e) => e.stopPropagation()} role="dialog" tabindex="-1" aria-label={t("setup.provider")} use:under={".bar .provider"}>
    <div class="items" role="radiogroup" aria-label={t("setup.provider")}>
      {#each providers as p (p.name)}
        <button class="item" role="radio" aria-checked={p.on} class:on={p.on} disabled={app.busy || switching} onclick={() => choose(p)}>
          <span class="text"><b>{p.label ?? (p.name === "main" ? p.name : profileLabel(p.name))}</b><small>{p.text}</small></span>
          {#if p.on}<span class="cur"><Icon name="check" size={15} stroke={2.4} /></span>{/if}
        </button>
      {:else}
        <p class="note">{error ? t("pp.cantList", { error }) : t("common.loading")}</p>
      {/each}
      {#if app.busy}<p class="note">{t("pp.wait")}</p>{/if}
    </div>
    <div class="foot">
      <button class="item" onclick={openProfiles} disabled={app.busy}><Icon name="settings" size={15} /> {t("pp.edit")}</button>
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
    padding-top: 10vh;
  }
  .picker {
    width: min(340px, 92vw);
    border-radius: var(--radius-lg);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    box-shadow: var(--shadow);
    overflow: hidden;
    outline: none;
    animation: fade-up 0.14s var(--ease);
  }
  .items {
    max-height: 60vh;
    overflow-y: auto;
    padding: 6px;
  }
  .foot {
    padding: 6px;
    border-top: 1px solid var(--border);
  }
  .item {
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
  .item:hover:not(:disabled),
  .item:focus-visible {
    background: var(--surface-2);
    color: var(--text);
    outline: none;
  }
  .item.on {
    background: var(--accent-soft);
    color: var(--text);
  }
  .item:disabled:not(.on) {
    opacity: 0.55;
  }
  .text {
    flex: 1;
    min-width: 0;
    display: grid;
    gap: 1px;
  }
  .text b {
    font-weight: var(--fw-medium);
    font-size: var(--fs-md);
  }
  .text small {
    font-size: var(--fs-xs);
    color: var(--muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .cur {
    color: var(--accent-fg);
  }
  .note {
    margin: 0;
    padding: 6px 10px 8px;
    font-size: var(--fs-sm);
    color: var(--muted);
    overflow-wrap: anywhere;
  }
</style>
