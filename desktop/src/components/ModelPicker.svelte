<script>
  import { onMount } from "svelte";
  import { app, listProfiles, listModels, setModel, setProvider, openProfiles, focusComposer } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";

  let query = $state(app.modelQuery);
  let info = $state(null); // the core's `profiles` answer
  let lists = $state([]); // one per model in use: [{ profile, role, provider, models, current, closed, error, loading }]
  let switching = $state(false);
  let index = $state(0);
  let input = $state();

  onMount(() => {
    app.modelQuery = "";
    if (!app.touch) input.focus(); // on a phone the keyboard would cover the lists
    load();
  });

  async function load() {
    try {
      info = await listProfiles();
    } catch (err) {
      lists = [{ profile: null, models: [], error: err.message }];
      return;
    }
    const duo = app.status.duo;
    const wanted = duo
      ? [{ profile: duo.worker, role: "Worker" }, { profile: duo.expert, role: "Expert" }]
      : [{ profile: app.status.profile || "main", role: null }];
    lists = wanted.map((w) => ({ ...w, provider: describe(w.profile), models: [], loading: true }));
    for (const list of lists) {
      listModels(list.profile)
        .then((result) => Object.assign(list, result))
        .catch((err) => (list.error = err.message))
        .finally(() => (list.loading = false));
    }
  }

  function describe(name) {
    return (name === "main" ? info.main : info.profiles.find((p) => p.name === name))?.provider ?? "";
  }

  let providers = $derived.by(() => {
    if (!info) return [];
    const duo = app.status.duo;
    const out = [{ name: "main", provider: info.main.provider, model: info.main.model }, ...info.profiles.map((p) => ({ name: p.name, provider: p.provider, model: p.model_now }))]
      .map((p) => ({ ...p, on: !duo && (app.status.profile || "main") === p.name }));
    if (info.duo.worker) {
      const [worker, expert] = duo ? [duo.worker, duo.expert] : [info.duo.worker, info.duo.expert];
      out.unshift({ name: null, label: "Duo", provider: `${worker} + ${expert}`, model: "A worker and an expert share the work", on: !!duo });
    }
    return out;
  });

  async function choose(provider) {
    if (provider.on || switching) return;
    switching = true;
    if (await setProvider(provider.name)) {
      query = "";
      await load();
    }
    switching = false;
  }

  // What the arrows and Enter go through: every list's models, then the typed name for the
  // servers that may take one they don't list.
  let shown = $derived.by(() => {
    const typed = query.trim();
    const q = typed.toLowerCase();
    return lists.map((list) => {
      const rows = (q ? list.models.filter((m) => m.id.toLowerCase().includes(q)) : list.models).slice(0, 200);
      const custom = typed && !list.loading && !list.closed && !list.models.some((m) => m.id === typed) ? typed : null;
      return { ...list, rows, custom };
    });
  });
  let options = $derived([
    ...shown.flatMap((list) => list.rows.map((m) => ({ key: `${list.role}/${m.id}`, id: m.id, list }))),
    ...shown.filter((list) => list.custom).map((list) => ({ key: `${list.role}//`, id: list.custom, list })),
  ]);
  let selected = $derived(options[Math.min(index, options.length - 1)]?.key);
  const hover = (key) => (index = options.findIndex((o) => o.key === key));

  $effect(() => {
    void query;
    index = 0;
  });

  function close() {
    app.modelPicker = false;
    focusComposer();
  }

  function pick(id, list) {
    close();
    if (id && id !== list.current) setModel(id, list.profile);
  }

  function onKeydown(e) {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      close();
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      index = Math.min(index + 1, options.length - 1);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      index = Math.max(index - 1, 0);
    } else if (e.key === "Enter" && e.target === input) {
      e.preventDefault();
      const option = options[Math.min(index, options.length - 1)];
      if (option) pick(option.id, option.list);
    }
  }

  const fmt = (n) => (n >= 1_000_000 ? `${(n / 1_000_000).toFixed(1)}M` : `${Math.round(n / 1000)}k`);
</script>

