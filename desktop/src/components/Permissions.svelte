<script>
  import { onMount } from "svelte";
  import { listPermissions, addPermission, removePermission, trustPermissions } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";
  import { t } from "../lib/i18n.svelte.js";

  let data = $state(null);
  let error = $state(null);
  let kind = $state("allow");
  let rule = $state("");
  let everywhere = $state(false);
  let busy = $state(false);

  const EXAMPLES = ["run_shell(pytest *)", "run_shell(git push*)", "files(docs/*)", "read_file(*.env)", "mcp(github.*)"];

  async function run(work) {
    busy = true;
    error = null;
    try {
      data = await work();
    } catch (err) {
      error = err.message || String(err);
    } finally {
      busy = false;
    }
  }

  onMount(() => run(listPermissions));

  async function add(e) {
    e.preventDefault();
    const text = rule.trim();
    if (!text) return;
    await run(() => addPermission(kind, text, everywhere));
    if (!error) rule = "";
  }

  const rows = (found) => [
    ...(found?.allow || []).map((r) => ({ kind: "allow", rule: r })),
    ...(found?.deny || []).map((r) => ({ kind: "deny", rule: r })),
  ];
  const mine = $derived(rows(data?.user));
  const everywhereRows = $derived(rows(data?.everywhere));
  const theirs = $derived(rows(data?.project));
  const waiting = $derived(Boolean(data && !data.project_trusted && data.project?.allow?.length));
</script>

