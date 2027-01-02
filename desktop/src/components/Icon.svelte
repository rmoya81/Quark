<script>
  // Stroke icons, 24x24 grid.
  let { name, size = 16, stroke = 1.8 } = $props();
  const paths = {
    plus: "M12 5v14M5 12h14",
    info: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 8h.01",
    send: "M5 12h14M13 6l6 6-6 6",
    stop: "M7 7h10v10H7z",
    folder: "M3 7.5A1.5 1.5 0 0 1 4.5 6h4l2 2h9A1.5 1.5 0 0 1 21 9.5v8a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z",
    chevron: "M9 6l6 6-6 6",
    down: "M6 9l6 6 6-6",
    up: "M6 15l6-6 6 6",
    flow: "M4 4h5v5H4zM15 4h5v5h-5zM9.5 15h5v5h-5zM9 6.5h6M6.5 9v2.5a3 3 0 0 0 3 3M17.5 9v2.5a3 3 0 0 1-3 3",
    check: "M5 12.5l4.5 4.5L19 7.5",
    x: "M6 6l12 12M18 6L6 18",
    bell: "M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15zM10 20.5a2 2 0 0 0 4 0",
    "bell-on": "M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15zM10 20.5a2 2 0 0 0 4 0M3 7.5a9 9 0 0 1 2.5-4M21 7.5a9 9 0 0 0-2.5-4",
    install: "M12 4v11M7 10.5l5 5 5-5M5 20h14",
    branch: "M6 3v12M18 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM6 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM18 9a9 9 0 0 1-9 9",
    copy: "M9 9h10v10H9zM5 15V5h10",
    edit: "M4 20h4L19 9l-4-4L4 16zM14 6l4 4",
    trash: "M4 7h16M10 11v6M14 11v6M6 7l1 12h10l1-12M9 7V4h6v3",
    tool: "M14.5 6.5a4 4 0 0 0-5.3 5.3L4 17v3h3l5.2-5.2a4 4 0 0 0 5.3-5.3l-2.6 2.6-2.4-.6-.6-2.4z",
    terminal: "M4 5h16v14H4zM8 10l3 2-3 2M13 15h3",
    file: "M7 3h7l5 5v13H7zM14 3v5h5",
    gauge: "M4 17a8 8 0 1 1 16 0M12 17l4-5M12 17h.01",
    search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4",
    globe: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM3 12h18M12 3c2.5 2.5 3.5 5.5 3.5 9s-1 6.5-3.5 9c-2.5-2.5-3.5-5.5-3.5-9s1-6.5 3.5-9z",
    server: "M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01M12 7h5M12 17h5",
    bot: "M6 8h12v10H6zM12 4v4M9 13h.01M15 13h.01M3 12v3M21 12v3",
    brain: "M9 4a3 3 0 0 0-3 3 3 3 0 0 0-2 5 3 3 0 0 0 2 5 3 3 0 0 0 6 1V5a3 3 0 0 0-3-1zM15 4a3 3 0 0 1 3 3 3 3 0 0 1 2 5 3 3 0 0 1-2 5 3 3 0 0 1-6 1",
    sidebar: "M4 5h16v14H4zM9 5v14",
    menu: "M4 7h16M4 12h16M4 17h16",
    home: "M4 11l8-7 8 7v9h-5v-6h-6v6H4z",
    back: "M15 6l-6 6 6 6",
    panel: "M4 5h16v14H4zM15 5v14M17.5 9h.01M17.5 12h.01",
    settings: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z",
    sun: "M12 17a5 5 0 1 0 0-10 5 5 0 0 0 0 10zM12 1v2M12 21v2M4.2 4.2l1.4 1.4M18.4 18.4l1.4 1.4M1 12h2M21 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4",
    moon: "M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z",
    command: "M9 6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3z",
    shield: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z",
    image: "M4 5h16v14H4zM4 16l5-5 4 4 2-2 5 5M15.5 9.5h.01",
    paperclip: "M20 11.5l-8.2 8.2a5 5 0 0 1-7.1-7.1L13 4.4a3.3 3.3 0 0 1 4.7 4.7l-8.3 8.3a1.7 1.7 0 0 1-2.4-2.4L14.6 7.4",
    rewind: "M11 18l-7-6 7-6zM20 18l-7-6 7-6z",
    compress: "M4 14h6v6M20 10h-6V4M14 10l7-7M3 21l7-7",
    sparkle: "M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8zM19 15l.8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8z",
    window: "M4 5h16v14H4zM4 9h16",
    monitor: "M3 4h18v12H3zM8 20h8M12 16v4",
    alert: "M12 3l10 18H2zM12 10v4M12 17.5h.01",
    clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2",
    pin: "M9 4h6M10 4v6l-3 4h10l-3-4V4M12 14v6",
    archive: "M4 5h16v4H4zM5.5 9v10h13V9M10 13h4",
    dots: "M5 12h.01M12 12h.01M19 12h.01",
    list: "M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01",
    eye: "M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z",
    eyeoff: "M3 3l18 18M10.6 5.1A10 10 0 0 1 12 5c6.5 0 10 7 10 7a17 17 0 0 1-3.2 4.1M6.6 6.6A17 17 0 0 0 2 12s3.5 7 10 7a9.7 9.7 0 0 0 5.4-1.6M9.9 9.9a3 3 0 0 0 4.2 4.2",
    key: "M15 9a4 4 0 1 0-3.9 4.9L9 16H7v2H5v2H3v-3l6.1-6.1A4 4 0 0 0 15 9zM16 8h.01",
    download: "M12 4v11M7 10l5 5 5-5M5 20h14",
    cloud: "M7 18h10.5a4.5 4.5 0 0 0 .6-8.96A6 6 0 0 0 6.5 10.1 4 4 0 0 0 7 18z",
    external: "M14 4h6v6M20 4l-9 9M18 14v6H4V6h6",
    share: "M12 15V3M7 8l5-5 5 5M5 12v8h14v-8",
    phone: "M7 3h10v18H7zM11 18h2",
    mic: "M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3",
    message: "M4 5h16v11H9l-5 4z",
    refresh: "M20 11a8 8 0 0 0-14.8-3.7L3 10M3 4v6h6M4 13a8 8 0 0 0 14.8 3.7L21 14M21 20v-6h-6",
    // Momentum mode: a ball on the move, with speed lines (the ball is in `solid` below).
    momentum: "M4 8h6M2 12h6.5M4 16h6",
  };
  // Parts drawn filled as well as stroked.
  const solid = {
    momentum: "M12 12a4.5 4.5 0 1 0 9 0 4.5 4.5 0 1 0-9 0z",
  };
</script>

<svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width={stroke}
  stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" class="icon">
  <path d={paths[name] ?? ""} />
  {#if solid[name]}<path d={solid[name]} fill="currentColor" />{/if}
</svg>

<style>
  .icon {
    flex: none;
    display: block;
  }
</style>
