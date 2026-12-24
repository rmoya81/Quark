"""Voice notes: speech to text for Telegram, the web and the phone app.

Three ways to turn a recording into text, chosen with "voice" in ~/.quark/config.json (or the
QUARK_VOICE_* environment variables):

- "local": whisper.cpp on this computer. Through its Python binding (``pip install
  "quark-ai[voice]"``, which brings pywhispercpp) or, without it, a ``whisper-cli`` binary on the
  PATH (``brew install whisper-cpp`` and similar). The model file is downloaded once into
  ~/.quark/voice/ (``quark voice setup``). Nothing leaves the computer.
- "api": an OpenAI-compatible ``/audio/transcriptions`` endpoint (OpenAI, Groq, a local
  speaches/LocalAI server...).
- "auto" (default): local when it is installed, otherwise the endpoint when it has a key.
- "off": voice notes stay files, as before.

Audio is decoded with the ``ffmpeg`` binary, or with PyAV when there is no ffmpeg.

Example::

    "voice": {"engine": "local", "model": "small", "language": "es"}
    "voice": {"engine": "api", "api_base": "https://api.groq.com/openai/v1",
              "api_key": "gsk_...", "api_model": "whisper-large-v3-turbo"}
"""

from __future__ import annotations

import atexit
import os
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

httpx = lazy_import("httpx")  # imported on first use, not at start: see quark/lazy.py

ENGINES = ("auto", "local", "api", "off")
DEFAULT_MODEL = "small"  # base is 3x faster but mishears Spanish; see docs/voice.md
MODELS = {  # whisper.cpp ggml models worth offering, with their download size in MB
    "tiny": 78,
    "base": 148,
    "small": 488,
    "medium": 1530,
    "large-v3-turbo-q5_0": 574,
    "large-v3-turbo": 1620,
}
MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-{name}.bin"
DEFAULT_API_BASE = "https://api.openai.com/v1"
DEFAULT_API_MODEL = "whisper-1"
SAMPLE_RATE = 16000
SILENCE_PEAK = 0.004  # RMS of the loudest 20 ms below this (about -48 dBFS): nobody spoke
MAX_SECONDS = 15 * 60  # longer recordings are cut: a voice note, not a meeting
API_TIMEOUT = 300.0
# Words that help whisper spell names it doesn't know. Passed as the initial prompt.
DEFAULT_PROMPT = "Quark"

# What whisper "hears" in silence or noise, learnt from its subtitle training data.
_HALLUCINATIONS = re.compile(
    r"^\W*(subt[ií]tulos (realizados|por) .*|subtitles by .*|thanks for watching!?|"
    r"gracias por ver(lo| el v[ií]deo)?|m[uú]sica|music|\[[^\]]*\]|\([^)]*\)|♪+)\W*$",
    re.IGNORECASE,
)


class VoiceError(Exception):
    """A recording could not be transcribed. The message is meant for the user."""


@dataclass
class VoiceSettings:
    engine: str = "auto"
    model: str = DEFAULT_MODEL  # a name from MODELS or the path of a ggml .bin file
    language: str | None = None  # "es", "en"..., "auto" = detect; None = the chat's or browser's language
    prompt: str = DEFAULT_PROMPT
    threads: int = 0  # 0 = all cores
    api_base: str = DEFAULT_API_BASE
    api_key: str | None = None
    api_model: str = DEFAULT_API_MODEL
    models_dir: Path = field(default_factory=lambda: config.CONFIG_DIR / "voice")

    @property
    def model_path(self) -> Path:
        given = Path(os.path.expanduser(self.model))
        if given.suffix == ".bin" or given.is_absolute() or os.sep in self.model:
            return given
        return self.models_dir / f"ggml-{self.model}.bin"


@dataclass
class Transcript:
    text: str
    engine: str  # "local" or "api"
    seconds: float  # time it took
    duration: float | None = None  # length of the audio, when known


