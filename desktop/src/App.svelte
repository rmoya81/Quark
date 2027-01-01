<script>
  import { onMount } from "svelte";
  import {
    app, startCore, pickWorkspace, newSession, toggleMode, cancel, newWindow, focusComposer,
    openWorkspace, closeWorkspace, loadSetup, closeSetup, layerOpen, syncBack, watchScreen, canLeave,
    tasks, refreshTasks,
  } from "./lib/store.svelte.js";
  import Welcome from "./components/Welcome.svelte";
  import Setup from "./components/Setup.svelte";
  import Sidebar from "./components/Sidebar.svelte";
  import Chat from "./components/Chat.svelte";
  import Home from "./components/Home.svelte";
  import Palette from "./components/Palette.svelte";
  import ModelPicker from "./components/ModelPicker.svelte";
  import ProviderPicker from "./components/ProviderPicker.svelte";
  import Phone from "./components/Phone.svelte";
  import PluginPanel from "./components/PluginPanel.svelte";
  import Toast from "./components/Toast.svelte";
  import TaskDetail from "./components/TaskDetail.svelte";
  import UpdateBanner from "./components/UpdateBanner.svelte";
  import { startUpdateChecks } from "./lib/updater.svelte.js";
  import Logo from "./components/Logo.svelte";
  import { t, i18n } from "./lib/i18n.svelte.js";
  import { tellLanguage } from "./lib/core.js";
  import { android, tellAndroid } from "./lib/android.js";

  const isMac = navigator.userAgent.includes("Mac");
  const mod = (e) => (isMac ? e.metaKey : e.ctrlKey);

  let prefersDark = $state(window.matchMedia("(prefers-color-scheme: dark)").matches);
  let theme = $derived(app.theme === "system" ? (prefersDark ? "dark" : "light") : app.theme);
  $effect(() => {
    document.documentElement.dataset.theme = theme;
    // In the phone app, the status and navigation bars take the page's own background, so the
    // top of the screen is one piece (and their icons stay readable).
    if (android) {
      const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
      tellAndroid("colors", { background: bg, dark: theme === "dark", chosen: app.theme !== "system" });
    }
  });

  $effect(() => tellLanguage(i18n.lang));

  // Whether the phone showed a conversation (not the first screen) when the page went away.
  const ON_CHAT_KEY = "quark.onChat";
  const ON_CHAT_FOR = 30 * 60 * 1000; // a fresh start after that long opens on the first screen
  function backToChat() {
    const at = Number(localStorage.getItem(ON_CHAT_KEY)) || 0;
    if (!at) return false;
    const reload = performance.getEntriesByType?.("navigation")?.[0]?.type === "reload";
    return reload || Date.now() - at < ON_CHAT_FOR;
  }
  function noteScreen() {
    if (!app.narrow || app.screen !== "chat") return;
    if (app.tab) localStorage.removeItem(ON_CHAT_KEY);
    else localStorage.setItem(ON_CHAT_KEY, String(Date.now()));
  }
  $effect(() => {
    void [app.tab, app.narrow, app.screen];
    noteScreen();
  });
  $effect(() => {
    const hidden = () => document.visibilityState === "hidden" && noteScreen();
    document.addEventListener("visibilitychange", hidden);
    window.addEventListener("pagehide", noteScreen);
    return () => {
      document.removeEventListener("visibilitychange", hidden);
      window.removeEventListener("pagehide", noteScreen);
    };
  });

  let layer = $derived(layerOpen());
  $effect(() => syncBack(layer));

  // Text selected in the conversation stays selected when something else takes the screen, and a
  // phone keeps drawing its handles over the sidebar, Settings or the next conversation. A new
  // screen starts with nothing selected.
  $effect(() => {
    void [app.screen, app.drawer, app.sidebar, app.sessionsCurrent, app.palette, app.phone, app.panel,
      app.modelPicker, app.providerPicker, tasks.detail];
    const selection = window.getSelection();
    if (selection && !selection.isCollapsed) selection.removeAllRanges();
  });

  onMount(() => {
    const unwatch = watchScreen();
    // A phone opens on its first screen, unless the address names a conversation or the page comes
    // back to one it showed: reloaded, or remade by Android while the app was in the background.
    if (app.narrow && !new URLSearchParams(location.search).get("session") && !backToChat()) app.tab = "home";
    document.documentElement.dataset.platform = isMac ? "mac" : navigator.userAgent.includes("Windows") ? "windows" : "linux";
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = (e) => (prefersDark = e.matches);
    media.addEventListener("change", onChange);
    startCore();
    startUpdateChecks();
    refreshTasks();
    return () => {
      unwatch();
      media.removeEventListener("change", onChange);
    };
  });

  function onKeydown(e) {
    const inChat = app.screen === "chat";
    if (mod(e) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (inChat) app.palette = !app.palette;
    } else if (mod(e) && e.shiftKey && e.key.toLowerCase() === "n") {
      e.preventDefault();
      newWindow();
    } else if (mod(e) && e.key.toLowerCase() === "n") {
      e.preventDefault();
      if (inChat && canLeave()) newSession();
    } else if (mod(e) && e.key.toLowerCase() === "o") {
      e.preventDefault();
      pickWorkspace();
    } else if (mod(e) && e.key.toLowerCase() === "b") {
      e.preventDefault();
      if (app.narrow) app.drawer = !app.drawer;
      else app.sidebar = !app.sidebar;
    } else if (mod(e) && e.key === ".") {
      e.preventDefault();
      if (inChat) toggleMode();
    } else if (mod(e) && e.key === ",") {
      e.preventDefault();
      if (inChat) loadSetup();
    } else if (e.key === "Escape" && app.screen === "setup" && app.info?.ready) {
      e.preventDefault();
      closeSetup();
    } else if (e.key === "Escape" && inChat && !app.palette && !app.modelPicker && !app.providerPicker && !app.phone) {
      if (app.panel) {
        e.preventDefault();
        app.panel = null;
        return;
      }
      if (app.narrow && app.drawer) {
        e.preventDefault();
        app.drawer = false;
      } else if (app.busy) {
        e.preventDefault();
        cancel();
      } else {
        focusComposer();
      }
    }
  }
