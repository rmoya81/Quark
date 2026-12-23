import base64
import json
import os
import shutil
import subprocess
import threading
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np
import pytest

from quark import voice
from quark.providers.base import CompletionResult

from test_telegram import OWNER, make_bridge, run_until
from test_webui import request, server  # noqa: F401 - the `server` fixture

HERE = Path(__file__).parent


# -- settings -----------------------------------------------------------------------------


def test_settings_come_from_config_and_the_environment_wins(tmp_path):
    saved = {"voice": {"engine": "LOCAL", "model": "base", "language": "es", "threads": 2, "models_dir": str(tmp_path)}}
    settings = voice.load_settings(saved, env={"QUARK_VOICE_MODEL": "tiny"})
    assert (settings.engine, settings.model, settings.language, settings.threads) == ("local", "tiny", "es", 2)
    assert settings.model_path == tmp_path / "ggml-tiny.bin"
    assert voice.load_settings({"voice": "off"}, env={}).engine == "off"
    assert voice.load_settings({"voice": {"language": "Auto"}}, env={}).language == "auto"
    custom = voice.load_settings({"voice": {"model": "~/models/ggml-es.bin"}}, env={})
    assert custom.model_path == Path(os.path.expanduser("~/models/ggml-es.bin"))
    with pytest.raises(voice.VoiceError, match="Unknown voice engine"):
        voice.load_settings({"voice": {"engine": "magic"}}, env={})
    with pytest.raises(voice.VoiceError, match="must be an object"):
        voice.load_settings({"voice": 3}, env={})


def test_the_endpoints_key_is_found_by_its_host():
    groq = voice.load_settings({"voice": {"api_base": "https://api.groq.com/openai/v1/"}}, env={"GROQ_API_KEY": "g"})
    assert (groq.api_key, groq.api_base) == ("g", "https://api.groq.com/openai/v1")
    assert voice.load_settings({}, env={"OPENAI_API_KEY": "o"}).api_key == "o"
    assert voice.load_settings({}, env={"OPENAI_API_KEY": "o", "QUARK_VOICE_API_KEY": "q"}).api_key == "q"
    other = voice.load_settings({"voice": {"api_base": "https://example.net/v1"}}, env={"OPENAI_API_KEY": "o"})
    assert other.api_key is None  # never send the OpenAI key to another host


def test_auto_prefers_local_then_an_endpoint_with_a_key_and_explains_otherwise(monkeypatch):
    monkeypatch.setattr(voice, "local_available", lambda: True)
    assert voice.choose_engine(voice.load_settings({}, env={})) == "local"
    monkeypatch.setattr(voice, "local_available", lambda: False)
    assert voice.choose_engine(voice.load_settings({}, env={"OPENAI_API_KEY": "k"})) == "api"
    local_server = voice.load_settings({"voice": {"api_base": "http://localhost:8000/v1"}}, env={})
    assert voice.choose_engine(local_server) == "api"
    with pytest.raises(voice.VoiceError, match=r"quark-ai\[voice\]"):
        voice.choose_engine(voice.load_settings({}, env={}))
    assert voice.choose_engine(voice.load_settings({"voice": "off"}, env={})) == "off"


# -- text and audio -------------------------------------------------------------------------


def test_whispers_inventions_in_silence_are_dropped_but_real_words_stay():
    for invented in ("Subtítulos realizados por la comunidad de Amara.org", "[Música]", "(risas)", "♪♪", " [BLANK_AUDIO] "):
        assert voice.clean(invented) == "", invented
    for real in ("Gracias.", "Thank you", "  Crea  una rama\nnueva. ", "música de fondo no, quita la música"):
        assert voice.clean(real) == " ".join(real.split())


def test_silence_is_told_apart_from_speech():
    t = np.arange(voice.SAMPLE_RATE) / voice.SAMPLE_RATE
    assert voice.is_silent(np.zeros(voice.SAMPLE_RATE, np.float32))
    assert voice.is_silent(np.random.default_rng(1).normal(0, 0.0005, voice.SAMPLE_RATE).astype(np.float32))
    quiet_voice = 0.03 * np.sin(2 * np.pi * 220 * t)
    assert not voice.is_silent(quiet_voice.astype(np.float32))
    assert voice.is_silent(np.zeros(0, np.float32))


