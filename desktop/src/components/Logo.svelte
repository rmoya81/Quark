<script>
  // Quark's mark: the triangle of three dots, the same as the phone app's icon. `tile`: on its
  // purple square, as the app icon (the avatar of Quark's answers); `mono`: in the text colour.
  let { size = 28, mono = false, tile = false } = $props();
  const uid = `q${Math.random().toString(36).slice(2, 8)}`;
</script>

{#if tile}
  <svg width={size} height={size} viewBox="0 0 64 64" aria-label="Quark" role="img">
    <defs>
      <linearGradient id="{uid}-bg" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stop-color="#8c63ff" />
        <stop offset="1" stop-color="#4a22c9" />
      </linearGradient>
    </defs>
    <rect width="64" height="64" rx="16" fill="url(#{uid}-bg)" />
    <g transform="translate(14.4 16.2) scale(0.55)">
      <g stroke="#fff" stroke-width="4.2" stroke-linecap="round">
        <line x1="32" y1="9" x2="13" y2="47" />
        <line x1="32" y1="9" x2="51" y2="47" />
        <line x1="13" y1="47" x2="51" y2="47" />
      </g>
      <g fill="#fff">
        <circle cx="32" cy="9" r="7.5" />
        <circle cx="13" cy="47" r="7.5" />
        <circle cx="51" cy="47" r="7.5" />
      </g>
    </g>
  </svg>
{:else}
  <svg width={size} height={size} viewBox="0 0 64 64" aria-label="Quark" role="img" class:mono>
    <defs>
      <linearGradient id="{uid}-grad" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stop-color="#9b7bff" />
        <stop offset="1" stop-color="#6a3df0" />
      </linearGradient>
    </defs>
    <g stroke={mono ? "currentColor" : `url(#${uid}-grad)`} stroke-width="3.6" stroke-linecap="round">
      <line x1="32" y1="11" x2="14" y2="47" />
      <line x1="32" y1="11" x2="50" y2="47" />
      <line x1="14" y1="47" x2="50" y2="47" />
    </g>
    <g fill={mono ? "currentColor" : `url(#${uid}-grad)`}>
      <circle cx="32" cy="11" r="7.5" />
      <circle cx="14" cy="47" r="7.5" />
      <circle cx="50" cy="47" r="7.5" />
    </g>
  </svg>
{/if}