<div class="panel">
  <header>
    <h2>{t("perm.title")}</h2>
    <p>
      {t("perm.intro1")} <code>{t("perm.toolPattern")}</code>{t("perm.intro2")} <code>*</code> {t("perm.intro3")}
    </p>
  </header>

  {#if !data && !error}
    <p class="hint">{t("common.loading")}</p>
  {:else}
    <form class="add" onsubmit={add}>
      <div class="kind" role="radiogroup" aria-label={t("perm.kind")}>
        <label class:active={kind === "allow"}><input type="radio" name="kind" value="allow" bind:group={kind} /> {t("approval.allow")}</label>
        <label class:active={kind === "deny"}><input type="radio" name="kind" value="deny" bind:group={kind} /> {t("approval.deny")}</label>
      </div>
      <input class="rule" bind:value={rule} placeholder="run_shell(pytest *)" aria-label={t("perm.rule")} spellcheck="false" autocomplete="off" />
      <button type="submit" class="btn primary" disabled={busy || !rule.trim()}><Icon name="plus" size={14} /> {t("common.add")}</button>
      <label class="everywhere"><input type="checkbox" bind:checked={everywhere} /> {t("perm.inEvery")}</label>
    </form>
    <p class="examples">
      {t("perm.forExample")}
      {#each EXAMPLES as example}<button type="button" class="chip" onclick={() => (rule = example)}>{example}</button>{/each}
    </p>
    {#if error}<div class="error selectable"><Icon name="alert" size={15} /> {error}</div>{/if}

    <section>
      <h3>{t("perm.thisProject")}{#if data?.workspace} <span class="path">{data.workspace}</span>{/if}</h3>
      {#each mine as r (r.kind + r.rule)}
        <div class="row">
          <span class="badge {r.kind}">{t(`perm.${r.kind}`)}</span><code>{r.rule}</code>
          <button type="button" class="icon-btn" title={t("common.remove")} aria-label={t("perm.removeRule", { rule: r.rule })} onclick={() => run(() => removePermission(r.rule))} disabled={busy}><Icon name="trash" size={15} /></button>
        </div>
      {:else}
        <p class="hint">{t("perm.none")}</p>
      {/each}
    </section>

    {#if everywhereRows.length}
      <section>
        <h3>{t("perm.everyProject")}</h3>
        {#each everywhereRows as r (r.kind + r.rule)}
          <div class="row">
            <span class="badge {r.kind}">{t(`perm.${r.kind}`)}</span><code>{r.rule}</code>
            <button type="button" class="icon-btn" title={t("common.remove")} aria-label={t("perm.removeRule", { rule: r.rule })} onclick={() => run(() => removePermission(r.rule))} disabled={busy}><Icon name="trash" size={15} /></button>
          </div>
        {/each}
      </section>
    {/if}

    {#if data?.project_file}
      <section>
        <h3>{t("perm.fromFile")} <span class="path">.quark/permissions.json</span></h3>
        {#if waiting}
          <div class="warning">
            <Icon name="shield" size={15} />
            <span>
              {t("perm.warning")}
            </span>
          </div>
        {/if}
        {#each theirs as r (r.kind + r.rule)}
          <div class="row" class:off={r.kind === "allow" && !data.project_trusted}>
            <span class="badge {r.kind}">{t(`perm.${r.kind}`)}</span><code>{r.rule}</code>
            {#if r.kind === "allow" && !data.project_trusted}<span class="state">{t("perm.notCounting")}</span>{/if}
          </div>
        {/each}
        {#if data.project?.allow?.length}
          <div class="trust">
            {#if data.project_trusted}
              <span class="ok"><Icon name="check" size={14} /> {t("perm.accepted")}</span>
              <button type="button" class="btn small" onclick={() => run(() => trustPermissions(false))} disabled={busy}>{t("perm.stopAccepting")}</button>
            {:else}
              <button type="button" class="btn small primary" onclick={() => run(() => trustPermissions(true))} disabled={busy}>{t("perm.accept")}</button>
            {/if}
          </div>
        {/if}
      </section>
    {/if}
  {/if}
</div>

<style>
  .panel {
    width: min(680px, 100%);
    background: var(--bg-elev);
    border: 1px solid var(--border);
    border-radius: var(--r-xl);
    box-shadow: var(--shadow);
    padding: 24px 28px;
  }
  h2 {
    margin: 0;
    font-size: var(--fs-lg);
    font-weight: var(--fw-strong);
  }
  header p,
  .hint {
    margin: 4px 0 0;
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  h3 {
    font-size: var(--fs-md);
    font-weight: var(--fw-strong);
    margin: 18px 0 6px;
  }
  /* The folder goes under the title, as help, so a long path never breaks the title. */
  .path {
    display: block;
    margin-top: 2px;
    font-size: var(--fs-sm);
    font-weight: var(--fw-regular);
    color: var(--muted);
    overflow-wrap: anywhere;
  }
  .add {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    margin-top: 16px;
  }
  .kind {
    display: inline-flex;
    border: 1px solid var(--border);
    border-radius: var(--r-sm);
    overflow: hidden;
  }
  .kind label {
    padding: 6px 10px;
    font-size: var(--fs-sm);
    cursor: pointer;
  }
  .kind label.active {
    background: var(--accent-soft);
  }
  .kind input {
    position: absolute;
    opacity: 0;
    pointer-events: none;
  }
  .kind label:has(input:focus-visible) {
    outline: 2px solid var(--accent);
    outline-offset: -2px;
  }
  .rule {
    flex: 1 1 220px;
    min-width: 0;
    font-family: var(--mono);
    font-size: var(--fs-sm);
    padding: 8px 10px;
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
  }
  .everywhere {
    font-size: var(--fs-sm);
    color: var(--text-2);
    display: inline-flex;
    gap: 6px;
    align-items: center;
  }
  .examples {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
    font-size: var(--fs-xs);
    color: var(--muted);
    margin: 10px 0 0;
  }
  .chip {
    height: 24px;
    padding: 0 8px;
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: var(--surface);
    font-family: var(--mono);
    font-size: var(--fs-xs);
  }
  .row {
    display: flex;
    gap: 10px;
    align-items: center;
    padding: 6px 0;
    border-bottom: 1px solid var(--border);
    font-size: var(--fs-sm);
  }
  .row code {
    flex: 1;
    overflow-wrap: anywhere;
  }
  .row.off code {
    color: var(--muted);
    text-decoration: line-through;
  }
  .badge {
    font-size: var(--fs-xs);
    font-weight: var(--fw-strong);
    text-transform: uppercase;
    padding: 2px 6px;
    border-radius: var(--r-xs);
    min-width: 44px;
    text-align: center;
  }
  .badge.allow {
    background: color-mix(in srgb, var(--ok) 18%, transparent);
    color: var(--text);
  }
  .badge.deny {
    background: color-mix(in srgb, var(--danger) 18%, transparent);
    color: var(--text);
  }
  .state {
    font-size: var(--fs-xs);
    color: var(--muted);
  }
  .warning {
    display: flex;
    gap: 8px;
    padding: 10px 12px;
    border-radius: var(--radius);
    border: 1px solid color-mix(in srgb, var(--warn) 50%, var(--border));
    background: color-mix(in srgb, var(--warn) 8%, var(--surface));
    font-size: var(--fs-sm);
    margin-bottom: 8px;
  }
  .trust {
    display: flex;
    gap: 10px;
    align-items: center;
    justify-content: flex-end;
    margin-top: 10px;
  }
  .ok {
    display: inline-flex;
    gap: 4px;
    align-items: center;
    font-size: var(--fs-sm);
    color: var(--text-2);
  }
  .error {
    margin-top: 10px;
    display: flex;
    gap: 6px;
    align-items: center;
    color: var(--danger);
    font-size: var(--fs-sm);
  }
  .icon-btn {
    border: none;
    background: none;
    color: var(--muted);
    padding: 4px;
    border-radius: var(--r-xs);
  }
  .icon-btn:hover {
    color: var(--danger);
  }
</style>
