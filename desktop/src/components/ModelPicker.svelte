<script>
  import { onMount } from "svelte";
  import { app, listModels, setModel, focusComposer } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";

  let query = $state("");
  let models = $state([]);
  let current = $state(app.status.model);
  let error = $state(null);
  let loading = $state(true);
  let index = $state(0);
  let input;

  onMount(async () => {
    input.focus();
    try {
      const result = await listModels();
      models = result.models || [];
      current = result.current;
      error = result.error || null;
    } catch (err) {
      error = err.message;
    } finally {
      loading = false;
    }
  });

  let shown = $derived.by(() => {
    const q = query.trim().toLowerCase();
    const list = q ? models.filter((m) => m.id.toLowerCase().includes(q)) : models;
    return list.slice(0, 200);
  });

  $effect(() => {
    void query;
    index = 0;
  });

  function close() {
    app.modelPicker = false;
    focusComposer();
  }

  function pick(id) {
    close();
    if (id && id !== current) setModel(id);
  }

  function onKeydown(e) {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      close();
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      index = Math.min(index + 1, shown.length - 1);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      index = Math.max(index - 1, 0);
    } else if (e.key === "Enter") {
      e.preventDefault();
      pick(shown[index]?.id ?? query.trim());
    }
  }

  const fmt = (n) => (n >= 1_000_000 ? `${(n / 1_000_000).toFixed(1)}M` : `${Math.round(n / 1000)}k`);
</script>

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="overlay" onclick={close}>
  <div class="picker" onclick={(e) => e.stopPropagation()} role="dialog" tabindex="-1" aria-label="Models">
    <div class="search">
      <Icon name="bot" size={16} />
      <input bind:this={input} bind:value={query} onkeydown={onKeydown}
        placeholder={loading ? "Loading models…" : "Search, or type any model name and press Enter"} />
    </div>
    {#if error}
      <p class="note">Couldn't list this provider's models ({error}). Type a model name and press Enter.</p>
    {/if}
    <div class="items">
      {#each shown as m, i (m.id)}
        <button class:sel={i === index} onmouseenter={() => (index = i)} onclick={() => pick(m.id)}>
          <span class="id">{m.id}</span>
          {#if m.context_window}<span class="ctx">{fmt(m.context_window)}</span>{/if}
          {#if m.images}<span class="cap" title="Accepts images"><Icon name="image" size={13} /></span>{/if}
          {#if m.id === current}<span class="cur"><Icon name="check" size={14} stroke={2.4} /></span>{/if}
        </button>
      {:else}
        {#if !loading && query.trim()}
          <button class="sel" onclick={() => pick(query.trim())}>Use <span class="id">{query.trim()}</span></button>
        {/if}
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
  }
  .picker {
    width: min(560px, 92vw);
    border-radius: 16px;
    border: 1px solid var(--border);
    background: var(--bg-elev);
    box-shadow: var(--shadow);
    overflow: hidden;
    animation: fade-up 0.14s var(--ease);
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
    font-size: 15px;
    color: var(--text);
  }
  .note {
    margin: 0;
    padding: 10px 16px;
    font-size: 12.5px;
    color: var(--muted);
    border-bottom: 1px solid var(--border);
  }
  .items {
    max-height: 50vh;
    overflow-y: auto;
    padding: 6px;
  }
  button {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 8px 10px;
    border: 0;
    border-radius: 9px;
    background: transparent;
    color: var(--text-2);
    text-align: left;
  }
  button.sel {
    background: var(--accent-soft);
    color: var(--text);
  }
  .id {
    font: 13px var(--mono);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .ctx {
    margin-left: auto;
    font-size: 12px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .cap {
    color: var(--muted);
  }
  .cur {
    color: var(--accent);
  }
  .id + .cap,
  .id + .cur {
    margin-left: auto;
  }
</style>
