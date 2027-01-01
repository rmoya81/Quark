<script>
  import {
    app, newSession, openSession, deleteSession, renameSession, markSession, pickWorkspace, closeWorkspace, openWorkspace,
    loadSetup, setTheme, baseName, newWindow, confirmAction, setSearch, answeringElsewhere, canLeave, sessionLabel, exportChat,
    tasks, openTask, leaveTask,
  } from "../lib/store.svelte.js";
  import { webBoot } from "../lib/core.js";
  import { android, tellAndroid } from "../lib/android.js";
  import { pwa, install, togglePush, appleInstallHint } from "../lib/pwa.svelte.js";
  import Icon from "./Icon.svelte";
  import Logo from "./Logo.svelte";
  import { t, i18n } from "../lib/i18n.svelte.js";

  let menu = $state(false);
  // On a phone, what was chosen shows right away (also from the Conversations tab, Home.svelte).
  const closeDrawer = () => {
    app.drawer = false;
    app.tab = null;
  };

  // Session.tree() nodes -> a flat list in tree order with depth, newest roots first. A node whose
  // parent is in another group (or gone) is a root in its own.
  function treeRows(nodes) {
    const byName = new Map(nodes.map((n) => [n.name, n]));
    const children = new Map();
    for (const node of nodes) {
      const parent = byName.has(node.parent) ? node.parent : null;
      if (!children.has(parent)) children.set(parent, []);
      children.get(parent).push(node);
    }
    const out = [];
    const walk = (parent, depth) => {
      const list = (children.get(parent) || []).slice().sort((a, b) => (depth === 0 ? b.mtime - a.mtime : a.mtime - b.mtime));
      for (const node of list) {
        out.push({ ...node, depth });
        walk(node.name, depth + 1);
      }
    };
    walk(null, 0);
    return out;
  }

  // One that is answering its first message may not be in the list yet, and is the way back to it.
  let unlisted = $derived(
    Object.keys(app.others)
      .filter((name) => answeringElsewhere(name) && !app.sessions.some((s) => s.name === name))
      .map((name) => ({ name, mtime: Date.now() / 1000 })),
  );
  let pinned = $derived(treeRows(app.sessions.filter((n) => n.mark === "pinned")));
  let others = $derived(treeRows([...unlisted, ...app.sessions.filter((n) => !n.mark)]));
  // Conversations by day, like a phone's history: Today, Yesterday, This week, Earlier. A
  // branch stays under its conversation, whatever its own date.
  function bucket(mtime) {
    const start = new Date();
    start.setHours(0, 0, 0, 0);
    const day = start.getTime() / 1000;
    if (mtime >= day) return "today";
    if (mtime >= day - 86400) return "yesterday";
    if (mtime >= day - 86400 * 6) return "week";
    return "earlier";
  }
  let grouped = $derived.by(() => {
    const out = [];
    let last = null;
    for (const row of others) {
      const b = row.depth > 0 || !row.mtime ? last ?? "today" : bucket(row.mtime);
      if (b !== last) out.push({ head: b });
      out.push({ row });
      last = b;
    }
    return out;
  });
  let archived = $derived(treeRows(app.sessions.filter((n) => n.mark === "archived")));
  let showArchived = $state(false);

  function when(mtime) {
    const seconds = Date.now() / 1000 - mtime;
    if (seconds < 60) return t("when.now");
    if (seconds < 3600) return t("when.minutes", { n: Math.floor(seconds / 60) });
    if (seconds < 86400) return t("when.hours", { n: Math.floor(seconds / 3600) });
    if (seconds < 86400 * 7) return t("when.days", { n: Math.floor(seconds / 86400) });
    return new Date(mtime * 1000).toLocaleDateString(i18n.lang, { month: "short", day: "numeric" });
  }

  let searching = $derived(!!app.search.query.trim());
  let searchField;

  function clearSearch() {
    setSearch("");
    searchField.focus();
  }

  function searchKeys(event) {
    if (event.key === "Escape" && app.search.query) {
      event.preventDefault();
      event.stopPropagation(); // Escape again, with the field empty, does what it does elsewhere
      setSearch("");
    }
  }

  const STATE = { working: "side.answering", waiting: "side.needsPermission", done: "side.finished", error: "side.hitError" };

  const RELATION = { fork: "side.forked", clone: "side.copy", abandoned: "side.rewound" };

  function cycleTheme() {
    setTheme(app.theme === "system" ? "dark" : app.theme === "dark" ? "light" : "system");
  }

  // Inline rename: the row's name turns into a text field (Enter saves, Esc cancels).
  let editing = $state(null);
  let draft = $state("");
  let options = $state(null); // the session whose options are showing

  function startRename(name) {
    options = null;
    editing = name;
    draft = name;
  }

  async function finishRename(save) {
    const name = editing;
    if (name === null) return;
    editing = null;
    if (save) await renameSession(name, draft);
  }

  function renameKeys(event) {
    if (event.key === "Enter") {
      event.preventDefault();
      finishRename(true);
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      finishRename(false);
    }
  }

  function focusSelect(node) {
    node.focus();
    node.select();
  }

  // Escape closes the row's options or the folder menu, whichever is open.
  function closeMenus(event) {
    if (event.key !== "Escape" || event.defaultPrevented || (options === null && !menu)) return;
    options = null;
    menu = false;
    event.preventDefault();
    event.stopImmediatePropagation(); // not also: close the drawer, or cancel the running turn
  }

  // The last row's options open below the fold of the list: bring them (Delete) into view.
  function showOptions(node) {
    node.scrollIntoView({ block: "nearest" });
  }

  function mark(name, value) {
    options = null;
    markSession(name, value);
  }

  async function confirmDelete(name) {
    options = null;
    if (await confirmAction(t("side.confirmDelete", { name }))) deleteSession(name);
  }