</script>

<svelte:window onkeydown={onKeydown} />

{#if app.screen === "welcome"}
  <Welcome />
{:else if app.screen === "setup"}
  <Setup />
{:else if app.screen === "starting"}
  <div class="center" data-tauri-drag-region>
    <div class="starting">
      <div class="pulse"><Logo size={44} /></div>
      <p>{t("app.starting")}</p>
    </div>
  </div>
{:else if app.screen === "crashed"}
  <div class="center" data-tauri-drag-region>
    <div class="crash">
      <h2>{t("app.crashed")}</h2>
      <pre class="selectable">{app.crash}</pre>
      <div class="row">
        <button class="btn primary" onclick={() => openWorkspace(app.workspace)}>{t("app.restart")}</button>
        <button class="btn" onclick={closeWorkspace}>{t("app.otherFolder")}</button>
      </div>
    </div>
  </div>
{:else}
  <div class="shell" class:collapsed={app.narrow || !app.sidebar} class:with-panel={!!app.panel && !app.narrow}>
    {#if app.narrow ? app.drawer : app.sidebar}
      {#if app.narrow}
        <button class="scrim" aria-label={t("app.closeSidebar")} onclick={() => (app.drawer = false)}></button>
      {/if}
      <Sidebar />
    {/if}
    <Chat />
    {#if app.narrow && app.tab}
      <Home />
    {/if}
    {#if app.panel}
      {#key `${app.panel.plugin}/${app.panel.id}`}
        <div class="panel-slot" class:over={app.narrow}><PluginPanel panel={app.panel} /></div>
      {/key}
    {/if}
  </div>
  {#if app.palette}
    <Palette />
  {/if}
  {#if app.phone}
    <Phone />
  {/if}
  {#if app.providerPicker}
    <ProviderPicker />
  {/if}
  {#if app.modelPicker}
    <ModelPicker />
  {/if}
  {#if tasks.detail}
    <TaskDetail />
  {/if}
{/if}

<UpdateBanner />
<Toast />

<style>
  .shell {
    display: grid;
    grid-template-columns: var(--sidebar-w) 1fr;
    height: 100%;
  }
  .shell.collapsed {
    grid-template-columns: 1fr;
  }
  .shell.with-panel {
    grid-template-columns: var(--sidebar-w) minmax(0, 1fr) var(--plugin-panel-w, min(420px, 38vw));
  }
  .shell.collapsed.with-panel {
    grid-template-columns: minmax(0, 1fr) var(--plugin-panel-w, min(420px, 38vw));
  }
  .panel-slot {
    min-width: 0;
    height: 100%;
  }
  /* On a phone the panel covers the conversation; Back or its X closes it. */
  .panel-slot.over {
    position: fixed;
    inset: 0;
    z-index: 40;
  }
  .center {
    height: 100%;
    display: grid;
    place-items: center;
  }
  .starting {
    text-align: center;
    color: var(--muted);
  }
  .pulse {
    animation: pulse 1.4s ease-in-out infinite;
    display: inline-block;
  }
  .crash {
    width: min(640px, 90vw);
  }
  .crash h2 {
    margin: 0 0 12px;
    font-weight: 650;
  }
  .crash pre {
    max-height: 50vh;
    overflow: auto;
    background: var(--code-bg);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 12px;
    font: var(--fs-xs)/1.5 var(--mono);
    white-space: pre-wrap;
  }
  .row {
    display: flex;
    gap: 8px;
    margin-top: 16px;
  }
</style>
