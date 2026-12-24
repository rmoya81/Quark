"""Quark's own voice: text to speech, so a conversation can be spoken both ways.

voice.py turns what you say into text; this turns Quark's answer into audio. Used by the
hands-free conversation in `quark web` (POST /api/speak) and by the Telegram bot, which
answers a voice note with a voice note.

Engines, chosen with "speech" inside "voice" in ~/.quark/config.json (or QUARK_SPEECH_*):

- "piper": Piper (https://github.com/OHF-Voice/piper1-gpl) on this computer, nothing leaves it.
  Installed apart (``pip install piper-tts``, or ``pipx inject quark-ai piper-tts``) and run as
  its own process, so Quark doesn't link to it. The voice is downloaded once into
  ~/.quark/voice/piper/ (``quark voice setup``).
- "api": an OpenAI-compatible ``/audio/speech`` endpoint (OpenAI, a local Kokoro-FastAPI or
  speaches server...). Only used when configured: it may cost money.
- "browser": the page speaks with the browser's own voices (Web Speech API). Nothing to
  install; on Android they are Google's, which work offline once downloaded.
- "auto" (default): Piper when it is installed, otherwise the endpoint when "speech" names
  one, otherwise the browser.
- "off".

Example::

    "voice": {"language": "es", "speech": {"engine": "piper", "voice": "es_ES-davefx-medium"}}
    "voice": {"speech": {"engine": "api", "api_base": "http://localhost:8880/v1",
                         "api_model": "kokoro", "api_voice": "ef_dora"}}
"""

from __future__ import annotations

import atexit
import importlib.util
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import config
from .lazy import lazy_import
from .voice import VoiceError

httpx = lazy_import("httpx")  # imported on first use, not at start: see quark/lazy.py

ENGINES = ("auto", "piper", "api", "browser", "off")
DEFAULT_VOICES = {  # Piper voices per language, the clearest "medium" ones
    "es": "es_ES-davefx-medium",
    "en": "en_US-lessac-medium",
    "ca": "ca_ES-upc_ona-medium",
    "fr": "fr_FR-siwis-medium",
    "de": "de_DE-thorsten-medium",
    "it": "it_IT-paola-medium",
    "pt": "pt_PT-tugão-medium",
}
VOICE_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/{lang}/{locale}/{name}/{quality}/{voice}.onnx"
DEFAULT_API_MODEL = "tts-1"
DEFAULT_API_VOICE = "alloy"
MAX_CHARS = 1500  # what is read aloud of one answer; the rest stays on screen
MAX_REQUEST_CHARS = 4000  # one /api/speak request
WORKER_IDLE = 300.0  # seconds before an unused Piper process is stopped
SYNTH_TIMEOUT = 60.0

PLACEHOLDERS = {
    "es": {"code": "Te dejo el código en pantalla.", "rest": "El resto lo tienes en pantalla.", "table": "Hay una tabla en pantalla."},
    "en": {"code": "The code is on screen.", "rest": "The rest is on screen.", "table": "There is a table on screen."},
}


@dataclass
class SpeechSettings:
    engine: str = "auto"
    voice: str | None = None  # a Piper voice name or .onnx path; None = DEFAULT_VOICES[language]
    language: str | None = None
    speed: float = 1.0
    api_base: str | None = None
    api_key: str | None = None
    api_model: str = DEFAULT_API_MODEL
    api_voice: str = DEFAULT_API_VOICE
    max_chars: int = MAX_CHARS
    voices_dir: Path = field(default_factory=lambda: config.CONFIG_DIR / "voice" / "piper")

    def voice_for(self, language: str | None) -> str | None:
        if self.voice:
            return self.voice
        return DEFAULT_VOICES.get(_lang(language or self.language) or "es")

    def voice_path(self, language: str | None) -> Path | None:
        name = self.voice_for(language)
        if name is None:
            return None
        given = Path(os.path.expanduser(name))
        if given.suffix == ".onnx" or given.is_absolute() or os.sep in name:
            return given
        return self.voices_dir / f"{name}.onnx"


def _lang(language: str | None) -> str | None:
    if not language or language == "auto":
        return None
    return language.replace("_", "-").split("-")[0].lower()


