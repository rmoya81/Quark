<script>
  import { updater, installUpdate } from "../lib/updater.svelte.js";
  import { renderMarkdown, markdownClicks } from "../lib/markdown.js";
  import Icon from "./Icon.svelte";

  let showNotes = $state(false);
  let busy = $derived(updater.phase === "downloading" || updater.phase === "installing");
</script>

{#if updater.update && (!updater.dismissed || busy)}
  <div class="update" role="status">
    <div class="head">
      <Icon name="download" size={16} />
      <div class="text">
        <strong>Quark {updater.update.version} is available</strong>
        {#if updater.phase === "downloading"}
          <span class="muted">Downloading{updater.progress >= 0 ? ` ${Math.round(updater.progress * 100)}%` : "…"}</span>
        {:else if updater.phase === "installing"}
          <span class="muted">Installing, Quark will restart…</span>
        {:else if updater.update.notes}
          <button class="link" onclick={() => (showNotes = !showNotes)}>{showNotes ? "Hide" : "What's new"}</button>
        {/if}
      </div>
    </div>
    {#if busy}
      <div class="bar" class:indeterminate={updater.progress < 0 || updater.phase === "installing"}>
        <div style="width: {updater.progress > 0 ? updater.progress * 100 : 0}%"></div>
      </div>
    {:else}
      {#if showNotes}
        <div class="notes selectable" use:markdownClicks>{@html renderMarkdown(updater.update.notes)}</div>
      {/if}
      <div class="row">
        <button class="btn" onclick={() => (updater.dismissed = true)}>Later</button>
        <button class="btn primary" onclick={installUpdate}>Update and restart</button>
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
