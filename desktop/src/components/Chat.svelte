<script>
  import { tick } from "svelte";
  import { app, setMode, toggleMode, modeList, modeName, modeHint, modeIcon, isMomentum, editFrom, forkFrom, baseName, currentSessionLabel } from "../lib/store.svelte.js";
  import Composer from "./Composer.svelte";
  import Turn from "./Turn.svelte";
  import ContextMeter from "./ContextMeter.svelte";
  import Icon from "./Icon.svelte";
  import PullReload from "./PullReload.svelte";
  import { webBoot } from "../lib/core.js";
  import Logo from "./Logo.svelte";
  import { renderMarkdown, markdownClicks } from "../lib/markdown.js";

  let scroller;
  let sharedOpen = $state(false);
  let pinned = $state(true);

  function onScroll() {
    pinned = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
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
    waiting = seen ? null : card.getAttribute("aria-label") || "Quark is waiting for you";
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
    // A phone's keyboard shrinks the conversation: stay at the latest if that's where you were.
    if (app.narrow) observer.observe(scroller);
    return () => observer.disconnect();
  });

  $effect(() => {
    void app.sessionsCurrent;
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
    await navigator.clipboard.writeText(text);
  }

  const SUGGESTIONS = [
    "Explain how this project is organized",
    "Find and fix a bug in the tests",
    "What would you improve first here?",
  ];
</script>

<main class="chat">
  <header class="bar" data-tauri-drag-region>
    {#if app.narrow}
      <button class="icon-btn" title="Sessions and settings" aria-label="Open the sidebar" onclick={() => (app.drawer = true)}><Icon name="sidebar" /></button>
    {:else if !app.sidebar}
      <button class="icon-btn" title="Show sidebar" onclick={() => (app.sidebar = true)}><Icon name="sidebar" /></button>
    {/if}
    <div class="title" data-tauri-drag-region>
      <h1 class="session" title={app.sessionsCurrent}>{app.sessionsCurrent ? currentSessionLabel() : "…"}</h1>
      {#if app.sharedWith && app.sharedWith === app.sessionsCurrent}
        <button class="shared" class:open={sharedOpen} onclick={() => (sharedOpen = !sharedOpen)}
          title="Also open on another screen: both show it live" aria-label="Also open on another screen" aria-expanded={sharedOpen}>
          <Icon name="monitor" size={14} />
        </button>
        {#if sharedOpen}
          <button class="shared-note" onclick={() => (sharedOpen = false)}>Also open on another screen: both show it live, and either can answer.</button>
        {/if}
      {/if}
      <span class="sep">·</span>
      <span class="ws" title={app.workspace}>{baseName(app.workspace)}</span>
    </div>
    <div class="spacer" data-tauri-drag-region></div>
    {#if !app.narrow}
    <div class="modes" role="radiogroup" aria-label="Mode">
      {#each modeList() as m (m.id)}
        <button role="radio" aria-checked={app.status.mode === m.id} class:on={app.status.mode === m.id}
          class:plan={m.id === "plan"} class:momentum={isMomentum(m.id)}
          onclick={() => setMode(m.id)} title="{modeHint(m.id)} (Shift+Tab switches)">
          {#if isMomentum(m.id)}<Icon name={modeIcon(m.id)} size={13} />{/if}{m.name}</button>
      {/each}
    </div>
    <button class="model provider" onclick={() => (app.providerPicker = true)} title="Switch provider" aria-label="Provider: {app.status.duo ? "duo" : app.status.profile || "main"}">
      <span class="pname">{app.status.duo ? "Duo" : app.status.profile || "main"}</span>
      <Icon name="down" size={13} />
    </button>
    <button class="model" onclick={() => (app.modelPicker = true)}
      title={app.status.duo ? `Duo: ${app.status.duo.worker_model} does the work, ${app.status.duo.expert_model} takes hard turns and reviews (/duo)` : "Switch model"}>
      {#if app.status.duo}
        <span class="mname">{app.status.duo.worker_model} + {app.status.duo.expert_model}</span>
      {:else}
        <span class="mname">{app.status.model}</span>
      {/if}
      <Icon name="down" size={13} />
    </button>
    {/if}
    <!-- On a phone the mode and the model sit above the message box (Composer.svelte). -->
    <ContextMeter />
    {#if app.sidebar && !app.narrow}
      <button class="icon-btn" title="Hide sidebar" onclick={() => (app.sidebar = false)}><Icon name="sidebar" /></button>
    {/if}
  </header>

  {#if app.opening}
    <div class="opening" role="status">Opening “{app.opening}”…</div>
  {/if}

  <div class="scroller" bind:this={scroller} onscroll={onScroll}>
    <div class="column" bind:this={column}>
      {#if !app.timeline.length}
        <div class="empty">
          <Logo size={42} />
          <h2>What are we building in {baseName(app.workspace)}?</h2>
          <p>Mention files with <code>@</code>, paste screenshots, or type <code>/</code> for commands.</p>
          <div class="suggestions">
            {#each SUGGESTIONS as s (s)}
              <button onclick={() => { app.composer.text = s; app.composerFocus++; }}>{s}</button>
            {/each}
          </div>
        </div>
      {/if}

      {#each app.timeline as item, index (item.key)}
        {#if item.kind === "user"}
          <div class="user-row">
            <div class="user selectable">
              {#if item.mode && item.mode !== "build"}<span class="mode-tag" class:momentum={isMomentum(item.mode)}>{modeName(item.mode)}</span>{/if}
              <div class="utext">{item.text}</div>
              {#if item.images}<div class="imgs"><Icon name="image" size={13} /> {item.images} image{item.images > 1 ? "s" : ""}</div>{/if}
              {#if item.files?.length}
                <div class="imgs">{#each item.files as f (f)}<span class="fchip"><Icon name="file" size={13} /> {f}</span>{/each}</div>
              {/if}
            </div>
            {#if !app.busy}
              <div class="user-actions">
                <button class="icon-btn" title="Copy" onclick={() => copy(item.text)}><Icon name="copy" size={14} /></button>
                <button class="icon-btn" title="Edit and resend from here (the rest is kept as a rewound branch)"
                  onclick={() => editFrom(ordinalOf(index))}><Icon name="edit" size={14} /></button>
                <button class="icon-btn" title="Try this message another way in a new branch"
                  onclick={() => forkFrom(ordinalOf(index))}><Icon name="branch" size={14} /></button>
              </div>
            {/if}
          </div>
        {:else if item.kind === "assistant"}
          <Turn {item} />
        {:else}
          <div class="system" class:error={item.tone === "error"}>
            <div class="md selectable" use:markdownClicks>{@html renderMarkdown(item.text)}</div>
          </div>
        {/if}
      {/each}

      {#each app.queued as q (q.turn)}
        <div class="user-row queued">
          <div class="user"><span class="mode-tag">Queued{q.mode && q.mode !== "build" ? ` · ${modeName(q.mode)}` : ""}</span>{q.text}{#if q.files?.length} · {q.files.join(", ")}{/if}</div>
        </div>
      {/each}
    </div>
  </div>

  {#if !pinned}
    <button class="jump" class:lifted={waiting} onclick={toBottom} title="Jump to the latest"><Icon name="down" size={16} /></button>
  {/if}

  {#if waiting}
    <button class="waiting" onclick={showWaiting}>
      <Icon name="shield" size={15} /><span class="wq">{waiting}</span><span class="wgo">Answer</span>
    </button>
  {/if}
  <Composer />
  {#if webBoot}<PullReload />{/if}
</main>

<style>
  .opening {
    align-self: center;
    margin: 8px 0 -8px;
    padding: 4px 12px;
    border-radius: 999px;
    background: var(--accent-soft);
    font-size: 12.5px;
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
    font-weight: 620;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .sep,
  .ws {
    color: var(--muted);
    font-size: 13px;
  }
  .ws {
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .spacer {
    flex: 1;
    align-self: stretch;
  }
  .modes {
    display: flex;
    padding: 3px;
    border-radius: 10px;
    background: var(--surface-2);
    border: 1px solid var(--border);
  }
  .modes button {
    border: 0;
    background: transparent;
    padding: 3px 12px;
    border-radius: 7px;
    font-size: 12.5px;
    font-weight: 560;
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
    gap: 5px;
  }
  .modes button.on.plan {
    color: var(--warn);
  }
  .modes button.on.momentum,
  .mode-switch.momentum {
    color: var(--accent);
  }
  .model {
    display: flex;
    align-items: center;
    gap: 6px;
    max-width: 280px;
    height: 32px;
    padding: 0 10px;
    border-radius: 9px;
    border: 1px solid var(--border);
    background: var(--surface);
    font-size: 12.5px;
  }
  .model:hover {
    border-color: var(--border-strong);
  }
  .pname {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .mname {
    font-family: var(--mono);
    font-size: 12px;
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
    font-size: 20px;
    font-weight: 650;
    letter-spacing: -0.01em;
  }
  .empty p {
    color: var(--muted);
    margin: 0 0 22px;
  }
  .empty code {
    font: 12px var(--mono);
    padding: 1px 5px;
    border-radius: 5px;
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
    border-radius: 20px;
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text-2);
    font-size: 13px;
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
    color: var(--accent);
  }
  .mode-tag {
    display: inline-block;
    font-size: 10.5px;
    font-weight: 650;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--warn);
    margin-bottom: 2px;
    margin-right: 6px;
  }
  .imgs {
    display: flex;
    align-items: center;
    gap: 5px;
    font-size: 12px;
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
  .user-row:hover .user-actions {
    opacity: 1;
  }
  .queued .user {
    opacity: 0.6;
    border-style: dashed;
  }
  .system {
    align-self: center;
    max-width: 90%;
    font-size: 13px;
    color: var(--muted);
    padding: 6px 14px;
    border-radius: 10px;
    background: var(--surface);
    border: 1px solid var(--border);
  }
  .system.error {
    color: var(--danger);
  }
  .jump {
    position: absolute;
    left: 50%;
    bottom: 130px;
    transform: translateX(-50%);
    width: 34px;
    height: 34px;
    border-radius: 50%;
    border: 1px solid var(--border);
    background: var(--bg-elev);
    box-shadow: var(--shadow);
    display: grid;
    place-items: center;
    color: var(--text-2);
  }
  .title {
    position: relative;
  }
  .shared {
    flex: none;
    align-self: center;
    display: inline-grid;
    place-items: center;
    width: 26px;
    height: 26px;
    padding: 0;
    border: 0;
    border-radius: 7px;
    background: transparent;
    color: var(--muted);
  }
  .shared:hover,
  .shared.open {
    background: var(--surface-2);
    color: var(--text-2);
  }
  .shared-note {
    position: absolute;
    top: calc(100% + 10px);
    left: 0;
    z-index: 20;
    width: max-content;
    max-width: min(320px, 80vw);
    padding: 8px 12px;
    border: 1px solid var(--border);
    border-radius: 10px;
    background: var(--bg-elev);
    box-shadow: var(--shadow);
    color: var(--text-2);
    font: inherit;
    font-size: 13px;
    font-weight: 400;
    white-space: normal;
    text-align: left;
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
    border-radius: 12px;
    background: color-mix(in srgb, var(--warn) 12%, var(--bg-elev));
    color: var(--text);
    font: inherit;
    font-size: 13.5px;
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
    font-weight: 600;
  }
  .wgo {
    flex: none;
    color: var(--warn);
    font-weight: 650;
  }
</style>
