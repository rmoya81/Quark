<script>
  import { app, pickWorkspace, openWorkspace, forgetWorkspace, baseName } from "../lib/store.svelte.js";
  import Logo from "./Logo.svelte";
  import Icon from "./Icon.svelte";
  import { t } from "../lib/i18n.svelte.js";

  const isMac = navigator.userAgent.includes("Mac");
  const modKey = isMac ? "⌘" : "Ctrl";
</script>

<div class="welcome" data-tauri-drag-region>
  <div class="card">
    <div class="brand">
      <Logo size={56} />
      <h1>Quark</h1>
      <p>{t("welcome.tagline")}</p>
    </div>

    <button class="btn primary lg open" onclick={pickWorkspace}>
      <Icon name="folder" size={18} /> {t("store.openFolder")}
      <span class="shortcut">{modKey} O</span>
    </button>

    {#if app.recent.length}
      <div class="recent">
        <h2>{t("welcome.recent")}</h2>
        <ul>
          {#each app.recent as path (path)}
            <li>
              <button class="item" onclick={() => openWorkspace(path)} title={path}>
                <span class="glyph"><Icon name="folder" size={16} /></span>
                <span class="text">
                  <span class="name">{baseName(path)}</span>
                  <span class="path">{path}</span>
                </span>
              </button>
              <button class="icon-btn forget" title={t("welcome.forget")} onclick={() => forgetWorkspace(path)}>
                <Icon name="x" size={14} />
              </button>
            </li>
          {/each}
        </ul>
      </div>
    {/if}
  </div>
</div>

<style>
  .welcome {
    height: 100%;
    display: grid;
    place-items: center;
    background: var(--bg);
  }
  .card {
    width: min(460px, 90vw);
    animation: fade-up 0.4s var(--ease);
  }
  .brand {
    text-align: center;
    margin-bottom: 28px;
  }
  .brand h1 {
    margin: 12px 0 4px;
    font-size: var(--fs-3xl);
    font-weight: var(--fw-strong);
    letter-spacing: -0.02em;
  }
  .brand p {
    margin: 0;
    color: var(--muted);
  }
  .open {
    width: 100%;
    position: relative;
  }
  :global([data-touch]) .shortcut {
    display: none;
  }
  .shortcut {
    position: absolute;
    right: 16px;
    font-size: var(--fs-xs);
    opacity: 0.7;
  }
  .recent {
    margin-top: 28px;
  }
  /* Same grouped list as Settings: a quiet title over one card with dividers. */
  .recent h2 {
    font-size: var(--fs-sm);
    color: var(--muted);
    margin: 0 14px 6px;
    font-weight: var(--fw-medium);
  }
  ul {
    list-style: none;
    padding: 0;
    margin: 0;
    background: var(--bg-elev);
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    overflow: hidden;
  }
  li {
    position: relative;
  }
  li + li {
    border-top: 1px solid var(--border);
  }
  .item {
    width: 100%;
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 10px 40px 10px 10px;
    border: 0;
    background: transparent;
    border-radius: 0;
    text-align: left;
  }
  .item:hover {
    background: var(--surface);
  }
  .glyph {
    color: var(--accent-fg);
    display: grid;
    place-items: center;
    width: 32px;
    height: 32px;
    border-radius: var(--r-sm);
    background: var(--accent-soft);
  }
  .text {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  .name {
    font-weight: var(--fw-medium);
  }
  .path {
    font-size: var(--fs-xs);
    color: var(--muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .forget {
    position: absolute;
    right: 6px;
    top: 50%;
    transform: translateY(-50%);
    opacity: 0;
  }
  li:hover .forget {
    opacity: 1;
  }
</style>
