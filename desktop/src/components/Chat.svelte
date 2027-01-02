<script>
  import { tick } from "svelte";
  import { app, setMode, toggleMode, modeList, modeName, modeHint, modeIcon, isMomentum, editFrom, forkFrom, currentSessionLabel, projectName, whereLabel, modelName, providerShown, profileLabel, tasks, leaveTask, toast, openProfiles } from "../lib/store.svelte.js";
  import Composer from "./Composer.svelte";
  import Turn from "./Turn.svelte";
  import ContextMeter from "./ContextMeter.svelte";
  import Icon from "./Icon.svelte";
  import PullReload from "./PullReload.svelte";
  import Toast from "./Toast.svelte";
  import { webBoot } from "../lib/core.js";
  import { copyText } from "../lib/clipboard.js";
  import Logo from "./Logo.svelte";
  import { renderMarkdown, markdownClicks } from "../lib/markdown.js";
  import { t, i18n } from "../lib/i18n.svelte.js";

  let scroller;
  let pinned = $state(true);
  let actionsFor = $state(null); // the message whose actions a long press opened (phones)
  const clock = (at) => new Date(at).toLocaleTimeString(i18n.lang, { hour: "2-digit", minute: "2-digit" });

  // A line with the day before the first message of each day. Messages saved before Quark
  // kept times have none, and get no line: no made-up dates.
  const dayKey = (at) => new Date(at).toDateString();
  function dayLabel(at) {
    const today = new Date();
    const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
    if (dayKey(at) === today.toDateString()) return t("chat.today");
    if (dayKey(at) === yesterday.toDateString()) return t("chat.yesterday");
    const options = { weekday: "long", day: "numeric", month: "long" };
    if (new Date(at).getFullYear() !== today.getFullYear()) options.year = "numeric";
    return new Date(at).toLocaleDateString(i18n.lang, options);
  }
  // The mode shows on your message only where it changes, not on every one in a row (the chip
  // below already says the current mode).
  let modeChanges = $derived.by(() => {
    const keys = new Set();
    let last = "build";
    for (const item of app.timeline) {
      if (item.kind !== "user") continue;
      const mode = item.mode || "build";
      if (mode !== last) keys.add(item.key);
      last = mode;
    }
    return keys;
  });
  let newDay = $derived.by(() => {
    const starts = new Set();
    let last = null;
    for (const item of app.timeline) {
      if (item.kind !== "user" || !item.at) continue;
      if (dayKey(item.at) !== last) starts.add(item.key);
      last = dayKey(item.at);
    }
    return starts;
  });

  // Pinned to the latest until the user scrolls UP. A scroll event alone isn't enough: the one
  // that following the stream causes can arrive after the next step has already grown the
  // page, and then it looked like the user had left the bottom (an approval ended up hidden
  // under the message box).
  // Near the bottom it stays pinned, except while the user is the one moving up: on a phone the
  // line about a waiting approval appears as soon as the card leaves the view, shrinks the
  // conversation, and being pinned then pulled it back down after every few pixels of a swipe
  // (no reading what came before the approval).
  // A finger resting on the answer while it streams is not a scroll up: the text under it is
  // redrawn on every word, so its touchend never reached here and the chat stayed "touched" for
  // good; then the smallest jump unpinned it and the answer kept growing out of view. So no
  // "finger down" state, only when a finger or the wheel last moved; and at the very bottom it
  // always follows, whatever moved it there.
  let lastTop = 0;
  let lastInput = -Infinity; // when a finger or the wheel last moved the conversation
  const byUser = () => performance.now() - lastInput < 1000;
  $effect(() => {
    if (!scroller) return;
    const input = () => (lastInput = performance.now());
    const names = ["touchstart", "touchmove", "wheel"];
    for (const name of names) scroller.addEventListener(name, input, { passive: true });
    return () => {
      for (const name of names) scroller.removeEventListener(name, input);
    };
  });
  function onScroll() {
    const top = scroller.scrollTop;
    const gap = scroller.scrollHeight - top - scroller.clientHeight;
    const up = top < lastTop - 2 || (top < lastTop && byUser());
    if (gap <= 2) pinned = true;
    else if (up && (byUser() || gap >= 80)) pinned = false;
    else if (gap < 80) pinned = true;
    lastTop = top;
    findWaiting();
  }

  // On a phone a question waiting for an answer is easily out of sight (scrolled past, or under
  // the keyboard): a line above the message box says so and brings it back.
  let waiting = $state(null); // the question of the first pending approval that isn't in view
  function findWaiting() {
    if (!app.narrow || !scroller) return (waiting = null);
    const card = scroller.querySelector(".approval.pending");
    if (!card) return (waiting = null);
    const box = scroller.getBoundingClientRect();
    const at = card.getBoundingClientRect();
    // In view = its buttons are: the bottom of the card is what has to be reachable.
    const seen = at.bottom <= box.bottom + 1 && at.bottom - 40 >= box.top;
    waiting = seen ? null : card.getAttribute("aria-label") || t("chat.waiting");
  }
  function showWaiting() {
    const card = scroller?.querySelector(".approval.pending");
    card?.scrollIntoView({ block: "end", behavior: "smooth" });
  }

  // Follow the stream while the user is at the bottom; leave them alone once they scroll up.
  let column;
  $effect(() => {
    if (!column) return;
    const observer = new ResizeObserver(() => {
      if (pinned) scroller.scrollTop = scroller.scrollHeight;
      findWaiting();
    });
    observer.observe(column);
    // Whatever shrinks the conversation (a phone's keyboard, the message box growing, the
    // stop button and its hint while Quark answers): stay at the latest if that's where you were.
    observer.observe(scroller);
    return () => observer.disconnect();
  });

  $effect(() => {
    void app.sessionsCurrent;
    pinned = true;
    lastTop = 0; // another conversation: its own scroll, not the last one's
    tick().then(() => scroller && (scroller.scrollTop = scroller.scrollHeight));
  });

  // Sending a message means you want to see the answer: follow it again, even if you had
  // scrolled up to read something before.
  let lastSent = app.sent;
  $effect(() => {
    if (app.sent === lastSent) return;
    lastSent = app.sent;
    pinned = true;
    tick().then(() => scroller && (scroller.scrollTop = scroller.scrollHeight));
  });

  function toBottom() {
    pinned = true;
    scroller.scrollTo({ top: scroller.scrollHeight, behavior: "smooth" });
  }

  // How many user messages come after this one, plus one (1 = the last user message).
  function ordinalOf(index) {
    let n = 0;
    for (let i = app.timeline.length - 1; i >= index; i--) if (app.timeline[i].kind === "user") n++;
    return n;
  }

  async function copy(text) {
    if (!(await copyText(text))) toast(t("common.cantCopy"), "error");
  }

  const SUGGESTIONS = ["chat.suggest1", "chat.suggest2", "chat.suggest3"];