<svelte:window onkeydown={onKeydown} />

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="overlay" onclick={close}>
  <div class="picker" onclick={(e) => e.stopPropagation()} role="dialog" tabindex="-1" aria-label="Provider and model">
    <div class="providers">
      <div class="head">
        <span class="title">Provider</span>
        <button class="manage" onclick={openProfiles} disabled={app.busy}><Icon name="settings" size={13} /> Add or edit…</button>
        <button class="icon-btn" title="Close" aria-label="Close" onclick={close}><Icon name="x" size={15} /></button>
      </div>
      <div class="chips" role="radiogroup" aria-label="Provider">
        {#each providers as p (p.name)}
          <button class="prov" role="radio" aria-checked={p.on} class:on={p.on} disabled={app.busy || switching} title={p.model} onclick={() => choose(p)}>
            <b>{p.label ?? p.name}</b><small>{p.provider}</small>
          </button>
        {/each}
      </div>
      {#if app.busy}<p class="hint">Wait for the reply to finish to change provider.</p>{/if}
    </div>
    <div class="search">
      <Icon name="search" size={16} />
      <input bind:this={input} bind:value={query} placeholder="Search a model, or type any name" spellcheck="false" autocapitalize="off" autocomplete="off" />
    </div>
    <div class="items">
      {#each shown as list (list.role)}
        {#if list.role}
          <div class="list-head"><b>{list.role}</b> {list.profile} · {list.provider}</div>
        {/if}
        {#if list.error}
          <p class="note">Couldn't list the models of {list.profile} ({list.error}). You can type a name.</p>
        {:else if list.loading}
          <p class="note">Loading models…</p>
        {/if}
        {#each list.rows as m (m.id)}
          {@const key = `${list.role}/${m.id}`}
          <button class="item" class:sel={key === selected} onmouseenter={() => hover(key)} onclick={() => pick(m.id, list)}>
            <span class="id">{m.id}</span>
            {#if m.context_window}<span class="ctx">{fmt(m.context_window)}</span>{/if}
            {#if m.images}<span class="cap" title="Accepts images"><Icon name="image" size={13} /></span>{/if}
            {#if m.id === list.current}<span class="cur"><Icon name="check" size={14} stroke={2.4} /></span>{/if}
          </button>
        {:else}
          {#if !list.loading && !list.error && list.closed}<p class="note">{list.profile} has no model with that name.</p>{/if}
        {/each}
      {/each}
      {#each shown.filter((l) => l.custom) as list (list.role)}
        {@const key = `${list.role}//`}
        <button class="item" class:sel={key === selected} onmouseenter={() => hover(key)} onclick={() => pick(list.custom, list)}>
          Use <span class="id">{list.custom}</span>{#if list.role}<span class="ctx">as the {list.role.toLowerCase()} ({list.profile})</span>{/if}
        </button>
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
    padding-top: 10vh;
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
    padding: 6px 10px 8px;
    font-size: 12.5px;
    color: var(--muted);
    overflow-wrap: anywhere;
  }
  .providers {
    padding: 10px 14px 12px;
    border-bottom: 1px solid var(--border);
  }
  .head {
    display: flex;
    align-items: center;
    gap: 4px;
    margin-bottom: 6px;
  }
  .title,
  .list-head {
    flex: 1;
    font-size: 12px;
    color: var(--muted);
  }
  .list-head {
    padding: 8px 10px 4px;
  }
  .list-head b {
    color: var(--text);
    margin-right: 4px;
  }
  .manage {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 4px 8px;
    border: 0;
    border-radius: 7px;
    background: transparent;
    color: var(--muted);
    font-size: 12.5px;
  }
  .manage:hover:not(:disabled) {
    background: var(--surface-2);
    color: var(--text);
  }
  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .prov {
    display: grid;
    gap: 1px;
    padding: 6px 12px;
    border: 1px solid var(--border);
    border-radius: 9px;
    background: var(--surface);
    color: var(--text-2);
    text-align: left;
  }
  .prov b {
    font-weight: 560;
    font-size: 13px;
  }
  .prov small {
    font-size: 11.5px;
    color: var(--muted);
  }
  .prov.on {
    border-color: var(--accent);
    background: var(--accent-soft);
    color: var(--text);
  }
  .prov:disabled:not(.on),
  .manage:disabled {
    opacity: 0.55;
  }
  .hint {
    margin: 8px 0 0;
    font-size: 12.5px;
    color: var(--muted);
  }
  .items {
    max-height: 50vh;
    overflow-y: auto;
    padding: 6px;
  }
  .item {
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
  .item.sel {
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
