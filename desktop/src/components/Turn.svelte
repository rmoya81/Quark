<script>
  import { renderMarkdown, markdownClicks } from "../lib/markdown.js";
  import { app, toast } from "../lib/store.svelte.js";
  import { copyText } from "../lib/clipboard.js";
  import ToolCard from "./ToolCard.svelte";
  import Steps from "./Steps.svelte";
  import { foldable } from "../lib/steps.js";
  import Approval from "./Approval.svelte";
  import Icon from "./Icon.svelte";
  import Downloads from "./Downloads.svelte";
  import { core } from "../lib/core.js";
  import { t, localizeMomentum, serverText } from "../lib/i18n.svelte.js";

  let { item, last = false } = $props();

  // The reasoning box scrolls on its own (it has a height limit): while the model thinks, keep
  // its latest line in view, as the conversation does, until you scroll it up to read.
  function followEnd(node) {
    let stuck = true;
    const onScroll = () => (stuck = node.scrollHeight - node.scrollTop - node.clientHeight <= 24);
    const observer = new MutationObserver(() => {
      if (stuck) node.scrollTop = node.scrollHeight;
    });
    observer.observe(node, { characterData: true, childList: true, subtree: true });
    node.addEventListener("scroll", onScroll, { passive: true });
    node.scrollTop = node.scrollHeight;
    return {
      destroy() {
        observer.disconnect();
        node.removeEventListener("scroll", onScroll);
      },
    };
  }

  let lastText = $derived(item.blocks.findLast((b) => b.type === "text")?.text ?? "");
  let working = $derived(
    !item.done &&
      (item.blocks.length === 0 ||
        (item.blocks.at(-1).type === "tool" && !item.blocks.at(-1).running) ||
        item.blocks.at(-1).type === "reasoning"),
  );
  let copied = $state(false);
  // Quiet steps in a row fold into one line (Steps); the rest render as before.
  // Only steps that change nothing fold (lib/steps.js): a command that changes things, an MCP
  // call or a memory change stays a card you see without opening anything.
  const quiet = foldable;
  let parts = $derived.by(() => {
    const out = [];
    item.blocks.forEach((block, i) => {
      const prev = out.at(-1);
      if (quiet(block) && prev?.steps) prev.steps.push(block);
      else if (quiet(block)) out.push({ i, steps: [block] });
      else out.push({ i, block });
    });
    return out;
  });
  // The end of a task (a turn that used tools), on the last one only: one clear "done" line
  // instead of nothing, and not under every answer. Momentum writes its own.
  let steps = $derived(item.blocks.filter((b) => b.type === "tool").length);
  let finished = $derived(
    last && item.done && !app.busy && !item.error && steps > 0 && !item.blocks.some((b) => b.type === "text" && FOOTER.test(b.text)),
  );

  // The files this task added or changed (each once, in the order it first touched them), to open
  // or download under the answer once it's done: the ones its file tools wrote, and the ones the
  // computer saw change during it (item.changed: a file a command made, a helper agent's). Not in
  // the desktop app's window: it has no server to download from, and the files are on that same
  // computer.
  const WRITES = new Set(["write_file", "edit_file"]);
  const relative = (path) => {
    let p = String(path).trim().replace(/\\/g, "/").replace(/^\.\//, "");
    const root = (app.workspace || "").replace(/\\/g, "/").replace(/\/+$/, "");
    if (root && p.startsWith(root + "/")) p = p.slice(root.length + 1);
    return p;
  };
  let written = $derived.by(() => {
    if (!item.done || !core.fileUrl(".")) return [];
    const seen = new Map();
    for (const b of item.blocks) {
      const path = b.type === "tool" && WRITES.has(b.name) && !b.error && b.output != null && b.approval?.state !== "denied" ? b.arguments?.path : null;
      if (typeof path === "string" && path.trim() && !seen.has(relative(path))) seen.set(relative(path), path.trim());
    }
    for (const path of item.changed || []) if (!seen.has(relative(path))) seen.set(relative(path), path);
    return [...seen.values()];
  });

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
    if (!(await copyText(lastText))) return toast(t("common.cantCopy"), "error");
    copied = true;
    setTimeout(() => (copied = false), 1200);
  }
</script>

<div class="turn" class:streaming={!item.done}
  oncontextmenu={(e) => { if (app.touch && item.done && lastText) { e.preventDefault(); actions = !actions; } }}>
  <!-- Calm: no name over every answer; only a job (/init, /compact) says what it is. -->
  {#if item.job}
    <div class="who"><span class="job">{item.job === "init" ? "/init" : "/compact"}</span></div>
  {/if}

  <div class="body">
    {#each parts as part (part.i)}
      {@const block = part.block}
      {@const i = part.i}
      {#if part.steps}
        <Steps blocks={part.steps} />
      {:else if block.type === "text"}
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
          <div class="reasoning-text selectable" use:followEnd>{block.text}</div>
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

    {#if written.length}
      <Downloads paths={written} />
    {/if}

    {#if finished}
      <p class="footer finished"><Icon name="check" size={13} /><span>{t("turn.done")} · {t("turn.steps", { n: steps })}</span></p>
    {/if}
    {#if item.error}
      <div class="error selectable"><Icon name="alert" size={15} /> <span>{serverText(item.error)}</span></div>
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
    font-size: var(--fs-sm);
    font-weight: var(--fw-strong);
    color: var(--text-2);
    margin-bottom: 6px;
  }
  /* The app's icon, small: the same mark everywhere. */
  .avatar {
    display: grid;
    width: 18px;
    height: 18px;
  }
  .avatar.live {
    animation: pulse 1.6s ease-in-out infinite;
  }
  .job {
    font-size: var(--fs-xs);
    font-weight: var(--fw-strong);
    color: var(--accent-fg);
    text-transform: none;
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
    font-size: var(--fs-sm);
    list-style: none;
  }
  .reasoning summary::-webkit-details-marker {
    display: none;
  }
  .reasoning-text {
    margin-top: 6px;
    white-space: pre-wrap;
    font-size: var(--fs-sm);
    line-height: 1.55;
    max-height: 320px;
    overflow-y: auto;
    /* A long name or path in the reasoning wraps: no sideways scrollbar under it. */
    overflow-x: hidden;
    overflow-wrap: anywhere;
  }
  .working {
    display: flex;
    align-items: center;
    gap: 10px;
    color: var(--muted);
    font-size: var(--fs-sm);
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
    /* Calm: a card like the others, readable text, the red only on its icon and edge. */
    padding: 12px 14px;
    border-radius: var(--radius-lg);
    color: var(--text);
    background: var(--bg-elev);
    border: 1px solid color-mix(in srgb, var(--danger) 35%, var(--border));
    font-size: var(--fs-sm);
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
    font-size: var(--fs-sm);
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
  .error :global(svg) {
    flex: none;
    margin-top: 2px;
    color: var(--danger);
  }
</style>