</script>

<svelte:window onkeydowncapture={closeMenus} />

{#snippet session(row)}
  {@const answering = (app.busy && row.name === app.sessionsCurrent) || answeringElsewhere(row.name)}
  {@const state = app.others[row.name]?.state ?? (answering ? "working" : null)}
  <div class="row" class:active={row.name === app.sessionsCurrent} class:opened={options === row.name} style="--depth: {row.depth}">
    {#if editing === row.name}
      <input
        class="rename"
        aria-label={t("side.newName", { name: row.name })}
        maxlength="100"
        bind:value={draft}
        onkeydown={renameKeys}
        onblur={() => finishRename(true)}
        use:focusSelect
      />
    {:else}
      <button class="open" onclick={() => { closeDrawer(); openSession(row.name); }} disabled={!canLeave() && row.name !== app.sessionsCurrent}
        ondblclick={() => !answering && startRename(row.name)}
        oncontextmenu={(e) => { if (app.touch && !answering) { e.preventDefault(); options = options === row.name ? null : row.name; } }}
        title={row.summary || (sessionLabel(row.name, row.title) !== row.name ? `${row.title}\n(${row.name})` : row.name)}>
        {#if row.depth > 0}<span class="branch"><Icon name="branch" size={13} /></span>{/if}
        <span class="sname">{sessionLabel(row.name, row.title)}</span>
        {#if row.relation}<span class="tag tag-{row.relation}">{RELATION[row.relation] ? t(RELATION[row.relation]) : row.relation}</span>{/if}
        {#if state}
          <span class="state {state}" role="img" title={t(STATE[state])} aria-label={t(STATE[state])}></span>
        {:else}
          <span class="meta">{when(row.mtime)}</span>
        {/if}
      </button>
      {#if !answering}
        <div class="actions">
          <button class="icon-btn" title={t("side.options")} aria-label={t("side.optionsFor", { name: row.name })} aria-expanded={options === row.name}
            onclick={() => (options = options === row.name ? null : row.name)}>
            <Icon name="dots" size={app.touch ? 18 : 15} stroke={2.6} />
          </button>
        </div>
      {/if}
    {/if}
  </div>
  {#if options === row.name && editing !== row.name && !answering}
    <div class="options" use:showOptions>
      <button onclick={() => startRename(row.name)}><Icon name="edit" size={15} /> {t("side.rename")}</button>
      <button title={t("side.shareTitle")}
        onclick={() => { options = null; exportChat("html", row.name); }}><Icon name="share" size={15} /> {t("side.share")}</button>
      <button title={t("side.shareOnlyTitle")}
        onclick={() => { options = null; exportChat("html", row.name, { tools: false }); }}><Icon name="message" size={15} /> {t("side.shareOnly")}</button>
      <button onclick={() => mark(row.name, row.mark === "pinned" ? null : "pinned")}>
        <Icon name="pin" size={15} /> {row.mark === "pinned" ? t("side.unpin") : t("side.pin")}
      </button>
      <button onclick={() => mark(row.name, row.mark === "archived" ? null : "archived")}>
        <Icon name="archive" size={15} /> {row.mark === "archived" ? t("side.unarchive") : t("side.archive")}
      </button>
      <button class="danger" onclick={() => confirmDelete(row.name)}><Icon name="trash" size={15} /> {t("common.delete")}</button>
    </div>
  {/if}
{/snippet}

<aside class="sidebar">
  <div class="top" data-tauri-drag-region>
    <div class="workspace-wrap">
      <button class="workspace" onclick={() => { options = null; menu = !menu; }} title={app.workspace}>
        <Logo size={20} />
        <span class="ws-name">{baseName(app.workspace)}</span>
        <Icon name="down" size={14} />
      </button>
      {#if menu}
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <div class="backdrop" onclick={() => (menu = false)}></div>
        <div class="menu" role="menu">
          <div class="menu-path">{app.workspace}</div>
          <button role="menuitem" onclick={() => { menu = false; pickWorkspace(); }}><Icon name="folder" size={15} /> {t("side.openFolder")}</button>
          <button role="menuitem" onclick={() => { menu = false; newWindow(); }}><Icon name="window" size={15} /> {t("side.newWindow")}</button>
          {#if app.recent.filter((p) => p !== app.workspace).length}
            <div class="menu-sep"></div>
            {#each app.recent.filter((p) => p !== app.workspace).slice(0, 5) as path (path)}
              <button role="menuitem" onclick={() => { menu = false; openWorkspace(path); }} title={path}>
                <Icon name="clock" size={15} /> {baseName(path)}
              </button>
            {/each}
          {/if}
          <div class="menu-sep"></div>
          <button role="menuitem" onclick={() => { menu = false; closeWorkspace(); }}><Icon name="x" size={15} /> {t("side.closeFolder")}</button>
        </div>
      {/if}
    </div>
  </div>


  <div class="search">
    <Icon name="search" size={14} />
    <input
      type="text"
      aria-label={t("side.searchSessions")}
      placeholder={t("side.search")}
      enterkeyhint="search"
      autocomplete="off"
      spellcheck="false"
      bind:this={searchField}
      value={app.search.query}
      oninput={(e) => setSearch(e.currentTarget.value)}
      onkeydown={searchKeys}
    />
    {#if app.search.query}
      <button class="icon-btn" title={t("side.clearSearch")} aria-label={t("side.clearSearch")} onclick={clearSearch}>
        <Icon name="x" size={14} />
      </button>
    {/if}
  </div>

  <button class="new-chat" onclick={() => { closeDrawer(); newSession(); }} disabled={!canLeave()}>
    <Icon name="plus" size={16} /> {t("side.newChat")}
  </button>

  <div class="list">
    {#if searching}
      {#if !app.search.results || app.search.results.length}
        <div class="list-title" role="status">{app.search.results ? t("side.results", { n: app.search.results.length }) : t("side.searching")}</div>
      {/if}
      {#each app.search.results ?? [] as hit (hit.name)}
        <button class="hit" class:active={hit.name === app.sessionsCurrent} title={hit.name}
          disabled={!canLeave() && hit.name !== app.sessionsCurrent}
          onclick={() => { closeDrawer(); openSession(hit.name); }}>
          <span class="hit-head">
            <span class="sname">{hit.name}</span>
            {#if hit.mark}<span class="tag">{t(`side.mark.${hit.mark}`)}</span>{/if}
            <span class="meta">{when(hit.mtime)}</span>
          </span>
          {#if hit.snippet}<span class="snippet">{hit.snippet}</span>{/if}
        </button>
      {:else}
        {#if app.search.results}<p class="empty">{t("side.noMatch")}</p>{/if}
      {/each}
    {:else}
    {#if app.info?.panels?.length}
      <div class="list-title">{t("side.panels")}</div>
      {#each app.info.panels as p (`${p.plugin}/${p.id}`)}
        <button class="panel-row" class:active={app.panel?.plugin === p.plugin && app.panel?.id === p.id}
          title={t("side.fromPlugin", { name: p.plugin })} aria-pressed={app.panel?.plugin === p.plugin && app.panel?.id === p.id}
          onclick={() => { closeDrawer(); app.panel = app.panel?.plugin === p.plugin && app.panel?.id === p.id ? null : p; }}>
          <Icon name="panel" size={15} /><span class="sname">{p.title}</span>
        </button>
      {/each}
    {/if}
    {#if tasks.list.some((x) => x.status !== "merged")}
      <div class="list-title">{t("tasks.title")}</div>
      {#each tasks.list.filter((x) => x.status !== "merged").slice(0, 8) as task (task.name)}
        <button class="panel-row task-row" title={task.prompt}
          onclick={() => { closeDrawer(); openTask(task); }}>
          <Icon name={task.status === "done" ? "check" : task.status === "running" || task.status === "queued" ? "momentum" : "branch"} size={15} />
          <span class="sname">{task.name}</span>
          <span class="tstate s-{task.status}">{t(`tasks.status.${task.status}`)}</span>
        </button>
      {/each}
    {/if}
    {#if tasks.viewing}
      <button class="panel-row" onclick={() => { closeDrawer(); leaveTask(); }}>
        <Icon name="chevron" size={15} /><span class="sname">{t("tasks.back")}</span>
      </button>
    {:else}
    {#if pinned.length}
      <div class="list-title">{t("side.pinned")}</div>
      {#each pinned as row (row.name)}{@render session(row)}{/each}
    {/if}
    {#each grouped as g (g.head ? `head-${g.head}` : g.row.name)}
      {#if g.head}<div class="list-title">{t(`side.day.${g.head}`)}</div>{:else}{@render session(g.row)}{/if}
    {:else}
      {#if !app.sessions.length}<p class="empty">{t("side.noSessions")}</p>{/if}
    {/each}
    {#if app.sessions.length && app.sessions.length <= 2}<p class="empty few">{t("side.fewHint")}</p>{/if}
    {#if app.touch && app.sessions.length}<p class="empty hold">{t("side.longPressHint")}</p>{/if}
    {#if archived.length}
      <button class="list-title fold" aria-expanded={showArchived} onclick={() => (showArchived = !showArchived)}>
        <Icon name={showArchived ? "down" : "chevron"} size={12} /> {t("side.archived", { n: archived.length })}
      </button>
      {#each archived as row (row.name)}
        {#if showArchived || row.name === app.sessionsCurrent || app.others[row.name]}{@render session(row)}{/if}
      {/each}
    {/if}
    {/if}
    {/if}
  </div>

  <div class="bottom">
    <button class="icon-btn" title={t("side.settings")} onclick={() => { closeDrawer(); loadSetup(); }}><Icon name="settings" /><span class="blabel">{t("side.settingsShort")}</span></button>
    <button class="icon-btn" title={t("side.theme", { theme: t(`theme.${app.theme}`) })} onclick={cycleTheme}>
      <Icon name={app.theme === "light" ? "sun" : app.theme === "dark" ? "moon" : "monitor"} /><span class="blabel">{t("side.themeShort")}</span>
    </button>
    <button class="icon-btn" title={t("side.commands")} onclick={() => { closeDrawer(); app.palette = true; }}><Icon name={app.touch ? "list" : "command"} /><span class="blabel">{t("side.commandsShort")}</span></button>
    {#if pwa.push}
      <button class="icon-btn" class:lit={pwa.subscribed} disabled={pwa.busy}
        title={pwa.subscribed ? t("side.noticesOn") : t("side.noticesOffTitle")}
        aria-label={pwa.subscribed ? t("side.noticesTurnOff") : t("side.noticesTurnOn")}
        aria-pressed={pwa.subscribed} onclick={togglePush}><Icon name={pwa.subscribed ? "bell-on" : "bell"} /><span class="blabel">{t("side.noticesShort")}</span></button>
    {/if}
    {#if pwa.canInstall}
      <button class="icon-btn" title={t("side.install")} aria-label={t("side.install")} onclick={install}><Icon name="install" /><span class="blabel">{t("side.installShort")}</span></button>
    {/if}
    {#if pwa.appleHint}
      <button class="icon-btn" title={t("side.install")} aria-label={t("side.install")} onclick={appleInstallHint}><Icon name="install" /><span class="blabel">{t("side.installShort")}</span></button>
    {/if}
    {#if android}
      <button class="icon-btn" title={t("side.phoneAppTitle")} aria-label={t("side.phoneApp")} onclick={() => { closeDrawer(); tellAndroid("settings"); }}><Icon name="phone" /><span class="blabel">{t("side.computersShort")}</span></button>
    {/if}
    {#if webBoot?.phone}
      <button class="icon-btn" title={t("side.openOnPhone")} aria-label={t("side.openOnPhone")} onclick={() => { closeDrawer(); app.phone = true; }}><Icon name="phone" /><span class="blabel">{t("side.phoneShort")}</span></button>
    {/if}
  </div>
</aside>

<style>
  .sidebar {
    display: flex;
    flex-direction: column;
    min-height: 0;
    background: var(--bg);
    border-right: 1px solid var(--border);
  }
  .top {
    padding: 12px 10px 6px;
  }
  :global([data-platform="mac"]) .top {
    padding-top: 38px;
  }
  .workspace-wrap {
    position: relative;
  }
  .workspace {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 8px 8px;
    border-radius: var(--radius);
    border: 0;
    background: transparent;
    font-weight: var(--fw-strong);
    font-size: var(--fs-body);
    text-align: left;
  }
  .workspace:hover {
    background: var(--surface-2);
  }
  .ws-name {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .backdrop {
    position: fixed;
    inset: 0;
    z-index: 10;
  }
  .menu {
    position: absolute;
    top: calc(100% + 4px);
    left: 0;
    right: 0;
    z-index: 11;
    padding: 6px;
    border-radius: var(--radius-lg);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    box-shadow: var(--shadow);
    animation: fade-up 0.14s var(--ease);
  }
  .menu-path {
    font: var(--fs-xs) var(--font);
    color: var(--muted);
    padding: 6px 8px 8px;
    overflow-wrap: anywhere;
  }
  .menu button {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 8px 8px;
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    text-align: left;
    color: var(--text-2);
  }
  .menu button:hover {
    background: var(--surface-2);
    color: var(--text);
  }
  .menu-sep {
    height: 1px;
    background: var(--border);
    margin: 6px 4px;
  }
  /* Calm: the one action of the list, in the accent's colour, without a box. */
  .new-chat {
    margin: 2px 6px 4px;
    display: flex;
    align-items: center;
    gap: 8px;
    height: 36px;
    padding: 0 10px;
    border-radius: var(--radius);
    border: 0;
    background: none;
    color: var(--accent-fg);
    font-weight: var(--fw-medium);
  }
  .new-chat:hover:not(:disabled) {
    background: var(--surface-2);
  }
  .new-chat:disabled {
    opacity: 0.5;
  }
  .search {
    display: flex;
    align-items: center;
    gap: 6px;
    margin: 0 10px 4px;
    padding-left: 10px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    color: var(--muted);
  }
  .search:focus-within {
    border-color: var(--accent);
  }
  .search input {
    flex: 1;
    min-width: 0;
    height: 30px;
    border: 0;
    background: transparent;
    color: var(--text);
    font: inherit;
    font-size: var(--fs-md);
    outline: none;
  }
  .search .icon-btn {
    width: 28px;
    height: 28px;
  }
  .hit {
    display: flex;
    flex-direction: column;
    justify-content: center;
    gap: 2px;
    width: 100%;
    padding: 6px 10px;
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    color: var(--text-2);
    text-align: left;
    font-size: var(--fs-md);
  }
  .hit:hover:not(:disabled) {
    background: var(--surface-2);
    color: var(--text);
  }
  .hit:disabled {
    opacity: 0.55;
    cursor: default;
  }
  .hit.active {
    background: var(--accent-soft);
    color: var(--text);
  }
  .hit-head {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .snippet {
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
    overflow-wrap: anywhere;
    font-size: var(--fs-xs);
    color: var(--muted);
  }
  .list {
    flex: 1;
    overflow-y: auto;
    padding: 0 6px 10px;
  }
  .list-title {
    font-size: var(--fs-xs);
    color: var(--muted);
    font-weight: var(--fw-medium);
    padding: 14px 10px 4px;
  }
  .fold {
    display: flex;
    align-items: center;
    gap: 4px;
    width: 100%;
    border: 0;
    background: transparent;
  }
  .fold:hover {
    color: var(--text-2);
  }
  .options {
    margin: 2px 4px 8px 10px;
    padding: 4px;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--bg-elev);
  }
  .options button {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 6px 8px;
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    color: var(--text-2);
    font-size: var(--fs-md);
    text-align: left;
  }
  .options button:hover {
    background: var(--surface-2);
    color: var(--text);
  }
  /* Delete stands apart from the rest. */
  .options .danger {
    margin-top: 10px;
    color: var(--danger);
  }
  .row {
    position: relative;
    padding-left: calc(var(--depth) * 14px);
  }
  .open {
    display: flex;
    align-items: center;
    gap: 6px;
    width: 100%;
    padding: 6px 10px;
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    color: var(--text-2);
    text-align: left;
    font-size: var(--fs-md);
  }
  .open:hover:not(:disabled) {
    background: var(--surface-2);
    color: var(--text);
  }
  .open:disabled {
    opacity: 0.55;
    cursor: default;
  }
  .row.active .open {
    background: var(--bg-elev);
    box-shadow: 0 0 0 1px var(--border);
    color: var(--text);
    font-weight: var(--fw-medium);
  }
  .branch {
    color: var(--muted);
  }
  .sname {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .tag {
    font-size: var(--fs-xs);
    padding: 1px 6px;
    border-radius: var(--r-xs);
    background: var(--surface-2);
    color: var(--muted);
  }
  .tag-abandoned {
    color: var(--warn);
  }
  .meta {
    font-size: var(--fs-xs);
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .state {
    flex: none;
    width: 8px;
    height: 8px;
    margin: 0 4px;
    border-radius: 50%;
    background: var(--accent);
  }
  .state.working {
    animation: pulse 1.4s ease-in-out infinite;
  }
  .state.waiting {
    background: var(--warn);
  }
  .state.error {
    background: var(--danger);
  }
  .actions {
    position: absolute;
    right: 4px;
    top: 50%;
    transform: translateY(-50%);
    display: flex;
    gap: 2px;
    opacity: 0;
  }
  .actions .icon-btn {
    width: 24px;
    height: 24px;
  }
  .row:hover .actions,
  .row.opened .actions,
  .actions:focus-within {
    opacity: 1;
  }
  .row:hover .open,
  .row.opened .open {
    padding-right: 34px;
  }
  .rename {
    width: 100%;
    padding: 6px 10px;
    border-radius: var(--r-sm);
    border: 1px solid var(--accent);
    background: var(--bg-elev);
    color: var(--text);
    font: inherit;
    outline: none;
  }
  .row.active .meta {
    color: var(--muted);
  }
  .row:hover .meta,
  .row.opened .meta {
    visibility: hidden;
  }
  .empty {
    color: var(--muted);
    font-size: var(--fs-sm);
    padding: 4px 10px;
  }
  .bottom .lit {
    color: var(--accent-fg);
  }
  .bottom {
    display: flex;
    align-items: center;
    gap: 2px;
    padding: 8px 10px;
    border-top: 1px solid var(--border);
  }
  .blabel {
    display: none;
  }
  .few,
  .hold {
    margin-top: 10px;
    line-height: 1.4;
  }
  .task-row .sname {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .tstate {
    font-size: var(--fs-xs);
    color: var(--muted);
  }
  .tstate.s-running, .tstate.s-queued { color: var(--accent-fg); }
  .tstate.s-done { color: var(--ok); }
  .tstate.s-failed, .tstate.s-interrupted { color: var(--danger); }
  .panel-row {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    padding: 8px 10px;
    border: 0;
    border-radius: var(--r-sm);
    background: none;
    color: var(--text-2);
    text-align: left;
    font: inherit;
    cursor: pointer;
  }
  .panel-row:hover {
    background: var(--surface-2);
  }
  .panel-row.active {
    background: var(--accent-soft);
    color: var(--text);
  }
</style>
