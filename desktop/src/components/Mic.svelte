<script>
  // Voice notes in `quark web`: record with the microphone, have the computer transcribe it
  // (POST /api/transcribe, quark/voice.py) and put the text in the box to read before sending.
  // Only shown when `quark web` says it has a speech-to-text engine (window.__QUARK_WEB__.voice).
  import { onDestroy } from "svelte";
  import { app, toast } from "../lib/store.svelte.js";

  const MAX_SECONDS = 5 * 60;

  let state = $state("idle"); // idle | recording | working
  let seconds = $state(0);
  let recorder = null;
  let chunks = [];
  let timer = null;
  let cancelled = false;

  const pickType = () =>
    ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4", "audio/webm"].find(
      (t) => typeof MediaRecorder !== "undefined" && MediaRecorder.isTypeSupported?.(t),
    ) || "";

  async function start() {
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      toast("This browser can't record audio here (it needs HTTPS or localhost).", "error");
      return;
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch (e) {
      toast(e?.name === "NotAllowedError" ? "Microphone access was denied." : `Microphone: ${e?.message || e}`, "error");
      return;
    }
    const type = pickType();
    recorder = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
    chunks = [];
    cancelled = false;
    recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    recorder.onstop = () => {
      stream.getTracks().forEach((t) => t.stop());
      clearInterval(timer);
      if (cancelled) {
        state = "idle";
        app.composerFocus++; // back to the box, so Enter sends instead of recording again
        return;
      }
      finish(new Blob(chunks, { type: recorder.mimeType || type || "audio/webm" }));
    };
    recorder.start();
    seconds = 0;
    state = "recording";
    timer = setInterval(() => {
      seconds += 1;
      if (seconds >= MAX_SECONDS) stop();
    }, 1000);
  }

  function stop() {
    if (recorder?.state === "recording") recorder.stop();
  }

  function cancelRecording() {
    if (state !== "recording") return false;
    cancelled = true;
    stop();
    return true;
  }

  async function finish(blob) {
    state = "working";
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
        body: JSON.stringify({ audio, type: blob.type, language: (navigator.language || "").split("-")[0] }),
      });
      if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
      const { text } = await res.json();
      if (!text) {
        toast("I couldn't hear anything in that recording.");
      } else {
        const typed = app.composer.text;
        app.composer.text = typed && !/\s$/.test(typed) ? `${typed} ${text}` : `${typed}${text}`;
        app.composerFocus++;
      }
    } catch (e) {
      toast(`Couldn't transcribe it: ${e?.message || e}`, "error");
    } finally {
      state = "idle";
    }
  }

  function onclick() {
    if (state === "idle") start();
    else if (state === "recording") stop();
  }

  onDestroy(() => cancelRecording());

  const clock = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
</script>

<svelte:window onkeydowncapture={(e) => { if (e.key === "Escape" && cancelRecording()) { e.preventDefault(); e.stopPropagation(); } }} />

<button
  class="icon-btn mic"
  class:recording={state === "recording"}
  class:working={state === "working"}
  {onclick}
  disabled={state === "working"}
  aria-pressed={state === "recording"}
  title={state === "recording" ? "Stop and transcribe (Esc cancels)" : state === "working" ? "Transcribing…" : "Dictate a voice note"}
  aria-label={state === "recording" ? "Stop recording" : "Dictate a voice note"}
>
  {#if state === "working"}
    <span class="spin" aria-hidden="true"></span>
  {:else}
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
      stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3" />
    </svg>
  {/if}
  {#if state === "recording"}<span class="time">{clock(seconds)}</span>{/if}
</button>

<style>
  .mic {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    width: auto;
    min-width: 30px;
  }
  .mic.recording {
    color: #fff;
    background: var(--danger, #d64545);
    border-radius: 8px;
    padding: 0 8px;
  }
  .mic.recording svg {
    animation: pulse 1.2s ease-in-out infinite;
  }
  .time {
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    font-weight: 600;
  }
  .spin {
    width: 14px;
    height: 14px;
    border-radius: 50%;
    border: 2px solid currentColor;
    border-right-color: transparent;
    animation: rotate 0.8s linear infinite;
  }
  @keyframes pulse {
    50% {
      opacity: 0.45;
    }
  }
  @keyframes rotate {
    to {
      transform: rotate(360deg);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .mic.recording svg,
    .spin {
      animation: none;
    }
  }
</style>
