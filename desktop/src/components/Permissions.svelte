<script>
  import { onMount } from "svelte";
  import { listPermissions, addPermission, removePermission, trustPermissions } from "../lib/store.svelte.js";
  import Icon from "./Icon.svelte";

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
    <h1>Permission rules</h1>
    <p>
      Let the agent do some things in this project without asking, and refuse others outright (even in auto mode).
      A rule is <code>TOOL(PATTERN)</code>, where <code>*</code> matches anything. Deny wins over allow.
    </p>
  </header>

  {#if !data && !error}
    <p class="hint">Loading…</p>
  {:else}
    <form class="add" onsubmit={add}>
      <div class="kind" role="radiogroup" aria-label="Kind of rule">
        <label class:active={kind === "allow"}><input type="radio" name="kind" value="allow" bind:group={kind} /> Allow</label>
        <label class:active={kind === "deny"}><input type="radio" name="kind" value="deny" bind:group={kind} /> Deny</label>
      </div>
      <input class="rule" bind:value={rule} placeholder="run_shell(pytest *)" aria-label="Rule" spellcheck="false" autocomplete="off" />
      <button type="submit" class="btn primary" disabled={busy || !rule.trim()}><Icon name="plus" size={14} /> Add</button>
      <label class="everywhere"><input type="checkbox" bind:checked={everywhere} /> In every project</label>
    </form>
    <p class="examples">
      For example:
      {#each EXAMPLES as example}<button type="button" class="chip" onclick={() => (rule = example)}>{example}</button>{/each}
    </p>
    {#if error}<div class="error selectable"><Icon name="alert" size={15} /> {error}</div>{/if}

    <section>
      <h2>This project{#if data?.workspace} <span class="path">{data.workspace}</span>{/if}</h2>
      {#each mine as r (r.kind + r.rule)}
        <div class="row">
          <span class="badge {r.kind}">{r.kind}</span><code>{r.rule}</code>
          <button type="button" class="icon-btn" title="Remove" aria-label="Remove {r.rule}" onclick={() => run(() => removePermission(r.rule))} disabled={busy}><Icon name="trash" size={15} /></button>
        </div>
      {:else}
        <p class="hint">None yet. “Always in this project…” on a permission request adds one too.</p>
      {/each}
    </section>

    {#if everywhereRows.length}
      <section>
        <h2>Every project</h2>
        {#each everywhereRows as r (r.kind + r.rule)}
          <div class="row">
            <span class="badge {r.kind}">{r.kind}</span><code>{r.rule}</code>
            <button type="button" class="icon-btn" title="Remove" aria-label="Remove {r.rule}" onclick={() => run(() => removePermission(r.rule))} disabled={busy}><Icon name="trash" size={15} /></button>
          </div>
        {/each}
      </section>
    {/if}

    {#if data?.project_file}
      <section>
        <h2>From the project's own file <span class="path">.quark/permissions.json</span></h2>
        {#if waiting}
          <div class="warning">
            <Icon name="shield" size={15} />
            <span>
              This file came with the project. Its deny rules count; its <b>allow</b> rules don't until you accept them,
              so a repository you clone can't give itself permissions. If the file changes, you'll be asked again.
            </span>
          </div>
        {/if}
        {#each theirs as r (r.kind + r.rule)}
          <div class="row" class:off={r.kind === "allow" && !data.project_trusted}>
            <span class="badge {r.kind}">{r.kind}</span><code>{r.rule}</code>
            {#if r.kind === "allow" && !data.project_trusted}<span class="state">not counting</span>{/if}
          </div>
        {/each}
        {#if data.project?.allow?.length}
          <div class="trust">
            {#if data.project_trusted}
              <span class="ok"><Icon name="check" size={14} /> Accepted</span>
              <button type="button" class="btn small" onclick={() => run(() => trustPermissions(false))} disabled={busy}>Stop accepting</button>
            {:else}
              <button type="button" class="btn small primary" onclick={() => run(() => trustPermissions(true))} disabled={busy}>Accept its allow rules</button>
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
    border-radius: 18px;
    box-shadow: var(--shadow);
    padding: 24px 28px;
  }
  h1 {
    margin: 0;
    font-size: 18px;
    font-weight: 680;
  }
  header p,
  .hint {
    margin: 4px 0 0;
    color: var(--muted);
    font-size: 13px;
  }
  h2 {
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--faint);
    font-weight: 600;
    margin: 18px 0 8px;
  }
  .path {
    text-transform: none;
    letter-spacing: 0;
    font-family: var(--mono);
    font-weight: 400;
    overflow-wrap: anywhere;
    margin-left: 6px;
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
    border-radius: 8px;
    overflow: hidden;
  }
  .kind label {
    padding: 6px 10px;
    font-size: 13px;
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
    font-size: 13px;
    padding: 7px 10px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
  }
  .everywhere {
    font-size: 13px;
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
    font-size: 12px;
    color: var(--muted);
    margin: 10px 0 0;
  }
  .chip {
    height: 24px;
    padding: 0 8px;
    border-radius: 7px;
    border: 1px solid var(--border);
    background: var(--surface);
    font-family: var(--mono);
    font-size: 12px;
  }
  .row {
    display: flex;
    gap: 10px;
    align-items: center;
    padding: 6px 0;
    border-bottom: 1px solid var(--border);
    font-size: 13px;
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
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    padding: 2px 6px;
    border-radius: 6px;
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
    font-size: 12px;
    color: var(--muted);
  }
  .warning {
    display: flex;
    gap: 8px;
    padding: 10px 12px;
    border-radius: 10px;
    border: 1px solid color-mix(in srgb, var(--warn) 50%, var(--border));
    background: color-mix(in srgb, var(--warn) 8%, var(--surface));
    font-size: 13px;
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
    font-size: 13px;
    color: var(--text-2);
  }
  .error {
    margin-top: 10px;
    display: flex;
    gap: 6px;
    align-items: center;
    color: var(--danger);
    font-size: 13px;
  }
  .icon-btn {
    border: none;
    background: none;
    color: var(--muted);
    padding: 4px;
    border-radius: 6px;
  }
  .icon-btn:hover {
    color: var(--danger);
  }
</style>
