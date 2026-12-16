<script>
  import { onMount } from "svelte";
  import { encode } from "uqr";
  import { app, focusComposer } from "../lib/store.svelte.js";
  import { phoneLink } from "../lib/core.js";
  import Icon from "./Icon.svelte";

  let code = $state(null); // { size, path, host, days }
  let error = $state(null);
  let box;

  onMount(async () => {
    box.focus();
    try {
      const { url, days } = await phoneLink();
      const { data, size } = encode(url, { ecc: "M", border: 4 });
      const path = data.flatMap((row, y) => row.map((on, x) => (on ? `M${x} ${y}h1v1h-1z` : ""))).join("");
      code = { size, path, host: new URL(url).hostname, days };
    } catch (err) {
      error = err.message;
    }
  });

  function close() {
    app.phone = false;
    focusComposer();
  }

  function onKeydown(e) {
    if (e.key === "Escape") {
      e.preventDefault();
      close();
    }
  }
</script>

<svelte:window onkeydown={onKeydown} />

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="overlay" onclick={close}>
  <div class="card" bind:this={box} onclick={(e) => e.stopPropagation()} role="dialog" aria-modal="true" tabindex="-1" aria-label="Open on your phone">
    <div class="head">
      <b>Open on your phone</b>
      <button class="icon-btn" title="Close" aria-label="Close" onclick={close}><Icon name="x" /></button>
    </div>
    {#if code}
      <svg class="qr" viewBox="0 0 {code.size} {code.size}" shape-rendering="crispEdges" role="img" aria-label="QR code">
        <rect width={code.size} height={code.size} fill="#fff" />
        <path d={code.path} fill="#000" />
      </svg>
      <p>Scan it with the phone's camera. The phone has to reach <span class="host">{code.host}</span>: if that's a private network such as Tailscale, turn it on there first.</p>
      <p class="warn"><Icon name="key" size={14} /> The code carries your access key: whoever scans it can use Quark on this computer. The phone stays signed in for {code.days} days after its last visit.</p>
    {:else}
      <p>{error ? `Couldn't make the code (${error}).` : "Loading…"}</p>
    {/if}
  </div>
</div>

<style>
  .overlay {
    position: fixed;
    inset: 0;
    z-index: 40;
    background: rgba(0, 0, 0, 0.28);
    display: grid;
    place-items: center;
    padding: 16px;
  }
  .card {
    width: min(340px, 100%);
    max-height: 100%;
    overflow-y: auto;
    padding: 14px 18px 16px;
    border-radius: 14px;
    border: 1px solid var(--border);
    background: var(--bg-elev);
    box-shadow: var(--shadow);
    outline: none;
    animation: fade-up 0.14s var(--ease);
  }
  .head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 10px;
  }
  .qr {
    display: block;
    width: 100%;
    border-radius: 10px;
  }
  p {
    margin: 12px 0 0;
    font-size: 13px;
    line-height: 1.45;
    color: var(--text-2);
  }
  .host {
    overflow-wrap: anywhere;
    color: var(--text);
  }
  .warn {
    color: var(--muted);
    font-size: 12.5px;
  }
  .warn :global(.icon) {
    display: inline-block;
    vertical-align: -2px;
  }
</style>
