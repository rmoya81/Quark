<script>
  // The files a task wrote or edited, under its answer, each with a Download button: the file
  // itself, from the computer's folder, to this browser or phone (GET /api/file in quark/webui.py).
  import Icon from "./Icon.svelte";
  import { core } from "../lib/core.js";
  import { android, downloadOnPhone } from "../lib/android.js";
  import { toast } from "../lib/store.svelte.js";
  import { t } from "../lib/i18n.svelte.js";

  let { paths } = $props();
  let busy = $state("");

  const name = (path) => path.split(/[\\/]/).filter(Boolean).at(-1) || path;
  const folder = (path) => {
    const parts = path.split(/[\\/]/).filter(Boolean);
    return parts.length > 1 ? parts.slice(0, -1).join("/") : "";
  };

  async function download(path) {
    const url = core.fileUrl(path);
    if (!url || busy) return;
    busy = path;
    try {
      // Asked first, so a file that's gone or not allowed says why here, instead of the
      // browser saving an error as the file.
      const res = await fetch(`${url}&check=1`, { credentials: "same-origin" });
      if (!res.ok) return toast((await res.text()) || `HTTP ${res.status}`, "error");
      const { name: real } = await res.json();
      if (android) {
        // The app's WebView saves nothing by itself: the app fetches it with this phone's key
        // and puts it in Downloads.
        if (!(await downloadOnPhone(new URL(url, location.href).href, real))) toast(t("files.updateApp"), "error");
        return;
      }
      const a = document.createElement("a");
      a.href = url;
      a.download = real;
      a.rel = "noopener";
      document.body.append(a);
      a.click();
      a.remove();
    } catch (err) {
      toast(err.message || String(err), "error");
    } finally {
      busy = "";
    }
  }
</script>

<div class="files" role="list" aria-label={t("files.title")}>
  {#each paths as path (path)}
    <div class="file" role="listitem">
      <span class="ficon"><Icon name="file" size={16} /></span>
      <span class="text">
        <span class="fname" title={path}>{name(path)}</span>
        {#if folder(path)}<span class="fdir" title={path}>{folder(path)}</span>{/if}
      </span>
      <button class="btn get" onclick={() => download(path)} disabled={busy === path}
        aria-label={t("files.downloadNamed", { name: name(path) })} title={t("files.downloadNamed", { name: name(path) })}>
        {#if busy === path}<span class="spinner"></span>{:else}<Icon name="download" size={15} />{/if}
        <span class="label">{t("files.download")}</span>
      </button>
    </div>
  {/each}
</div>

<style>
  .files {
    display: grid;
    gap: 6px;
  }
  .file {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 8px 8px 8px 12px;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--surface);
    min-width: 0;
  }
  .ficon {
    display: grid;
    place-items: center;
    color: var(--muted);
    flex: none;
  }
  .text {
    display: grid;
    min-width: 0;
    flex: 1;
  }
  .fname {
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .fdir {
    font-size: var(--fs-xs);
    color: var(--muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .get {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    flex: none;
    min-height: 36px;
  }
  .spinner {
    width: 14px;
    height: 14px;
    border-radius: 50%;
    border: 2px solid var(--accent-soft);
    border-top-color: var(--accent);
    animation: spin 0.8s linear infinite;
  }
</style>