</script>

<main class="chat">
  <header class="bar" data-tauri-drag-region>
    {#if app.narrow}
      <!-- On a phone, back to the first screen (Home.svelte), at thumb size. -->
      <button class="icon-btn open-drawer" title={t("home.back")} aria-label={t("home.back")} onclick={() => (app.tab = "home")}><Icon name="back" size={24} stroke={2.2} /></button>
    {:else if !app.sidebar}
      <button class="icon-btn" title={t("chat.showSidebar")} onclick={() => (app.sidebar = true)}><Icon name="sidebar" /></button>
    {/if}
    <div class="title" data-tauri-drag-region>
      <h1 class="session" title={app.sessionsCurrent}>{app.sessionsCurrent ? currentSessionLabel() : "…"}</h1>
      <!-- Where you are: on a phone, a line of its own under the title (mobile.css), with the
           memory at its end so the title gets the whole width. -->
      <span class="where">
        <span class="sep">·</span>
        <span class="ws" title={app.workspace}>{whereLabel()}</span>
        {#if tasks.viewing}
          <span class="also" title={tasks.viewing}>{t("tasks.viewing")}</span>
          <button class="back-task" onclick={leaveTask}>{t("tasks.backShort")}</button>
        {/if}
        {#if app.sharedWith && app.sharedWith === app.sessionsCurrent}
          <span class="also" title={t("chat.sharedNote")}>{t("chat.alsoOpen")}</span>
        {/if}
        {#if app.narrow}<ContextMeter />{/if}
      </span>
    </div>
    <div class="spacer" data-tauri-drag-region></div>
    {#if !app.narrow}
    <div class="modes" role="radiogroup" aria-label={t("chat.mode")}>
      {#each modeList() as m (m.id)}
        <button role="radio" aria-checked={app.status.mode === m.id} class:on={app.status.mode === m.id}
          class:plan={m.id === "plan"} class:momentum={isMomentum(m.id)}
          onclick={() => setMode(m.id)} title={t("chat.modeHintKey", { hint: modeHint(m.id) })}>
          {#if isMomentum(m.id)}<Icon name={modeIcon(m.id)} size={13} />{/if}{modeName(m.id)}</button>
      {/each}
    </div>
    <button class="model provider" onclick={() => (app.providerPicker = true)} title={t("chat.switchProvider")} aria-label={t("chat.providerLabel", { name: app.status.duo ? "duo" : app.status.profile || "main" })}>
      <!-- The default profile is called "main", which reads like a git branch: name its provider. -->
      <span class="pname">{app.status.duo ? t("mp.duo") : !app.status.profile || app.status.profile === "main" ? providerShown(app.status.provider, app.status.base_url) || "main" : profileLabel(app.status.profile)}</span>
      <Icon name="down" size={13} />
    </button>
    {#if app.status.flow}
    <button class="model" onclick={openProfiles} title={t("composer.flowChip", { name: app.status.flow })}>
      <Icon name="flow" size={13} /><span class="mname">{app.status.flow}</span>
      <Icon name="down" size={13} />
    </button>
    {:else}
    <button class="model" onclick={() => (app.modelPicker = true)}
      title={app.status.duo ? t("chat.duoTitle", { worker: app.status.duo.worker_model, expert: app.status.duo.expert_model }) : t("chat.switchModel")}>
      {#if app.status.duo}
        <span class="mname">{modelName(app.status.duo.worker_model)} + {modelName(app.status.duo.expert_model)}</span>
      {:else}
        <span class="mname">{modelName(app.status.model)}</span>
      {/if}
      <Icon name="down" size={13} />
    </button>
    {/if}
    {/if}
    <!-- On a phone the mode and the model sit above the message box (Composer.svelte). -->
    {#if !app.narrow}<ContextMeter />{/if}
    {#if app.sidebar && !app.narrow}
      <button class="icon-btn" title={t("chat.hideSidebar")} onclick={() => (app.sidebar = false)}><Icon name="sidebar" /></button>
    {/if}
  </header>

  {#if app.opening}
    <div class="opening" role="status">{t("chat.opening", { name: app.opening })}</div>
  {/if}

  <div class="scroller" bind:this={scroller} onscroll={onScroll}>
    <div class="column" bind:this={column}>
      {#if !app.timeline.length}
        <div class="empty">
          <Logo size={42} />
          <h2>{t("chat.emptyTitle", { project: projectName(app.workspace) })}</h2>
          {#if !app.touch}<p class="hint-keys">{t("chat.emptyHint1")} <code>@</code>{t("chat.emptyHint2")} <code>/</code> {t("chat.emptyHint3")}</p>{/if}
          <div class="suggestions">
            {#each SUGGESTIONS as s (s)}
              <button onclick={() => { app.composer.text = t(s); app.composerFocus++; }}>{t(s)}</button>
            {/each}
          </div>
        </div>
      {/if}

      {#each app.timeline as item, index (item.key)}
        {#if newDay.has(item.key)}<div class="day" role="separator"><span>{dayLabel(item.at)}</span></div>{/if}
        {#if item.kind === "user"}
          <div class="user-row" class:acting={actionsFor === item.key}>
            <div class="user selectable"
              oncontextmenu={(e) => { if (app.touch && !app.busy) { e.preventDefault(); actionsFor = actionsFor === item.key ? null : item.key; } }}>
              {#if item.mode && item.mode !== "build" && modeChanges.has(item.key)}<span class="mode-tag" class:momentum={isMomentum(item.mode)}>{modeName(item.mode)}</span>{/if}
              <div class="utext">{item.text}</div>
              {#if item.images}<div class="imgs"><Icon name="image" size={13} /> {t("chat.images", { n: item.images })}</div>{/if}
              {#if item.files?.length}
                <div class="imgs">{#each item.files as f (f)}<span class="fchip"><Icon name="file" size={13} /> {f}</span>{/each}</div>
              {/if}
            </div>
            {#if !app.busy && app.touch && actionsFor === item.key}
              <!-- A phone: a long press on your message, and the actions in words. -->
              <div class="user-actions labelled">
                <button class="btn" onclick={() => { copy(item.text); actionsFor = null; }}><Icon name="copy" size={14} />{t("common.copy")}</button>
                <button class="btn" onclick={() => { actionsFor = null; editFrom(ordinalOf(index)); }}><Icon name="edit" size={14} />{t("chat.editShort")}</button>
                <button class="btn" onclick={() => { actionsFor = null; forkFrom(ordinalOf(index)); }}><Icon name="branch" size={14} />{t("chat.forkShort")}</button>
              </div>
            {:else if !app.busy && !app.touch}
              <div class="user-actions">
                <button class="icon-btn" title={t("common.copy")} onclick={() => copy(item.text)}><Icon name="copy" size={14} /></button>
                <button class="icon-btn" title={t("chat.editResend")}
                  onclick={() => editFrom(ordinalOf(index))}><Icon name="edit" size={14} /></button>
                <button class="icon-btn" title={t("chat.fork")}
                  onclick={() => forkFrom(ordinalOf(index))}><Icon name="branch" size={14} /></button>
              </div>
            {/if}
            {#if item.at}<span class="time">{clock(item.at)}</span>{/if}
          </div>
        {:else if item.kind === "assistant"}
          <Turn {item} last={index === app.timeline.length - 1} />
        {:else}
          <div class="system" class:error={item.tone === "error"}>
            <div class="md selectable" use:markdownClicks>{@html renderMarkdown(item.text)}</div>
          </div>
        {/if}
      {/each}

      {#each app.queued as q (q.turn)}
        <div class="user-row queued">
          <div class="user"><span class="mode-tag">{t("chat.queued")}{q.mode && q.mode !== "build" ? ` · ${modeName(q.mode)}` : ""}</span>{q.text}{#if q.files?.length} · {q.files.join(", ")}{/if}</div>
        </div>
      {/each}
    </div>
  </div>

  <!-- The bottom bar: what floats (the jump button) sits on top of it, never over the text. -->
  <div class="dock">
    {#if !pinned}
      <button class="jump" onclick={toBottom} title={t("chat.jump")} aria-label={t("chat.jump")}><Icon name="down" size={18} /></button>
    {/if}
    {#if waiting}
      <button class="waiting" onclick={showWaiting}>
        <Icon name="shield" size={15} /><span class="wq">{waiting}</span><span class="wgo">{t("chat.answer")}</span>
      </button>
    {/if}
    {#if app.narrow}<Toast docked />{/if}
    <Composer />
  </div>
  {#if webBoot}<PullReload />{/if}
</main>

<style>
  .back-task {
    margin-left: 6px;
    border: 1px solid var(--border);
    background: var(--surface);
    border-radius: var(--r-full);
    padding: 1px 10px;
    font: inherit;
    font-size: var(--fs-xs);
    color: var(--accent-fg);
    cursor: pointer;
  }
  .opening {
    align-self: center;
    margin: 8px 0 -8px;
    padding: 4px 12px;
    border-radius: var(--r-full);
    background: var(--accent-soft);
    font-size: var(--fs-sm);
    animation: fade-up 0.14s var(--ease);
  }
  .chat {
    position: relative;
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
    height: 100%;
  }
  .bar {
    display: flex;
    align-items: center;
    gap: 8px;
    height: 52px;
    padding: 0 12px 0 18px;
    border-bottom: 1px solid var(--border);
    flex: none;
  }
  :global([data-platform="mac"]) .chat .bar {
    padding-left: 18px;
  }
  :global([data-platform="mac"] .shell.collapsed) .chat .bar {
    padding-left: 84px;
  }
  .title {
    display: flex;
    align-items: baseline;
    gap: 6px;
    min-width: 0;
    white-space: nowrap;
  }
  .session {
    margin: 0;
    font-size: inherit;
    font-weight: var(--fw-strong);
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .sep,
  .ws {
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  .ws {
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .where {
    display: contents;
  }
  .also {
    color: var(--muted);
    font-size: var(--fs-xs);
    white-space: nowrap;
  }
  .also::before {
    content: "· ";
  }
  .spacer {
    flex: 1;
    align-self: stretch;
  }
  .modes {
    display: flex;
    padding: 4px;
    border-radius: var(--radius);
    background: var(--surface-2);
    border: 1px solid var(--border);
  }
  .modes button {
    border: 0;
    background: transparent;
    padding: 4px 12px;
    border-radius: var(--r-sm);
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    color: var(--muted);
  }
  .modes button.on {
    background: var(--bg-elev);
    color: var(--text);
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.15);
  }
  .modes button {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .modes button.on.plan {
    color: var(--ok);
  }
  .modes button.on.momentum,
  .mode-switch.momentum {
    color: var(--accent-fg);
  }
  .model {
    display: flex;
    align-items: center;
    gap: 6px;
    max-width: 280px;
    height: 32px;
    padding: 0 10px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--surface);
    font-size: var(--fs-sm);
  }
  .model:hover {
    border-color: var(--border-strong);
  }
  .pname {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  /* The model as people say it ("GLM 5.3 Flash"), like on a phone; the id is in the picker. */
  .mname {
    font-size: var(--fs-sm);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .scroller {
    flex: 1;
    overflow-y: auto;
    overflow-anchor: none;
  }
  .column {
    max-width: 820px;
    margin: 0 auto;
    padding: 24px 28px 40px;
    display: flex;
    flex-direction: column;
    gap: 18px;
  }
  .empty {
    margin-top: 12vh;
    text-align: center;
    animation: fade-up 0.4s var(--ease);
  }
  .empty h2 {
    margin: 14px 0 6px;
    font-size: var(--fs-2xl);
    font-weight: var(--fw-strong);
    letter-spacing: -0.01em;
  }
  .empty p {
    color: var(--muted);
    margin: 0 0 22px;
  }
  .empty code {
    font: var(--fs-xs) var(--mono);
    padding: 1px 6px;
    border-radius: var(--r-xs);
    background: var(--surface-2);
    border: 1px solid var(--border);
  }
  .suggestions {
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    gap: 8px;
  }
  .suggestions button {
    padding: 8px 14px;
    border-radius: var(--r-xl);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text-2);
    font-size: var(--fs-sm);
  }
  .suggestions button:hover {
    border-color: var(--accent);
    color: var(--text);
  }
  .user-row {
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    gap: 2px;
    animation: fade-up 0.2s var(--ease);
  }
  .user {
    max-width: 85%;
    padding: 10px 14px;
    border-radius: 16px 16px 4px 16px;
    background: var(--user-bubble);
    border: 1px solid color-mix(in srgb, var(--accent) 18%, transparent);
  }
  .utext {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  .mode-tag.momentum {
    color: var(--accent-fg);
  }
  .mode-tag {
    display: inline-block;
    font-size: var(--fs-xs);
    font-weight: var(--fw-strong);
    color: var(--ok);
    margin-bottom: 2px;
    margin-right: 6px;
  }
  .imgs {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: var(--fs-xs);
    color: var(--muted);
    margin-top: 4px;
  }
  .imgs {
    flex-wrap: wrap;
  }
  .fchip {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    margin-right: 8px;
  }
  .user-actions {
    display: flex;
    opacity: 0;
    transition: opacity 0.15s;
  }
  .user-actions .icon-btn {
    width: 26px;
    height: 26px;
  }
  .user-row:hover .user-actions,
  .user-actions.labelled {
    opacity: 1;
  }
  .user-actions.labelled {
    gap: 6px;
    flex-wrap: wrap;
    justify-content: flex-end;
    margin-top: 4px;
  }
  .user-actions.labelled .btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .day {
    display: flex;
    align-items: center;
    gap: 10px;
    margin: 6px 0 -4px;
    color: var(--muted);
    font-size: var(--fs-xs);
    font-weight: var(--fw-strong);
  }
  .day::before,
  .day::after {
    content: "";
    flex: 1;
    height: 1px;
    background: var(--border);
  }
  .day span::first-letter {
    text-transform: uppercase;
  }
  .time {
    font-size: var(--fs-xs);
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .queued .user {
    opacity: 0.6;
    border-style: dashed;
  }
  .system {
    align-self: center;
    max-width: 90%;
    font-size: var(--fs-sm);
    color: var(--muted);
    padding: 6px 14px;
    border-radius: var(--radius);
    background: var(--surface);
    border: 1px solid var(--border);
  }
  .system.error {
    color: var(--danger);
  }
  .dock {
    position: relative;
    flex: none;
    display: flex;
    flex-direction: column;
  }
  .jump {
    position: absolute;
    left: 50%;
    bottom: calc(100% + 10px);
    z-index: 3;
    transform: translateX(-50%);
    width: 38px;
    height: 38px;
    border-radius: 50%;
    border: 1px solid var(--border-strong);
    background: var(--surface-2);
    box-shadow: var(--shadow);
    display: grid;
    place-items: center;
    color: var(--text);
  }
  .title {
    position: relative;
  }



  /* Phones only (see findWaiting). */
  .waiting {
    flex: none;
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 0 calc(10px + env(safe-area-inset-right)) 6px calc(10px + env(safe-area-inset-left));
    min-height: 40px;
    padding: 6px 12px;
    border: 1px solid color-mix(in srgb, var(--warn) 55%, var(--border));
    border-radius: var(--radius-lg);
    background: color-mix(in srgb, var(--warn) 12%, var(--bg-elev));
    color: var(--text);
    font: inherit;
    font-size: var(--fs-md);
    text-align: left;
    animation: fade-up 0.16s var(--ease);
  }
  .waiting :global(svg) {
    flex: none;
    color: var(--warn);
  }
  .wq {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-weight: var(--fw-strong);
  }
  .wgo {
    flex: none;
    color: var(--warn);
    font-weight: var(--fw-strong);
  }
</style>