def load_settings(saved: dict | None = None, env: dict | None = None) -> SpeechSettings:
    env = os.environ if env is None else env
    voice_data = (config.load_saved_config() if saved is None else saved).get("voice") or {}
    if isinstance(voice_data, str):  # "voice": "off"
        voice_data = {"engine": voice_data}
    data = voice_data.get("speech") if isinstance(voice_data, dict) else None
    if isinstance(data, str):  # "speech": "off"
        data = {"engine": data}
    data = data or {}
    if not isinstance(data, dict):
        raise VoiceError('"speech" in "voice" must be an object, e.g. {"engine": "piper"}.')
    settings = SpeechSettings()
    if isinstance(voice_data, dict) and voice_data.get("language") not in (None, "", "auto"):
        settings.language = str(voice_data["language"])
    if isinstance(voice_data, dict) and voice_data.get("engine") == "off" and "engine" not in data:
        settings.engine = "off"  # "voice": "off" silences Quark too
    for key in ("engine", "voice", "speed", "api_base", "api_key", "api_model", "api_voice", "max_chars"):
        value = env.get(f"QUARK_SPEECH_{key.upper()}") or data.get(key)
        if value in (None, ""):
            continue
        if key == "speed":
            value = float(value)
        elif key == "max_chars":
            value = int(value)
        else:
            value = str(value).strip()
        setattr(settings, key, value)
    if data.get("voices_dir"):
        settings.voices_dir = Path(os.path.expanduser(str(data["voices_dir"])))
    settings.engine = settings.engine.lower()
    if settings.engine not in ENGINES:
        raise VoiceError(f'Unknown speech engine "{settings.engine}". Use one of: {", ".join(ENGINES)}.')
    if not 0.5 <= settings.speed <= 2.0:
        raise VoiceError('"speed" in "speech" goes from 0.5 to 2.0.')
    if settings.api_base:
        settings.api_base = settings.api_base.rstrip("/")
        if settings.api_key is None:
            host = httpx.URL(settings.api_base).host
            if host.endswith("openai.com"):
                settings.api_key = env.get("OPENAI_API_KEY")
    return settings


# -- what is available --------------------------------------------------------------------


def piper_command() -> list[str] | None:
    """How to run Piper: the module in this Python (pipx inject) or a `piper` on the PATH."""
    if importlib.util.find_spec("piper") is not None:
        return [sys.executable, "-m", "piper"]
    binary = shutil.which("piper")
    return [binary] if binary else None


def choose_engine(settings: SpeechSettings) -> str:
    """"piper", "api", "browser" or "off"."""
    if settings.engine == "piper" and piper_command() is None:
        raise VoiceError("Piper isn't installed: `pip install piper-tts` (with pipx: `pipx inject quark-ai piper-tts`).")
    if settings.engine == "api" and not settings.api_base:
        raise VoiceError('The "api" speech engine needs "api_base" in "speech".')
    if settings.engine != "auto":
        return settings.engine
    if piper_command() is not None:
        return "piper"
    if settings.api_base:
        return "api"
    return "browser"


def where(settings: SpeechSettings | None = None) -> str:
    """For the web page: "server" (ask /api/speak), "browser" (speak itself) or "off"."""
    try:
        engine = choose_engine(settings or load_settings())
    except VoiceError:
        return "browser"
    return {"piper": "server", "api": "server"}.get(engine, engine)


# -- what to say ----------------------------------------------------------------------------

_FENCE = re.compile(r"```.*?(```|$)", re.DOTALL)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_URL = re.compile(r"https?://\S*[^\s.,;:!?)]")
_SENTENCE_END = re.compile(r"(?<=[.!?…:;])\s+")