def write_tone(path: Path, seconds=1.0, rate=48000, amplitude=0.3):
    t = np.arange(int(seconds * rate)) / rate
    pcm = (amplitude * np.sin(2 * np.pi * 440 * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm.tobytes())


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_any_recording_is_decoded_to_16k_mono_and_long_ones_are_cut(tmp_path):
    wav = tmp_path / "tone.wav"
    write_tone(wav, seconds=2.0)
    ogg = tmp_path / "tone.ogg"  # what Telegram sends
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(wav), "-c:a", "libopus", str(ogg)], check=True)
    samples = voice.decode_audio(ogg)
    assert samples.dtype == np.float32 and abs(len(samples) / voice.SAMPLE_RATE - 2.0) < 0.1
    assert 0.2 < np.abs(samples).max() < 0.4
    assert abs(len(voice.decode_audio(wav, max_seconds=1)) - voice.SAMPLE_RATE) < 200
    (tmp_path / "bad.ogg").write_bytes(b"not audio")
    with pytest.raises(voice.VoiceError, match="Couldn't read the audio"):
        voice.decode_audio(tmp_path / "bad.ogg")


def test_without_ffmpeg_pyav_reads_it_or_the_user_is_told(tmp_path, monkeypatch):
    wav = tmp_path / "tone.wav"
    write_tone(wav)
    real_which = shutil.which
    monkeypatch.setattr(voice.shutil, "which", lambda name: None if name == "ffmpeg" else real_which(name))
    if voice._pyav() is None:
        with pytest.raises(voice.VoiceError, match="needs ffmpeg"):
            voice.decode_audio(wav)
    else:
        assert abs(len(voice.decode_audio(wav)) - voice.SAMPLE_RATE) < 400


# -- the endpoint ---------------------------------------------------------------------------


