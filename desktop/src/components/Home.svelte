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

  function open(name) {
    openChat();
    openSession(name);
  }
</script>

<div class="home" class:chats={app.tab === "chats"}>
  {#if app.tab === "chats"}
    <Sidebar />
  {:else}
    <div class="scroll">
      <header class="hello">
        <div>
          <div class="greet">{t(greeting)}</div>
          <h1>{t("home.question")}</h1>
        </div>
        <Logo size={44} tile />
      </header>

      <button class="computer" style="--i: 0" onclick={() => app.sessionsCurrent && open(app.sessionsCurrent)}>
        <span class="mark" aria-hidden="true"><Logo size={168} mono /></span>
        <span class="where"><span class="dot"></span>{webBoot?.computer ? t("home.connected", { name: webBoot.computer }) : t("home.thisComputer")}</span>
        <span class="project">{projectName(app.workspace)}</span>
        <span class="path">{app.workspace}</span>
        <span class="tags">
          {#if app.status.model}<span class="tag"><Icon name="bot" size={16} />{modelName(app.status.model)}</span>{/if}
          {#if app.status.mode}<span class="tag"><Icon name={modeIcon(app.status.mode)} size={16} />{modeName(app.status.mode)}</span>{/if}
          {#if pct != null}<span class="tag"><Icon name="gauge" size={16} />{t("home.memory", { pct })}</span>{/if}
        </span>
      </button>

      {#if waiting.length}
        <button class="waiting" style="--i: 1" onclick={() => open(waiting[0])}>
          <span class="wicon"><Icon name="shield" size={22} /></span>
          <span class="wtext">
            <span class="wtitle">{t("home.waiting", { n: waiting.length })}</span>
            <span class="wsub">{sessionLabel(waiting[0], app.sessions.find((s) => s.name === waiting[0])?.title)}</span>
          </span>
          <span class="wgo">{t("home.see")}</span>
        </button>
      {/if}

      <div class="quick" style="--i: 2" role="group" aria-label={t("home.startWith")}>
        {#each SUGGESTIONS as s (s.key)}
          <button onclick={() => start(t(s.key))} disabled={!canLeave()}>
            <span class="qicon"><Icon name={s.icon} size={20} /></span><span class="qtext">{t(s.key)}</span>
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

      <div class="head" style="--i: 3"><h2>{t("home.recent")}</h2>
        {#if listed.length > recent.length}<button class="all" onclick={() => (app.tab = "chats")}>{t("home.seeAll")}</button>{/if}
      </div>
      {#if recent.length}
        <div class="list" style="--i: 4">
          {#each recent as row (row.name)}
            {@const state = stateOf(row.name)}
            <button class="item" class:current={row.name === app.sessionsCurrent} onclick={() => open(row.name)}
              disabled={!canLeave() && row.name !== app.sessionsCurrent}>
              <span class="avatar a-{state}"><Icon name={AVATAR[state] || (row.mark === "pinned" ? "pin" : "message")} size={22} /></span>
              <span class="text">
                <span class="name">{sessionLabel(row.name, row.title)}</span>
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
    <button class="fab" onclick={() => start()} disabled={!canLeave()}><Icon name="edit" size={24} />{t("home.new")}</button>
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
    padding: 12px calc(16px + env(safe-area-inset-right)) 104px calc(16px + env(safe-area-inset-left));
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  button {
    font: inherit;
    color: inherit;
    text-align: left;
  }
  .hello {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 6px 4px;
  }
  .greet {
    color: var(--text-2);
    font-size: var(--fs-lg);
  }
  h1 {
    margin: 0;
    font-size: var(--fs-3xl);
    font-weight: var(--fw-strong);
    line-height: 1.15;
    letter-spacing: -0.01em;
  }
  h2 {
    margin: 6px 6px 0;
    font-size: var(--fs-md);
    font-weight: var(--fw-strong);
    color: var(--text-2);
  }
  .head {
    display: flex;
    align-items: center;
    justify-content: space-between;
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

  .computer {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: 18px 20px;
    border: 0;
    border-radius: 28px;
    background: var(--m-primary-container);
    color: var(--m-on-primary-container);
  }
  .where {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: var(--fs-md);
  }
  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--ok);
  }
  .project {
    font-size: var(--fs-2xl);
    font-weight: var(--fw-strong);
    margin-top: 2px;
  }
  .path {
    font-size: var(--fs-sm);
    opacity: 0.8;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .tags {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 10px;
  }
  .tag {
    padding: 5px 12px;
    border-radius: 10px;
    background: var(--bg);
    color: var(--text);
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
  }

  .waiting {
    display: flex;
    align-items: center;
    gap: 14px;
    padding: 14px 14px 14px 16px;
    border: 0;
    border-radius: 28px;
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
    padding: 0 18px;
    border-radius: var(--r-full);
    display: grid;
    place-items: center;
    background: var(--m-on-tertiary-container);
    color: var(--m-tertiary-container);
    font-weight: var(--fw-strong);
  }

  .list {
    display: flex;
    flex-direction: column;
    padding: 6px;
    border-radius: 28px;
    background: var(--surface-2);
  }
  .item {
    display: flex;
    align-items: center;
    gap: 14px;
    min-height: 64px;
    padding: 8px 12px;
    border: 0;
    border-radius: 22px;
    background: none;
  }
  .item.current {
    background: var(--m-secondary-container);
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
  .text {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
  }
  .name {
    font-size: var(--fs-lg);
    font-weight: var(--fw-medium);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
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
    font-size: var(--fs-sm);
    color: var(--text-2);
  }
  .empty {
    margin: 8px 6px;
    color: var(--text-2);
    font-size: var(--fs-body);
  }

  .fab {
    position: absolute;
    right: calc(16px + env(safe-area-inset-right));
    bottom: calc(96px + env(safe-area-inset-bottom));
    display: flex;
    align-items: center;
    gap: 10px;
    height: 60px;
    padding: 0 24px 0 20px;
    border: 0;
    border-radius: 20px;
    background: var(--accent);
    color: var(--accent-text);
    font-size: var(--fs-lg);
    font-weight: var(--fw-strong);
    box-shadow: 0 4px 12px rgb(0 0 0 / 0.25);
  }
  .fab:disabled {
    opacity: 0.5;
  }

  .tabs {
    flex: none;
    display: flex;
    padding: 10px calc(6px + env(safe-area-inset-right)) calc(14px + env(safe-area-inset-bottom)) calc(6px + env(safe-area-inset-left));
    background: var(--surface);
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
  .tabs .on {
    color: var(--text);
    font-weight: var(--fw-strong);
  }
  .tabs .on .ti {
    background: var(--m-secondary-container);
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
  /* ---- second pass: depth, motion and colour that says something */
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
  button:not(:disabled):active {
    transform: scale(0.98);
  }
  .computer,
  .waiting,
  .item,
  .quick button,
  .fab,
  .tabs button {
    transition: transform 0.12s var(--ease), background 0.15s;
  }
  h1 {
    font-size: var(--fs-2xl);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .greet {
    font-size: var(--fs-md);
    font-weight: var(--fw-medium);
    color: var(--accent-fg);
  }
  h2 {
    margin: 10px 6px 2px;
    font-size: var(--fs-lg);
    color: var(--text);
  }
  .computer {
    position: relative;
    overflow: hidden;
    padding: 20px;
    background:
      radial-gradient(120% 90% at 100% 0%, color-mix(in srgb, var(--accent) 22%, transparent), transparent 60%),
      var(--m-primary-container);
    box-shadow: 0 1px 2px rgb(0 0 0 / 0.06), 0 8px 24px -12px color-mix(in srgb, var(--accent) 55%, transparent);
  }
  .mark {
    position: absolute;
    right: -28px;
    bottom: -40px;
    opacity: 0.1;
    pointer-events: none;
  }
  .where {
    font-weight: var(--fw-medium);
  }
  .dot {
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--ok) 60%, transparent);
    animation: live 2.4s ease-out infinite;
  }
  @keyframes live {
    70% {
      box-shadow: 0 0 0 7px transparent;
    }
  }
  .project {
    font-size: var(--fs-3xl);
    line-height: 1.15;
    letter-spacing: -0.01em;
  }
  .tags {
    margin-top: 14px;
  }
  .tag {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 6px 12px 6px 10px;
    border-radius: var(--r-full);
    background: color-mix(in srgb, var(--bg) 78%, transparent);
  }
  .waiting {
    box-shadow: 0 8px 24px -14px color-mix(in srgb, var(--m-on-tertiary-container) 60%, transparent);
  }
  .quick {
    display: flex;
    gap: 8px;
    margin: 0 -16px;
    padding: 2px 16px;
    overflow-x: auto;
    scrollbar-width: none;
  }
  .quick::-webkit-scrollbar {
    display: none;
  }
  .quick button {
    flex: none;
    display: flex;
    align-items: center;
    gap: 12px;
    width: 232px;
    min-height: 72px;
    padding: 12px 14px;
    border: 1px solid var(--border);
    border-radius: 22px;
    background: var(--bg);
    font-size: var(--fs-md);
    line-height: 1.3;
    white-space: normal;
  }
  .qtext {
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .qicon {
    flex: none;
    width: 36px;
    height: 36px;
    border-radius: 12px;
    display: grid;
    place-items: center;
    background: var(--m-primary-container);
    color: var(--m-on-primary-container);
  }
  .list {
    gap: 2px;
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
  .fab {
    box-shadow: 0 10px 24px -8px color-mix(in srgb, var(--accent) 70%, transparent), 0 2px 6px rgb(0 0 0 / 0.15);
  }
  .tabs {
    box-shadow: 0 -1px 0 var(--border);
  }
  @media (prefers-reduced-motion: reduce) {
    .scroll > *,
    .dot,
    .item .avatar.a-working :global(svg) {
      animation: none;
    }
  }
</style>
