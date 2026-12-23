"""Voice notes in `quark telegram`: a recording becomes text and goes to the agent as a message.

The bridge hands every voice note, round video and audio file to `VoiceNotes.receive`. It is
downloaded into the uploads folder like any file, transcribed on a worker thread (whisper
takes a few seconds, and the bot must keep answering /stop meanwhile) and then sent on as if
the user had typed it, after showing them what was understood. When no speech-to-text engine
is set up, or it fails, the recording reaches the agent as a file, as before.

The answer to a voice note comes back as text and, when Quark has a voice of its own on this
computer (speech.py: Piper or a speech endpoint), also as a voice note, so a conversation can
go on without reading. "voice_replies" in telegram.json: "auto" (answer voice with voice, the
default), "always" or "off".
"""

from __future__ import annotations

import queue
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import speech, voice

if TYPE_CHECKING:
    from .telegram import TelegramBridge

KINDS = ("voice", "video_note", "audio")
PREVIEW_CHARS = 600  # how much of a long transcript to echo back

VOICE_STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "voice_listening": "🎤 Listening…",
        "voice_first_model": "🎤 Downloading the voice model ({model}, about {size} MB). Only the first time…",
        "voice_heard": "🎤 {text}",
        "voice_silence": "🎤 I couldn't hear anything in that recording.",
        "voice_failed": "⚠️ I couldn't transcribe it: {error}\nI'm passing it to the agent as a file.",
        "voice_off": "🎤 Voice notes aren't set up here, so it goes to the agent as a file. {hint}",
        "voice_reply_failed": "🔇 I couldn't say it aloud: {error}",
    },
    "es": {
        "voice_listening": "🎤 Escuchando…",
        "voice_first_model": "🎤 Descargando el modelo de voz ({model}, unos {size} MB). Solo la primera vez…",
        "voice_heard": "🎤 {text}",
        "voice_silence": "🎤 No he oído nada en esa grabación.",
        "voice_failed": "⚠️ No he podido transcribirla: {error}\nSe la paso al agente como archivo.",
        "voice_off": "🎤 Aquí no están configuradas las notas de voz, así que va al agente como archivo. {hint}",
        "voice_reply_failed": "🔇 No he podido decírtelo en voz alta: {error}",
    },
}


def merge_strings(strings: dict[str, dict[str, Any]]) -> None:
    for language, table in VOICE_STRINGS.items():
        strings.setdefault(language, {}).update(table)