class FakeTranscriptions:
    """An OpenAI-compatible /audio/transcriptions that records what it got."""

    def __init__(self, text="hola desde el servidor", status=200):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests.append((self.path, dict(self.headers), body))
                answer = json.dumps({"text": text} if status == 200 else {"error": "bad key"}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def endpoint():
    server = FakeTranscriptions()
    yield server
    server.close()


def test_the_endpoint_gets_the_file_model_language_and_key(tmp_path, endpoint):
    note = tmp_path / "note.ogg"
    note.write_bytes(b"OggS fake opus")
    settings = voice.load_settings({"voice": {"engine": "api", "api_base": endpoint.base, "api_key": "sk-1"}}, env={})
    result = voice.transcribe(note, settings, language="es-ES")
    assert (result.text, result.engine) == ("hola desde el servidor", "api")
    path, headers, body = endpoint.requests[0]
    assert path == "/v1/audio/transcriptions" and headers["Authorization"] == "Bearer sk-1"
    assert b'name="model"\r\n\r\nwhisper-1' in body and b'name="language"\r\n\r\nes' in body
    assert b'filename="note.ogg"' in body and b"OggS fake opus" in body
    assert b'name="prompt"\r\n\r\nQuark' in body
    settings.language = "auto"  # detect it, whatever the chat's language
    voice.transcribe(note, settings, language="en")
    assert b'name="language"' not in endpoint.requests[1][2]
    settings.language = "es"  # the config wins over the chat's language
    voice.transcribe(note, settings, language="en")
    assert b'name="language"\r\n\r\nes' in endpoint.requests[2][2]


def test_endpoint_errors_are_explained(tmp_path):
    server = FakeTranscriptions(status=401)
    try:
        note = tmp_path / "n.ogg"
        note.write_bytes(b"x")
        settings = voice.load_settings({"voice": {"engine": "api", "api_base": server.base, "api_key": "bad"}}, env={})
        with pytest.raises(voice.VoiceError, match="answered 401"):
            voice.transcribe(note, settings)
    finally:
        server.close()
    nobody = voice.load_settings({"voice": {"engine": "api", "api_base": "http://127.0.0.1:9/v1"}}, env={})
    with pytest.raises(voice.VoiceError, match="didn't answer"):
        voice.transcribe(note, nobody)


def test_web_uploads_are_checked_and_transcribed(monkeypatch, endpoint):
    settings = voice.load_settings({"voice": {"engine": "api", "api_base": endpoint.base, "api_key": "k"}}, env={})
    monkeypatch.setattr(voice, "load_settings", lambda: settings)
    body = json.dumps({"audio": base64.b64encode(b"webm bytes").decode(), "type": "audio/webm;codecs=opus", "language": "es"})
    heard = voice.transcribe_upload(body)
    assert heard["text"] == "hola desde el servidor" and heard["engine"] == "api"
    assert b'filename="note.webm"' in endpoint.requests[0][2]
    for bad in ("", "{}", '{"audio": "%%%"}', "[1]"):
        with pytest.raises(voice.VoiceError):
            voice.transcribe_upload(bad)


def test_turned_off_means_an_error_not_a_guess(tmp_path):
    note = tmp_path / "n.ogg"
    note.write_bytes(b"x")
    with pytest.raises(voice.VoiceError, match="turned off"):
        voice.transcribe(note, voice.load_settings({"voice": "off"}, env={}))


# -- the local engine ---------------------------------------------------------------------


def test_the_model_is_downloaded_once_and_a_cut_download_leaves_nothing(tmp_path, monkeypatch):
    payload = b"ggml" * 1000

    class Response:
        def __init__(self, total):
            self.headers = {"content-length": str(total)}

        def raise_for_status(self):
            pass

        def iter_bytes(self, size):
            yield payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    calls = []
    monkeypatch.setattr(voice.httpx, "stream", lambda method, url, **kw: calls.append(url) or Response(len(payload)))
    settings = voice.load_settings({"voice": {"model": "tiny", "models_dir": str(tmp_path)}}, env={})
    seen = []
    path = voice.download_model(settings, lambda done, total: seen.append((done, total)))
    assert path.read_bytes() == payload and seen[-1] == (len(payload), len(payload))
    assert calls == [voice.MODEL_URL.format(name="tiny")]
    voice.download_model(settings)
    assert len(calls) == 1  # already there

    monkeypatch.setattr(voice.httpx, "stream", lambda method, url, **kw: Response(len(payload) * 2))
    settings.model = "base"
    with pytest.raises(voice.VoiceError, match="stopped"):
        voice.download_model(settings)
    assert not settings.model_path.exists()
    settings.model = "huge-imaginary"
    with pytest.raises(voice.VoiceError, match="Use one of"):
        voice.download_model(settings)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_silence_never_reaches_whisper(tmp_path, monkeypatch):
    wav = tmp_path / "silence.wav"
    write_tone(wav, amplitude=0.0)
    settings = voice.load_settings({"voice": {"engine": "local", "models_dir": str(tmp_path)}}, env={})
    settings.model_path.write_bytes(b"model")
    monkeypatch.setattr(voice, "_local_binding", lambda *a: pytest.fail("whisper was called"))
    monkeypatch.setattr(voice, "_local_cli", lambda *a: pytest.fail("whisper was called"))
    result = voice.transcribe(wav, settings)
    assert result.text == "" and result.duration == pytest.approx(1.0, abs=0.05)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_whisper_cli_is_used_without_the_python_binding(tmp_path, monkeypatch):
    wav = tmp_path / "tone.wav"
    write_tone(wav)
    fake = tmp_path / "whisper-cli"
    fake.write_text('#!/bin/sh\necho "$@" > "$(dirname "$0")/args"\necho " Hola,"\necho " qué tal."\n')
    fake.chmod(0o755)
    monkeypatch.setattr(voice, "_binding_available", lambda: False)
    monkeypatch.setattr(voice, "_whisper_cli", lambda: str(fake))
    settings = voice.load_settings({"voice": {"engine": "auto", "models_dir": str(tmp_path), "threads": 3}}, env={})
    settings.model_path.write_bytes(b"model")
    result = voice.transcribe(wav, settings, language="es")
    assert (result.text, result.engine) == ("Hola, qué tal.", "local")
    args = (tmp_path / "args").read_text()
    assert f"-m {settings.model_path}" in args and "-l es" in args and "-t 3" in args and "--prompt Quark" in args


# -- `quark voice` ------------------------------------------------------------------------


def test_status_says_what_is_missing(monkeypatch, capsys):
    monkeypatch.setattr(voice, "local_available", lambda: False)
    monkeypatch.setattr(voice, "_binding_available", lambda: False)
    monkeypatch.setattr(voice, "_whisper_cli", lambda: None)
    monkeypatch.setattr(voice.config, "load_saved_config", lambda: {})
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("QUARK_VOICE_API_KEY", raising=False)
    from quark.cli import main

    assert main(["voice"]) == 1
    out = capsys.readouterr().out
    assert "Engine:   none" in out and "quark-ai[voice]" in out


# -- Telegram ---------------------------------------------------------------------------------


def voice_bridge(tmp_path, monkeypatch, responses, settings, transcribe=None):
    monkeypatch.chdir(tmp_path)  # no read_file tool: the workspace is the current folder
    monkeypatch.setattr(voice, "load_settings", lambda *a, **k: settings)
    from quark import speech  # Quark's own voice stays quiet here (see test_speech.py)

    monkeypatch.setattr(speech, "load_settings", lambda *a, **k: speech.SpeechSettings(engine="off"))
    if transcribe is not None:
        monkeypatch.setattr(voice, "transcribe", transcribe)
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, responses)
    api.files = {"v1": b"OggS voice", "v2": b"OggS second"}
    return bridge, api, agent