def load_settings(saved: dict | None = None, env: dict | None = None) -> VoiceSettings:
    """Settings from config.json's "voice" (or `saved`) and the QUARK_VOICE_* variables."""
    env = os.environ if env is None else env
    data = (config.load_saved_config() if saved is None else saved).get("voice") or {}
    if isinstance(data, str):  # "voice": "off"
        data = {"engine": data}
    if not isinstance(data, dict):
        raise VoiceError('"voice" in ~/.quark/config.json must be an object, e.g. {"engine": "local"}.')
    settings = VoiceSettings()
    for key in ("engine", "model", "language", "prompt", "api_base", "api_key", "api_model", "threads"):
        value = env.get(f"QUARK_VOICE_{key.upper()}") or data.get(key)
        if value not in (None, ""):
            setattr(settings, key, int(value) if key == "threads" else str(value).strip())
    if data.get("models_dir"):
        settings.models_dir = Path(os.path.expanduser(str(data["models_dir"])))
    settings.engine = settings.engine.lower()
    if settings.engine not in ENGINES:
        raise VoiceError(f'Unknown voice engine "{settings.engine}". Use one of: {", ".join(ENGINES)}.')
    if settings.language and settings.language.lower() in ("auto", "detect"):
        settings.language = "auto"
    if settings.api_key is None:
        settings.api_key = env.get("QUARK_VOICE_API_KEY") or _key_for(settings.api_base, env)
    settings.api_base = settings.api_base.rstrip("/")
    return settings


def _key_for(api_base: str, env) -> str | None:
    host = httpx.URL(api_base).host if api_base else ""
    if host.endswith("groq.com"):
        return env.get("GROQ_API_KEY")
    if host.endswith("openai.com"):
        return env.get("OPENAI_API_KEY")
    return None


# -- what is available --------------------------------------------------------------------


def _binding_available() -> bool:
    try:
        import pywhispercpp  # noqa: F401
    except ImportError:
        return False
    return True


def _whisper_cli() -> str | None:
    return shutil.which("whisper-cli") or shutil.which("whisper-cpp")


def _numpy_available() -> bool:
    try:
        import numpy  # noqa: F401
    except ImportError:
        return False
    return True


def local_available() -> bool:
    return _binding_available() or (_whisper_cli() is not None and _numpy_available())


def api_available(settings: VoiceSettings) -> bool:
    if settings.api_key:
        return True
    host = httpx.URL(settings.api_base).host
    return host in ("localhost", "127.0.0.1", "::1")  # local servers need no key


def choose_engine(settings: VoiceSettings) -> str:
    """"local", "api" or "off" for these settings, or VoiceError saying what to install."""
    if settings.engine in ("off", "local", "api"):
        return settings.engine
    if local_available():
        return "local"
    if api_available(settings):
        return "api"
    raise VoiceError(
        "Voice notes need a speech-to-text engine. Install the local one with "
        '`pip install "quark-ai[voice]"` and run `quark voice setup`, or set "voice": '
        '{"engine": "api", "api_key": "..."} in ~/.quark/config.json.'
    )


def status(settings: VoiceSettings | None = None) -> dict:
    """What `quark voice status` shows."""
    settings = settings or load_settings()
    try:
        engine = choose_engine(settings)
        problem = None
    except VoiceError as exc:
        engine, problem = "none", str(exc)
    return {
        "configured": settings.engine,
        "engine": engine,
        "binding": _binding_available(),
        "whisper_cli": _whisper_cli(),
        "decoder": "ffmpeg" if shutil.which("ffmpeg") else ("pyav" if _pyav() else None),
        "model": settings.model,
        "model_path": str(settings.model_path),
        "model_ready": settings.model_path.is_file(),
        "language": settings.language or "the chat's or browser's language",
        "api_base": settings.api_base,
        "api_key": bool(settings.api_key),
        "problem": problem,
    }


# -- audio ------------------------------------------------------------------------------------


def _pyav():
    try:
        import av
    except ImportError:
        return None
    return av


def decode_audio(path: Path, max_seconds: int = MAX_SECONDS):
    """The recording as 16 kHz mono float32 samples (a numpy array)."""
    try:
        import numpy as np
    except ImportError as exc:
        raise VoiceError('Reading audio needs numpy: `pip install "quark-ai[voice]"`.') from exc

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        command = [ffmpeg, "-nostdin", "-loglevel", "error", "-i", str(path), "-t", str(max_seconds)]
        command += ["-vn", "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"]
        result = subprocess.run(command, capture_output=True, timeout=120)
        if result.returncode != 0:
            raise VoiceError(f"Couldn't read the audio: {result.stderr.decode(errors='replace').strip()[:300]}")
        return np.frombuffer(result.stdout, np.int16).astype(np.float32) / 32768.0
    av = _pyav()
    if av is None:
        raise VoiceError("Reading audio needs ffmpeg (or `pip install av`). Install it and try again.")
    try:
        chunks = []
        with av.open(str(path)) as container:
            resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
            total = 0
            for frame in container.decode(audio=0):
                for out in resampler.resample(frame):
                    chunk = out.to_ndarray().reshape(-1)
                    chunks.append(chunk)
                    total += len(chunk)
                if total >= max_seconds * SAMPLE_RATE:
                    break
            for out in resampler.resample(None):
                chunks.append(out.to_ndarray().reshape(-1))
    except (av.error.FFmpegError, ValueError, IndexError) as exc:
        raise VoiceError(f"Couldn't read the audio: {exc}") from exc
    samples = np.concatenate(chunks) if chunks else np.zeros(0, np.int16)
    return samples[: max_seconds * SAMPLE_RATE].astype(np.float32) / 32768.0


