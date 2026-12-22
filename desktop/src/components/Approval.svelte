<script>
  import { app, approve, focusComposer } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";

  let { block, inline = false } = $props();

  // The card never takes the focus: someone typing their next message when it appears would
  // otherwise allow the command with the next space or Enter. It's answered with a click (or a
  // tap), Ctrl/⌘+Enter allows and Esc denies (denying is the safe way to get it wrong).
  const isMac = navigator.userAgent.includes("Mac");
  const modKey = isMac ? "⌘" : "Ctrl";
  // Clicks this soon after the card appears are ignored: they were meant for whatever was there.
  const SETTLE_MS = 600;
  const shownAt = performance.now();

  function answer(approved, e, always = false) {
    if (block.state !== "pending") return;
    if (e && e.type === "click" && performance.now() - shownAt < SETTLE_MS) return;
    approve(block.id, approved, always);
    focusComposer();
  }

  // Only the oldest pending card answers the shortcut, so one key press answers one question.
  function isFirstPending(node) {
    return document.querySelector(".approval.pending") === node;
  }

  let card = $state();

  function onWindowKeydown(e) {
    if (block.state !== "pending" || !card || !isFirstPending(card)) return;
    if (e.key === "Enter" && (isMac ? e.metaKey : e.ctrlKey) && !e.shiftKey && !e.altKey && !e.isComposing) {
      e.preventDefault();
      e.stopPropagation();
      answer(true);
    } else if (e.key === "Escape" && !app.palette && !app.modelPicker && !app.providerPicker && !app.phone) {
      // Before the window's own Esc, which would stop the whole reply instead.
      e.preventDefault();
      e.stopPropagation();
      answer(false);
    }
  }
</script>

<svelte:window onkeydowncapture={onWindowKeydown} />

<div class="approval {block.state}" class:inline bind:this={card} role="group" aria-label={block.question}>
  <div class="head">
    <span class="shield"><Icon name="shield" size={15} /></span>
    <span class="q">{block.question}</span>
    {#if block.state === "approved"}<span class="badge ok">Allowed</span>{/if}
    {#if block.state === "denied"}<span class="badge no">Denied</span>{/if}
  </div>
  <pre class="detail selectable">{block.detail}</pre>
  {#if block.state === "pending"}
    <div class="buttons">
      <button class="btn" onclick={(e) => answer(false, e)}>Deny {#if !app.touch}<kbd>Esc</kbd>{/if}</button>
      <button class="btn" onclick={(e) => answer(true, e, true)}
        title="Allow this and every request like it ({block.question.replace(/\?$/, "").toLowerCase()}) until the end of this conversation">Always in this chat</button>
      <button class="btn primary" onclick={(e) => answer(true, e)} title="Allow ({modKey}+Enter)">
        Allow {#if !app.touch}<kbd>{modKey} ↵</kbd>{/if}
      </button>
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