def test_a_voice_note_reaches_the_agent_as_text(tmp_path, monkeypatch, endpoint):
    settings = voice.load_settings({"voice": {"engine": "api", "api_base": endpoint.base, "api_key": "k"}}, env={})
    bridge, api, agent = voice_bridge(tmp_path, monkeypatch, [CompletionResult(content="done")], settings)
    api.push_message(voice={"file_id": "v1", "file_size": 10, "duration": 2, "mime_type": "audio/ogg"}, caption="")
    bridge.poll_once(timeout=0)
    bridge.voice_notes.wait()
    run_until(bridge, api, lambda: any("done" in e for e in api.edits()))
    assert agent.session.messages[0].content == "hola desde el servidor"
    assert "🎤 Listening…" in api.sent() and "🎤 hola desde el servidor" in api.edits()
    assert (tmp_path / "telegram-uploads" / "voice.ogg").read_bytes() == b"OggS voice"
    assert not any(s.startswith("📎") for s in api.sent())  # no "saved to" noise for a voice note
    assert b'name="language"\r\n\r\nen' in endpoint.requests[0][2]  # the chat's language


def test_voice_notes_keep_their_order_and_silence_is_reported(tmp_path, monkeypatch):
    heard = {"voice.ogg": "primero", "voice-1.ogg": ""}
    settings = voice.load_settings({"voice": {"engine": "api", "api_key": "k"}}, env={})

    def fake(path, settings, language=None):
        return voice.Transcript(heard[Path(path).name], "api", 0.1)

    bridge, api, agent = voice_bridge(tmp_path, monkeypatch, [CompletionResult(content="ok")], settings, fake)
    api.push_message(voice={"file_id": "v1", "file_size": 10})
    api.push_message(voice={"file_id": "v2", "file_size": 10})
    bridge.poll_once(timeout=0)
    bridge.voice_notes.wait()
    run_until(bridge, api, lambda: any("ok" in e for e in api.edits()))
    assert [m.content for m in agent.session.messages if m.role == "user"] == ["primero"]
    assert "🎤 I couldn't hear anything in that recording." in api.edits()


def test_a_caption_goes_first_and_a_failure_passes_the_file_on(tmp_path, monkeypatch):
    settings = voice.load_settings({"voice": {"engine": "api", "api_key": "k"}}, env={})

    def broken(path, settings, language=None):
        raise voice.VoiceError("boom")

    bridge, api, agent = voice_bridge(tmp_path, monkeypatch, [CompletionResult(content="ok")], settings, broken)
    api.push_message(audio={"file_id": "v1", "file_size": 10, "file_name": "meeting.m4a"}, caption="resume esto")
    bridge.poll_once(timeout=0)
    bridge.voice_notes.wait()
    run_until(bridge, api, lambda: any("ok" in e for e in api.edits()))
    assert agent.session.messages[0].content == "resume esto\n\n[Voice note from Telegram: telegram-uploads/meeting.m4a]"
    assert any("couldn't transcribe it: boom" in e for e in api.edits())


