<script>
  import { onMount } from "svelte";
  import { encode } from "uqr";
  import { app, focusComposer } from "../lib/store.svelte.js";
  import { listDevices, phoneLink, revokeDevice } from "../lib/core.js";
  import Icon from "./Icon.svelte";
  import { t, i18n } from "../lib/i18n.svelte.js";

  let code = $state(null); // { links: { relay, direct }, days, minutes, expires }
  let via = $state("relay"); // which link the QR shows when there are both
  let error = $state(null);
  let devices = $state(null); // [{ id, name, created, last_used }]
  let known = null; // device ids before this code was shown
  let paired = $state(null); // the device that just used the code
  let now = $state(Date.now());
  let box;

  async function makeCode() {
    error = null;
    paired = null;
    code = null;
    try {
      const { url, relay, direct, days, minutes } = await phoneLink();
      // With the relay on, its link first: it reaches this computer without Tailscale on the phone.
      // The direct one (Tailscale) also opens in a browser. Older cores send only "url".
      const links = { relay: relay ? drawn(relay) : null, direct: direct || !relay ? drawn(direct || url) : null };
      via = links.relay ? "relay" : "direct";
      code = { links, days, minutes, expires: Date.now() + minutes * 60_000 };
      known = devices ? new Set(devices.map((d) => d.id)) : null;
    } catch (err) {
      error = err.message;
    }
  }

  function drawn(url) {
    const { data, size } = encode(url, { ecc: "M", border: 4 });
    const path = data.flatMap((row, y) => row.map((on, x) => (on ? `M${x} ${y}h1v1h-1z` : ""))).join("");
    let host = "";
    try {
      host = new URL(url).hostname;
    } catch {}
    return { size, path, host, url };
  }

  // The relay's address, shown as its host: "relay.example.com".
  function relayHost(link) {
    try {
      return new URL(new URL(link.replace(/^quark:/, "https:")).searchParams.get("url") || "").hostname;
    } catch {
      return "";
    }
  }

  async function refresh() {
    try {
      devices = await listDevices();
    } catch {
      return;
    }
    if (known === null) known = new Set(devices.map((d) => d.id));
    const fresh = devices.find((d) => !known.has(d.id));
    if (fresh && code && !paired) paired = fresh;
  }

  async function revoke(device) {
    try {
      await revokeDevice(device.id);
    } catch (err) {
      error = err.message;
    }
    await refresh();
  }

  // Today: the time (two phones of the same model tell apart by it); before: the day.
  const day = (seconds) => {
    const date = new Date(seconds * 1000);
    return date.toDateString() === new Date().toDateString()
      ? date.toLocaleTimeString(i18n.lang, { hour: "2-digit", minute: "2-digit" })
      : date.toLocaleDateString(i18n.lang, { day: "numeric", month: "short" });
  };
  const left = $derived(code ? Math.max(0, Math.floor((code.expires - now) / 1000)) : 0);

  onMount(() => {
    box.focus();
    refresh().then(makeCode);
    // While it's open: notices the phone that signs in, and counts down the code's minutes.
    const poll = setInterval(refresh, 2000);
    const tick = setInterval(() => (now = Date.now()), 1000);
    return () => {
      clearInterval(poll);
      clearInterval(tick);
    };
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
  <div class="card" bind:this={box} onclick={(e) => e.stopPropagation()} role="dialog" aria-modal="true" tabindex="-1" aria-label={t("side.openOnPhone")}>
    <div class="head">
      <b>{t("side.openOnPhone")}</b>
      <button class="icon-btn" title={t("common.close")} aria-label={t("common.close")} onclick={close}><Icon name="x" /></button>
    </div>
    {#if paired}
      <p class="done" role="status"><Icon name="check" size={14} /> {t("phone.signedIn1")} <b>{paired.name}</b> {t("phone.signedIn2")}</p>
      <button class="ghost" onclick={makeCode}>{t("phone.another")}</button>
    {:else if code && left > 0}
      {@const shown = code.links[via]}
      {#if code.links.relay && code.links.direct}
        <div class="via" role="radiogroup" aria-label={t("phone.how")}>
          <button role="radio" aria-checked={via === "relay"} class:on={via === "relay"} onclick={() => (via = "relay")}>{t("phone.viaRelay")}</button>
          <button role="radio" aria-checked={via === "direct"} class:on={via === "direct"} onclick={() => (via = "direct")}>{t("phone.viaDirect")}</button>
        </div>
      {/if}
      <svg class="qr" viewBox="0 0 {shown.size} {shown.size}" shape-rendering="crispEdges" role="img" aria-label={t("phone.qr")}>
        <rect width={shown.size} height={shown.size} fill="#fff" />
        <path d={shown.path} fill="#000" />
      </svg>
      {#if via === "relay"}
        {@const host = relayHost(shown.url)}
        <p>{t("phone.relayScan1")}{#if host}{" "}<span class="host">{host}</span>{/if}{t("phone.relayScan2")}</p>
      {:else}
        <p>{t("phone.scan1")} <span class="host">{shown.host}</span>{t("phone.scan2")}</p>
      {/if}
      <p class="warn"><Icon name="key" size={14} /> {t("phone.works", { time: `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`, days: code.days })}</p>
    {:else if code}
      <p>{t("phone.expired")}</p>
      <button class="ghost" onclick={makeCode}>{t("phone.newCode")}</button>
    {:else}
      <p>{error ? t("phone.cantMake", { error }) : t("common.loading")}</p>
    {/if}
    {#if devices?.length}
      <h3>{t("phone.devices")}</h3>
      <ul class="devices">
        {#each devices as device (device.id)}
          <li>
            <span class="name" title={t("phone.id", { id: device.id })}>{device.name}</span>
            <span class="when">{t("phone.since", { created: day(device.created), last: day(device.last_used) })}</span>
            <button class="ghost small" onclick={() => revoke(device)} aria-label={t("phone.signOutName", { name: device.name })}>{t("phone.signOut")}</button>
          </li>
        {/each}
      </ul>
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
    border-radius: var(--radius-lg);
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
  .via {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 4px;
    margin-bottom: 10px;
    padding: 3px;
    border-radius: var(--radius);
    background: var(--surface);
  }
  .via button {
    font: inherit;
    font-size: var(--fs-xs);
    line-height: 1.3;
    padding: 6px 8px;
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    color: var(--text-2);
    cursor: pointer;
  }
  .via button.on {
    background: var(--bg-elev);
    color: var(--text);
    box-shadow: var(--shadow-sm, 0 1px 2px rgba(0, 0, 0, 0.08));
  }
  .qr {
    display: block;
    width: 100%;
    border-radius: var(--radius);
  }
  p {
    margin: 12px 0 0;
    font-size: var(--fs-sm);
    line-height: 1.45;
    color: var(--text-2);
  }
  .host {
    overflow-wrap: anywhere;
    color: var(--text);
  }
  .warn {
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  .warn :global(.icon),
  .done :global(.icon) {
    display: inline-block;
    vertical-align: -2px;
  }
  .done {
    color: var(--text);
    font-size: var(--fs-md);
  }
  .ghost {
    margin-top: 10px;
    font: inherit;
    font-size: var(--fs-sm);
    padding: 6px 12px;
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text);
    cursor: pointer;
  }
  .ghost:hover {
    background: var(--surface);
  }
  .ghost.small {
    margin: 0;
    padding: 4px 8px;
    font-size: var(--fs-xs);
  }
  h3 {
    margin: 16px 0 6px;
    font-size: var(--fs-sm);
    font-weight: var(--fw-strong);
    color: var(--text-2);
  }
  .devices {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  .devices li {
    display: grid;
    grid-template-columns: 1fr auto;
    align-items: center;
    column-gap: 8px;
    padding: 6px 0;
    border-top: 1px solid var(--border);
    font-size: var(--fs-sm);
  }
  .devices .name {
    color: var(--text);
    overflow-wrap: anywhere;
  }
  .devices .when {
    grid-row: 2;
    color: var(--muted);
    font-size: var(--fs-xs);
  }
  .devices button {
    grid-row: 1 / span 2;
    grid-column: 2;
  }
</style>
