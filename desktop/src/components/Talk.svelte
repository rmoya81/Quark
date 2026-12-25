<script>
  // Hands-free spoken conversation in `quark web`: listen until you stop talking, transcribe it
  // on the computer (POST /api/transcribe), send it, read the answer aloud and listen again.
  // Quark's voice comes from the computer (POST /api/speak: Piper or a speech endpoint, see
  // quark/speech.py) or, without one, from the browser's own voices. Tap the bar to interrupt
  // it; "End" (or saying "adiós" / "goodbye") stops the conversation.
  import { onDestroy } from "svelte";
  import { app, approve, send, toast } from "../lib/store.svelte.js";
  import { webBoot } from "../lib/core.js";
  import { t, i18n } from "../lib/i18n.svelte.js";
  import { openMic, releaseMic } from "../lib/mic.js";

  const START_LEVEL = 0.02; // RMS that counts as speech, raised over the room's noise
  const END_SILENCE_MS = 1300; // this long quiet after speaking ends what you say
  const MAX_UTTERANCE_MS = 60_000;
  const RESTART_IDLE_MS = 20_000; // nobody spoke: start a fresh recording, so it stays small
  const MAX_SPOKEN_CHARS = 1500;
  // A spoken answer to an approval. "No" anywhere denies (the safe side). "Yes" only counts as a
  // short answer of its own ("sí", "vale, adelante"): a TV or someone else talking in a longer
  // sentence doesn't approve anything. Both, or neither, asks again; twice, then it's the screen.
  const word = (list) => new RegExp(`(?<!\\p{L})(${list})(?!\\p{L})`, "iu");
  const YES = word("s[ií]|d'acord|endavant|fes-ho|permet(-ho)?|vale|adelante|hazlo|dale|perm[ií]te(lo)?|permitir|claro|ok|okay|de acuerdo|yes|yeah|yep|go ahead|allow|do it");
  const NO = word("no|denega(-ho)?|cancel·la|atura|deni[eé]ga(lo)?|denegar|cancela|cancelar|para|nope|deny|don't|stop");
  const ENDINGS = /^(adi[oó]s|ad[eé]u|acaba la conversa|terminar|termina la conversaci[oó]n|fin|goodbye|bye|end( the)? conversation|stop listening)[.!¡ ]*$/i;
  const lang = i18n.lang;
  const WORDS = {
    es: { code: "Te dejo el código en pantalla.", table: "Hay una tabla en pantalla.", rest: "El resto lo tienes en pantalla.",
          approval: "Necesito tu permiso para", ask: "¿Sí o no?", again: "Dime sí o no, o contesta en pantalla.",
          screen: "Necesito tu permiso para algo que tienes que revisar en pantalla.", screenNow: "No te he entendido. Contesta en pantalla.",
          error: "Ha habido un error. Lo tienes en pantalla." },
    ca: { code: "Et deixo el codi a la pantalla.", table: "Hi ha una taula a la pantalla.", rest: "La resta la tens a la pantalla.",
          approval: "Necessito el teu permís per", ask: "Sí o no?", again: "Digues sí o no, o respon a la pantalla.",
          screen: "Necessito el teu permís per a una cosa que has de revisar a la pantalla.", screenNow: "No t'he entès. Respon a la pantalla.",
          error: "Hi ha hagut un error. El tens a la pantalla." },
    en: { code: "The code is on screen.", table: "There is a table on screen.", rest: "The rest is on screen.",
          approval: "I need your permission to", ask: "Yes or no?", again: "Say yes or no, or answer on screen.",
          screen: "I need your permission for something you should check on screen.", screenNow: "I didn't get that. Please answer on screen.",
          error: "Something went wrong. It's on screen." },
  };
  const words = WORDS[lang] || WORDS.en;

  let phase = $state("off"); // off | listening | hearing | transcribing | waiting | speaking | approval
  let level = $state(0);
  let stream = null;
  let audioCtx = null;
  let analyser = null;
  let recorder = null;
  let chunks = [];
  let loop = null;
  let player = null;
  let speakToken = 0;
  let sentAt = $state(-1); // timeline index where our message went in
  let spokenApproval = null;
  let answering = $state(null); // the approval a spoken yes or no would answer
  let tries = 0;
  let discard = false; // drop what is being recorded (the approval was answered on screen)

  const pickType = () =>
    ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4", "audio/webm"].find(
      (t) => typeof MediaRecorder !== "undefined" && MediaRecorder.isTypeSupported?.(t),
    ) || "";

  // 10 ms of silence (WAV): played once from the tap that starts talking, it lets the page play sound
  // later on its own (iPhone Safari plays audio only from a tap, unless it was let once).
  const SILENCE = "data:audio/wav;base64,UklGRnQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YVAAAACAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgA==";

  // Called straight from the tap, before anything is awaited: that's when iPhone Safari lets a
  // page start sound (the level meter's AudioContext, the player, the browser's voice).
  function unlockSound() {
    audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    audioCtx.resume?.().catch(() => {});
    player = new Audio(SILENCE);
    player.play().catch(() => {});
    if (webBoot?.speech !== "server" && window.speechSynthesis) {
      speechSynthesis.speak(new SpeechSynthesisUtterance(""));
    }
  }

  async function begin() {
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      toast(t("voice.noRecord"), "error");
      return;
    }
    unlockSound();
    try {
      stream = await openMic("talk", { echoCancellation: true, noiseSuppression: true, autoGainControl: true });
    } catch (e) {
      toast(e.message, "error");
      audioCtx?.close().catch(() => {});
      audioCtx = player = null;
      return;
    }
    if (audioCtx.state === "suspended") await audioCtx.resume().catch(() => {});
    analyser = audioCtx.createAnalyser();
    analyser.fftSize = 1024;
    audioCtx.createMediaStreamSource(stream).connect(analyser);
    listen();
  }

  function end() {
    phase = "off";
    clearInterval(loop);
    stopSpeaking();
    if (recorder?.state === "recording") {
      recorder.onstop = null;
      recorder.stop();
    }
    releaseMic("talk", stream);
    audioCtx?.close().catch(() => {});
    stream = audioCtx = analyser = recorder = player = null;
    sentAt = -1;
  }

  function rms() {
    const data = new Float32Array(analyser.fftSize);
    analyser.getFloatTimeDomainData(data);
    let sum = 0;
    for (const v of data) sum += v * v;
    return Math.sqrt(sum / data.length);
  }

  // Record until you have spoken and then been quiet for a moment.
  function listen() {
    if (!stream) return;
    phase = "listening";
    chunks = [];
    const type = pickType();
    recorder = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
    recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    const started = Date.now();
    let floor = 0;
    let samples = 0;
    let spokeAt = 0;
    let quietSince = 0;
    let restart = false;
    recorder.onstop = () => {
      clearInterval(loop);
      if (phase === "off") return;
      if (discard) {
        discard = false;
        phase = "waiting";
        return;
      }
      if (restart || !spokeAt) return listen();
      hear(new Blob(chunks, { type: recorder.mimeType || type || "audio/webm" }));
    };
    recorder.start(250);
    clearInterval(loop);
    loop = setInterval(() => {
      const now = Date.now();
      const value = rms();
      level = value;
      if (now - started < 400) { // the room's noise, before anyone speaks
        floor = (floor * samples + value) / ++samples;
        return;
      }
      const threshold = Math.max(START_LEVEL, Math.min(floor * 3, 0.06)); // calibrated mid-speech: not deaf for long
      if (!spokeAt) {
        if (value > threshold) {
          spokeAt = now;
          phase = "hearing";
        } else if (now - started > RESTART_IDLE_MS) {
          restart = true;
          recorder.stop();
        }
        return;
      }
      if (value > threshold * 0.6) quietSince = 0;
      else if (!quietSince) quietSince = now;
      if ((quietSince && now - quietSince > END_SILENCE_MS) || now - spokeAt > MAX_UTTERANCE_MS) recorder.stop();
    }, 50);
  }

  async function hear(blob) {
    const asked = answering; // what this recording answers, if anything
    phase = "transcribing";
    let text = "";
    try {
      const audio = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
        reader.onerror = () => reject(reader.error);
        reader.readAsDataURL(blob);
      });
      const res = await fetch("/api/transcribe", {
        method: "POST",
        credentials: "same-origin",
        body: JSON.stringify({ audio, type: blob.type, language: lang }),
      });
      if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
      text = ((await res.json()).text || "").trim();
    } catch (e) {
      toast(t("voice.cantTranscribe", { error: e?.message || e }), "error");
    }
    if (phase === "off") return;
    if (asked) {
      if (answering !== asked) { // answered on screen meanwhile: this was for nothing
        phase = "waiting";
        return;
      }
      const id = asked;
      if (!text) return listen();
      if (ENDINGS.test(text)) return end();
      const yes = YES.test(text);
      const no = NO.test(text);
      const short = text.split(/\s+/).filter(Boolean).length <= 4;
      const verdict = no && !yes ? false : yes && !no && short ? true : null;
      if (verdict === null) {
        if (++tries < 2) return speak(words.again, true, true);
        answering = null; // the screen it is
        phase = "approval";
        return speak(words.screenNow, false, true);
      }
      answering = null;
      phase = "waiting";
      await approve(id, verdict);
      return;
    }
    if (!text) return listen();
    if (ENDINGS.test(text)) return end();
    sentAt = app.timeline.length;
    spokenApproval = null;
    phase = "waiting";
    if (!(await send(text))) {
      sentAt = -1;
      listen();
    }
  }

  // The answer to what we sent: the first assistant item after our message.
  const answer = $derived(sentAt < 0 ? null : app.timeline.slice(sentAt).find((i) => i.kind === "assistant") || null);
  const pendingApproval = $derived(
    answer?.blocks.map((b) => (b.type === "approval" ? b : b.approval)).find((a) => a?.state === "pending") || null,
  );

  $effect(() => {
    if (phase === "off" || (!answering && phase !== "waiting" && phase !== "approval")) return;
    if (pendingApproval && spokenApproval !== pendingApproval.id) {
      spokenApproval = pendingApproval.id;
      phase = "approval";
      if (pendingApproval.spoken) {
        // Read whole and word for word: the server only offers short, plain, harmless commands.
        answering = pendingApproval.id;
        tries = 0;
        speak(`${words.approval}: ${pendingApproval.spoken}. ${words.ask}`, true, true);
      } else {
        speak(words.screen, false, true);
      }
    } else if (!pendingApproval && phase === "approval" && !answering) {
      stopSpeaking();
      phase = "waiting";
    } else if (!pendingApproval && answering) {
      answering = null; // answered on screen (or it expired)
      if (recorder?.state === "recording") {
        discard = true;
        recorder.stop();
      } else if (phase === "speaking" || phase === "approval") {
        stopSpeaking();
        phase = "waiting";
      }
    }
    if (answer?.done) {
      const item = answer;
      sentAt = -1;
      if (item.cancelled) return listen();
      if (item.error) return speak(words.error);
      const lastTool = item.blocks.findLastIndex((b) => b.type === "tool");
      const text = item.blocks.slice(lastTool + 1).filter((b) => b.type === "text").map((b) => b.text).join("\n\n");
      if (text.trim()) speak(text);
      else listen();
    }
  });

  // -- speaking ---------------------------------------------------------------------------

  function speakable(text) {
    let out = (text || "").replace(/```[\s\S]*?(```|$)/g, `\n${words.code}\n`);
    const lines = [];
    let table = false;
    for (let line of out.split("\n")) {
      line = line.trim();
      if (line.startsWith("|")) {
        if (!table) lines.push(words.table);
        table = true;
        continue;
      }
      table = false;
      if (!line || /^[-*_=]{3,}$/.test(line)) continue;
      line = line.replace(/^#{1,6}\s+/, "").replace(/^(?:[-*+•]|\d+[.)])\s+/, "").replace(/^>\s?/, "");
      if (line && !/[.!?…:;,)]$/.test(line)) line += ".";
      lines.push(line);
    }
    out = lines.join(" ")
      .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/https?:\/\/\S*[^\s.,;:!?)]/g, "")
      .replace(/`([^`]*)`/g, "$1")
      .replace(/(\*\*|__|~~|\*)/g, "")
      .replace(/\s+/g, " ")
      .replace(/\s+([.,;:!?])/g, "$1")
      .trim();
    if (out.length > MAX_SPOKEN_CHARS) {
      const cut = out.slice(0, MAX_SPOKEN_CHARS);
      const stop = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf("? "), cut.lastIndexOf("! "));
      out = (stop > MAX_SPOKEN_CHARS / 3 ? cut.slice(0, stop + 1) : cut) + " " + words.rest;
    }
    return out;
  }

  const sentences = (text) =>
    text.split(/(?<=[.!?…:;])\s+/).flatMap((s) => (s.length > 260 ? s.split(/(?<=,)\s+/) : [s])).filter((s) => s.trim());

  async function fetchSpeech(sentence) {
    const res = await fetch("/api/speak", {
      method: "POST",
      credentials: "same-origin",
      body: JSON.stringify({ text: sentence, language: lang }),
    });
    if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
    return URL.createObjectURL(await res.blob());
  }

  function play(url, token) {
    return new Promise((resolve) => {
      if (token !== speakToken) return resolve();
      // The same player every time: the one the tap let play (see unlockSound).
      player ||= new Audio();
      player.src = url;
      player.onended = player.onerror = () => {
        URL.revokeObjectURL(url);
        resolve();
      };
      player.play().catch(resolve);
    });
  }

  function browserSay(sentence, token) {
    return new Promise((resolve) => {
      if (token !== speakToken || !window.speechSynthesis) return resolve();
      const u = new SpeechSynthesisUtterance(sentence);
      u.lang = navigator.language || lang;
      const voice = speechSynthesis.getVoices().find((v) => v.lang?.toLowerCase().startsWith(lang));
      if (voice) u.voice = voice;
      // Some browsers never say when they finish (or have no voice at all): don't wait forever.
      const guard = setTimeout(resolve, 4000 + sentence.length * 120);
      u.onend = u.onerror = () => {
        clearTimeout(guard);
        resolve();
      };
      speechSynthesis.speak(u);
    });
  }

  async function speak(text, thenListen = true, raw = false) {
    const token = ++speakToken;
    const pieces = sentences(raw ? text : speakable(text));
    phase = phase === "approval" ? "approval" : "speaking";
    const server = webBoot?.speech === "server";
    if (webBoot?.speech !== "off") {
      // Ask for the next sentence while this one plays.
      let next = server && pieces.length ? fetchSpeech(pieces[0]) : null;
      for (let i = 0; i < pieces.length && token === speakToken; i++) {
        if (server) {
          let url;
          try {
            url = await next;
          } catch (e) {
            toast(t("voice.cantSpeak", { error: e?.message || e }), "error");
            break;
          }
          next = i + 1 < pieces.length ? fetchSpeech(pieces[i + 1]) : null;
          await play(url, token);
        } else {
          await browserSay(pieces[i], token);
        }
      }
    }
    if (token !== speakToken || phase === "off") return;
    if (!thenListen) return;
    await new Promise((r) => setTimeout(r, 350)); // let the speaker's echo die out first
    if (token === speakToken && phase !== "off") listen();
  }

  function stopSpeaking() {
    speakToken++;
    player?.pause();
    window.speechSynthesis?.cancel();
  }

  function interrupt() {
    if (phase === "speaking") {
      stopSpeaking();
      listen();
    } else if (phase === "hearing" || phase === "listening") {
      recorder?.state === "recording" && recorder.stop(); // "done talking", without waiting for the pause
    }
  }

  onDestroy(end);

  const label = $derived(answering && (phase === "listening" || phase === "hearing") ? t("voice.sayYesNo") : t(LABELS[phase]));

  const LABELS = {
    listening: "voice.listening",
    hearing: "voice.hearing",
    transcribing: "voice.transcribing",
    waiting: "voice.waiting",
    speaking: "voice.speaking",
    approval: "voice.approval",
  };
</script>

<button
  class="icon-btn talk"
  class:on={phase !== "off"}
  onclick={() => (phase === "off" ? begin() : end())}
  aria-pressed={phase !== "off"}
  title={phase === "off" ? t("voice.talkTitle") : t("voice.endTalk")}
  aria-label={phase === "off" ? t("voice.startTalk") : t("voice.endTalk")}
>
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
    stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path d="M3 10v4M7 7v10M11 4v16M15 8v8M19 11v2" />
  </svg>
</button>

{#if phase !== "off"}
  <div class="talk-bar" role="status" aria-live="polite">
    <button class="state {phase}" class:approval={answering} onclick={interrupt} aria-label={label}>
      <span class="dot" style:--level={Math.min(1, level * 12)}></span>
      <span>{label}</span>
    </button>
    <button class="end" onclick={end}>{t("voice.end")}</button>
  </div>
{/if}

<style>
  .talk.on {
    color: var(--accent-text);
    background: var(--accent);
    border-radius: var(--r-sm);
  }
  .talk-bar {
    position: absolute;
    left: 50%;
    bottom: calc(100% + 10px);
    transform: translateX(-50%);
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 6px;
    border-radius: var(--r-full);
    border: 1px solid var(--border);
    background: var(--bg-elev);
    box-shadow: 0 6px 24px rgba(0, 0, 0, 0.18);
    z-index: 5;
    max-width: calc(100% - 16px);
  }
  .state {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 8px 14px;
    border: 0;
    border-radius: var(--r-full);
    background: var(--accent-soft);
    color: var(--text);
    font-size: var(--fs-md);
    font-weight: var(--fw-medium);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .state.speaking {
    background: color-mix(in srgb, var(--accent) 22%, transparent);
  }
  .state.approval {
    background: color-mix(in srgb, var(--warn) 22%, transparent);
  }
  .dot {
    flex: none;
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: var(--accent);
    transform: scale(calc(1 + var(--level, 0) * 0.9));
    transition: transform 0.06s linear;
  }
  .state.listening .dot,
  .state.hearing .dot {
    background: var(--danger);
  }
  .state.transcribing .dot,
  .state.waiting .dot {
    animation: pulse 1s ease-in-out infinite;
  }
  .end {
    border: 1px solid var(--border);
    background: transparent;
    border-radius: var(--r-full);
    padding: 8px 12px;
    font-size: var(--fs-sm);
    font-weight: var(--fw-medium);
    color: var(--text-2);
  }
  @keyframes pulse {
    50% {
      opacity: 0.35;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .dot {
      transition: none;
      animation: none !important;
    }
  }
</style>