def is_silent(samples, threshold: float = SILENCE_PEAK) -> bool:
    """Whether the loudest stretch of the recording is still quiet enough to be no speech."""
    import numpy as np

    if len(samples) == 0:
        return True
    frame = SAMPLE_RATE // 50  # 20 ms
    usable = len(samples) // frame * frame
    if usable == 0:
        return float(np.abs(samples).max()) < threshold
    loudness = np.sqrt((samples[:usable].reshape(-1, frame) ** 2).mean(axis=1))
    return float(loudness.max()) < threshold


def _write_wav(samples, target: Path) -> None:
    import wave

    import numpy as np

    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    with wave.open(str(target), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm)


# -- models -----------------------------------------------------------------------------------


def download_model(
    settings: VoiceSettings, progress: Callable[[int, int], None] | None = None
) -> Path:
    """Fetches the ggml model into ~/.quark/voice/ unless it is already there."""
    target = settings.model_path
    if target.is_file():
        return target
    if settings.model not in MODELS:
        raise VoiceError(f"The voice model {target} doesn't exist. Use one of: {', '.join(MODELS)}.")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part")
    url = MODEL_URL.format(name=settings.model)
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=60.0) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length") or 0)
            done = 0
            with partial.open("wb") as out:
                for chunk in response.iter_bytes(1 << 20):
                    out.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
        if total and done != total:
            raise VoiceError(f"The model download stopped at {done} of {total} bytes. Try again.")
        partial.replace(target)
    except httpx.HTTPError as exc:
        partial.unlink(missing_ok=True)
        raise VoiceError(f"Couldn't download the voice model from {url}: {exc}") from exc
    return target


# -- engines ----------------------------------------------------------------------------------

_models: dict[tuple[str, int], object] = {}
atexit.register(_models.clear)  # free them while the binding can still do it
_model_lock = threading.Lock()  # one transcription at a time: each already uses every core


def _local_binding(samples, settings: VoiceSettings, language: str | None) -> str:
    from pywhispercpp.model import Model

    threads = settings.threads or os.cpu_count() or 4
    key = (str(settings.model_path), threads)
    model = _models.get(key)
    if model is None:
        model = Model(
            str(settings.model_path),
            n_threads=threads,
            print_progress=False,
            print_realtime=False,
            redirect_whispercpp_logs_to=None,
        )
        _models[key] = model
    options = {"initial_prompt": settings.prompt} if settings.prompt else {}
    segments = model.transcribe(samples, language=language or "", **options)
    return " ".join(segment.text.strip() for segment in segments)


def _local_cli(samples, settings: VoiceSettings, language: str | None) -> str:
    binary = _whisper_cli()
    if binary is None:
        raise VoiceError('No whisper.cpp found. Install it with `pip install "quark-ai[voice]"`.')
    with tempfile.TemporaryDirectory(prefix="quark-voice-") as folder:
        wav = Path(folder) / "note.wav"
        _write_wav(samples, wav)
        command = [binary, "-m", str(settings.model_path), "-f", str(wav), "-nt", "-np", "-l", language or "auto"]
        if settings.threads:
            command += ["-t", str(settings.threads)]
        if settings.prompt:
            command += ["--prompt", settings.prompt]
        result = subprocess.run(command, capture_output=True, timeout=MAX_SECONDS)
    if result.returncode != 0:
        raise VoiceError(f"whisper.cpp failed: {result.stderr.decode(errors='replace').strip()[-300:]}")
    return " ".join(line.strip() for line in result.stdout.decode(errors="replace").splitlines())


def _transcribe_local(path: Path, settings: VoiceSettings, language: str | None) -> tuple[str, float]:
    if not settings.model_path.is_file():
        download_model(settings)
    samples = decode_audio(path)
    duration = len(samples) / SAMPLE_RATE
    if duration < 0.3 or is_silent(samples):  # whisper would take seconds to invent something
        return "", duration
    with _model_lock:
        if _binding_available():
            return _local_binding(samples, settings, language), duration
        return _local_cli(samples, settings, language), duration


