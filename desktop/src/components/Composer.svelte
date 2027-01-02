<script>
  import { onMount, tick } from "svelte";
  import { app, send, cancel, setMode, toggleMode, cycleEffort, mentions, BUILTIN_COMMANDS, toast, isMomentum, modeName, modeList, modeHint, modeIcon, modelName, tasks, startTask, openProfiles } from "../lib/store.svelte.js";
  import { isTauri, webBoot } from "../lib/core.js";
  import Icon from "./Icon.svelte";
  import Mic from "./Mic.svelte";
  import Talk from "./Talk.svelte";
  import { android, onShared, tellAndroid } from "../lib/android.js";
  import { t } from "../lib/i18n.svelte.js";

  const MAX_IMAGES = 4;
  const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
  const IMAGE_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
  // Other attachments: the core extracts their text (PDF) or reads them as text (quark/documents.py).
  const MAX_FILES = 8;
  const MAX_FILE_BYTES = 20 * 1024 * 1024;
  const TEXT_EXTENSIONS = [
    "txt", "md", "markdown", "rst", "csv", "tsv", "json", "jsonl", "yaml", "yml", "toml", "ini", "cfg", "conf",
    "xml", "html", "htm", "css", "log", "sql", "sh", "bash", "ps1", "bat", "py", "js", "mjs", "cjs", "ts", "tsx",
    "jsx", "svelte", "vue", "java", "kt", "c", "h", "cpp", "hpp", "cs", "go", "rs", "rb", "php", "swift", "scala",
    "r", "lua", "pl", "tex", "diff", "patch",
  ];
  const ACCEPT = [...IMAGE_TYPES, ".pdf", "application/pdf", "text/*", ...TEXT_EXTENSIONS.map((e) => `.${e}`)].join(",");
  const effortLabel = (level) => (level ? t(`effort.${level}`) : t("effort.auto"));

  function isDocument(file) {
    const ext = (file.name || "").toLowerCase().split(".").pop();
    return file.type === "application/pdf" || ext === "pdf" || file.type.startsWith("text/") || TEXT_EXTENSIONS.includes(ext);
  }

  let textarea;
  let menu = $state(null); // { kind: "mention"|"command", items, index, start }
  let history = [];
  let historyPos = -1;
  let dragging = $state(false);
  let sending = $state(false);

  $effect(() => {
    void app.composerFocus;
    tick().then(() => {
      // On a phone, focusing an empty box would only raise the keyboard over the conversation.
      if (!app.touch || app.composer.text) textarea?.focus();
      autosize();
    });
  });

  $effect(() => {
    void app.composer.text;
    void app.narrow, app.busy; // the buttons of the line change with these
    tick().then(autosize);
  });

  function autosize() {
    if (!textarea) return;
    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(textarea.scrollHeight, 280)}px`;
    // A scroll bar only once the text is taller than the box can grow (not for a wrapped hint).
    textarea.style.overflowY = textarea.scrollHeight > 280 ? "auto" : "hidden";
    alignButtons();
  }

  // On a phone the buttons share the box's line with the text: their middle goes on the middle
  // of its last line, whatever size the phone's font setting gives the text (Android scales the
  // text of the app, not the buttons).
  function alignButtons() {
    const row = textarea?.parentElement?.querySelector(":scope > .row");
    if (!row) return;
    const style = getComputedStyle(textarea);
    const middle = parseFloat(style.paddingBottom) + parseFloat(style.lineHeight) / 2;
    for (const button of row.querySelectorAll(":scope > .icon-btn, :scope > .send")) {
      const lift = app.narrow && middle ? Math.max(0, middle - button.offsetHeight / 2) : 0;
      button.style.marginBottom = lift ? `${lift}px` : "";
    }
  }

  // On a phone the hint fits one line (the mode is on the chip above the box).
  let placeholder = $derived(
    app.narrow && app.busy
      ? t("composer.busyShort") // the stop button takes the room of the longer hint
      : app.status.mode === "plan"
      ? app.narrow ? t("composer.planShort") : t("composer.planLong")
      : isMomentum(app.status.mode) && tasks.background
        ? t("tasks.placeholder")
      : isMomentum(app.status.mode)
        ? app.narrow
          ? t("composer.momentumShort")
          : t("composer.momentumLong", { name: modeName(app.status.mode) })
        : app.narrow ? t("composer.buildShort") : t("composer.buildLong"),
  );

  async function submit() {
    if (sending) return;
    const text = app.composer.text;
    const images = app.composer.images;
    const files = app.composer.files;
    if (!text.trim() && !images.length && !files.length) return;
    sending = true;
    // Emptied now, not when the core answers: whatever is typed meanwhile is the next message.
    app.composer.text = "";
    app.composer.images = [];
    app.composer.files = [];
    menu = null;
    // "In the background" (Momentum, `quark web`): a task on its own branch, not this conversation.
    const background = tasks.background && isMomentum(app.status.mode) && !images.length && !files.length;
    const ok = background ? await startTask(text) : await send(text, images, files);
    sending = false;
    if (ok) {
      if (text.trim()) history = [text, ...history.filter((h) => h !== text)].slice(0, 100);
      historyPos = -1;
    } else {
      // Not sent: give it back, ahead of anything typed since.
      const typed = app.composer.text;
      app.composer.text = typed ? `${text}\n${typed}` : text;
      app.composer.images = [...images, ...app.composer.images];
      app.composer.files = [...files, ...app.composer.files];
    }
  }

  // ------------------------------------------------------------------ @mentions and /commands

  let mentionTimer;
  async function updateMenu() {
    const value = app.composer.text;
    const caret = textarea.selectionStart;
    const before = value.slice(0, caret);

    const cmd = /^\/([\w-]*)$/.exec(before);
    if (cmd) {
      const q = cmd[1].toLowerCase();
      const custom = (app.info?.commands || []).map((c) => ({ name: c.name, description: c.description || t("composer.customCommand") }));
      const items = [...BUILTIN_COMMANDS, ...custom].filter((c) => c.name.toLowerCase().startsWith(q)).slice(0, 12);
      menu = items.length ? { kind: "command", items, index: 0, start: 0 } : null;
      return;
    }

    const at = /(^|\s)@([^\s@]*)$/.exec(before);
    if (at) {
      const fragment = at[2];
      const start = caret - fragment.length - 1;
      clearTimeout(mentionTimer);
      mentionTimer = setTimeout(async () => {
        const matches = fragment ? await mentions(fragment, !menu) : [];
        if (app.composer.text.slice(0, textarea.selectionStart).endsWith(`@${fragment}`)) {
          menu = matches.length
            ? { kind: "mention", items: matches.map((m) => ({ name: m })), index: 0, start }
            : fragment ? null : { kind: "mention", items: [], index: 0, start, hint: true };
        }
      }, 70);
      return;
    }
    menu = null;
  }

  function accept(item) {
    if (!menu) return;
    const value = app.composer.text;
    const caret = textarea.selectionStart;
    let insert, start = menu.start;
    if (menu.kind === "command") {
      insert = `/${item.name} `;
      start = 0;
    } else {
      insert = `@${item.name} `;
    }
    app.composer.text = value.slice(0, start) + insert + value.slice(caret);
    menu = null;
    tick().then(() => {
      const pos = start + insert.length;
      textarea.setSelectionRange(pos, pos);
      textarea.focus();
    });
  }

  function onKeydown(e) {
    if (menu && menu.items.length) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const n = menu.items.length;
        menu.index = (menu.index + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        accept(menu.items[menu.index]);
        return;
      }
    }
    if (menu && e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      menu = null;
      return;
    }
    if (e.key === "Tab" && e.shiftKey) {
      e.preventDefault();
      toggleMode();
      return;
    }
    // A touch keyboard has no Shift+Enter: Enter starts a new line and the button sends.
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !app.touch) {
      e.preventDefault();
      submit();
      return;
    }
    // Shell-style history when the box is empty or you're already browsing it.
    if ((e.key === "ArrowUp" || e.key === "ArrowDown") && history.length && (!app.composer.text || historyPos >= 0)) {
      if (e.key === "ArrowUp" && textarea.selectionStart !== 0 && app.composer.text) return;
      e.preventDefault();
      historyPos = Math.max(-1, Math.min(history.length - 1, historyPos + (e.key === "ArrowUp" ? 1 : -1)));
      app.composer.text = historyPos >= 0 ? history[historyPos] : "";
    }
  }

  // ------------------------------------------------------------------ images

  async function addFiles(files) {
    for (let file of files) {
      if (!IMAGE_TYPES.includes(file.type)) {
        if (isDocument(file)) await addDocument(file);
        else toast(t("composer.badFile", { name: file.name || t("composer.thatFile") }), "error");
        continue;
      }
      if (app.composer.images.length >= MAX_IMAGES) {
        toast(t("composer.maxImages", { n: MAX_IMAGES }), "error");
        break;
      }
      const original = file;
      file = await shrinkImage(file);
      if (file.size > MAX_IMAGE_BYTES) {
        toast(t("composer.imageTooBig", { name: original.name || t("composer.theImage") }), "error");
        continue;
      }
      const data = await new Promise((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.readAsDataURL(file);
      });
      app.composer.images.push({
        name: file.name || `pasted.${file.type.split("/")[1]}`,
        media_type: file.type,
        data: data.split(",")[1],
        preview: data,
      });
    }
  }

  // A phone's photo (4,000 px and 5-20 MB) is far more than a model looks at (they scale images
  // down to about 1,500-2,000 px): it's made smaller here, before it travels, so it's never refused
  // for its size and goes in a fraction of the time. Animated GIFs stay as they are.
  const MAX_SIDE = 2048;
  const SHRINK_OVER = 1.5 * 1024 * 1024;

  async function shrinkImage(file) {
    if (file.type === "image/gif" || typeof createImageBitmap === "undefined") return file;
    let bitmap;
    try {
      bitmap = await createImageBitmap(file); // turned as the photo's EXIF says
    } catch {
      return file;
    }
    const scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
    if (scale === 1 && file.size <= SHRINK_OVER) {
      bitmap.close();
      return file;
    }
    const width = Math.max(1, Math.round(bitmap.width * scale));
    const height = Math.max(1, Math.round(bitmap.height * scale));
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    canvas.getContext("2d").drawImage(bitmap, 0, 0, width, height);
    bitmap.close();
    const encode = (type, quality) => new Promise((resolve) => canvas.toBlob(resolve, type, quality));
    // A screenshot stays sharp as PNG when that's small enough; a photo goes as JPEG.
    let blob = file.type === "image/png" ? await encode("image/png") : null;
    if (!blob || blob.size > SHRINK_OVER) blob = await encode("image/jpeg", 0.85);
    if (!blob || blob.size >= file.size) return file;
    const base = (file.name || "pasted").replace(/\.[^.]+$/, "");
    return new File([blob], `${base}${blob.type === "image/png" ? ".png" : ".jpg"}`, { type: blob.type });
  }

  async function addDocument(file) {
    if (file.size > MAX_FILE_BYTES) return toast(t("composer.fileTooBig", { name: file.name }), "error");
    if (app.composer.files.length >= MAX_FILES) return toast(t("composer.maxFiles", { n: MAX_FILES }), "error");
    const data = await new Promise((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.readAsDataURL(file);
    });
    app.composer.files.push({ name: file.name, media_type: file.type, data: data.split(",")[1], size: file.size });
  }

  function onPaste(e) {
    const files = [...(e.clipboardData?.files || [])].filter((f) => f.type.startsWith("image/"));
    if (files.length) {
      e.preventDefault();
      addFiles(files);
    }
  }

  function insertText(text) {
    const value = app.composer.text;
    const caret = textarea?.selectionStart ?? value.length;
    const pad = caret > 0 && !/\s$/.test(value.slice(0, caret)) ? " " : "";
    app.composer.text = value.slice(0, caret) + pad + text + " " + value.slice(caret);
    app.composerFocus++;
  }

  // Files dropped from the OS: paths inside the project become @mentions; images outside
  // it are attached by path (Quark reads image paths it's given).
  function insertPaths(paths) {
    const ws = (app.workspace || "").replace(/[\\/]+$/, "");
    for (const path of paths) {
      const rel = ws && path.startsWith(ws) ? path.slice(ws.length + 1).replace(/\\/g, "/") : null;
      if (rel) insertText(`@${rel}`);
      else if (/\.(png|jpe?g|gif|webp)$/i.test(path)) insertText(/\s/.test(path) ? `"${path}"` : path);
      else toast(t("composer.outside", { path }), "error");
    }
  }

  // Text, photos or files shared into Quark from another app of the phone (Quark for Android).
  onMount(() => {
    if (!android) return;
    const off = onShared(async (text, files) => {
      app.tab = null; // on the phone's first screen: show the box it went into
      if (text) app.composer.text = app.composer.text ? `${app.composer.text}\n${text}` : text;
      if (files.length) await addFiles(files);
      app.composerFocus++;
    });
    tellAndroid("ready");
    return off;
  });

  onMount(() => {
    if (!isTauri) return;
    let unlisten;
    import("@tauri-apps/api/webviewWindow").then(async ({ getCurrentWebviewWindow }) => {
      unlisten = await getCurrentWebviewWindow().onDragDropEvent((event) => {
        const t = event.payload.type;
        if (t === "enter" || t === "over") dragging = true;
        else if (t === "leave") dragging = false;
        else if (t === "drop") {
          dragging = false;
          insertPaths(event.payload.paths || []);
        }
      });
    });
    return () => unlisten?.();
  });

  function onDrop(e) {
    // Browser fallback (in the app, Tauri delivers drops as paths instead).
    e.preventDefault();
    dragging = false;
    addFiles([...(e.dataTransfer?.files || [])]);
  }

  let attach;
  let modesOpen = $state(false);
  // "Plan: read only, …" under the word Plan: without the name again.
  function bareHint(id) {
    const hint = modeHint(id).replace(`${modeName(id)}: `, "");
    return hint.charAt(0).toUpperCase() + hint.slice(1);
  }
</script>

<div class="composer-wrap">
  {#if app.narrow}
    {#if modesOpen}
      <!-- What each mode does, since "Momentum" says nothing by itself. -->
      <div class="modes-menu" role="radiogroup" aria-label={t("chat.mode")}>
        {#each modeList() as m (m.id)}
          <button role="radio" aria-checked={app.status.mode === m.id} class:on={app.status.mode === m.id}
            onclick={() => { setMode(m.id); modesOpen = false; }}>
            <Icon name={modeIcon(m.id)} size={16} />
            <span class="mtext"><b>{modeName(m.id)}</b><span>{bareHint(m.id)}</span></span>
          </button>
        {/each}
      </div>
    {/if}
  {/if}
  <!-- svelte-ignore a11y_no_static_element_interactions -->
  <div
    class="composer"
    class:plan={app.status.mode === "plan"}
    class:momentum={isMomentum(app.status.mode)}
    class:dragging
    ondragover={(e) => { e.preventDefault(); dragging = true; }}
    ondragleave={() => (dragging = false)}
    ondrop={onDrop}
  >
    {#if menu}
      <div class="menu" role="listbox">
        {#if menu.hint}
          <div class="menu-hint">{t("composer.searchFiles")}</div>
        {/if}
        {#each menu.items as item, i (item.name)}
          <button role="option" aria-selected={i === menu.index} class:sel={i === menu.index}
            onmousedown={(e) => { e.preventDefault(); accept(item); }} onmouseenter={() => (menu.index = i)}>
            {#if menu.kind === "command"}
              <span class="cmd">/{item.name}</span>
              {#if item.hint}<span class="arg">{item.hint}</span>{/if}
              <span class="desc">{item.description}</span>
            {:else}
              <Icon name="file" size={14} />
              <span class="path">{item.name}</span>
            {/if}
          </button>
        {/each}
      </div>
    {/if}

    {#if app.composer.images.length}
      <div class="images">
        {#each app.composer.images as img, i (i)}
          <div class="thumb">
            <img src={img.preview} alt={img.name} />
            <button class="rm" title={t("common.remove")} onclick={() => app.composer.images.splice(i, 1)}><Icon name="x" size={11} stroke={2.6} /></button>
          </div>
        {/each}
      </div>
    {/if}

    {#if app.composer.files.length}
      <div class="files">
        {#each app.composer.files as f, i (i)}
          <div class="file-chip" title={f.name}>
            <Icon name="file" size={14} />
            <span class="fname">{f.name}</span>
            <button class="rm-file" title={t("common.remove")} onclick={() => app.composer.files.splice(i, 1)}><Icon name="x" size={11} stroke={2.6} /></button>
          </div>
        {/each}
      </div>
    {/if}

  {#if app.narrow}
      <!-- A phone: what the next message goes with (mode, model, effort) sits inside the box, on
           the line under the text, as quiet words, next to attach, the microphone and send. -->
      {@const model = app.status.duo ? `${modelName(app.status.duo.worker_model)} + ${modelName(app.status.duo.expert_model)}` : modelName(app.status.model)}
      <div class="strip">
        <button class="chip mode-switch" class:plan={app.status.mode === "plan"} class:momentum={isMomentum(app.status.mode)}
          onclick={() => (modesOpen = !modesOpen)} aria-expanded={modesOpen}
          aria-label={t("composer.modeChip", { mode: modeName(app.status.mode) })}>
          <Icon name={modeIcon(app.status.mode)} size={13} /><span class="what">{t("composer.modeWord")}</span>{modeName(app.status.mode)}
          <Icon name="down" size={12} />
        </button>
        {#if app.status.flow}
        <button class="chip model" onclick={openProfiles} aria-label={t("composer.flowChip", { name: app.status.flow })}>
          <Icon name="flow" size={13} /><span class="mname">{app.status.flow}</span>
          <Icon name="down" size={12} />
        </button>
        {:else}
        <button class="chip model" onclick={() => (app.modelPicker = true)}
          title={app.status.duo ? `${app.status.duo.worker_model} + ${app.status.duo.expert_model}` : app.status.model}
          aria-label={t("composer.modelChip", { model })}>
          <span class="mname">{model}</span>
          <Icon name="down" size={12} />
        </button>
        {/if}
        {#if app.status.effort_supported !== undefined && (app.status.effort_supported || app.status.effort)}
          <button class="chip effort" class:set={app.status.effort} onclick={cycleEffort}
            aria-label={t("composer.effortChip", { effort: effortLabel(app.status.effort) })}>
            <Icon name="gauge" size={13} /><span class="what">{t("composer.effortWord")}</span>{effortLabel(app.status.effort)}{#if !app.status.effort_supported}<span class="off">✕</span>{/if}
          </button>
        {/if}
      </div>
  {/if}
    <textarea
      bind:this={textarea}
      bind:value={app.composer.text}
      {placeholder}
      rows="1"
      spellcheck="true"
      onkeydown={onKeydown}
      oninput={updateMenu}
      onclick={updateMenu}
      onpaste={onPaste}
      onblur={() => setTimeout(() => (menu = null), 120)}
    ></textarea>

    <div class="row">
      <button class="icon-btn" title={t("composer.attach")} onclick={() => attach.click()}><Icon name="paperclip" /></button>
      <input bind:this={attach} type="file" accept={ACCEPT} multiple hidden
        onchange={(e) => { addFiles([...e.target.files]); e.target.value = ""; }} />
      {#if webBoot?.voice}<Mic /><Talk />{:else if webBoot}
        <!-- Voice notes exist even when the computer hasn't set them up: say how. -->
        <button class="icon-btn mic off" title={t("composer.voiceOff")} aria-label={t("composer.voiceOff")}
          onclick={() => toast(t("composer.voiceOff"))}><Icon name="mic" /></button>
      {/if}
      {#if webBoot && tasks.available && isMomentum(app.status.mode)}
        <!-- Momentum on its own branch, in the background, instead of in this conversation. -->
        <button class="icon-btn background" class:on={tasks.background} aria-pressed={tasks.background}
          title={tasks.background ? t("tasks.backgroundOn") : t("tasks.backgroundOff")}
          aria-label={t("tasks.background")} onclick={() => (tasks.background = !tasks.background)}>
          <Icon name="branch" />
        </button>
      {/if}
      {#if !app.narrow && app.status.effort_supported !== undefined && (app.status.effort_supported || app.status.effort)}
        <button class="mode effort" class:set={app.status.effort} onclick={cycleEffort}
          title={app.status.effort_supported
            ? t("composer.effortTitle")
            : t("composer.effortUnsupported")}>
          <Icon name="gauge" size={13} />{effortLabel(app.status.effort)}{#if !app.status.effort_supported}<span class="off">✕</span>{/if}
        </button>
      {/if}
      <span class="hint">
        {#if app.busy}
          {app.queued.length ? `${t("composer.queued", { n: app.queued.length })} · ` : ""}{t("composer.busyKeys")}
        {:else}
          {t("composer.keys")}
        {/if}
      </span>
      {#if app.busy}
        <button class="send stop" onclick={cancel} title={t("composer.stop")}><Icon name="stop" size={14} stroke={2.4} /></button>
      {/if}
      <button class="send" onclick={submit} disabled={!app.composer.text.trim() && !app.composer.images.length && !app.composer.files.length}
        title={app.busy ? t("composer.queue") : t("composer.send")}>
        <Icon name="send" size={16} stroke={2.2} />
      </button>
    </div>
  </div>
</div>

<style>
  .composer-wrap {
    padding: 0 28px 18px;
    flex: none;
  }
  .composer {
    position: relative;
    max-width: 820px;
    margin: 0 auto;
    border: 1px solid var(--border);
    border-radius: var(--r-xl);
    background: var(--bg-elev);
    box-shadow: 0 4px 18px rgba(0, 0, 0, 0.12);
    padding: 10px 10px 8px 14px;
    transition: border-color 0.15s, box-shadow 0.15s;
  }
  .composer:focus-within {
    border-color: color-mix(in srgb, var(--accent) 60%, var(--border));
    box-shadow: 0 0 0 3px var(--accent-soft), 0 4px 18px rgba(0, 0, 0, 0.12);
  }
  .composer.plan:focus-within {
    border-color: color-mix(in srgb, var(--warn) 60%, var(--border));
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--warn) 14%, transparent), 0 4px 18px rgba(0, 0, 0, 0.12);
  }
  .icon-btn.background.on {
    color: var(--accent-fg);
    background: var(--accent-soft);
  }
  .composer.momentum:focus-within {
    border-color: color-mix(in srgb, var(--accent) 60%, var(--border));
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 14%, transparent), 0 4px 18px rgba(0, 0, 0, 0.12);
  }
  .composer.dragging {
    border-style: dashed;
    border-color: var(--accent);
  }
  textarea {
    display: block;
    width: 100%;
    resize: none;
    border: 0;
    outline: none;
    background: transparent;
    padding: 4px 0 6px;
    font-size: var(--fs-body);
    line-height: 1.5;
    max-height: 280px;
    user-select: text;
    -webkit-user-select: text;
  }
  textarea::placeholder {
    color: var(--muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .row {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .mode {
    display: flex;
    align-items: center;
    gap: 6px;
    height: 28px;
    padding: 0 10px;
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: transparent;
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    color: var(--text-2);
  }
  .effort {
    color: var(--muted);
  }
  .effort.set {
    color: var(--text-2);
    border-color: var(--accent);
  }
  .effort .off {
    color: var(--warn);
    font-size: var(--fs-xs);
  }
  .files {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    padding: 10px 12px 0;
  }
  .file-chip {
    display: flex;
    align-items: center;
    gap: 6px;
    max-width: 260px;
    padding: 6px 6px 6px 10px;
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: var(--surface-2);
    font-size: var(--fs-sm);
    color: var(--text-2);
  }
  .fname {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .rm-file {
    display: grid;
    place-items: center;
    width: 18px;
    height: 18px;
    border: 0;
    border-radius: var(--r-xs);
    background: transparent;
    color: var(--muted);
  }
  .rm-file:hover {
    background: var(--surface-3, var(--border));
    color: var(--text);
  }
  .hint {
    flex: 1;
    font-size: var(--fs-xs);
    color: var(--muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    text-align: right;
    padding-right: 4px;
  }
  .send {
    display: grid;
    place-items: center;
    width: 34px;
    height: 34px;
    border-radius: var(--radius);
    border: 0;
    background: var(--accent);
    color: var(--accent-text);
    transition: background 0.15s, opacity 0.15s;
  }
  .send:hover:not(:disabled) {
    background: var(--accent-strong);
  }
  /* Nothing to send yet: a quiet grey button, not a faded purple one that looks broken. */
  .send:disabled {
    background: var(--surface-2);
    color: var(--muted);
    cursor: default;
  }
  .send.stop {
    background: var(--surface-2);
    color: var(--text);
    border: 1px solid var(--border);
  }
  .send.stop:hover {
    background: color-mix(in srgb, var(--danger) 18%, var(--surface-2));
  }
  .images {
    display: flex;
    gap: 8px;
    margin-bottom: 8px;
  }
  .thumb {
    position: relative;
    width: 64px;
    height: 64px;
    border-radius: var(--radius);
    overflow: hidden;
    border: 1px solid var(--border);
  }
  .thumb img {
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  .rm {
    position: absolute;
    top: 3px;
    right: 3px;
    width: 18px;
    height: 18px;
    border-radius: 50%;
    border: 0;
    display: grid;
    place-items: center;
    background: rgba(0, 0, 0, 0.65);
    color: #fff;
  }
  .menu {
    position: absolute;
    left: 8px;
    right: 8px;
    bottom: calc(100% + 6px);
    max-height: 320px;
    overflow-y: auto;
    padding: 6px;
    border-radius: var(--radius-lg);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    box-shadow: var(--shadow);
    z-index: 5;
    animation: fade-up 0.12s var(--ease);
  }
  .menu-hint {
    padding: 6px 8px;
    color: var(--muted);
    font-size: var(--fs-sm);
  }
  .menu button {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 6px 10px;
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    text-align: left;
    color: var(--text-2);
    font-size: var(--fs-sm);
  }
  .menu button.sel {
    background: var(--accent-soft);
    color: var(--text);
  }
  .cmd,
  .path {
    font-family: var(--mono);
    font-size: var(--fs-sm);
  }
  .cmd {
    font-weight: var(--fw-strong);
    color: var(--text);
  }
  .arg {
    font: var(--fs-xs) var(--mono);
    color: var(--muted);
  }
  .desc {
    margin-left: auto;
    color: var(--muted);
    font-size: var(--fs-sm);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  /* Phones only: the line above the box. */
  .strip {
    display: flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
    padding: 0 2px 6px;
  }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    flex: none;
    min-width: 0;
    height: 30px;
    padding: 0 10px;
    border: 1px solid var(--border);
    border-radius: var(--r-full);
    background: var(--bg-elev);
    color: var(--text-2);
    font: inherit;
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    white-space: nowrap;
  }
  .chip.mode-switch {
    color: var(--text);
    font-weight: var(--fw-medium);
  }
  /* Plan only reads: green, like "Only looks" on an approval. Amber stays for "waiting for
     you", so a mode never looks like a warning. */
  .chip.mode-switch.plan {
    border-color: color-mix(in srgb, var(--ok) 60%, var(--border));
    background: color-mix(in srgb, var(--ok) 12%, var(--bg-elev));
    color: var(--ok);
  }
  /* One rule for every mode: the same chip, its own icon, and a colour only when it changes
     what Quark may do (Plan: read only) or how long it goes on (Momentum). */
  .chip.mode-switch.momentum {
    border-color: color-mix(in srgb, var(--accent) 60%, var(--border));
    background: var(--accent-soft);
    color: var(--accent-fg);
  }
  .chip .what {
    color: var(--muted);
    font-weight: var(--fw-medium);
    margin-right: 1px;
  }
  .modes-menu {
    display: grid;
    gap: 2px;
    margin: 0 0 8px;
    padding: 4px;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--bg-elev);
    box-shadow: var(--shadow);
    animation: fade-up 0.12s var(--ease);
  }
  .modes-menu button {
    display: flex;
    align-items: flex-start;
    gap: 10px;
    min-height: 44px;
    padding: 8px 10px;
    border: 0;
    border-radius: var(--radius);
    background: transparent;
    color: var(--text-2);
    text-align: left;
  }
  .modes-menu .effort-row {
    border-top: 1px solid var(--border);
    border-radius: 0;
    margin-top: 2px;
    padding-top: 10px;
  }
  .modes-menu button.on {
    background: var(--accent-soft);
    color: var(--text);
  }
  .modes-menu .mtext {
    display: grid;
    gap: 1px;
    font-size: var(--fs-sm);
  }
  .modes-menu .mtext b {
    color: var(--text);
    font-size: var(--fs-md);
  }
  .mic.off {
    color: var(--muted);
  }
  .chip.model {
    flex: 0 1 auto;
    color: var(--muted);
  }
  .chip.model .mname {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .chip.effort {
    color: var(--muted);
  }
  .chip.effort.set {
    color: var(--text-2);
    border-color: var(--accent);
  }
</style>
