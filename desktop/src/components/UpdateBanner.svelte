<script>
  import { updater, installUpdate, cancelWebUpdate } from "../lib/updater.svelte.js";
  import { toast } from "../lib/store.svelte.js";
  import { renderMarkdown, markdownClicks } from "../lib/markdown.js";
  import Icon from "./Icon.svelte";

  let showNotes = $state(false);
  let busy = $derived(["downloading", "installing", "restarting"].includes(updater.phase));
  // quark web: the Quark on the computer updates; some installs only say how to do it by hand.
  let web = $derived(updater.update?.web);
  let manual = $derived(web && !web.automatic);

  async function copy(text) {
    try {
      await navigator.clipboard.writeText(text);
      toast("Copied.");
    } catch {
      toast("Couldn't copy: select the command and copy it.", "error");
    }
  }
</script>

{#if updater.update && (!updater.dismissed || busy)}
  <div class="update" role="status">
    <div class="head">
      <Icon name="download" size={16} />
      <div class="text">
        <strong>Quark {updater.update.version} is available</strong>
        {#if updater.phase === "downloading"}
          <span class="muted">Downloading{updater.progress >= 0 ? ` ${Math.round(updater.progress * 100)}%` : "…"}</span>
        {:else if updater.phase === "waiting"}
          <span class="muted">Waiting for the running task to finish, then Quark updates and restarts.</span>
        {:else if updater.phase === "installing"}
          <span class="muted">Installing, Quark will restart…</span>
        {:else if updater.phase === "restarting"}
          <span class="muted">Restarting Quark, this page reloads by itself…</span>
        {:else if updater.update.notes}
          <button class="link" onclick={() => (showNotes = !showNotes)}>{showNotes ? "Hide" : "What's new"}</button>
        {/if}
      </div>
    </div>
    {#if busy}
      <div class="bar" class:indeterminate={updater.progress < 0 || updater.phase === "installing"}>
        <div style="width: {updater.progress > 0 ? updater.progress * 100 : 0}%"></div>
      </div>
    {:else if updater.phase === "waiting"}
      <div class="row">
        <button class="btn" onclick={cancelWebUpdate}>Cancel</button>
      </div>
    {:else}
      {#if web}
        <div class="muted where">You have {web.current}. {web.note}</div>
        {#if manual && web.command}
          <div class="cmd selectable"><code>{web.command}</code></div>
        {/if}
      {/if}
      {#if showNotes}
        <div class="notes selectable" use:markdownClicks>{@html renderMarkdown(updater.update.notes)}</div>
      {/if}
      <div class="row">
        <button class="btn" onclick={() => (updater.dismissed = true)}>Later</button>
        {#if manual}
          {#if web.command}<button class="btn primary" onclick={() => copy(web.command)}>Copy command</button>{/if}
        {:else}
          <button class="btn primary" onclick={installUpdate}>Update and restart</button>
        {/if}
      </div>
    {/if}
  </div>
{/if}

<style>
  .update {
    position: fixed;
    right: 20px;
    bottom: 20px;
    z-index: 40;
    width: min(360px, calc(100vw - 40px));
    padding: 14px;
    border-radius: var(--radius-lg);
    background: var(--bg-elev);
    border: 1px solid var(--border);
    box-shadow: var(--shadow);
    font-size: 13px;
    animation: fade-up 0.2s var(--ease);
  }
  /* A phone: the bottom of the screen is the composer and its Send button, so the card goes on top. */
  @media (max-width: 640px) {
    .update {
      top: calc(env(safe-area-inset-top, 0px) + 8px);
      bottom: auto;
      left: 8px;
      right: 8px;
      width: auto;
    }
  }
  .head {
    display: flex;
    gap: 10px;
    align-items: flex-start;
    color: var(--accent);
  }
  .text {
    display: flex;
    flex-direction: column;
    gap: 2px;
    color: var(--text);
  }
  .muted {
    color: var(--muted);
  }
  .link {
    all: unset;
    cursor: pointer;
    color: var(--accent);
    width: fit-content;
  }
  .link:hover {
    text-decoration: underline;
  }
  .notes {
    margin-top: 10px;
    max-height: 220px;
    overflow: auto;
    padding: 2px 10px;
    border-radius: var(--radius);
    background: var(--code-bg);
    font-size: 12.5px;
  }
  .notes :global(h3) {
    font-size: 13px;
    margin: 10px 0 4px;
  }
  .notes :global(ul) {
    padding-left: 18px;
    margin: 4px 0;
  }
  .where {
    margin-top: 8px;
  }
  .cmd {
    margin-top: 8px;
    padding: 6px 8px;
    border-radius: var(--radius);
    background: var(--code-bg);
    font-size: 12px;
    overflow-wrap: anywhere;
  }
  .row {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
    margin-top: 12px;
  }
  .bar {
    margin-top: 12px;
    height: 4px;
    border-radius: 2px;
    background: var(--accent-soft);
    overflow: hidden;
  }
  .bar div {
    height: 100%;
    background: var(--accent);
    transition: width 0.2s;
  }
  .bar.indeterminate div {
    width: 30% !important;
    animation: slide 1.1s ease-in-out infinite;
  }
  @keyframes slide {
    from {
      transform: translateX(-100%);
    }
    to {
      transform: translateX(340%);
    }
  }
</style>
