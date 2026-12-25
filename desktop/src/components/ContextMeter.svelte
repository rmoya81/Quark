<script>
  import { app, toast } from "../lib/store.svelte.js";
  import { t } from "../lib/i18n.svelte.js";

  // How full the conversation's memory is (the context, up to where Quark summarizes it).
  // Calm until it's nearly full: amber near the end, never red, since filling up is normal.
  let fraction = $derived(Math.min(1, app.status.context_fraction ?? 0));
  let known = $derived(app.status.context_fraction != null);
  let pct = $derived(Math.round(fraction * 100));
  let tone = $derived(fraction >= 0.8 ? "warn" : "ok");
  const R = 7;
  const C = 2 * Math.PI * R;

  function compactNumber(n) {
    if (n == null) return "–";
    if (n < 1000) return String(n);
    if (n < 1_000_000) return `${(n / 1000).toFixed(n < 10_000 ? 1 : 0)}k`;
    return `${(n / 1_000_000).toFixed(1)}M`;
  }
  let title = $derived(
    t("meter.tokens", { n: `${app.status.tokens_estimated ? "~" : ""}${(app.status.tokens ?? 0).toLocaleString()}` }) +
      (known ? ` ${t("meter.window", { pct })}` : "") +
      (app.status.cost != null ? ` · ${t("meter.cost", { cost: `$${app.status.cost.toFixed(4)}` })}` : "") +
      `. ${t("meter.explain")}.`,
  );
</script>

<!-- A button, since a phone has no hover: a tap says what it is. -->
<button type="button" class="meter {tone}" {title} aria-label={title} onclick={() => toast(title)}>
  <svg width="16" height="16" viewBox="0 0 18 18" aria-hidden="true">
    <circle cx="9" cy="9" r={R} class="track" />
    {#if known}
      <circle cx="9" cy="9" r={R} class="fill" stroke-dasharray={C} stroke-dashoffset={C * (1 - fraction)} />
    {/if}
  </svg>
  <!-- On a phone the ring and the number; the word is in the tap's explanation. -->
  <span>{known ? (app.narrow ? t("meter.pct", { pct }) : t("meter.memory", { pct })) : compactNumber(app.status.tokens)}</span>
  {#if app.status.cost != null}<span class="cost">${app.status.cost < 0.01 ? app.status.cost.toFixed(4) : app.status.cost.toFixed(2)}</span>{/if}
</button>

<style>
  .meter {
    border: 0;
    background: transparent;
    border-radius: var(--r-sm);
    cursor: pointer;
    white-space: nowrap;
    display: flex;
    align-items: center;
    gap: 6px;
    height: 32px;
    padding: 0 8px;
    font-size: var(--fs-xs);
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  svg {
    transform: rotate(-90deg);
  }
  circle {
    fill: none;
    stroke-width: 2.6;
  }
  .track {
    stroke: var(--border-strong);
  }
  .fill {
    stroke: var(--muted);
    stroke-linecap: round;
    transition: stroke-dashoffset 0.4s var(--ease);
  }
  .warn .fill {
    stroke: var(--warn);
  }
  .meter.warn {
    color: var(--warn);
  }
  .meter:hover {
    background: var(--surface-2);
  }
  .cost {
    padding-left: 6px;
    border-left: 1px solid var(--border);
  }
</style>
