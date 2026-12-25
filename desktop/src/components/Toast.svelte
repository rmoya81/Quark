<script>
  import { untrack } from "svelte";
  import { app } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";
  import { t } from "../lib/i18n.svelte.js";

  // docked: on a phone's chat the notice is a line in the bottom bar, above the chips, so it
  // moves the conversation up instead of covering it.
  let { docked = false } = $props();
  $effect(() => {
    if (!docked) return;
    // Untracked: reading the count here would make this effect depend on what it changes, and
    // Svelte stops the page with effect_update_depth_exceeded.
    untrack(() => app.dockedToasts++);
    return () => untrack(() => app.dockedToasts--);
  });
</script>

{#if app.toast && (docked || !app.dockedToasts)}
  {#key app.toast.id}
    <div class="toast {app.toast.tone}" class:docked role="status">
      <Icon name={app.toast.tone === "error" ? "alert" : "check"} size={15} />
      <span class="selectable">{app.toast.text}</span>
      {#if app.toast.action}
        <button class="btn primary act" onclick={() => { const run = app.toast.action.run; app.toast = null; run(); }}>{app.toast.action.label}</button>
      {/if}
      <button class="icon-btn" onclick={() => (app.toast = null)} title={t("common.dismiss")}><Icon name="x" size={13} /></button>
    </div>
  {/key}
{/if}

<style>
  .toast {
    position: fixed;
    left: 50%;
    bottom: 24px;
    transform: translateX(-50%);
    z-index: 50;
    display: flex;
    align-items: center;
    gap: 10px;
    max-width: min(560px, 90vw);
    padding: 8px 8px 8px 14px;
    border-radius: var(--radius-lg);
    background: var(--bg-elev);
    border: 1px solid var(--border);
    box-shadow: var(--shadow);
    font-size: var(--fs-sm);
    animation: fade-up 0.2s var(--ease);
  }
  .toast.error {
    color: var(--danger);
    border-color: color-mix(in srgb, var(--danger) 40%, var(--border));
  }
  .icon-btn {
    width: 24px;
    height: 24px;
  }
  /* In the flow of the bottom bar: no shadow, no floating. */
  .toast.docked {
    position: static;
    transform: none;
    width: auto;
    max-width: none;
    margin: 8px 10px 0;
    box-shadow: none;
    animation: none;
  }
  .toast.docked span {
    flex: 1;
    min-width: 0;
  }
  .act {
    flex: none;
    padding: 4px 10px;
    font-size: var(--fs-xs);
  }
</style>
