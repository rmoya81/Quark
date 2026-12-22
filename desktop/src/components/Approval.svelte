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

  function answer(approved, e, always = false, note = null) {
    if (block.state !== "pending") return;
    if (e && e.type === "click" && performance.now() - shownAt < SETTLE_MS) return;
    approve(block.id, approved, always, note);
    focusComposer();
  }

  // A file edit asked with --edit-mode ask comes as "edit PATH:" and the change, one line per
  // "- old" / "+ new": shown in colour, like a diff.
  const diffLines = $derived.by(() => {
    const match = /^(edit [^\n]+:)\n([\s\S]*)$/.exec(block.detail || "");
    if (!match) return null;
    const lines = match[2].split("\n").map((text) => ({
      text: text || " ",
      kind: text.startsWith("+ ") ? "add" : text.startsWith("- ") ? "del" : "",
    }));
    return { head: match[1], lines };
  });

  // "Tell it what to do": refuses, and the model gets the text with the refusal.
  let telling = $state(false);
  let instead = $state("");
  let insteadBox = $state();

  function startTelling(e) {
    if (e && performance.now() - shownAt < SETTLE_MS) return;
    telling = true;
    queueMicrotask(() => insteadBox?.focus());
  }

  function sendInstead(e) {
    e?.preventDefault();
    const text = instead.trim();
    if (!text) return;
    telling = false;
    answer(false, null, false, text);
  }

  function onInsteadKeydown(e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) sendInstead(e);
    else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      telling = false;
      focusComposer();
    }
  }

  // An answer that's refused by itself after a while ("approval_deny_after"): how long is left.
  let now = $state(Date.now());
  $effect(() => {
    if (!block.expires || block.state !== "pending") return;
    const tick = setInterval(() => (now = Date.now()), 1000);
    return () => clearInterval(tick);
  });
  const left = $derived(block.expires ? Math.max(0, Math.round((block.expires - now) / 1000)) : null);

  // Only the oldest pending card answers the shortcut, so one key press answers one question.
  function isFirstPending(node) {
    return document.querySelector(".approval.pending") === node;
  }

  let card = $state();

  function onWindowKeydown(e) {
    if (block.state !== "pending" || !card || !isFirstPending(card) || telling) return;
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
  {#if diffLines}
    <pre class="detail selectable diff"><span class="file">{diffLines.head}</span>{#each diffLines.lines as line}<span class={line.kind}>{line.text}</span>{/each}</pre>
  {:else}
    <pre class="detail selectable">{block.detail}</pre>
  {/if}
  {#if block.state === "denied" && block.note}
    <p class="note"><Icon name="message" size={13} /> {block.note}</p>
  {/if}
  {#if block.state === "pending" && telling}
    <form class="instead" onsubmit={sendInstead}>
      <textarea bind:this={insteadBox} bind:value={instead} onkeydown={onInsteadKeydown} rows="2"
        placeholder="What should it do instead? (e.g. use pytest -x)" aria-label="What should it do instead"></textarea>
      <div class="buttons">
        <button type="button" class="btn" onclick={() => ((telling = false), focusComposer())}>Back</button>
        <button type="submit" class="btn primary" disabled={!instead.trim()}>Deny and tell it</button>
      </div>
    </form>
  {:else if block.state === "pending"}
    {#if left !== null}
      <p class="expires">Refused by itself in {Math.floor(left / 60)}:{String(left % 60).padStart(2, "0")} if nobody answers.</p>
    {/if}
    <div class="buttons">
      <button class="btn" onclick={(e) => answer(false, e)}>Deny {#if !app.touch}<kbd>Esc</kbd>{/if}</button>
      <button class="btn" onclick={startTelling} title="Deny, and tell the model what to do instead">Tell it what to do…</button>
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
  .diff span {
    display: block;
  }
  .diff .file {
    color: var(--muted);
  }
  .diff .add {
    display: block;
    color: var(--ok);
    background: color-mix(in srgb, var(--ok) 10%, transparent);
  }
  .diff .del {
    display: block;
    color: var(--danger);
    background: color-mix(in srgb, var(--danger) 10%, transparent);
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
  .buttons {
    flex-wrap: wrap;
  }
  .instead textarea {
    display: block;
    width: 100%;
    box-sizing: border-box;
    margin-top: 10px;
    padding: 8px 10px;
    border-radius: 8px;
    border: 1px solid var(--border-strong);
    background: var(--bg-elev);
    color: var(--text);
    font: inherit;
    resize: vertical;
  }
  .note,
  .expires {
    margin: 6px 0 0;
    font-size: 12.5px;
    color: var(--muted);
  }
  .note :global(.icon) {
    display: inline-block;
    vertical-align: -2px;
  }
  .buttons kbd {
    margin-left: 2px;
    background: transparent;
    border-color: color-mix(in srgb, currentColor 30%, transparent);
    color: inherit;
    opacity: 0.8;
  }
</style>
