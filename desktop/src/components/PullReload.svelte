<script>
  // Pulling down reloads the page, as in other web sites. The browser's own gesture needs a page
  // that scrolls, and here only the conversation does. It works from the header, or anywhere in
  // the conversation once it's at the top.
  import { onMount } from "svelte";
  import { app, reloadPage } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";

  const ENOUGH = 70; // pixels of pull that reload
  const SLOP = 10;

  let pull = $state(0);
  let loading = $state(false);
  let anchor;
  let start = null;

  // Something under the finger that can still scroll up takes the gesture.
  function scrollsUp(node, root) {
    for (; node && node !== root; node = node.parentElement) if (node.scrollTop > 0) return true;
    return false;
  }

  function onStart(e) {
    start = null;
    pull = 0;
    if (!app.touch || loading || e.touches.length !== 1 || e.target.closest(".composer-wrap, .overlay")) return;
    if (scrollsUp(e.target, anchor.parentElement) || !getSelection().isCollapsed) return;
    start = { x: e.touches[0].clientX, y: e.touches[0].clientY, on: false };
  }

  function onMove(e) {
    if (!start) return;
    const dx = e.touches[0].clientX - start.x;
    const dy = e.touches[0].clientY - start.y;
    if (e.touches.length !== 1 || (!start.on && (dy < -SLOP || Math.abs(dx) > SLOP)) || !getSelection().isCollapsed) {
      start = null;
      pull = 0;
      return;
    }
    // Ours from the first pixel down: once the browser starts a scroll of its own, even one with
    // nowhere to go, it stops sending the finger's moves (or sends only a few).
    if (dy > 0 && e.cancelable) e.preventDefault();
    if (dy > SLOP) start.on = true;
    pull = start.on ? Math.max(0, Math.min(110, (dy - SLOP) * 0.5)) : 0;
  }

  function onEnd() {
    if (start && pull >= ENOUGH) loading = reloadPage();
    start = null;
    if (!loading) pull = 0;
  }

  function onCancel() {
    start = null;
    if (!loading) pull = 0;
  }

  onMount(() => {
    const area = anchor.parentElement;
    const on = { touchstart: onStart, touchmove: onMove, touchend: onEnd, touchcancel: onCancel };
    for (const [name, handler] of Object.entries(on)) area.addEventListener(name, handler, { passive: name !== "touchmove" });
    return () => {
      for (const [name, handler] of Object.entries(on)) area.removeEventListener(name, handler);
    };
  });
</script>

<div class="anchor" bind:this={anchor} aria-hidden="true">
  {#if pull > 0}
    <div class="disc" class:ready={pull >= ENOUGH} class:loading style="--pull: {pull}px; --turn: {pull * 3}deg">
      <Icon name="refresh" size={18} stroke={2.2} />
    </div>
  {/if}
</div>

<style>
  .anchor {
    position: absolute;
    inset: 0 0 auto;
    z-index: 5;
    height: 0;
    pointer-events: none;
  }
  .disc {
    position: absolute;
    top: -42px;
    left: calc(50% - 19px);
    display: grid;
    place-items: center;
    width: 38px;
    height: 38px;
    border-radius: 50%;
    border: 1px solid var(--border);
    background: var(--bg-elev);
    color: var(--muted);
    box-shadow: var(--shadow);
    transform: translateY(var(--pull)) rotate(var(--turn));
  }
  .disc.ready {
    color: var(--accent-fg);
    border-color: var(--accent);
  }
  .disc.loading {
    animation: turning 0.8s linear infinite;
  }
  @keyframes turning {
    from {
      transform: translateY(var(--pull)) rotate(0);
    }
    to {
      transform: translateY(var(--pull)) rotate(360deg);
    }
  }
</style>
