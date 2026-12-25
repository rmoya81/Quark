<script>
  import { app, approve, focusComposer } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";
  import { t, question, serverText } from "../lib/i18n.svelte.js";
  import { approvalRisk } from "../lib/risk.js";

  let { block, inline = false } = $props();
  let risk = $derived(approvalRisk(block));

  // The card never takes the focus: someone typing their next message when it appears would
  // otherwise allow the command with the next space or Enter. It's answered with a click (or a
  // tap), Ctrl/⌘+Enter allows and Esc denies (denying is the safe way to get it wrong).
  const isMac = navigator.userAgent.includes("Mac");
  const modKey = isMac ? "⌘" : t("approval.ctrl");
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
      ruleError = t("approval.ruleError");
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

<div class="approval {block.state}" class:inline bind:this={card} role="group" aria-label={question(block.question)}>
  <div class="head">
    <span class="shield"><Icon name="shield" size={15} /></span>
    <span class="q">{question(block.question)}</span>
    {#if block.state === "approved"}<span class="badge ok">{t("tool.allowed")}</span>{/if}
    {#if block.state === "denied"}<span class="badge no">{t("tool.denied")}</span>{/if}
  </div>
  {#if block.state === "pending"}
    <p class="risk {risk.level}"><span class="dot"></span>{t(risk.key)}</p>
  {/if}
  {#if diffLines}
    <pre class="detail selectable diff"><span class="file">{diffLines.head}</span>{#each diffLines.lines as line}<span class={line.kind}>{line.text}</span>{/each}</pre>
  {:else}
    <pre class="detail selectable">{block.detail}</pre>
  {/if}
  {#if block.state === "denied" && block.note}
    <p class="note"><Icon name="message" size={13} /> {serverText(block.note)}</p>
  {/if}
  {#if block.savedRule}
    <p class="note"><Icon name="shield" size={13} /> {t("approval.savedRule")} <code>{block.savedRule}</code></p>
  {/if}
  {#if block.state === "pending" && remembering}
    <form class="instead" onsubmit={saveRule}>
      <label class="rule-label" for="rule-{block.id}">{t("approval.ruleLabel")}</label>
      <input id="rule-{block.id}" class="rule" bind:this={ruleBox} bind:value={rule} onkeydown={onRuleKeydown}
        spellcheck="false" autocomplete="off" />
      <p class="rule-help">{t("approval.ruleHelp")}</p>
      {#if ruleError}<p class="rule-error">{ruleError}</p>{/if}
      <div class="buttons">
        <button type="button" class="btn" onclick={() => ((remembering = false), focusComposer())}>{t("common.back")}</button>
        <button type="submit" class="btn primary" disabled={!rule.trim()}>{t("approval.allowSave")}</button>
      </div>
    </form>
  {:else if block.state === "pending" && telling}
    <form class="instead" onsubmit={sendInstead}>
      <textarea bind:this={insteadBox} bind:value={instead} onkeydown={onInsteadKeydown} rows="2"
        placeholder={t("approval.insteadPlaceholder")} aria-label={t("approval.insteadLabel")}></textarea>
      <div class="buttons">
        <button type="button" class="btn" onclick={() => ((telling = false), focusComposer())}>{t("common.back")}</button>
        <button type="submit" class="btn primary" disabled={!instead.trim()}>{t("approval.denyTell")}</button>
      </div>
    </form>
  {:else if block.state === "pending"}
    {#if left !== null}
      <p class="expires">{t("approval.expires", { time: `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}` })}</p>
    {/if}
    <div class="buttons">
      <button class="btn deny" onclick={(e) => answer(false, e)}>{t("approval.deny")} {#if !app.touch}<kbd>Esc</kbd>{/if}</button>
      {#if app.narrow && !others}
        <button class="btn more" onclick={() => (others = true)} aria-expanded="false">{t("approval.others")}</button>
      {:else}
        <button class="btn more" onclick={startTelling} title={t("approval.tellTitle")}>{t("approval.tell")}</button>
        <button class="btn more" onclick={(e) => answer(true, e, true)}
          title={t("approval.alwaysChatTitle")}>{t("approval.alwaysChat")}</button>
        {#if block.rule}
          <button class="btn more" onclick={startRemembering} title={t("approval.alwaysProjectTitle")}>{t("approval.alwaysProject")}</button>
        {/if}
      {/if}
      <button class="btn primary allow" onclick={(e) => answer(true, e)} title={t("approval.allowTitle", { key: modKey })}>
        {t("approval.allow")} {#if !app.touch}<kbd>{modKey} ↵</kbd>{/if}
      </button>
    </div>
  {/if}
</div>

<style>
  .rule-label {
    display: block;
    font-size: var(--fs-sm);
    color: var(--text-2);
    margin-bottom: 6px;
  }
  .rule {
    width: 100%;
    font-family: var(--mono);
    font-size: var(--fs-sm);
    padding: 8px 10px;
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    color: var(--text);
  }
  .rule-help,
  .rule-error {
    margin: 6px 0 0;
    font-size: var(--fs-xs);
    color: var(--muted);
  }
  .rule-error {
    color: var(--danger);
  }
  .approval {
    border: 1px solid var(--border);
    background: var(--bg-elev);
    border-radius: 20px;
    box-shadow: 0 1px 3px rgb(0 0 0 / 0.06);
    padding: 14px;
    animation: fade-up 0.2s var(--ease);
  }
  /* Inside its step's card: no second box, the step's card wears the colour (ToolCard). */
  .approval.inline {
    animation: none;
    box-shadow: none;
    border-radius: 0;
    border: 0;
    background: transparent;
    padding: 2px 0 0;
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
    font-weight: var(--fw-strong);
  }
  .shield {
    color: var(--accent-fg);
  }
  .q {
    flex: 1;
  }
  .badge {
    font-size: var(--fs-xs);
    font-weight: var(--fw-strong);
    padding: 2px 8px;
    border-radius: var(--r-xs);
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
    padding: 10px 12px;
    border-radius: var(--r-sm);
    background: var(--code-bg);
    border: 1px solid var(--border);
    font: var(--fs-xs)/1.5 var(--mono);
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
    border-radius: var(--r-sm);
    border: 1px solid var(--border-strong);
    background: var(--bg-elev);
    color: var(--text);
    font: inherit;
    resize: vertical;
  }
  .note,
  .expires {
    margin: 6px 0 0;
    font-size: var(--fs-sm);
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
  .risk {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 2px 0 8px;
    font-size: var(--fs-sm);
    color: var(--text-2);
  }
  .risk .dot {
    flex: none;
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--ok);
  }
  .risk.change .dot {
    background: var(--warn);
  }
  .risk.danger {
    color: var(--danger);
    font-weight: var(--fw-strong);
  }
  .risk.danger .dot {
    background: var(--danger);
  }
</style>
