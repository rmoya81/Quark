<script>
  // Quark's mark on a small frosted tile, for the corner of a coloured card. Without `onpress` it is
  // a plain picture (no press effect); give it one and it becomes a 40px button, e.g. to switch
  // project or open quick actions later.
  import Logo from "./Logo.svelte";
  let { onpress = null, label = "Quark" } = $props();
</script>

{#if onpress}
  <button class="mark" onclick={onpress} aria-label={label}><Logo size={24} mono /></button>
{:else}
  <span class="mark" aria-hidden="true"><Logo size={24} mono /></span>
{/if}

<style>
  .mark {
    position: absolute;
    top: 10px; /* centred on the status line */
    right: 10px;
    display: grid;
    place-items: center;
    width: 40px;
    height: 40px;
    padding: 0;
    border-radius: 12px;
    /* Light card (pale violet): white glass would vanish, so the mark takes the brand colour. */
    border: 1px solid color-mix(in srgb, var(--brand) 20%, transparent);
    background: rgb(255 255 255 / 0.55);
    color: var(--brand);
    -webkit-backdrop-filter: blur(8px);
    backdrop-filter: blur(8px);
  }
  :global([data-theme="dark"]) .mark {
    border-color: rgb(255 255 255 / 0.2);
    background: rgb(255 255 255 / 0.14);
    color: #ffffff;
  }
  button.mark {
    cursor: pointer;
    font: inherit;
  }
  button.mark:active {
    transform: scale(0.96);
  }
  .mark :global(svg) {
    display: block;
  }
</style>
