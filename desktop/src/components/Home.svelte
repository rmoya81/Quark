<script>
  // A phone's first screen (quark web and the Android app): the computer it is talking to, what
  // waits for your OK, the latest conversations, and tabs at the bottom. It lies over the chat,
  // which stays mounted under it (nothing it was doing stops). See app.tab in store.svelte.js.
  import {
    app, newSession, openSession, loadSetup, canLeave, sessionLabel, answeringElsewhere, tasks, openTask,
    projectName, modeName, modelName, modeIcon, openChat, focusComposer,
  } from "../lib/store.svelte.js";
  import { webBoot } from "../lib/core.js";
  import { android, tellAndroid } from "../lib/android.js";
  import Sidebar from "./Sidebar.svelte";
  import Icon from "./Icon.svelte";
  import Logo from "./Logo.svelte";
  import { t, i18n } from "../lib/i18n.svelte.js";

  const STATE = { working: "side.answering", waiting: "side.needsPermission", done: "side.finished", error: "side.hitError" };

  const hour = new Date().getHours();
  const greeting = hour < 6 || hour >= 21 ? "home.evening" : hour < 14 ? "home.morning" : "home.afternoon";

  const pendingIn = (item) => item.blocks?.some((b) => (b.type === "approval" ? b : b.approval)?.state === "pending");
  let hereWaiting = $derived(app.sessionsCurrent && app.timeline.some(pendingIn));
  // Conversations that wait for an OK: the one on screen, then the ones other cores run.
  let waiting = $derived([
    ...(hereWaiting ? [app.sessionsCurrent] : []),
    ...Object.keys(app.others).filter((name) => app.others[name]?.state === "waiting" && name !== app.sessionsCurrent),
  ]);

  // The conversation on screen may be too new to be in the list yet (its first answer is running).
  let listed = $derived(
    app.sessionsCurrent && app.timeline.length && !app.sessions.some((s) => s.name === app.sessionsCurrent)
      ? [{ name: app.sessionsCurrent, mtime: Date.now() / 1000 }, ...app.sessions]
      : app.sessions,
  );
  let recent = $derived(
    listed
      .filter((s) => s.mark !== "archived" && !s.parent)
      .slice()
      .sort((a, b) => (b.mark === "pinned") - (a.mark === "pinned") || b.mtime - a.mtime)
      .slice(0, 5),
  );
  let openTasks = $derived(tasks.list.filter((x) => x.status !== "merged").slice(0, 3));

  function stateOf(name) {
    if (name === app.sessionsCurrent) return hereWaiting ? "waiting" : app.busy ? "working" : null;
    return app.others[name]?.state ?? (answeringElsewhere(name) ? "working" : null);
  }

  function when(mtime) {
    const seconds = Date.now() / 1000 - mtime;
    if (seconds < 60) return t("when.now");
    const date = new Date(mtime * 1000);
    if (seconds < 86400 && date.getDate() === new Date().getDate()) {
      return date.toLocaleTimeString(i18n.lang, { hour: "2-digit", minute: "2-digit" });
    }
    if (seconds < 86400 * 7) return date.toLocaleDateString(i18n.lang, { weekday: "short" });
    return date.toLocaleDateString(i18n.lang, { month: "short", day: "numeric" });
  }

  let pct = $derived(app.status.context_fraction != null ? Math.round(Math.min(1, app.status.context_fraction) * 100) : null);

  async function start(text = "") {
    if (!canLeave()) return;
    if (await newSession()) {
      openChat();
      if (text) {
        app.composer.text = text;
        focusComposer();
      }
    }
  }
  const SUGGESTIONS = [
    { key: "chat.suggest1", icon: "folder" },
    { key: "chat.suggest2", icon: "check" },
    { key: "chat.suggest3", icon: "sparkle" },
  ];
  const AVATAR = { waiting: "shield", working: "momentum", error: "alert", done: "check" };

  // First letter in capitals ("explícame…" -> "Explícame…"); the rest as written.
  let scrolled = $state(false); // the greeting stays on top: a blurred bar with an edge once the page moves

  // The model chip(s): the duo's two models, else the one in use (status.model is only one of them).
  let models = $derived(
    app.status.duo
      ? [{ role: "Worker", id: app.status.duo.worker_model }, { role: "Expert", id: app.status.duo.expert_model }]
      : app.status.model ? [{ role: null, id: app.status.model }] : []
  );

  const sentence = (text) => (text ? text.charAt(0).toLocaleUpperCase(i18n.lang) + text.slice(1) : text);

  function open(name) {
    openChat();
    openSession(name);
  }