class VoiceNotes:
    """Transcribes the bridge's voice notes one at a time, in the order they arrive."""

    def __init__(self, bridge: TelegramBridge):
        self.bridge = bridge
        self._queue: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None
        self._lock = threading.Lock()
        self._told_off = False
        self._spoken: list[str] = []  # messages that came from a voice note, oldest first
        self._told_mute = False

    def handles(self, message: dict) -> bool:
        if not any(message.get(kind) for kind in KINDS):
            return False
        try:
            settings = voice.load_settings()
        except voice.VoiceError:
            return True  # say what is wrong with the config, then pass the file on
        return settings.engine != "off"

    def receive(self, chat: int, message: dict, caption: str) -> None:
        kind = next(kind for kind in KINDS if message.get(kind))
        item = message[kind]
        default = {"voice": "voice.ogg", "video_note": "video.mp4"}.get(kind, "audio")
        name = Path(item.get("file_name") or default).name
        self._queue.put(("hear", chat, item["file_id"], name, item.get("file_size", 0), caption))
        self._ensure_worker()

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, name="telegram-voice", daemon=True)
                self._worker.start()

    def wait(self, timeout: float = 30.0) -> None:
        """For tests: until every note received so far has been dealt with."""
        done = threading.Event()
        self._queue.put(done)
        self._ensure_worker()
        done.wait(timeout)

    def _run(self) -> None:
        while True:
            try:
                job = self._queue.get(timeout=60)
            except queue.Empty:
                return
            if isinstance(job, threading.Event):
                job.set()
                continue
            try:
                if job[0] == "speak":
                    self._speak(*job[1:])
                else:
                    self._handle(*job[1:])
            except Exception as exc:  # noqa: BLE001 - one bad note mustn't stop the worker
                print(f"telegram: voice note failed: {exc}", file=sys.stderr)

    def _handle(self, chat: int, file_id: str, name: str, size: int, caption: str) -> None:
        bridge = self.bridge
        target = bridge._download_incoming(chat, file_id, name, size)
        if target is None:
            return
        try:
            settings = voice.load_settings()
            voice.choose_engine(settings)
        except voice.VoiceError as exc:
            if not self._told_off:  # once per run of the bot is enough
                self._told_off = True
                bridge.send(chat, bridge.t("voice_off", hint=exc))
            return self._as_file(chat, target, caption)
        status = bridge.send(chat, bridge.t("voice_listening"))
        if voice.choose_engine(settings) == "local" and not settings.model_path.is_file():
            note = bridge.t("voice_first_model", model=settings.model, size=voice.MODELS.get(settings.model, "?"))
            self._show(chat, status, note)
        try:
            result = voice.transcribe(target, settings, language=bridge.language)
        except voice.VoiceError as exc:
            self._show(chat, status, bridge.t("voice_failed", error=exc))
            return self._as_file(chat, target, caption)
        if not result.text:
            self._show(chat, status, bridge.t("voice_silence"))
            return
        preview = result.text if len(result.text) <= PREVIEW_CHARS else result.text[:PREVIEW_CHARS] + "…"
        self._show(chat, status, bridge.t("voice_heard", text=preview))
        print(
            f"telegram: voice note {result.duration or 0:.1f}s transcribed by {result.engine} in {result.seconds:.1f}s",
            file=sys.stderr,
        )
        message = f"{caption}\n\n{result.text}".strip()
        with self._lock:
            self._spoken = [*self._spoken[-20:], message]
        bridge._send_to_agent(chat, message)

    # -- answering aloud ------------------------------------------------------------------

    def wants_voice_reply(self, user_text: str) -> bool:
        mode = str(self.bridge.settings.get("voice_replies", "auto")).lower()
        with self._lock:
            spoken = user_text in self._spoken
            if spoken:
                self._spoken.remove(user_text)
        if mode in ("off", "false", "no"):
            return False
        if mode not in ("always", "true", "yes") and not spoken:
            return False
        try:
            return speech.choose_engine(speech.load_settings()) in ("piper", "api")
        except voice.VoiceError:
            return spoken  # say once why the answer to a voice note has no voice

    def reply_aloud(self, chat: int, user_text: str, answer: str) -> None:
        """After the text answer: the same answer as a voice note, made on the worker thread."""
        if not answer.strip() or not self.wants_voice_reply(user_text):
            return
        self._queue.put(("speak", chat, answer))
        self._ensure_worker()

    def _speak(self, chat: int, answer: str) -> None:
        import tempfile

        bridge = self.bridge
        try:
            settings = speech.load_settings()
            spoken = speech.say_answer(answer, settings, bridge.language)
            ogg = speech.to_ogg_opus(spoken.audio)
        except voice.VoiceError as exc:
            if not self._told_mute:
                self._told_mute = True
                bridge.send(chat, bridge.t("voice_reply_failed", error=exc))
            return
        with tempfile.TemporaryDirectory(prefix="quark-say-") as folder:
            path = Path(folder) / "quark.ogg"
            path.write_bytes(ogg)
            try:
                bridge.api.call("sendVoice", chat_id=chat, voice=path)
            except Exception as exc:  # noqa: BLE001 - TelegramError or network: the text is there
                print(f"telegram: voice reply failed: {exc}", file=sys.stderr)
                return
        print(f"telegram: voice reply by {spoken.engine} in {spoken.seconds:.1f}s", file=sys.stderr)

    def _show(self, chat: int, message_id: int | None, text: str) -> None:
        if message_id is None or not self.bridge.edit(chat, message_id, text):
            self.bridge.send(chat, text)

    def _as_file(self, chat: int, target: Path, caption: str) -> None:
        shown = self.bridge._shown_path(target)
        self.bridge._send_to_agent(chat, f"{caption}\n\n[Voice note from Telegram: {shown}]".strip())