def test_without_an_engine_the_user_is_told_once_and_the_file_still_arrives(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "local_available", lambda: False)
    settings = voice.load_settings({}, env={})
    bridge, api, agent = voice_bridge(tmp_path, monkeypatch, [CompletionResult(content="a"), CompletionResult(content="b")], settings)
    api.push_message(voice={"file_id": "v1", "file_size": 10})
    bridge.poll_once(timeout=0)
    bridge.voice_notes.wait()
    run_until(bridge, api, lambda: any(e == "a" for e in api.edits()))
    api.push_message(voice={"file_id": "v2", "file_size": 10})
    bridge.poll_once(timeout=0)
    bridge.voice_notes.wait()
    run_until(bridge, api, lambda: any(e == "b" for e in api.edits()))
    assert sum("aren't set up" in s for s in api.sent()) == 1
    assert agent.session.messages[0].content == "[Voice note from Telegram: telegram-uploads/voice.ogg]"


def test_voice_off_keeps_the_old_behaviour(tmp_path, monkeypatch):
    settings = voice.load_settings({"voice": "off"}, env={})
    bridge, api, agent = voice_bridge(tmp_path, monkeypatch, [CompletionResult(content="ok")], settings)
    api.push_message(voice={"file_id": "v1", "file_size": 10})
    run_until(bridge, api, lambda: any("ok" in e for e in api.edits()))
    assert agent.session.messages[0].content == "[File from Telegram: telegram-uploads/voice.ogg]"


# -- quark web -------------------------------------------------------------------------------


def test_the_web_page_learns_whether_it_can_offer_the_microphone(server, monkeypatch):  # noqa: F811
    monkeypatch.setattr("quark.webui.voice_ready", lambda: True)
    _, res = request(server, "GET", "/")
    assert '"voice": true' in res.read().decode()
    monkeypatch.setattr("quark.webui.voice_ready", lambda: False)
    _, res = request(server, "GET", "/")
    assert '"voice": false' in res.read().decode()


def test_the_web_transcribes_a_recording_for_its_owner_only(server, monkeypatch, endpoint):  # noqa: F811
    settings = voice.load_settings({"voice": {"engine": "api", "api_base": endpoint.base, "api_key": "k"}}, env={})
    monkeypatch.setattr(voice, "load_settings", lambda: settings)
    body = json.dumps({"audio": base64.b64encode(b"webm").decode(), "type": "audio/webm"})
    port = server.server_address[1]
    origin = {"Origin": f"http://127.0.0.1:{port}"}
    _, res = request(server, "POST", "/api/transcribe", body, origin)
    assert res.status == 200 and json.loads(res.read())["text"] == "hola desde el servidor"
    _, res = request(server, "POST", "/api/transcribe", body, origin, cookie=False)
    assert res.status == 401
    _, res = request(server, "POST", "/api/transcribe", body, {"Origin": "https://evil.example"})
    assert res.status == 403
    _, res = request(server, "POST", "/api/transcribe", "{}", origin)
    assert res.status == 422 and b"empty" in res.read()
    assert len(endpoint.requests) == 1


# -- real whisper (only where the model is installed) -------------------------------------

REAL_MODEL = os.environ.get("QUARK_VOICE_TEST_MODEL")  # e.g. ~/.quark/voice/ggml-small.bin
REAL_AUDIO = os.environ.get("QUARK_VOICE_TEST_AUDIO")  # a Spanish recording


@pytest.mark.skipif(not (REAL_MODEL and REAL_AUDIO), reason="set QUARK_VOICE_TEST_MODEL and QUARK_VOICE_TEST_AUDIO")
def test_real_whisper_transcribes_spanish():
    settings = voice.load_settings({"voice": {"engine": "local", "model": REAL_MODEL}}, env={})
    result = voice.transcribe(REAL_AUDIO, settings, language="es")
    assert result.engine == "local" and len(result.text.split()) >= 3
