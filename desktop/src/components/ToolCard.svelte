<script>
  import Icon from "./Icon.svelte";
  import { highlight } from "../lib/markdown.js";
  import Approval from "./Approval.svelte";
  import { t, toolName, serverText } from "../lib/i18n.svelte.js";

  let { block } = $props();
  let open = $state(false);

  const ICONS = {
    read_file: "file", write_file: "edit", edit_file: "edit", delete_file: "trash", delete_directory: "trash",
    list_dir: "folder", search_files: "search", run_shell: "terminal", web_search: "globe",
    spawn_agent: "bot", request_tools: "sparkle", load_skill: "sparkle",
  };
  let icon = $derived(ICONS[block.name] || "tool");

  // The label is "<tool> <main argument>"; show the argument on its own.
  // "." and "./" are the project itself, which the card's title already says: no lone dot.
  let target = $derived.by(() => {
    const rest = block.label?.startsWith(block.name) ? block.label.slice(block.name.length).trim() : "";
    return rest === "." || rest === "./" ? "" : rest;
  });

  let summary = $derived.by(() => {
    if (block.running) return t("tool.running");
    if (block.output == null) return "";
    if (block.error) return "";
    // A command's "[exit code N]" line is not output: say it in words, or nothing when it's 0.
    const exit = /\n?\[exit code (-?\d+)\]\s*$/.exec(block.output);
    const body = exit ? block.output.slice(0, exit.index) : block.output;
    if (!body.trim()) return exit && exit[1] !== "0" ? t("tool.exit", { n: exit[1] }) : t("tool.noOutput");
    const lines = body.split("\n").length;
    return lines > 1 ? t("tool.lines", { n: lines }) : body.slice(0, 60);
  });

  // Why it failed, whole: it's the one thing worth reading on a failed step.
  let why = $derived(
    block.error && block.output ? serverText(block.output.split("\n")[0].replace(/^Error:\s*/, ""), { lines: false }) : "",
  );
  let denied = $derived(block.approval?.state === "denied");

  // Edits are worth seeing without opening the card: show their diff-like arguments.
  let preview = $derived.by(() => {
    const a = block.arguments || {};
    if (block.name === "edit_file") {
      const edits = Array.isArray(a.edits) ? a.edits : [{ old_text: a.old_text ?? a.old_string, new_text: a.new_text ?? a.new_string }];
      const lines = [];
      for (const e of edits) {
        if (e.old_text == null && e.new_text == null) continue;
        for (const l of String(e.old_text ?? "").split("\n")) lines.push(`- ${l}`);
        for (const l of String(e.new_text ?? "").split("\n")) lines.push(`+ ${l}`);
      }
      return lines.length ? { lang: "diff", text: lines.join("\n") } : null;
    }
    if (block.name === "write_file" && typeof a.content === "string") {
      const ext = (a.path || "").split(".").pop();
      return { lang: ext, text: a.content };
    }
    if (block.name === "run_shell" && a.command) return { lang: "bash", text: `$ ${a.command}` };
    return null;
  });
</script>

