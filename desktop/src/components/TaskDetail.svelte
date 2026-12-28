<script>
  // A background task that isn't working (done, failed, stopped): what it did, its changes, and
  // what to do with them. One that is working opens as its conversation instead (openTask).
  import { onMount } from "svelte";
  import { tasks, runTaskAction, focusComposer } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";
  import { t, localizeMomentum } from "../lib/i18n.svelte.js";

  let box;
  let follow = $state("");
  const task = $derived(tasks.detail);

  function close() {
    tasks.detail = null;
    focusComposer();
  }

  function onKeydown(e) {
    if (e.key === "Escape") {
      e.preventDefault();
      close();
    }
  }

  // The diff by file, each line coloured by what it does.
  const lines = $derived((tasks.diff?.diff || "").split("\n"));
  const kind = (line) =>
    line.startsWith("diff --git") ? "file" : line.startsWith("@@") ? "hunk"
    : line.startsWith("+") && !line.startsWith("+++") ? "add"
    : line.startsWith("-") && !line.startsWith("---") ? "del" : "";

  onMount(() => box?.focus());
</script>

<svelte:window onkeydown={onKeydown} />

{#if task}
<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="overlay" onclick={close}>
  <div class="card" bind:this={box} onclick={(e) => e.stopPropagation()} role="dialog" aria-modal="true" tabindex="-1" aria-label={t("tasks.title")}>
    <div class="head">
      <Icon name="branch" size={16} />
      <b class="name">{task.name}</b>
      <span class="status s-{task.status}">{t(`tasks.status.${task.status}`)}</span>
      <button class="icon-btn" title={t("common.close")} aria-label={t("common.close")} onclick={close}><Icon name="x" /></button>
    </div>
    <p class="asked">{task.prompt}</p>
    <p class="meta">{t("tasks.branch", { branch: task.branch })}{#if task.copied} · {t("tasks.copied", { n: task.copied })}{/if}</p>
    {#if task.summary}<pre class="summary">{localizeMomentum(task.summary)}</pre>{/if}
    {#if task.error}<p class="error"><Icon name="alert" size={14} /> {task.error}</p>{/if}
    {#each task.refused as question}<p class="refused">{t("tasks.refused", { what: question })}</p>{/each}

    {#if task.status === "done"}
      {#if task.files.length}
        <p class="files">{t("tasks.files", { n: task.files.length })}</p>
        <div class="diff" aria-label={t("tasks.changes")}>
          {#if tasks.diff === null}
            <p class="muted">…</p>
          {:else if tasks.diff.error}
            <p class="error">{tasks.diff.error}</p>
          {:else}
            {#each lines as line, i (i)}<div class="dl {kind(line)}">{line || " "}</div>{/each}
            {#if tasks.diff.cut}<p class="muted">{t("tasks.diffCut")}</p>{/if}
          {/if}
        </div>
      {:else}
        <p class="muted">{t("tasks.noChanges")}</p>
      {/if}
      {#if task.files.length && tasks.target}
        <p class="muted">{t("tasks.mergeTarget", { folder: tasks.target.folder, branch: tasks.target.branch || t("tasks.noBranch") })}</p>
      {/if}
      <div class="actions">
        {#if task.files.length}
          <button class="btn primary" disabled={tasks.busy} onclick={() => runTaskAction(task.name, "merge")}><Icon name="check" size={15} /> {t("tasks.merge")}</button>
        {/if}
        <button class="btn danger" disabled={tasks.busy} onclick={() => runTaskAction(task.name, "discard")}><Icon name="trash" size={15} /> {t("tasks.discard")}</button>
      </div>
      {#if task.push && task.files.length}<p class="muted pr">{t("tasks.pr")}</p><pre class="cmd">{task.push}</pre>{/if}
    {:else if task.status === "running" || task.status === "queued"}
      <p class="muted">{task.status === "queued" ? t("tasks.queuedHint") : t("tasks.startingHint")}</p>
      <div class="actions">
        <button class="btn danger" disabled={tasks.busy} onclick={() => runTaskAction(task.name, "stop")}><Icon name="stop" size={15} /> {t("tasks.stop")}</button>
      </div>
    {:else if task.status !== "merged"}
      <textarea bind:value={follow} rows="2" placeholder={t("tasks.followPlaceholder")}></textarea>
      <div class="actions">
        <button class="btn primary" disabled={tasks.busy} onclick={() => { runTaskAction(task.name, "resume", follow); follow = ""; close(); }}><Icon name="momentum" size={15} /> {t("tasks.resume")}</button>
        <button class="btn danger" disabled={tasks.busy} onclick={() => runTaskAction(task.name, "discard")}><Icon name="trash" size={15} /> {t("tasks.discard")}</button>
      </div>
    {/if}
  </div>
</div>
{/if}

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
    width: min(760px, 100%);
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
    gap: 8px;
  }
  .head .name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .status {
    font-size: var(--fs-xs);
    padding: 2px 8px;
    border-radius: 999px;
    background: var(--surface-2);
  }
  .s-done { color: var(--ok); }
  .s-failed, .s-interrupted { color: var(--danger); }
  .asked {
    margin: 10px 0 4px;
    white-space: pre-wrap;
    max-height: 7.5em;
    overflow: auto;
  }
  .meta, .muted, .files, .refused {
    color: var(--muted);
    font-size: var(--fs-sm);
    margin: 4px 0;
  }
  .summary, .cmd {
    white-space: pre-wrap;
    font-size: var(--fs-sm);
    background: var(--code-bg);
    padding: 8px 10px;
    border-radius: var(--radius);
    margin: 8px 0;
  }
  .error {
    color: var(--danger);
    font-size: var(--fs-sm);
  }
  .diff {
    font-family: var(--mono);
    font-size: var(--fs-xs);
    max-height: 40vh;
    overflow: auto;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 6px 0;
  }
  .dl {
    white-space: pre;
    padding: 0 10px;
  }
  .dl.file { font-weight: 600; margin-top: 6px; }
  .dl.hunk { color: var(--muted); }
  .dl.add { background: rgba(46, 160, 67, 0.15); }
  .dl.del { background: rgba(248, 81, 73, 0.15); }
  textarea {
    width: 100%;
    box-sizing: border-box;
    margin-top: 10px;
    font: inherit;
    padding: 8px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--bg);
    color: inherit;
    resize: vertical;
  }
  .actions {
    display: flex;
    gap: 8px;
    margin-top: 12px;
  }
  .actions .btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .pr { margin-top: 12px; }
</style>
