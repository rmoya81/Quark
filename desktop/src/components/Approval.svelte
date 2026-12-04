<script>
  import { onMount } from "svelte";
  import { approve } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";

  let { block, inline = false } = $props();
  let allowBtn = $state();

  onMount(() => {
    if (block.state === "pending") allowBtn?.focus();
  });

  function onKeydown(e) {
    if (block.state !== "pending") return;
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      approve(block.id, false);
    }
  }
</script>

<!-- svelte-ignore a11y_no_static_element_interactions -->
<div class="approval {block.state}" class:inline onkeydown={onKeydown}>
  <div class="head">
    <span class="shield"><Icon name="shield" size={15} /></span>
    <span class="q">{block.question}</span>
    {#if block.state === "approved"}<span class="badge ok">Allowed</span>{/if}
    {#if block.state === "denied"}<span class="badge no">Denied</span>{/if}
  </div>
  <pre class="detail selectable">{block.detail}</pre>
  {#if block.state === "pending"}
    <div class="buttons">
      <button class="btn" onclick={() => approve(block.id, false)}>Deny <kbd>Esc</kbd></button>
      <button class="btn primary" bind:this={allowBtn} onclick={() => approve(block.id, true)}>Allow <kbd>↵</kbd></button>
    </div>
  {/if}
</div>

<style>
  .approval {
    border: 1px solid color-mix(in srgb, var(--warn) 50%, var(--border));
    background: color-mix(in srgb, var(--warn) 7%, var(--surface));
    border-radius: var(--radius);
    padding: 12px;
    animation: fade-up 0.2s var(--ease);
  }
  .approval.inline {
    animation: none;
  }
  .approval.approved,
  .approval.denied {
    border-color: var(--border);
    background: var(--surface);
    padding: 8px 12px;
  }
  .head {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 600;
  }
  .shield {
    color: var(--warn);
  }
  .q {
    flex: 1;
  }
  .badge {
    font-size: 11.5px;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 6px;
  }
  .badge.ok {
    color: var(--ok);
    background: color-mix(in srgb, var(--ok) 13%, transparent);
  }
  .badge.no {
    color: var(--danger);
    background: color-mix(in srgb, var(--danger) 13%, transparent);
  }
  .detail {
    margin: 8px 0 0;
    padding: 9px 11px;
    border-radius: 8px;
    background: var(--code-bg);
    border: 1px solid var(--border);
    font: 12.5px/1.5 var(--mono);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    max-height: 220px;
    overflow: auto;
  }
  .approved .detail,
  .denied .detail {
    display: none;
  }
  .buttons {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
    margin-top: 10px;
  }
  .buttons kbd {
    margin-left: 2px;
    background: transparent;
    border-color: color-mix(in srgb, currentColor 30%, transparent);
    color: inherit;
    opacity: 0.8;
  }
</style>