<div class="tool" class:error={block.error} class:running={block.running} class:asking={block.approval?.state === "pending"}>
  <button class="head" onclick={() => (open = !open)} aria-expanded={open}>
    <!-- One icon: the tool's, which turns into a spinner while it runs. -->
    <span class="ticon">{#if block.running}<span class="spinner"></span>{:else}<Icon name={icon} size={15} />{/if}</span>
    <span class="name" title={block.name}>{toolName(block.name)}</span>
    <!-- A command shows whole under the title; the title doesn't repeat it cut. -->
    {#if target && !(block.name === "run_shell" && preview)}<span class="target">{target}</span>{/if}
    <span class="summary">{block.approval?.state === "pending" ? t("tool.waiting") : summary}</span>
    {#if block.approval && block.approval.state !== "pending"}
      <span class="verdict" class:denied={block.approval.state === "denied"}>{block.approval.state === "approved" ? t("tool.allowed") : t("tool.denied")}</span>
    {/if}
    <span class="chev" class:open><Icon name="chevron" size={17} /></span>
  </button>
  {#if why && !open}<p class="why" class:denied>{why}</p>{/if}
  {#if open}
    <div class="detail selectable">
      {#if preview}
        <pre class="code"><code class="hljs">{@html highlight(preview.text, preview.lang)}</code></pre>
      {:else if block.arguments && Object.keys(block.arguments).length}
        <pre class="code args"><code class="hljs">{@html highlight(JSON.stringify(block.arguments, null, 2), "json")}</code></pre>
      {/if}
      {#if block.output}
        <div class="out-label">{t("tool.result")}</div><!-- what the step answered -->
        <pre class="code out">{block.error && !block.output.includes("\n") ? serverText(block.output, { lines: false }) : block.output}</pre>
      {/if}
    </div>
  {:else if preview && (block.name === "edit_file" || block.name === "run_shell") && block.approval?.state !== "pending"}
    <pre class="code peek"><code class="hljs">{@html highlight(preview.text.split("\n").slice(0, 8).join("\n"), preview.lang)}</code></pre>
  {/if}
  {#if block.approval?.state === "pending"}
    <div class="ask"><Approval block={block.approval} inline /></div>
  {:else if block.approval?.state === "denied" && block.approval.note}
    <p class="told">{t("tool.toldIt", { note: block.approval.note })}</p>
  {:else if block.approval?.savedRule}
    <p class="told">{t("tool.allowedFromNow")} <code>{block.approval.savedRule}</code></p>
  {/if}
</div>

<style>
  .told {
    margin: 4px 0 2px 30px;
    font-size: var(--fs-sm);
    color: var(--muted);
    overflow-wrap: anywhere;
  }
  .tool {
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--surface);
    overflow: hidden;
    font-size: var(--fs-sm);
  }
  .tool.running {
    border-color: color-mix(in srgb, var(--accent) 45%, var(--border));
  }
  /* Waiting for you: one colour, the one every question uses. */
  /* Waiting for you: a calm card of its own (the question says what it is, so no step line
     over it), lifted a little from the page. */
  .tool.asking {
    border-color: var(--border);
    background: var(--bg-elev);
    border-radius: 20px;
    box-shadow: 0 1px 3px rgb(0 0 0 / 0.06);
    padding: 14px;
  }
  .tool.asking > .head {
    display: none;
  }
  .tool.asking .ask {
    padding: 0;
  }
  .head {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    padding: 8px 10px;
    border: 0;
    background: transparent;
    text-align: left;
  }
  .head:hover {
    background: var(--surface-2);
  }
  /* A failed step is normal (a file that isn't there): grey, not alarm red. Only a refusal
     of yours is marked. */
  .why {
    margin: -2px 10px 8px 32px;
    font-size: var(--fs-sm);
    color: var(--muted);
    overflow-wrap: anywhere;
  }
  .why.denied {
    color: var(--danger);
  }
  .spinner {
    width: 14px;
    height: 14px;
    border-radius: 50%;
    border: 2px solid var(--accent-soft);
    border-top-color: var(--accent);
    animation: spin 0.8s linear infinite;
  }
  .ticon {
    display: grid;
    place-items: center;
    width: 17px;
    flex: none;
    color: var(--muted);
  }
  /* One line, one face: "Leer archivo  README.md  2 líneas". The file or command is code only
     once the card is open. */
  .name {
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    flex: none;
  }
  .target {
    font-size: var(--fs-sm);
    color: var(--text-2);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
    flex: 0 1 auto;
  }
  .summary {
    margin-left: auto;
    color: var(--muted);
    font-size: var(--fs-xs);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    /* When the line is short, the count gives way first: the file name matters more. */
    min-width: 0;
    flex: 0 1000 auto;
  }
  .chev {
    display: grid;
    place-items: center;
    color: var(--muted);
    transition: transform 0.15s;
  }
  .chev.open {
    transform: rotate(90deg);
  }
  .detail {
    border-top: 1px solid var(--border);
    padding: 8px 10px 10px;
    display: grid;
    gap: 6px;
  }
  .out-label {
    font-size: var(--fs-xs);
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--muted);
    font-weight: var(--fw-strong);
  }
  .code {
    margin: 0;
    padding: 10px 12px;
    border-radius: var(--r-sm);
    background: var(--code-bg);
    border: 1px solid var(--border);
    font: var(--fs-xs)/1.55 var(--mono);
    overflow: auto;
    max-height: 360px;
    white-space: pre;
  }
  .out {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    color: var(--text-2);
  }
  .verdict {
    font-size: var(--fs-xs);
    font-weight: var(--fw-strong);
    color: var(--ok);
    flex: none;
  }
  .verdict.denied {
    color: var(--danger);
  }
  .ask {
    padding: 0 10px 10px;
  }
  /* No box in a box: the command sits on the card's own surface, and wraps instead of
     scrolling sideways. */
  /* At most six lines, cut with "…" instead of a scroll box inside the page's scroll; the
     card opens to show it all. */
  .peek {
    margin: 0 10px 10px;
    border: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    overflow: hidden;
  }
  .peek code {
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 6;
    line-clamp: 6;
    overflow: hidden;
  }
  .detail .code {
    border: 0;
  }
</style>
