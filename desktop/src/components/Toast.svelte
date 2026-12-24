<script>
  import { app } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";
  import { t } from "../lib/i18n.svelte.js";
</script>

{#if app.toast}
  {#key app.toast.id}
    <div class="toast {app.toast.tone}" role="status">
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
    border-radius: 12px;
    background: var(--bg-elev);
    border: 1px solid var(--border);
    box-shadow: var(--shadow);
    font-size: 13px;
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
  .act {
    flex: none;
    padding: 4px 10px;
    font-size: 12px;
  }
</style>