def _transcribe_api(path: Path, settings: VoiceSettings, language: str | None) -> str:
    if not api_available(settings):
        raise VoiceError(f'The transcription endpoint {settings.api_base} needs a key ("api_key" in "voice").')
    data = {"model": settings.api_model, "response_format": "json"}
    if language:
        data["language"] = language
    if settings.prompt:
        data["prompt"] = settings.prompt
    headers = {"Authorization": f"Bearer {settings.api_key}"} if settings.api_key else {}
    try:
        with path.open("rb") as audio:
            response = httpx.post(
                f"{settings.api_base}/audio/transcriptions",
                data=data,
                files={"file": (path.name, audio, "application/octet-stream")},
                headers=headers,
                timeout=API_TIMEOUT,
            )
    except httpx.HTTPError as exc:
        raise VoiceError(f"The transcription endpoint didn't answer: {exc}") from exc
    if response.status_code >= 400:
        detail = response.text.strip()[:300]
        raise VoiceError(f"The transcription endpoint answered {response.status_code}: {detail}")
    try:
        return str(response.json().get("text", ""))
    except ValueError:
        return response.text


def clean(text: str) -> str:
    """The transcript without whisper's noise: extra spaces and what it invents in silence."""
    text = re.sub(r"\s+", " ", text).strip()
    return "" if _HALLUCINATIONS.match(text) else text


def transcribe(path: Path | str, settings: VoiceSettings | None = None, language: str | None = None) -> Transcript:
    """Turns a recording (ogg/opus from Telegram, webm from a browser, m4a, mp3, wav...) into text.

    `language` is used when the settings don't fix one (e.g. the Telegram user's language).
    Raises VoiceError with a message for the user. An empty text means no speech was heard.
    """
    settings = settings or load_settings()
    path = Path(path)
    if settings.language == "auto":  # always detect it: twice as slow, but bilingual users want it
        language = None
    else:
        language = settings.language or language
    if language:
        language = language.split("-")[0].lower()
    engine = choose_engine(settings)
    if engine == "off":
        raise VoiceError("Voice notes are turned off (\"voice\" in ~/.quark/config.json).")
    started = time.monotonic()
    duration = None
    if engine == "local":
        text, duration = _transcribe_local(path, settings, language)
    else:
        text = _transcribe_api(path, settings, language)
    return Transcript(clean(text), engine, time.monotonic() - started, duration)


def enabled(settings: VoiceSettings | None = None) -> bool:
    """Whether voice notes should be transcribed at all (anything but "off" or a broken config)."""
    try:
        settings = settings or load_settings()
    except VoiceError:
        return False
    return settings.engine != "off"


# -- `quark voice` --------------------------------------------------------------------------


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser(
        "voice",
        help="Voice: see which speech-to-text and text-to-speech engines Quark uses, download "
        "their models, transcribe a recording or say a text.",
    )
    sub = parser.add_subparsers(dest="voice_command")
    sub.add_parser("status", help="Show the engine, the model and what is missing (the default).")
    setup = sub.add_parser("setup", help="Download the local whisper.cpp model (once).")
    setup.add_argument("--model", default=None, help=f"Model name ({', '.join(MODELS)}). Default: {DEFAULT_MODEL}.")
    setup.add_argument("--voice", default=None, help="Piper voice for Quark to speak with, e.g. es_ES-davefx-medium.")
    test = sub.add_parser("transcribe", help="Transcribe an audio file and show how long it took.")
    test.add_argument("file", help="ogg, opus, webm, m4a, mp3, wav...")
    test.add_argument("--language", default=None, help="Language code, e.g. es. Default: detect it.")
    say = sub.add_parser("say", help="Say a text with Quark's voice (Piper or the speech endpoint) into a WAV file.")
    say.add_argument("text", help="What to say. Markdown is read as Quark reads its answers.")
    say.add_argument("-o", "--output", default="quark-says.wav", help="WAV file to write (default quark-says.wav).")
    say.add_argument("--language", default=None, help="Language code, e.g. es (picks the default voice).")


