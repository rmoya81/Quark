<script>
  import { renderMarkdown, markdownClicks } from "../lib/markdown.js";
  import { app, isMomentum, modeName } from "../lib/store.svelte.js";
  import ToolCard from "./ToolCard.svelte";
  import Approval from "./Approval.svelte";
  import Icon from "./Icon.svelte";
  import { t, localizeMomentum } from "../lib/i18n.svelte.js";

  let { item } = $props();

  let lastText = $derived(item.blocks.findLast((b) => b.type === "text")?.text ?? "");
  let working = $derived(
    !item.done &&
      (item.blocks.length === 0 ||
        (item.blocks.at(-1).type === "tool" && !item.blocks.at(-1).running) ||
        item.blocks.at(-1).type === "reasoning"),
  );
  let copied = $state(false);

  // Momentum's last line ("— Momentum: 2 steps, 1s"): a quiet footer instead of text.
  const FOOTER = /\n*— Momentum: ([^\n]+)\s*$/;
  function split(text) {
    const found = FOOTER.exec(text);
    if (!found) return { body: text, footer: null };
    const stopped = /stopped:/.test(found[1]);
    const summary = localizeMomentum(`— Momentum: ${found[1]}`).replace(/^— Momentum: /, "").replace(/, /g, " · ");
    return { body: text.slice(0, found.index), footer: { stopped, summary } };
  }
  // On a phone the copy button waits for a long press instead of standing under every reply.
  let actions = $state(false);

  async function copy() {
    await navigator.clipboard.writeText(lastText);
    copied = true;
    setTimeout(() => (copied = false), 1200);
  }
</script>

<div class="turn" class:streaming={!item.done}
  oncontextmenu={(e) => { if (app.touch && item.done && lastText) { e.preventDefault(); actions = !actions; } }}>
  <div class="who">
    <span class="avatar" class:live={!item.done}></span>
    <span>Quark</span>
    {#if item.mode === "plan"}<span class="plan">{modeName("plan")}</span>{:else if isMomentum(item.mode)}<span class="plan momentum"><Icon name="momentum" size={11} />{modeName(item.mode)}</span>{/if}
    {#if item.job}<span class="job">{item.job === "init" ? "/init" : "/compact"}</span>{/if}
  </div>

  <div class="body">
    {#each item.blocks as block, i (i)}
      {#if block.type === "text"}
        {@const parts = split(block.text)}
        {#if parts.body.trim()}<div class="md selectable" use:markdownClicks>{@html renderMarkdown(localizeMomentum(parts.body))}</div>{/if}
        {#if parts.footer}
          <p class="footer" class:stopped={parts.footer.stopped}>
            <Icon name={parts.footer.stopped ? "alert" : "check"} size={13} />
            <span>{parts.footer.stopped ? t("turn.stopped") : t("turn.done")} · {parts.footer.summary}</span>
          </p>
        {/if}
      {:else if block.type === "reasoning" && block.text.trim()}
        <details class="reasoning" bind:open={block.open}>
          <summary><Icon name="brain" size={14} /> {t("turn.thinking")}{!item.done && i === item.blocks.length - 1 ? "…" : ""}</summary>
          <div class="reasoning-text selectable">{block.text}</div>
        </details>
      {:else if block.type === "tool"}
        <ToolCard {block} />
      {:else if block.type === "approval"}
        <Approval {block} />
      {/if}
    {/each}

    {#if working}
      <div class="working">
        <span class="dots"><i></i><i></i><i></i></span>
        {item.label || (item.blocks.length ? t("turn.working") : t("turn.thinking"))}
      </div>
    {/if}

    {#if item.error}
      <div class="error selectable"><Icon name="alert" size={15} /> <span>{item.error}</span></div>
    {/if}

    {#if item.done && lastText && !app.busy && (!app.touch || actions)}
      <div class="actions" class:shown={actions}>
        {#if app.touch}
          <button class="btn act" onclick={() => { copy(); actions = false; }}><Icon name={copied ? "check" : "copy"} size={14} />{t("turn.copyReply")}</button>
        {:else}
          <button class="icon-btn" title={t("turn.copyReply")} onclick={copy}><Icon name={copied ? "check" : "copy"} size={14} /></button>
        {/if}
      </div>
    {/if}
  </div>
</div>

<style>
  .turn {
    animation: fade-up 0.22s var(--ease);
  }
  .who {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 12.5px;
    font-weight: 620;
    color: var(--text-2);
    margin-bottom: 6px;
  }
  .avatar {
    width: 18px;
    height: 18px;
    border-radius: 6px;
    background:
      radial-gradient(circle at 50% 22%, #fff 0 2.6px, transparent 3px),
      radial-gradient(circle at 22% 74%, #fff 0 2.6px, transparent 3px),
      radial-gradient(circle at 78% 74%, #fff 0 2.6px, transparent 3px),
      linear-gradient(135deg, #9b7bff, #6a3df0);
  }
  .avatar.live {
    animation: pulse 1.6s ease-in-out infinite;
  }
  .plan,
  .job {
    font-size: 10.5px;
    font-weight: 650;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--warn);
  }
  .plan.momentum {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    color: var(--accent);
  }
  .job {
    color: var(--accent);
    text-transform: none;
    font-family: var(--mono);
    letter-spacing: 0;
  }
  .body {
    display: flex;
    flex-direction: column;
    gap: 10px;
    padding-left: 26px;
  }
  .reasoning {
    border-left: 2px solid var(--border-strong);
    padding: 2px 0 2px 12px;
    color: var(--muted);
  }
  .reasoning summary {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    cursor: pointer;
    font-size: 12.5px;
    list-style: none;
  }
  .reasoning summary::-webkit-details-marker {
    display: none;
  }
  .reasoning-text {
    margin-top: 6px;
    white-space: pre-wrap;
    font-size: 13px;
    line-height: 1.55;
    max-height: 320px;
    overflow-y: auto;
  }
  .working {
    display: flex;
    align-items: center;
    gap: 10px;
    color: var(--muted);
    font-size: 13px;
  }
  .dots {
    display: inline-flex;
    gap: 4px;
  }
  .dots i {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--accent);
    animation: pulse 1.2s ease-in-out infinite;
  }
  .dots i:nth-child(2) {
    animation-delay: 0.15s;
  }
  .dots i:nth-child(3) {
    animation-delay: 0.3s;
  }
  .error {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    padding: 10px 12px;
    border-radius: 10px;
    color: var(--danger);
    background: color-mix(in srgb, var(--danger) 9%, transparent);
    border: 1px solid color-mix(in srgb, var(--danger) 25%, transparent);
    font-size: 13px;
    overflow-wrap: anywhere;
  }
  .actions {
    display: flex;
    margin-top: -4px;
    opacity: 0;
    transition: opacity 0.15s;
  }
  .actions .icon-btn {
    width: 26px;
    height: 26px;
  }
  .turn:hover .actions,
  .actions.shown {
    opacity: 1;
  }
  .act {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 40px;
  }
  .footer {
    display: flex;
    align-items: center;
    gap: 6px;
    margin: 0;
    font-size: 12.5px;
    color: var(--muted);
  }
  .footer :global(svg) {
    color: var(--ok);
  }
  .footer.stopped :global(svg) {
    color: var(--warn);
  }
  /* Thinking, folded: just its line, no bar beside nothing. */
  .reasoning:not([open]) {
    border-left-color: transparent;
    padding-left: 0;
  }
</style>
