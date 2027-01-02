<script>
  import { onMount, tick } from "svelte";
  import { app, listProfiles, listModels, setModel, setEffort, focusComposer, providerShown, profileLabel, modelName, EFFORT_LEVELS } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";
  import { under } from "../lib/under.js";
  import { t } from "../lib/i18n.svelte.js";

  let query = $state(app.modelQuery);
  let info = $state(null); // the core's `profiles` answer
  let lists = $state([]); // one per model in use: [{ profile, role, provider, models, current, closed, error, loading }]
  let index = $state(null); // null until it's moved: the model in use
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

  const NOT_CHAT = /(^|[\/_:.-])(embed(ding)?s?|text-embedding|nomic-embed|bge|e5|gte|minilm|mxbai-embed|rerank(er)?|snowflake-arctic-embed)([\/_:.-]|\d|$)/i;

  function describe(name) {
    const p = name === "main" ? info.main : info.profiles.find((x) => x.name === name);
    return p ? providerShown(p.provider, name === "main" ? app.setup?.flags?.base_url : p.base_url) : "";
  }

  // What the arrows and Enter go through: every list's models, then the typed name for the
  // servers that may take one they don't list.
  let shown = $derived.by(() => {
    const typed = query.trim();
    const q = typed.toLowerCase();
    return lists.map((list) => {
      // Models that only turn text into numbers (embeddings, rerankers) can't hold a conversation:
      // left out, unless it's the one in use or you search for it by name.
      const talks = list.models.filter((m) => q || m.id === list.current || !NOT_CHAT.test(m.id));
      // The model in use comes first when its server doesn't list it (renamed, removed, or a name
      // the server takes without listing): the picker must still show, and tick, what is in use.
      if (list.current && !list.loading && !list.models.some((m) => m.id === list.current))
        talks.unshift({ id: list.current, unlisted: !list.error }); // can't say it isn't listed if the list didn't come
      // The model in use first, as in Settings › Models: seen without scrolling.
      if (!q) {
        const at = talks.findIndex((m) => m.id === list.current);
        if (at > 0) talks.unshift(...talks.splice(at, 1));
      }
      const rows = (q ? talks.filter((m) => m.id.toLowerCase().includes(q)) : talks).slice(0, 200);
      const custom = typed && !list.loading && !list.closed && !list.models.some((m) => m.id === typed) && typed !== list.current ? typed : null;
      return { ...list, rows, custom };
    });
  });
  let options = $derived([
    ...shown.flatMap((list) => list.rows.map((m) => ({ key: `${list.role}/${m.id}`, id: m.id, list }))),
    ...shown.filter((list) => list.custom).map((list) => ({ key: `${list.role}//`, id: list.custom, list })),
  ]);
  // Opened from one of the duo's chips: start on that model (the expert's chip lands on the expert).
  const role = typeof app.modelPicker === "string" ? app.modelPicker : null;
  const inUse = (o) => o.id === o.list.current && (!role || o.list.role === role);
  let at = $derived(
    index === null ? (query.trim() ? 0 : Math.max(0, options.findIndex(inUse))) : Math.min(index, options.length - 1)
  );
  // On a phone the keyboard highlight only shows once you type or move: at first the models in use
  // are the only marked rows, all marked the same way.
  let moved = $derived(!app.narrow || index !== null || !!query.trim());
  let selected = $derived(options[at]?.key);
  let hovered = null;
  const hover = (key) => {
    hovered = key;
    index = options.findIndex((o) => o.key === key);
  };

  // Keep the selected row in sight when it moved by itself or with the arrows, not the mouse.
  let items;
  $effect(() => {
    if (selected !== hovered)
      tick().then(() => {
        const row = items?.querySelector(`[data-key="${CSS.escape(selected ?? "")}"]`);
        // The chosen role's section from its heading, so you see whose list it is.
        const from = index === null && !query.trim() && role ? row?.closest(".group") : null;
        (from ?? row)?.scrollIntoView({ block: from ? "start" : "nearest" });
      });
    hovered = null;
  });

  $effect(() => {
    void query;
    index = null;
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
      index = Math.min(at + 1, options.length - 1);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      index = Math.max(at - 1, 0);
    } else if (e.key === "Enter" && e.target === input) {
      e.preventDefault();
      const option = options[at];
      if (option) pick(option.id, option.list);
    }
  }

  const fmt = (n) => (n >= 1_000_000 ? `${(n / 1_000_000).toFixed(1)}M` : `${Math.round(n / 1000)}k`);