def speakable(text: str, language: str | None = None, max_chars: int = MAX_CHARS) -> str:
    """An answer written for the screen, as it should be read aloud: no code, tables, URLs or
    Markdown marks, and cut at a sentence after `max_chars` with a note that the rest is on screen."""
    words = PLACEHOLDERS.get(_lang(language) or "es", PLACEHOLDERS["en"])
    text = _FENCE.sub(f"\n{words['code']}\n", text or "")
    lines, in_table = [], False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("|"):
            if not in_table:
                lines.append(words["table"])
            in_table = True
            continue
        in_table = False
        if not line or re.fullmatch(r"[-*_=]{3,}", line):
            continue
        line = re.sub(r"^#{1,6}\s+", "", line)
        line = re.sub(r"^(?:[-*+•]|\d+[.)])\s+", "", line)
        line = re.sub(r"^>\s?", "", line)
        if line and line[-1] not in ".!?…:;,)":
            line += "."
        lines.append(line)
    text = " ".join(lines)
    text = _IMAGE.sub("", text)
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"(\*\*|__|~~|\*|(?<!\w)_(?!\s))", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([.,;:!?])", r"\1", text)
    if len(text) > max_chars:
        cut = text[:max_chars]
        stop = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
        text = (cut[: stop + 1] if stop > max_chars // 3 else cut.rsplit(" ", 1)[0] + "…") + " " + words["rest"]
    return text


def sentences(text: str, longest: int = 260) -> list[str]:
    """Pieces to synthesize one after another: whole sentences, long ones split at commas."""
    pieces: list[str] = []
    for sentence in _SENTENCE_END.split(text.strip()):
        while len(sentence) > longest:
            cut = sentence.rfind(", ", 0, longest)
            cut = cut + 1 if cut > longest // 3 else sentence.rfind(" ", 0, longest)
            if cut <= 0:
                cut = longest
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            pieces.append(sentence)
    return pieces


# -- permissions by voice -----------------------------------------------------------------

VOICE_APPROVAL_MAX = 100  # longer commands are approved on screen, where they can be read whole
_PLAIN_COMMAND = re.compile(r"[A-Za-z0-9_\s\-./=:,@+%~'\"]+", re.ASCII)
# Not by voice even when short: they delete, move, overwrite, stop, reach outside, or run
# another command given as their argument (so what is read aloud isn't what decides).
_SCREEN_ONLY = re.compile(
    r"\b(rm|rmdir|unlink|mv|dd|truncate|shred|kill|pkill|killall|chmod|chown|chgrp|ln|tee|install|"
    r"curl|wget|scp|sftp|ftp|rsync|ssh|nc|ncat|netcat|socat|telnet|"
    r"sudo|doas|su|pkexec|runas|eval|exec|xargs|crontab|"
    r"docker|podman|kubectl|systemctl|service|npm\s+publish|twine|"
    r"git\s+(push|reset|clean|checkout|restore|rebase|branch\s+-D|stash\s+(drop|clear)|commit\s+--amend))\b"
    # In-place edits and deletes, and code given inline (python -c, perl -e, bash -c...): its
    # words aren't commands, so nothing above would see what it does.
    r"|\s-(exec|execdir|ok|okdir|delete)\b|\bsed\b.*\s-[A-Za-z]*i|--in-place\b"
    r"|\b(python[\d.]*|py|perl|ruby|node|deno|bun|php|lua|Rscript|osascript|bash|sh|zsh|dash|fish|ksh|pwsh|"
    r"powershell)\b.*\s-[A-Za-z]*[ceCE]\b|\bcmd\b.*\s/[cCkK]\b",
    re.ASCII,
)


def voice_approval(question: str, detail: str | None) -> str | None:
    """What Quark reads aloud for a permission that may be answered by voice, or None when it
    must be answered on screen. Only a short, single, plain shell command qualifies, and it is
    read whole, word for word: no summary that could differ from what runs. File edits, MCP
    calls, long or chained commands (`;`, `&&`, `|`, redirections, `$(...)`) and destructive
    ones (`rm`, `mv`, `sudo`, `git push`, `curl`...) always need the screen."""
    from .telegram import DANGEROUS_SHELL
    from .tools.shell import SHELL_QUESTION

    command = (detail or "").strip()
    if question != SHELL_QUESTION or not command or "\n" in command or len(command) > VOICE_APPROVAL_MAX:
        return None
    if not _PLAIN_COMMAND.fullmatch(command):
        return None
    # The shell joins quoted pieces into one word (r''m is rm): look at the words it runs.
    unquoted = command.replace("'", "").replace('"', "")
    for text in (command, unquoted):
        if DANGEROUS_SHELL.search(text) or _SCREEN_ONLY.search(text):
            return None
    return command


# -- Piper ------------------------------------------------------------------------------------


def download_voice(settings: SpeechSettings, language: str | None = None,
                   progress: Callable[[int, int], None] | None = None) -> Path:
    """Fetches a Piper voice (.onnx and its .json) unless it is already there."""
    target = settings.voice_path(language)
    if target is None:
        raise VoiceError(f'There is no default voice for "{language}": set "voice" in "speech".')
    config_file = target.with_suffix(".onnx.json")
    if target.is_file() and config_file.is_file():
        return target
    name = target.stem
    parts = name.split("-")
    if len(parts) < 3 or "_" not in parts[0]:
        raise VoiceError(f"The voice {target} doesn't exist, and {name!r} isn't a Piper voice name to download.")
    locale, quality = parts[0], parts[-1]
    url = VOICE_URL.format(lang=locale.split("_")[0], locale=locale, name="-".join(parts[1:-1]), quality=quality, voice=name)
    target.parent.mkdir(parents=True, exist_ok=True)
    for source, destination in ((url + ".json", config_file), (url, target)):
        partial = destination.with_name(destination.name + ".part")
        try:
            with httpx.stream("GET", source, follow_redirects=True, timeout=60.0) as response:
                response.raise_for_status()
                total = int(response.headers.get("content-length") or 0)
                done = 0
                with partial.open("wb") as out:
                    for chunk in response.iter_bytes(1 << 20):
                        out.write(chunk)
                        done += len(chunk)
                        if progress and destination == target:
                            progress(done, total)
            if total and done != total:
                raise VoiceError(f"The voice download stopped at {done} of {total} bytes. Try again.")
            partial.replace(destination)
        except httpx.HTTPError as exc:
            partial.unlink(missing_ok=True)
            raise VoiceError(f"Couldn't download the voice from {source}: {exc}") from exc
    return target


class PiperWorker:
    """One Piper process per voice, kept running: loading a voice takes a second or two, a
    sentence a fraction of that. Piper reads a line, writes one WAV file per line into a folder
    and logs its name; the worker waits for that line."""

    def __init__(self, command: list[str], voice: Path, speed: float = 1.0):
        self.folder = tempfile.mkdtemp(prefix="quark-piper-")
        args = [*command, "-m", str(voice), "-d", self.folder]
        if speed != 1.0:
            args += ["--length-scale", f"{1.0 / speed:.3f}"]
        self.process = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self.lines: queue.Queue = queue.Queue()
        self.log: list[str] = []
        self.lock = threading.Lock()
        self.used = time.monotonic()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stderr:
            self.lines.put(line.rstrip("\n"))
        self.lines.put(None)

    def alive(self) -> bool:
        return self.process.poll() is None

    def say(self, text: str, timeout: float = SYNTH_TIMEOUT) -> bytes:
        with self.lock:
            self.used = time.monotonic()
            if not self.alive():
                raise VoiceError(f"Piper stopped: {' '.join(self.log[-3:])[-300:]}")
            try:
                self.process.stdin.write(" ".join(text.split()) + "\n")
                self.process.stdin.flush()
            except OSError:  # it died since alive() (Windows says EINVAL, not a broken pipe)
                self.stop()
                raise VoiceError(f"Piper stopped: {' '.join(self.log[-3:])[-300:]}") from None
            deadline = time.monotonic() + timeout
            while True:
                try:
                    line = self.lines.get(timeout=max(0.1, deadline - time.monotonic()))
                except queue.Empty:
                    self.stop()
                    raise VoiceError("Piper took too long to answer.") from None
                if line is None:  # its output closed: make sure it's gone, so the next call starts another
                    self.stop()
                    raise VoiceError(f"Piper stopped: {' '.join(self.log[-3:])[-300:]}")
                found = re.search(r"Wrote (.+\.wav)\s*$", line)
                if not found:
                    self.log.append(line)
                    continue
                path = Path(found.group(1))
                if not path.is_absolute():
                    path = Path(self.folder) / path.name
                audio = path.read_bytes()
                path.unlink(missing_ok=True)
                self.used = time.monotonic()
                return audio

    def stop(self) -> None:
        if self.alive():
            try:
                self.process.stdin.close()
                self.process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                self.process.kill()
        shutil.rmtree(self.folder, ignore_errors=True)


_workers: dict[tuple[str, float], PiperWorker] = {}
_workers_lock = threading.Lock()


def _stop_all() -> None:
    with _workers_lock:
        for worker in _workers.values():
            worker.stop()
        _workers.clear()


atexit.register(_stop_all)


def _reap() -> None:
    while True:
        time.sleep(WORKER_IDLE / 5)
        with _workers_lock:
            for key, worker in list(_workers.items()):
                if time.monotonic() - worker.used > WORKER_IDLE and not worker.lock.locked():
                    worker.stop()
                    del _workers[key]


_reaper: threading.Thread | None = None


def _worker(settings: SpeechSettings, language: str | None) -> PiperWorker:
    global _reaper
    command = piper_command()
    if command is None:
        raise VoiceError("Piper isn't installed: `pip install piper-tts`.")
    voice = settings.voice_path(language)
    if voice is None or not (voice.is_file() and voice.with_suffix(".onnx.json").is_file()):
        voice = download_voice(settings, language)
    key = (str(voice), settings.speed)
    with _workers_lock:
        worker = _workers.get(key)
        if worker is None or not worker.alive():
            worker = _workers[key] = PiperWorker(command, voice, settings.speed)
        if _reaper is None:
            _reaper = threading.Thread(target=_reap, name="piper-reaper", daemon=True)
            _reaper.start()
    return worker


# -- speaking ---------------------------------------------------------------------------------


@dataclass
class Speech:
    audio: bytes
    mime: str
    engine: str
    seconds: float


def synthesize(text: str, settings: SpeechSettings | None = None, language: str | None = None) -> Speech:
    """`text` (already speakable) as audio. Raises VoiceError with a message for the user."""
    settings = settings or load_settings()
    text = " ".join(text.split())
    if not text:
        raise VoiceError("Nothing to say.")
    if len(text) > MAX_REQUEST_CHARS:
        raise VoiceError("Too much text to say at once.")
    engine = choose_engine(settings)
    language = _lang(settings.language) or _lang(language)
    started = time.monotonic()
    if engine == "piper":
        audio = _worker(settings, language).say(text)
        return Speech(audio, "audio/wav", engine, time.monotonic() - started)
    if engine == "api":
        return Speech(_api(text, settings), "audio/wav", engine, time.monotonic() - started)
    raise VoiceError("Quark speaks in the browser here (\"speech\": \"browser\")." if engine == "browser"
                     else "Quark's voice is turned off (\"speech\" in \"voice\").")


def _api(text: str, settings: SpeechSettings) -> bytes:
    headers = {"Authorization": f"Bearer {settings.api_key}"} if settings.api_key else {}
    payload = {"model": settings.api_model, "input": text, "voice": settings.api_voice, "response_format": "wav"}
    if settings.speed != 1.0:
        payload["speed"] = settings.speed
    try:
        response = httpx.post(f"{settings.api_base}/audio/speech", json=payload, headers=headers, timeout=120.0)
    except httpx.HTTPError as exc:
        raise VoiceError(f"The speech endpoint didn't answer: {exc}") from exc
    if response.status_code >= 400:
        raise VoiceError(f"The speech endpoint answered {response.status_code}: {response.text.strip()[:300]}")
    return response.content


def say_answer(text: str, settings: SpeechSettings | None = None, language: str | None = None) -> Speech:
    """A whole answer, made speakable, as one recording (Telegram's voice reply)."""
    settings = settings or load_settings()
    spoken = speakable(text, language or settings.language, settings.max_chars)
    parts = [synthesize(piece, settings, language) for piece in sentences(spoken)]
    if not parts:
        raise VoiceError("Nothing to say.")
    return Speech(join_wavs([p.audio for p in parts]), "audio/wav", parts[0].engine, sum(p.seconds for p in parts))


def join_wavs(chunks: list[bytes], pause: float = 0.25) -> bytes:
    """WAV files with the same format, one after another with a short pause between them."""
    import io
    import wave

    if len(chunks) == 1:
        return chunks[0]
    out = io.BytesIO()
    writer = None
    for chunk in chunks:
        with wave.open(io.BytesIO(chunk)) as part:
            if writer is None:
                writer = wave.open(out, "wb")
                writer.setparams(part.getparams())
                silence = b"\0" * int(part.getframerate() * pause) * part.getsampwidth() * part.getnchannels()
            else:
                writer.writeframes(silence)
            writer.writeframes(part.readframes(part.getnframes()))
    writer.close()
    return out.getvalue()


def to_ogg_opus(wav: bytes) -> bytes:
    """What Telegram plays as a voice note."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise VoiceError("Sending a voice note needs ffmpeg.")
    result = subprocess.run(
        [ffmpeg, "-nostdin", "-loglevel", "error", "-f", "wav", "-i", "-", "-c:a", "libopus", "-b:a", "32k", "-f", "ogg", "-"],
        input=wav,
        capture_output=True,
        timeout=120,
    )
    if result.returncode != 0 or not result.stdout:
        raise VoiceError(f"Couldn't encode the voice note: {result.stderr.decode(errors='replace').strip()[:200]}")
    return result.stdout


def speak_request(body: str) -> Speech:
    """POST /api/speak of `quark web`: {"text": "...", "language": "es"} -> audio."""
    import json

    try:
        request = json.loads(body or "{}")
        text = request.get("text")
    except (ValueError, AttributeError) as exc:
        raise VoiceError('Send {"text": "...", "language": "es"}.') from exc
    if not isinstance(text, str) or not text.strip():
        raise VoiceError("Nothing to say.")
    language = request.get("language") if isinstance(request.get("language"), str) else None
    return synthesize(text, load_settings(), language)