def run(args) -> int:
    try:
        settings = load_settings()
        command = getattr(args, "voice_command", None) or "status"
        if command == "setup":
            return _run_setup(settings, args.model, args.voice)
        if command == "say":
            from . import speech

            spoken = speech.say_answer(args.text, language=args.language)
            Path(args.output).write_bytes(spoken.audio)
            print(f"{args.output} [{spoken.engine}: {spoken.seconds:.1f} s]")
            return 0
        if command == "transcribe":
            result = transcribe(args.file, settings, language=args.language)
            print(result.text or "(no speech heard)")
            length = f"{result.duration:.1f} s of audio, " if result.duration else ""
            print(f"[{result.engine}: {length}{result.seconds:.1f} s]", file=sys.stderr)
            return 0
        return _run_status(settings)
    except VoiceError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def _run_status(settings: VoiceSettings) -> int:
    info = status(settings)
    print(f"Engine:   {info['engine']} (configured: {info['configured']})")
    print(f"Local:    pywhispercpp {'yes' if info['binding'] else 'no'}, whisper-cli {info['whisper_cli'] or 'no'}")
    ready = "downloaded" if info["model_ready"] else "not downloaded yet: run `quark voice setup`"
    print(f"Model:    {info['model']}: {info['model_path']} ({ready})")
    print(f"Audio:    {info['decoder'] or 'nothing to read audio with: install ffmpeg'}")
    print(f"Language: {info['language']}")
    print(f"Endpoint: {info['api_base']} ({'with' if info['api_key'] else 'no'} key)")
    from . import speech

    try:
        spoken = speech.load_settings()
        engine = speech.choose_engine(spoken)
        voice = spoken.voice_path(settings.language)
        detail = {
            "piper": f"Piper, voice {voice} ({'downloaded' if voice and voice.is_file() else 'downloaded on first use'})",
            "api": f"{spoken.api_base} ({spoken.api_model}, {spoken.api_voice})",
            "browser": "the browser's own voices (install Piper for a local one: `pipx inject quark-ai piper-tts`)",
            "off": "off",
        }[engine]
    except VoiceError as exc:
        detail = f"not working: {exc}"
    print(f"Speech:   {detail}")
    if info["problem"]:
        print(f"\n{info['problem']}")
    return 0 if info["problem"] is None else 1


def _run_setup(settings: VoiceSettings, model: str | None, voice: str | None = None) -> int:
    from . import speech

    spoken = speech.load_settings()
    if voice:
        spoken.voice = voice
    has_piper = speech.piper_command() is not None
    if has_piper:
        path = speech.download_voice(spoken, settings.language if settings.language != "auto" else None)
        print(f"Quark's voice: {path}")
    if model:
        settings.model = model
    if not local_available():
        print(
            'The local speech-to-text engine isn\'t installed. Run `pip install "quark-ai[voice]"` (or, with pipx, '
            '`pipx inject quark-ai pywhispercpp numpy`) and then this command again.',
            file=sys.stderr,
        )
        return 0 if has_piper else 1
    if settings.model_path.is_file():
        print(f"The model is already there: {settings.model_path}")
        return 0
    last = [-1]

    def progress(done: int, total: int) -> None:
        percent = done * 100 // total if total else 0
        if percent != last[0]:
            last[0] = percent
            print(f"\rDownloading {settings.model}: {percent}% ({done >> 20} MB)", end="", file=sys.stderr)

    path = download_model(settings, progress)
    print(f"\nSaved to {path}")
    if model and model != DEFAULT_MODEL:
        print(f'Use it with "voice": {{"model": "{model}"}} in ~/.quark/config.json.')
    return 0


# -- the web and the app ----------------------------------------------------------------------

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # OpenAI's limit for one file, and plenty for a voice note
_UPLOAD_SUFFIXES = {"webm": ".webm", "ogg": ".ogg", "mp4": ".m4a", "mpeg": ".mp3", "wav": ".wav", "aac": ".aac"}


def transcribe_upload(body: str) -> dict:
    """POST /api/transcribe of `quark web`: {"audio": base64, "type": "audio/webm", "language": "es"}
    -> {"text", "engine", "seconds", "duration"}. Raises VoiceError for the page to show."""
    import base64
    import binascii
    import json

    try:
        request = json.loads(body or "{}")
        audio = base64.b64decode(request.get("audio") or "", validate=True)
    except (ValueError, AttributeError, binascii.Error) as exc:
        raise VoiceError("Send the recording as {\"audio\": base64, \"type\": mime type}.") from exc
    if not audio:
        raise VoiceError("The recording is empty.")
    if len(audio) > MAX_UPLOAD_BYTES:
        raise VoiceError("The recording is too long.")
    kind = str(request.get("type") or "").split(";")[0].split("/")[-1].lower()
    language = request.get("language") if isinstance(request.get("language"), str) else None
    settings = load_settings()
    with tempfile.TemporaryDirectory(prefix="quark-voice-") as folder:
        path = Path(folder) / f"note{_UPLOAD_SUFFIXES.get(kind, '.webm')}"
        path.write_bytes(audio)
        result = transcribe(path, settings, language=language)
    return {"text": result.text, "engine": result.engine, "seconds": round(result.seconds, 2), "duration": result.duration}


def ready() -> bool:
    """Whether a voice note recorded now could be transcribed (for showing the microphone)."""
    try:
        return choose_engine(load_settings()) != "off"
    except VoiceError:
        return False
