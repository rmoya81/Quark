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

  // "Always in this project": allows it and saves a permission rule, shown (and editable)
  // first, so it's clear what else it will allow from now on.
  let remembering = $state(false);
  let rule = $state(block.rule || "");
  let ruleBox = $state();
  let ruleError = $state(null);

  function startRemembering(e) {
    if (e && performance.now() - shownAt < SETTLE_MS) return;
    rule = block.rule || "";
    ruleError = null;
    remembering = true;
    queueMicrotask(() => ruleBox?.focus());
  }

  async function saveRule(e) {
    e?.preventDefault();
    const text = rule.trim();
    if (!text || block.state !== "pending") return;
    const done = await approve(block.id, true, false, null, text);
    if (done === null) {
      ruleError = "It wasn't saved: check the rule (TOOL(PATTERN)).";
      return;
    }
    remembering = false;
    focusComposer();
  }

  function onRuleKeydown(e) {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      remembering = false;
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
  // A phone shows Deny and Allow; the other answers are one tap further.
  let others = $state(false);

  function onWindowKeydown(e) {
    if (block.state !== "pending" || !card || !isFirstPending(card) || telling || remembering) return;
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
  {#if block.savedRule}
    <p class="note"><Icon name="shield" size={13} /> Saved for this project: <code>{block.savedRule}</code></p>
  {/if}
  {#if block.state === "pending" && remembering}
    <form class="instead" onsubmit={saveRule}>
      <label class="rule-label" for="rule-{block.id}">Allow without asking, in this project, everything that matches:</label>
      <input id="rule-{block.id}" class="rule" bind:this={ruleBox} bind:value={rule} onkeydown={onRuleKeydown}
        spellcheck="false" autocomplete="off" />
      <p class="rule-help">* matches anything. You can change or remove it in Settings › Permission rules.</p>
      {#if ruleError}<p class="rule-error">{ruleError}</p>{/if}
      <div class="buttons">
        <button type="button" class="btn" onclick={() => ((remembering = false), focusComposer())}>Back</button>
        <button type="submit" class="btn primary" disabled={!rule.trim()}>Allow and save</button>
      </div>
    </form>
  {:else if block.state === "pending" && telling}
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
      <button class="btn deny" onclick={(e) => answer(false, e)}>Deny {#if !app.touch}<kbd>Esc</kbd>{/if}</button>
      {#if app.narrow && !others}
        <button class="btn more" onclick={() => (others = true)} aria-expanded="false">Other answers…</button>
      {:else}
        <button class="btn more" onclick={startTelling} title="Deny, and tell the model what to do instead">Tell it what to do…</button>
        <button class="btn more" onclick={(e) => answer(true, e, true)}
          title="Allow this and every request like it ({block.question.replace(/\?$/, "").toLowerCase()}) until the end of this conversation">Always in this chat</button>
        {#if block.rule}
          <button class="btn more" onclick={startRemembering} title="Allow it, and save a rule so requests like it aren't asked again in this project">Always in this project…</button>
        {/if}
      {/if}
      <button class="btn primary allow" onclick={(e) => answer(true, e)} title="Allow ({modKey}+Enter)">
        Allow {#if !app.touch}<kbd>{modKey} ↵</kbd>{/if}
      </button>
    </div>
  {/if}
</div>

<style>
  .rule-label {
    display: block;
    font-size: 13px;
    color: var(--text-2);
    margin-bottom: 6px;
  }
  .rule {
    width: 100%;
    font-family: var(--mono);
    font-size: 13px;
    padding: 8px 10px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--bg-elev);
    color: var(--text);
  }
  .rule-help,
  .rule-error {
    margin: 6px 0 0;
    font-size: 12px;
    color: var(--muted);
  }
  .rule-error {
    color: var(--danger, #c0392b);
  }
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
