<script>
  import { app } from "../lib/store.svelte.js";
  import { t } from "../lib/i18n.svelte.js";

  let fraction = $derived(Math.min(1, app.status.context_fraction ?? 0));
  let known = $derived(app.status.context_fraction != null);
  let tone = $derived(fraction > 0.85 ? "danger" : fraction > 0.6 ? "warn" : "ok");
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
      (known ? ` ${t("meter.window", { pct: Math.round(fraction * 100) })}` : "") +
      (app.status.cost != null ? ` · ${t("meter.cost", { cost: `$${app.status.cost.toFixed(4)}` })}` : ""),
  );
</script>

<div class="meter {tone}" {title}>
  <svg width="18" height="18" viewBox="0 0 18 18">
    <circle cx="9" cy="9" r={R} class="track" />
    {#if known}
      <circle cx="9" cy="9" r={R} class="fill" stroke-dasharray={C} stroke-dashoffset={C * (1 - fraction)} />
    {/if}
  </svg>
  <span>{compactNumber(app.status.tokens)}</span>
  {#if app.status.cost != null}<span class="cost">${app.status.cost < 0.01 ? app.status.cost.toFixed(4) : app.status.cost.toFixed(2)}</span>{/if}
</div>

<style>
  .meter {
    display: flex;
    align-items: center;
    gap: 6px;
    height: 32px;
    padding: 0 8px;
    font-size: 12px;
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
    stroke: var(--ok);
    stroke-linecap: round;
    transition: stroke-dashoffset 0.4s var(--ease);
  }
  .warn .fill {
    stroke: var(--warn);
  }
  .danger .fill {
    stroke: var(--danger);
  }
  .cost {
    padding-left: 6px;
    border-left: 1px solid var(--border);
  }
</style>