</script>

<div class="home" class:chats={app.tab === "chats"}>
  {#if app.tab === "chats"}
    <Sidebar />
  {:else}
    <div class="scroll" onscroll={(e) => (scrolled = e.currentTarget.scrollTop > 4)}>
      <header class="hello" class:scrolled>
        <div>
          <div class="greet">{t(greeting)}</div>
          <h1>{t("home.question")}</h1>
        </div>
        <span class="brand"><Logo size={48} tile /></span>
      </header>

      <!-- The card opens the conversation on screen; its model chip (the only one with ▾) opens the
           model picker. Mode and memory are information. -->
      <div class="computer" style="--i: 0">
        <button class="open-here" onclick={() => app.sessionsCurrent && open(app.sessionsCurrent)}>
          <span class="where"><span class="dot"></span>{webBoot?.computer ? t("home.connected", { name: webBoot.computer }) : t("home.thisComputer")}</span>
          <span class="project">{sentence(projectName(app.workspace))}</span>
          <span class="path">{app.workspace}</span>
        </button>
        <span class="tags">
          <!-- With the duo on, both models, as the picker lists them: the worker, then the expert. -->
          {#each models as m (m.role)}
            <button class="tag pick" onclick={() => (app.modelPicker = true)} aria-haspopup="dialog"
              aria-label={m.role ? `${t(`mp.role.${m.role}`)}: ${modelName(m.id)}` : undefined} title={m.id}>
              <Icon name={m.role === "Expert" ? "brain" : "bot"} size={16} /><span class="mname">{modelName(m.id)}</span><span class="caret"><Icon name="down" size={14} /></span>
            </button>
          {/each}
          {#if app.status.mode}<span class="tag"><Icon name={modeIcon(app.status.mode)} size={16} />{modeName(app.status.mode)}</span>{/if}
          {#if pct != null}<span class="tag"><Icon name="gauge" size={16} />{t("home.memory", { pct })}</span>{/if}
        </span>
      </div>

      {#if waiting.length}
        <button class="waiting" style="--i: 1" onclick={() => open(waiting[0])}>
          <span class="wicon"><Icon name="shield" size={22} /></span>
          <span class="wtext">
            <span class="wtitle">{t("home.waiting", { n: waiting.length })}</span>
            <span class="wsub">{sentence(sessionLabel(waiting[0], app.sessions.find((s) => s.name === waiting[0])?.title))}</span>
          </span>
          <span class="wgo">{t("home.see")}</span>
        </button>
      {/if}

      <!-- How to start: a new conversation, or one of three ready-made first messages. In the
           page's flow, not floating, so it never covers the list under it. -->
      <button class="new" style="--i: 2" onclick={() => start()} disabled={!canLeave()}><Icon name="plus" size={24} stroke={2.2} />{t("side.newChat")}</button>
      <div class="start" style="--i: 3" role="group" aria-label={t("home.startWith")}>
        {#each SUGGESTIONS as s (s.key)}
          <button class="sug" onclick={() => start(t(s.key))} disabled={!canLeave()}>
            <span class="qicon"><Icon name={s.icon} size={20} /></span><span class="qtext">{t(s.key)}</span>
            <span class="chev"><Icon name="chevron" size={18} /></span>
          </button>
        {/each}
      </div>

      {#if openTasks.length}
        <h2>{t("tasks.title")}</h2>
        <div class="list">
          {#each openTasks as task (task.name)}
            <button class="item" title={task.prompt} onclick={() => { openChat(); openTask(task); }}>
              <span class="avatar"><Icon name={task.status === "done" ? "check" : "momentum"} size={22} /></span>
              <span class="text"><span class="name">{task.name}</span><span class="sub">{t(`tasks.status.${task.status}`)}</span></span>
            </button>
          {/each}
        </div>
      {/if}

      <div class="head" style="--i: 4"><h2>{t("home.recent")}</h2>
        {#if listed.length > recent.length}<button class="all" onclick={() => (app.tab = "chats")}>{t("home.seeAll")}</button>{/if}
      </div>
      {#if recent.length}
        <div class="list" style="--i: 5">
          {#each recent as row (row.name)}
            {@const state = stateOf(row.name)}
            <button class="item" class:current={row.name === app.sessionsCurrent} onclick={() => open(row.name)}
              disabled={!canLeave() && row.name !== app.sessionsCurrent}>
              <span class="avatar a-{state}"><Icon name={AVATAR[state] || (row.mark === "pinned" ? "pin" : "message")} size={22} /></span>
              <span class="text">
                <span class="name">{sentence(sessionLabel(row.name, row.title))}</span>
                {#if state}<span class="sub s-{state}">{t(STATE[state])}</span>{/if}
              </span>
              <span class="time">{when(row.mtime)}</span>
            </button>
          {/each}
        </div>
      {:else}
        <p class="empty">{t("home.empty")}</p>
      {/if}
    </div>
  {/if}

  <nav class="tabs" aria-label={t("home.tabs")}>
    <button class:on={app.tab === "home"} aria-current={app.tab === "home" ? "page" : undefined} onclick={() => (app.tab = "home")}>
      <span class="ti"><Icon name="home" size={24} /></span>{t("home.tabHome")}</button>
    <button class:on={app.tab === "chats"} aria-current={app.tab === "chats" ? "page" : undefined} onclick={() => (app.tab = "chats")}>
      <span class="ti"><Icon name="message" size={24} /></span>{t("home.tabChats")}</button>
    {#if android}
      <button onclick={() => tellAndroid("settings")}><span class="ti"><Icon name="phone" size={24} /></span>{t("side.computersShort")}</button>
    {:else}
      <button onclick={() => (app.palette = true)}><span class="ti"><Icon name="list" size={24} /></span>{t("side.commandsShort")}</button>
    {/if}
    <button onclick={loadSetup}><span class="ti"><Icon name="settings" size={24} /></span>{t("side.settingsShort")}</button>
  </nav>
</div>

<style>
  /* One 8px rhythm: 16px around and between sections, 16px inside cards, 8px inside rows. */
  .home {
    position: fixed;
    inset: 0;
    z-index: 25;
    display: flex;
    flex-direction: column;
    background: var(--bg);
    padding-top: env(safe-area-inset-top);
  }
  .scroll {
    flex: 1;
    overflow-y: auto;
    overscroll-behavior: contain;
    padding: 16px calc(16px + env(safe-area-inset-right)) 24px calc(16px + env(safe-area-inset-left));
    display: flex;
    flex-direction: column;
    gap: 16px;
  }
  .scroll > * {
    flex: none;
    animation: rise 0.32s var(--ease) both;
    animation-delay: calc(var(--i, 0) * 40ms);
  }
  @keyframes rise {
    from {
      opacity: 0;
      transform: translateY(8px);
    }
  }
  button {
    font: inherit;
    color: inherit;
    text-align: left;
    transition: transform 0.12s var(--ease), background 0.15s;
  }
  button:not(:disabled):active {
    transform: scale(0.98);
  }

  /* ---- greeting: the logo as tall as the two lines beside it */
  .hello {
    display: flex;
    align-items: stretch;
    justify-content: space-between;
    gap: 16px;
  }
  .hello > div {
    min-width: 0;
    display: flex;
    flex-direction: column;
    justify-content: center;
  }
  /* On top while the page scrolls: translucent, blurred, with an edge once something is under it. */
  .hello {
    position: sticky;
    top: -16px;
    z-index: 2;
    margin: -16px -16px 0;
    padding: 16px 16px 12px;
    border-bottom: 1px solid transparent;
    background: color-mix(in srgb, var(--bg) 82%, transparent);
    -webkit-backdrop-filter: blur(16px);
    backdrop-filter: blur(16px);
    transition: border-color 0.2s, box-shadow 0.2s;
  }
  .hello.scrolled {
    border-bottom-color: var(--divider);
  }
  /* ...and what scrolls under it fades out instead of stopping at a hard line. */
  .hello::after {
    content: "";
    position: absolute;
    right: 0;
    bottom: -17px;
    left: 0;
    height: 16px;
    background: linear-gradient(to bottom, color-mix(in srgb, var(--bg) 85%, transparent), transparent);
    opacity: 0;
    transition: opacity 0.2s;
    pointer-events: none;
  }
  .hello.scrolled::after {
    opacity: 1;
  }
  .greet {
    font-size: var(--fs-md);
    font-weight: var(--fw-medium);
    color: var(--accent-fg);
    line-height: 1.3;
  }
  h1 {
    margin: 0;
    font-size: var(--fs-2xl);
    font-weight: var(--fw-strong);
    line-height: 1.2;
    letter-spacing: -0.01em;
  }
  .brand {
    flex: none;
    align-self: center;
    height: 56px;
    aspect-ratio: 1;
  }
  .brand :global(svg) {
    width: 100%;
    height: 100%;
    display: block;
  }

  /* ---- the computer and project */
  .computer {
    display: flex;
    flex-direction: column;
    gap: 4px;
    padding: 16px;
    border: 1px solid var(--card-line);
    border-radius: 24px;
    background:
      radial-gradient(120% 90% at 100% 0%, color-mix(in srgb, var(--brand) 22%, transparent), transparent 60%),
      var(--m-primary-container);
    color: var(--m-on-primary-container);
    box-shadow: 0 8px 24px -14px color-mix(in srgb, var(--brand) 60%, transparent);
  }
  .open-here {
    display: flex;
    flex-direction: column;
    gap: 4px;
    min-width: 0;
    padding: 0;
    border: 0;
    background: none;
  }
  .where {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: var(--fs-md);
    font-weight: var(--fw-medium);
  }
  .dot {
    flex: none;
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--live);
    box-shadow: var(--live-glow);
  }
  .project {
    font-size: var(--fs-3xl);
    font-weight: var(--fw-strong);
    line-height: 1.15;
    letter-spacing: -0.01em;
    overflow-wrap: anywhere;
  }
  .path {
    font-family: var(--mono);
    font-size: var(--fs-sm);
    opacity: 0.7;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  /* 70 % is 4.4:1 on the dark card, under the 4.5:1 that small text needs: 75 % there. */
  :global([data-theme="dark"]) .path {
    opacity: 0.75;
  }
  .tags {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-top: 8px;
  }
  .tag {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border: 1px solid var(--chip-line);
    border-radius: var(--r-full);
    background: var(--chip-bg);
    color: var(--m-on-primary-container);
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    line-height: 1.3;
  }

  .tag.pick {
    position: relative;
    max-width: 100%;
    min-width: 0;
    min-height: 32px;
    cursor: pointer;
  }
  .tag.pick::after {
    content: ""; /* a finger-sized target around a small chip */
    position: absolute;
    inset: -6px -4px;
  }
  .mname {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .caret {
    display: grid;
    margin-left: -2px;
    opacity: 0.6;
  }

  /* ---- waiting for your OK */
  .waiting {
    display: flex;
    align-items: center;
    gap: 16px;
    padding: 16px;
    border: 0;
    border-radius: 24px;
    background: var(--m-tertiary-container);
    color: var(--m-on-tertiary-container);
  }
  .wicon {
    flex: none;
    width: 44px;
    height: 44px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    background: var(--m-on-tertiary-container);
    color: var(--m-tertiary-container);
  }
  .wtext {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
  }
  .wtitle {
    font-size: var(--fs-lg);
    font-weight: var(--fw-strong);
  }
  .wsub {
    font-size: var(--fs-md);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .wgo {
    flex: none;
    min-height: 44px;
    padding: 0 16px;
    border-radius: var(--r-full);
    display: grid;
    place-items: center;
    background: var(--m-on-tertiary-container);
    color: var(--m-tertiary-container);
    font-weight: var(--fw-strong);
  }

  /* ---- how to start: the main button, then three ready-made first messages */
  .start,
  .list {
    display: flex;
    flex-direction: column;
    padding: 8px;
    border: 1px solid var(--card-line);
    border-radius: 24px;
    background: var(--card);
  }
  .new {
    display: flex;
    align-items: center;
    gap: 12px;
    min-height: 56px;
    padding: 0 16px;
    border: 0;
    border-radius: 16px;
    background: linear-gradient(180deg, color-mix(in srgb, var(--brand) 88%, white), var(--brand));
    color: #ffffff;
    font-size: var(--fs-lg);
    font-weight: var(--fw-strong);
    box-shadow: 0 8px 20px -10px color-mix(in srgb, var(--brand) 80%, transparent);
  }
  .sug {
    position: relative;
    display: flex;
    align-items: center;
    gap: 16px;
    min-height: 56px;
    padding: 8px;
    border: 0;
    border-radius: 16px;
    background: none;
    font-size: var(--fs-body);
    line-height: 1.35;
  }
  /* A thin line between rows, starting where the text starts. */
  .sug + .sug::before,
  .list .item + .item::before {
    content: "";
    position: absolute;
    top: 0;
    right: 8px;
    left: 60px;
    border-top: 1px solid var(--divider);
  }
  .qicon {
    flex: 0 0 36px;
    width: 36px;
    height: 36px;
    border-radius: 12px;
    display: grid;
    place-items: center;
    background: var(--m-primary-container);
    color: var(--m-on-primary-container);
  }
  .qtext {
    flex: 1;
    min-width: 0;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .chev {
    flex: none;
    display: grid;
    color: var(--muted);
  }
  :global([data-theme="dark"]) .chev {
    color: var(--text-2);
  }
  .new:disabled,
  .start button:disabled {
    opacity: 0.5;
  }

  /* ---- recent conversations: one grouped card, thin dividers */
  h2 {
    margin: 0;
    font-size: var(--fs-lg);
    font-weight: var(--fw-strong);
  }
  .head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: -8px; /* the heading sits with its list */
  }
  .all {
    min-height: 44px;
    padding: 0 8px;
    border: 0;
    background: none;
    color: var(--accent-fg);
    font-weight: var(--fw-strong);
    font-size: var(--fs-md);
  }
  .item {
    position: relative;
    display: flex;
    align-items: flex-start;
    gap: 16px;
    min-height: 60px;
    padding: 8px;
    border: 0;
    border-radius: 16px;
    background: none;
  }
  .item.current {
    background: var(--m-secondary-container);
  }
  .item.current::before,
  .item.current + .item::before {
    display: none;
  }
  .item:disabled {
    opacity: 0.5;
  }
  .avatar {
    flex: none;
    width: 44px;
    height: 44px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    background: var(--m-secondary-container);
    color: var(--text);
  }
  .item.current .avatar {
    background: var(--bg);
  }
  .item .avatar.a-waiting {
    background: var(--m-tertiary-container);
    color: var(--m-on-tertiary-container);
  }
  .item .avatar.a-working {
    background: var(--m-primary-container);
    color: var(--m-on-primary-container);
  }
  .item .avatar.a-working :global(svg) {
    animation: spin 1.6s linear infinite;
  }
  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }
  .item .avatar.a-error {
    background: color-mix(in srgb, var(--danger) 18%, transparent);
    color: var(--danger);
  }
  .text {
    flex: 1;
    min-width: 0;
    min-height: 44px;
    display: flex;
    flex-direction: column;
    justify-content: center;
  }
  .name {
    font-size: var(--fs-lg);
    font-weight: var(--fw-medium);
    line-height: 1.3;
    overflow-wrap: anywhere;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .sub {
    font-size: var(--fs-sm);
    color: var(--text-2);
  }
  .sub.s-waiting {
    color: var(--warn);
    font-weight: var(--fw-strong);
  }
  .sub.s-working {
    color: var(--accent-fg);
  }
  .time {
    flex: none;
    line-height: 44px; /* level with the icon's middle, whatever the title's lines */
    font-size: var(--fs-sm);
    font-variant-numeric: tabular-nums;
    color: var(--text-2);
  }
  .empty {
    margin: 0 8px;
    color: var(--text-2);
    font-size: var(--fs-body);
  }

  /* ---- tabs: the chosen one on a pill in the accent colour; the others quieter */
  .tabs {
    flex: none;
    display: flex;
    padding: 8px calc(8px + env(safe-area-inset-right)) calc(8px + env(safe-area-inset-bottom)) calc(8px + env(safe-area-inset-left));
    border-top: 1px solid var(--divider);
    background: var(--card);
  }
  .tabs button {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 4px;
    min-height: 56px;
    border: 0;
    background: none;
    color: var(--text-2);
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    text-align: center;
  }
  .ti {
    width: 64px;
    height: 32px;
    border-radius: 16px;
    display: grid;
    place-items: center;
  }
  .tabs button:not(.on) .ti {
    opacity: 0.6;
  }
  .tabs .on {
    color: var(--text);
    font-weight: var(--fw-strong);
  }
  .tabs .on .ti {
    background: var(--m-secondary-container);
    color: var(--accent-fg);
  }
  .tabs .on .ti :global(svg) {
    fill: color-mix(in srgb, currentColor 22%, transparent);
    stroke-width: 2.2;
  }

  /* The Conversations tab: the sidebar's list (search, pinned, by day, long-press options) as a
     page of its own. Its foot's buttons are the tabs now. */
  .chats :global(.sidebar) {
    flex: 1;
    min-height: 0;
    width: auto;
    border: 0;
    background: var(--bg);
  }
  .chats :global(.sidebar .bottom) {
    display: none;
  }

  @media (prefers-reduced-motion: reduce) {
    .scroll > *,
    .item .avatar.a-working :global(svg) {
      animation: none;
    }
  }
</style>