</script>

<svelte:window onkeydown={onKeydown} />

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="overlay" onclick={close}>
  <div class="picker" onclick={(e) => e.stopPropagation()} role="dialog" tabindex="-1" aria-label={t("setup.model")} use:under={".bar .model:not(.provider)"}>
    <div class="search">
      <Icon name="search" size={16} />
      <input bind:this={input} bind:value={query} placeholder={t("mp.search")} spellcheck="false" autocapitalize="off" autocomplete="off" />
    </div>
    {#if app.narrow}
      <!-- On a phone the header has no provider button: it's here. -->
      <button class="provider-row" onclick={() => { app.modelPicker = false; app.providerPicker = true; }}>
        <span>{t("setup.provider")}</span>
        <b>{app.status.duo ? t("mp.duo") : !app.status.profile || app.status.profile === "main" ? (info ? describe("main") : "") : profileLabel(app.status.profile)}</b>
        <Icon name="down" size={13} />
      </button>
    {/if}
    <div class="items" bind:this={items}>
      {#each shown as list (list.role)}
        <div class="group" class:duo={!!list.role} data-role={list.role}>
        {#if list.role}
          <!-- Same icons as the home card's chips: worker = bot, expert = brain. -->
          <div class="group-head">
            <span class="gicon"><Icon name={list.role === "Expert" ? "brain" : "bot"} size={18} /></span>
            <span class="gtext"><b>{t(`mp.role.${list.role}`)}</b><span>{list.profile} · {list.provider}</span></span>
          </div>
        {:else if list.profile && shown.length > 1}
          <div class="list-head">{list.profile} · {list.provider}</div>
        {/if}
        {#if list.error}
          <p class="note">{t("mp.cantList", { profile: list.profile, error: list.error })}</p>
        {:else if list.loading}
          <p class="note">{t("mp.loading")}</p>
        {/if}
        {#each list.rows as m (m.id)}
          {@const key = `${list.role}/${m.id}`}
          <button class="item" class:sel={key === selected && moved} class:now={m.id === list.current} data-key={key}
            onmouseenter={() => hover(key)} onclick={() => pick(m.id, list)} aria-current={m.id === list.current ? "true" : undefined}>
            {#if m.unlisted}
              <span class="two"><span class="id" title={m.id}>{modelName(m.id)}</span><span class="why">{t("mp.unlisted")}</span></span>
            {:else}
              <span class="id" title={m.id}>{modelName(m.id)}</span>
            {/if}
            {#if m.context_window}<span class="ctx">{fmt(m.context_window)}</span>{/if}
            {#if m.images}<span class="cap" title={t("mp.images")}><Icon name="image" size={13} /></span>{/if}
            {#if m.id === list.current}<span class="cur"><Icon name="check" size={14} stroke={2.4} /></span>{/if}
          </button>
        {:else}
          {#if !list.loading && !list.error && list.closed}<p class="note">{t("mp.noSuch", { profile: list.profile })}</p>{/if}
        {/each}
        </div>
      {/each}
      {#each shown.filter((l) => l.custom) as list (list.role)}
        {@const key = `${list.role}//`}
        <button class="item" class:sel={key === selected && moved} data-key={key} onmouseenter={() => hover(key)} onclick={() => pick(list.custom, list)}>
          {t("mp.use")} <span class="id">{list.custom}</span>{#if list.role}<span class="ctx">{t(`mp.as.${list.role}`, { profile: list.profile })}</span>{/if}
        </button>
      {/each}
    </div>
    {#if app.status.effort_supported !== undefined && (app.status.effort_supported || app.status.effort)}
      <!-- How much it thinks belongs with the model: chosen here, under the list, on every screen. -->
      <div class="effort">
        <span class="elabel">{t("mp.effort")}</span>
        <div class="seg" role="radiogroup" aria-label={t("mp.effort")}>
          {#each EFFORT_LEVELS as level (level ?? "auto")}
            <button role="radio" aria-checked={(app.status.effort ?? null) === level} class:on={(app.status.effort ?? null) === level}
              onclick={() => setEffort(level)}>{level ? t(`effort.${level}`) : t("effort.auto")}</button>
          {/each}
        </div>
        {#if !app.status.effort_supported}<p class="enote">{t("composer.effortUnsupported")}</p>{/if}
      </div>
    {/if}
  </div>
</div>

<style>
  .provider-row {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    min-height: 44px;
    padding: 0 14px;
    border: 0;
    border-bottom: 1px solid var(--border);
    background: none;
    color: var(--text-2);
    font: inherit;
    text-align: left;
  }
  .provider-row b {
    flex: 1;
    color: var(--text);
  }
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
    width: min(460px, 92vw);
    border-radius: var(--r-xl);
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
    font-size: var(--fs-body);
    color: var(--text);
  }
  .note {
    margin: 0;
    padding: 6px 10px 8px;
    font-size: var(--fs-sm);
    color: var(--muted);
    overflow-wrap: anywhere;
  }
  .list-head {
    font-size: var(--fs-xs);
    color: var(--muted);
    padding: 8px 10px 4px;
  }
  .list-head b {
    color: var(--text);
    margin-right: 4px;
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
    border-radius: var(--radius);
    background: transparent;
    color: var(--text-2);
    text-align: left;
  }
  /* The duo: each role in its own block, headed by its icon and name. */
  .group.duo {
    border: 1px solid var(--border);
    border-radius: var(--r-xl);
    background: color-mix(in srgb, var(--text) 3%, transparent);
    padding: 4px 4px 6px;
  }
  .group.duo + .group.duo {
    margin-top: 10px;
  }
  .group-head {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 8px 8px 8px;
    border-bottom: 1px solid var(--border);
    margin-bottom: 4px;
  }
  .gicon {
    flex: none;
    display: grid;
    place-items: center;
    width: 32px;
    height: 32px;
    border-radius: var(--r-sm);
    background: var(--accent-soft);
    color: var(--accent-fg);
  }
  .gtext {
    display: flex;
    flex-direction: column;
    min-width: 0;
    line-height: 1.3;
  }
  .gtext b {
    font-size: var(--fs-sm);
    font-weight: var(--fw-strong);
    color: var(--text);
  }
  .gtext span {
    font-size: var(--fs-xs);
    color: var(--muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  /* The model in use, in every list alike. */
  .item.now .id {
    font-weight: var(--fw-medium);
  }
  .item.now {
    background: color-mix(in srgb, var(--accent) 12%, transparent);
    color: var(--text);
    font-weight: var(--fw-medium);
  }
  .item.sel {
    background: var(--accent-soft);
    color: var(--text);
  }
  .id {
    font: var(--fs-sm) var(--font);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .two {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  .why {
    font-size: var(--fs-xs);
    color: var(--muted);
  }
  .two + .cur {
    margin-left: auto;
  }
  .ctx {
    margin-left: auto;
    font-size: var(--fs-xs);
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .cap {
    color: var(--muted);
  }
  .cur {
    color: var(--accent-fg);
  }
  .id + .cap,
  .id + .cur {
    margin-left: auto;
  }
  .effort {
    padding: 10px 12px 12px;
    border-top: 1px solid var(--border);
  }
  .elabel {
    display: block;
    margin: 0 2px 6px;
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    color: var(--muted);
  }
  .seg {
    display: flex;
    padding: 3px;
    gap: 2px;
    border-radius: var(--radius);
    background: var(--surface-2);
  }
  .seg button {
    flex: 1;
    min-height: 34px;
    border: 0;
    border-radius: var(--r-sm);
    background: none;
    color: var(--text-2);
    font-weight: var(--fw-medium);
    white-space: nowrap;
  }
  .seg button.on {
    background: var(--bg-elev);
    color: var(--text);
    box-shadow: 0 1px 2px rgb(0 0 0 / 0.15);
  }
  .enote {
    margin: 6px 2px 0;
    font-size: var(--fs-sm);
    color: var(--muted);
  }
</style>
