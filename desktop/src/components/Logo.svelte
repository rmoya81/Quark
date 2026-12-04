<script>
  let { size = 28, mono = false } = $props();
</script>

<svg width={size} height={size} viewBox="0 0 64 64" aria-label="Quark" role="img" class:mono>
  <defs>
    <linearGradient id="q-grad" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#9b7bff" />
      <stop offset="1" stop-color="#6a3df0" />
    </linearGradient>
  </defs>
  <g stroke={mono ? "currentColor" : "url(#q-grad)"} stroke-width="3.6" stroke-linecap="round">
    <line x1="32" y1="11" x2="14" y2="47" />
    <line x1="32" y1="11" x2="50" y2="47" />
    <line x1="14" y1="47" x2="50" y2="47" />
  </g>
  <g fill={mono ? "currentColor" : "url(#q-grad)"}>
    <circle cx="32" cy="11" r="7.5" />
    <circle cx="14" cy="47" r="7.5" />
    <circle cx="50" cy="47" r="7.5" />
  </g>
</svg>
