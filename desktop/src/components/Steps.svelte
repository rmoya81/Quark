<script>
  // Quiet steps (reading, listing, searching, a command that only looks) folded into one grey line:
  // "✓ Ver carpeta · Leer archivo README.md ›". Tap it for the cards. Edits, failures, running
  // steps and anything waiting for you never fold: they stay as cards where you see them.
  import Icon from "./Icon.svelte";
  import ToolCard from "./ToolCard.svelte";
  import { t, toolName } from "../lib/i18n.svelte.js";

  let { blocks } = $props();
  let open = $state(false);

  function target(b) {
    const rest = b.label?.startsWith(b.name) ? b.label.slice(b.name.length).trim() : "";
    return rest === "." || rest === "./" ? "" : rest.replace(/^.*\//, "");
  }
  let line = $derived.by(() => {
    const names = blocks.slice(0, 2).map((b) => [toolName(b.name), target(b)].filter(Boolean).join(" "));
    const more = blocks.length - names.length;
    return names.join(" · ") + (more > 0 ? ` · ${t("steps.more", { n: more })}` : "");
  });
</script>

<div class="steps" class:open>
  <button class="line" onclick={() => (open = !open)} aria-expanded={open}
    aria-label={t("steps.label", { n: blocks.length })}>
    <Icon name="check" size={14} />
    <span class="what">{line}</span>
    <span class="chev"><Icon name="chevron" size={13} /></span>
  </button>
  {#if open}
    <div class="cards">
      {#each blocks as block, i (i)}<ToolCard {block} />{/each}
    </div>
  {/if}
</div>

<style>
  .line {
    display: flex;
    align-items: center;
    gap: 8px;
    max-width: 100%;
    padding: 4px 0;
    border: 0;
    background: none;
    color: var(--muted);
    font-size: var(--fs-sm);
    text-align: left;
  }
  .line:hover {
    color: var(--text-2);
  }
  .what {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .chev {
    display: inline-flex;
    flex: none;
    transition: transform 0.15s;
  }
  .open .chev {
    transform: rotate(90deg);
  }
  .cards {
    display: grid;
    gap: 6px;
    margin-top: 6px;
  }
</style>
