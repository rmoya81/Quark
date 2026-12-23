import io
import json
import os
import shutil
import sys
import wave
from pathlib import Path

import pytest

from quark import speech, voice
from quark.providers.base import CompletionResult
from quark.voice import VoiceError

from test_telegram import make_bridge, run_until
from test_voice import FakeTranscriptions  # noqa: F401 - reused below
from test_webui import request, server  # noqa: F401 - the `server` fixture


def tone_wav(seconds=0.2, rate=22050) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x10\x00" * int(seconds * rate))
    return out.getvalue()


# -- settings -----------------------------------------------------------------------------


def test_settings_live_inside_voice_and_the_environment_wins(tmp_path):
    saved = {"voice": {"language": "es", "speech": {"engine": "PIPER", "voice": "es_MX-claude-high", "speed": 1.2,
                                                    "voices_dir": str(tmp_path)}}}
    settings = speech.load_settings(saved, env={"QUARK_SPEECH_SPEED": "0.9"})
    assert (settings.engine, settings.voice, settings.speed, settings.language) == ("piper", "es_MX-claude-high", 0.9, "es")
    assert settings.voice_path("en") == tmp_path / "es_MX-claude-high.onnx"  # a chosen voice is used for all
    default = speech.load_settings({}, env={})
    assert default.voice_path("en-GB").name == "en_US-lessac-medium.onnx"
    assert default.voice_path(None).name == "es_ES-davefx-medium.onnx"
    assert default.voice_path("xx") is None
    assert speech.load_settings({"voice": "off"}, env={}).engine == "off"  # voice off silences Quark too
    assert speech.load_settings({"voice": {"engine": "off", "speech": {"engine": "browser"}}}, env={}).engine == "browser"
    with pytest.raises(VoiceError, match="Unknown speech engine"):
        speech.load_settings({"voice": {"speech": {"engine": "sing"}}}, env={})
    with pytest.raises(VoiceError, match="0.5 to 2.0"):
        speech.load_settings({"voice": {"speech": {"speed": 5}}}, env={})


def test_auto_is_piper_then_a_configured_endpoint_then_the_browser(monkeypatch):
    monkeypatch.setattr(speech, "piper_command", lambda: ["piper"])
    assert speech.choose_engine(speech.load_settings({}, env={})) == "piper"
    assert speech.where(speech.load_settings({}, env={})) == "server"
    monkeypatch.setattr(speech, "piper_command", lambda: None)
    with_api = speech.load_settings({"voice": {"speech": {"api_base": "http://localhost:8880/v1/"}}}, env={})
    assert speech.choose_engine(with_api) == "api" and with_api.api_base == "http://localhost:8880/v1"
    plain = speech.load_settings({}, env={"OPENAI_API_KEY": "sk"})
    assert speech.choose_engine(plain) == "browser"  # never spends a paid quota unasked
    assert speech.where(plain) == "browser"
    assert speech.where(speech.load_settings({"voice": {"speech": "off"}}, env={})) == "off"
    with pytest.raises(VoiceError, match="pipx inject quark-ai piper-tts"):
        speech.choose_engine(speech.load_settings({"voice": {"speech": {"engine": "piper"}}}, env={}))
    assert speech.where(speech.load_settings({"voice": {"speech": {"engine": "piper"}}}, env={})) == "browser"
    openai = speech.load_settings({"voice": {"speech": {"api_base": "https://api.openai.com/v1"}}}, env={"OPENAI_API_KEY": "sk"})
    assert openai.api_key == "sk"


# -- what is said -------------------------------------------------------------------------


def test_answers_are_read_without_code_tables_urls_or_markdown():
    answer = (
        "## Resumen\n\nHe cambiado **dos** archivos:\n\n- `voice.py`: la voz\n- los tests\n\n"
        "```python\nprint('secret')\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n"
        "Mira [la guía](https://x.y/z), o https://example.com/a. ![logo](l.png) ¿Lo subo?"
    )
    said = speech.speakable(answer, "es")
    assert said == (
        "Resumen. He cambiado dos archivos: voice.py: la voz. los tests. Te dejo el código en pantalla. "
        "Hay una tabla en pantalla. Mira la guía, o. ¿Lo subo?"
    )
    assert "print" not in said and "http" not in said and "|" not in said
    assert speech.speakable("```\ncode\n```", "en") == "The code is on screen."


def test_long_answers_are_cut_at_a_sentence():
    text = " ".join(f"Frase número {i} del texto." for i in range(200))
    said = speech.speakable(text, "es", max_chars=200)
    assert said.endswith("del texto. El resto lo tienes en pantalla.") and len(said) < 260


def test_sentences_are_split_and_long_ones_cut_at_commas():
    assert speech.sentences("Hola. ¿Qué tal? Bien: gracias") == ["Hola.", "¿Qué tal?", "Bien:", "gracias"]
    long = ", ".join(["una parte bastante larga de la frase"] * 20) + "."
    pieces = speech.sentences(long, longest=120)
    assert all(len(p) <= 120 for p in pieces) and " ".join(pieces) == long


def test_wavs_are_joined_with_a_pause():
    one, two = tone_wav(0.1), tone_wav(0.2)
    joined = speech.join_wavs([one, two], pause=0.25)
    with wave.open(io.BytesIO(joined)) as w:
        assert w.getnframes() == int(0.1 * 22050) + int(0.25 * 22050) + int(0.2 * 22050)
    assert speech.join_wavs([one]) == one


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_telegram_gets_ogg_opus():
    assert speech.to_ogg_opus(tone_wav(0.5))[:4] == b"OggS"
    with pytest.raises(VoiceError, match="Couldn't encode"):
        speech.to_ogg_opus(b"not a wav")


# -- Piper --------------------------------------------------------------------------------

FAKE_PIPER = r"""
import sys, wave, os, time
args = sys.argv[1:]
folder = args[args.index("-d") + 1]
model = args[args.index("-m") + 1]
open(os.path.join(folder, "args"), "w", encoding="utf-8").write(" ".join(args))
print("INFO:piper:loading " + model, file=sys.stderr, flush=True)
for n, line in enumerate(sys.stdin.buffer):  # UTF-8, like the real Piper, whatever the locale
    line = line.decode("utf-8")
    text = line.strip()
    if text == "crash":
        print("RuntimeError: boom", file=sys.stderr, flush=True)
        sys.exit(1)
    path = os.path.join(folder, f"{n}.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050)
        w.writeframes(text.encode() + b"\0" * (len(text) % 2))
    print(f"INFO:__main__:Wrote {path}", file=sys.stderr, flush=True)
"""


@pytest.fixture
def fake_piper(tmp_path, monkeypatch):
    script = tmp_path / "fake_piper.py"
    script.write_text(FAKE_PIPER, encoding="utf-8")
    monkeypatch.setattr(speech, "piper_command", lambda: [sys.executable, str(script)])
    voices = tmp_path / "voices"
    voices.mkdir()
    for name in speech.DEFAULT_VOICES.values():  # else a test would download the real voice
        (voices / f"{name}.onnx").write_bytes(b"onnx")
        (voices / f"{name}.onnx.json").write_text("{}")

    def no_network(*a, **k):
        raise AssertionError("a test tried to download a voice")

    monkeypatch.setattr(speech.httpx, "stream", no_network)
    yield speech.load_settings({"voice": {"speech": {"engine": "piper", "voices_dir": str(voices)}}}, env={})
    speech._stop_all()


def frames(audio: bytes) -> bytes:
    with wave.open(io.BytesIO(audio)) as w:
        return w.readframes(w.getnframes())


def test_one_piper_process_says_one_sentence_after_another(fake_piper):
    first = speech.synthesize("Hola  Rubén,\nya está.", fake_piper, "es")
    second = speech.synthesize("Otra frase.", fake_piper, "es")
    assert first.engine == "piper" and first.mime == "audio/wav"
    assert frames(first.audio).rstrip(b"\0") == "Hola Rubén, ya está.".encode()
    assert frames(second.audio).rstrip(b"\0") == b"Otra frase."
    assert len(speech._workers) == 1
    worker = next(iter(speech._workers.values()))
    assert not any(Path(worker.folder).glob("*.wav"))  # each file is removed once read
    fake_piper.speed = 1.25
    speech.synthesize("Más rápido.", fake_piper, "es")
    assert len(speech._workers) == 2
    newest = list(speech._workers.values())[-1]
    assert "--length-scale 0.800" in (Path(newest.folder) / "args").read_text()


def test_a_crashed_piper_is_explained_and_replaced(fake_piper):
    with pytest.raises(VoiceError, match="Piper stopped: .*boom"):
        speech.synthesize("crash", fake_piper, "es")
    assert frames(speech.synthesize("De nuevo.", fake_piper, "es").audio).rstrip(b"\0") == b"De nuevo."


def test_a_whole_answer_becomes_one_recording(fake_piper):
    spoken = speech.say_answer("Primera frase. Segunda frase.\n\n```\ncode\n```", fake_piper, "es")
    audio = frames(spoken.audio)
    assert b"Primera frase." in audio and b"Segunda frase." in audio and b"Te dejo el c" in audio
    assert b"code" not in audio.replace(b"c\xc3\xb3digo", b"")


def test_voices_are_downloaded_with_their_config(tmp_path, monkeypatch):
    urls = []

    class Response:
        def __init__(self, body):
            self.body = body
            self.headers = {"content-length": str(len(body))}

        def raise_for_status(self):
            pass

        def iter_bytes(self, size):
            yield self.body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    monkeypatch.setattr(speech.httpx, "stream", lambda m, url, **kw: urls.append(url) or Response(url.encode()))
    settings = speech.load_settings({"voice": {"speech": {"voice": "en_US-hfc_female-medium", "voices_dir": str(tmp_path)}}}, env={})
    path = speech.download_voice(settings)
    base = "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/hfc_female/medium/en_US-hfc_female-medium.onnx"
    assert urls == [base + ".json", base]
    assert path.read_bytes() == base.encode() and path.with_suffix(".onnx.json").is_file()
    speech.download_voice(settings)
    assert len(urls) == 2
    settings.voice = "my-voice"
    with pytest.raises(VoiceError, match="isn't a Piper voice name"):
        speech.download_voice(settings)
    with pytest.raises(VoiceError, match="no default voice"):
        speech.download_voice(speech.load_settings({"voice": {"speech": {"voices_dir": str(tmp_path)}}}, env={}), "xx")


# -- an endpoint --------------------------------------------------------------------------


def test_the_speech_endpoint_gets_model_voice_and_text():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    got = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.path, self.headers.get("Authorization"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            body = tone_wav() if got[-1][2]["input"] != "fail" else b'{"error":"no"}'
            self.send_response(200 if got[-1][2]["input"] != "fail" else 500)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}/v1"
        settings = speech.load_settings(
            {"voice": {"speech": {"engine": "api", "api_base": base, "api_key": "k", "api_model": "kokoro", "api_voice": "ef_dora", "speed": 1.1}}},
            env={},
        )
        spoken = speech.synthesize("Hola.", settings)
        assert spoken.engine == "api" and spoken.audio[:4] == b"RIFF"
        assert got[0] == ("/v1/audio/speech", "Bearer k", {"model": "kokoro", "input": "Hola.", "voice": "ef_dora", "response_format": "wav", "speed": 1.1})
        with pytest.raises(VoiceError, match="answered 500"):
            speech.synthesize("fail", settings)
    finally:
        srv.shutdown()


def test_browser_and_off_never_make_audio_on_the_computer():
    with pytest.raises(VoiceError, match="in the browser"):
        speech.synthesize("Hola", speech.SpeechSettings(engine="browser"))
    with pytest.raises(VoiceError, match="turned off"):
        speech.synthesize("Hola", speech.SpeechSettings(engine="off"))
    with pytest.raises(VoiceError, match="Nothing"):
        speech.synthesize("   ", speech.SpeechSettings(engine="off"))
    with pytest.raises(VoiceError, match="Too much"):
        speech.synthesize("a" * 5000, speech.SpeechSettings(engine="off"))


# -- quark web ----------------------------------------------------------------------------


def test_the_page_learns_where_quark_speaks_and_may_play_blobs(server, monkeypatch):  # noqa: F811
    monkeypatch.setattr("quark.webui.speech_where", lambda: "server")
    _, res = request(server, "GET", "/")
    assert '"speech": "server"' in res.read().decode()
    assert "media-src 'self' blob:" in res.getheader("Content-Security-Policy")


def test_the_web_speaks_for_its_owner_only(server, monkeypatch, fake_piper):  # noqa: F811
    monkeypatch.setattr(speech, "load_settings", lambda *a, **k: fake_piper)
    port = server.server_address[1]
    origin = {"Origin": f"http://127.0.0.1:{port}"}
    body = json.dumps({"text": "Hola desde la web.", "language": "es"})
    _, res = request(server, "POST", "/api/speak", body, origin)
    assert res.status == 200 and res.getheader("Content-Type") == "audio/wav"
    assert frames(res.read()).rstrip(b"\0") == "Hola desde la web.".encode()
    _, res = request(server, "POST", "/api/speak", body, origin, cookie=False)
    assert res.status == 401
    _, res = request(server, "POST", "/api/speak", body, {"Origin": "https://evil.example"})
    assert res.status == 403
    _, res = request(server, "POST", "/api/speak", '{"text": ""}', origin)
    assert res.status == 422


# -- Telegram -----------------------------------------------------------------------------


def settle(bridge, api):
    """Until the turn is over and its spoken reply dealt with: the text shows while the answer
    streams, before the turn's end hands it to the voice queue."""
    run_until(bridge, api, lambda: not bridge.turns)
    bridge.voice_notes.wait()


def talk_bridge(tmp_path, monkeypatch, responses, fake_piper, settings=None):
    monkeypatch.chdir(tmp_path)
    heard = voice.load_settings({"voice": {"engine": "api", "api_key": "k"}}, env={})
    monkeypatch.setattr(voice, "load_settings", lambda *a, **k: heard)
    monkeypatch.setattr(voice, "transcribe", lambda path, s, language=None: voice.Transcript("¿qué hora es?", "api", 0.1))
    monkeypatch.setattr(speech, "load_settings", lambda *a, **k: fake_piper)
    monkeypatch.setattr(speech, "to_ogg_opus", lambda wav: b"OggS" + frames(wav))
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, responses, settings=settings)
    api.files = {"v1": b"OggS voice"}
    sent_voice = []
    real_call = api.call

    def call(method, **params):
        if method == "sendVoice":
            sent_voice.append((params["chat_id"], params["voice"].read_bytes()))
        return real_call(method, **params)

    api.call = call
    return bridge, api, agent, sent_voice


def test_a_voice_note_is_answered_with_text_and_a_voice_note(tmp_path, monkeypatch, fake_piper):
    bridge, api, agent, sent_voice = talk_bridge(tmp_path, monkeypatch, [CompletionResult(content="Son las **cinco**.")], fake_piper)
    api.push_message(voice={"file_id": "v1", "file_size": 10})
    bridge.poll_once(timeout=0)
    bridge.voice_notes.wait()
    run_until(bridge, api, lambda: any("cinco" in e for e in api.edits()))
    settle(bridge, api)
    assert len(sent_voice) == 1
    chat, ogg = sent_voice[0]
    assert ogg.startswith(b"OggS") and b"Son las cinco." in ogg and b"**" not in ogg


def test_typed_messages_get_text_only_unless_always(tmp_path, monkeypatch, fake_piper):
    bridge, api, agent, sent_voice = talk_bridge(tmp_path, monkeypatch, [CompletionResult(content="Hola")], fake_piper)
    api.push_text("hola")
    run_until(bridge, api, lambda: any("Hola" == e for e in api.edits()))
    settle(bridge, api)
    assert sent_voice == []

    (tmp_path / "b").mkdir()
    bridge2, api2, _, sent2 = talk_bridge(tmp_path / "b", monkeypatch, [CompletionResult(content="Hola")], fake_piper,
                                          settings={"voice_replies": "always"})
    api2.push_text("hola")
    run_until(bridge2, api2, lambda: any("Hola" == e for e in api2.edits()))
    settle(bridge2, api2)
    assert len(sent2) == 1


def test_voice_replies_off_and_a_browser_only_voice_send_text(tmp_path, monkeypatch, fake_piper):
    bridge, api, agent, sent_voice = talk_bridge(tmp_path, monkeypatch, [CompletionResult(content="Vale")], fake_piper,
                                                 settings={"voice_replies": "off"})
    api.push_message(voice={"file_id": "v1", "file_size": 10})
    bridge.poll_once(timeout=0)
    bridge.voice_notes.wait()
    run_until(bridge, api, lambda: any("Vale" == e for e in api.edits()))
    settle(bridge, api)
    assert sent_voice == []
    monkeypatch.setattr(speech, "load_settings", lambda *a, **k: speech.SpeechSettings(engine="browser"))
    assert not bridge.voice_notes.wants_voice_reply("x")


def test_a_failed_voice_reply_is_said_once_and_the_text_stays(tmp_path, monkeypatch, fake_piper):
    bridge, api, agent, sent_voice = talk_bridge(
        tmp_path, monkeypatch, [CompletionResult(content="Uno"), CompletionResult(content="Dos")], fake_piper,
        settings={"voice_replies": "always"},
    )

    def broken(*a, **k):
        raise VoiceError("no ffmpeg")

    monkeypatch.setattr(speech, "to_ogg_opus", broken)
    for text, reply in (("uno", "Uno"), ("dos", "Dos")):
        api.push_text(text)
        run_until(bridge, api, lambda r=reply: any(r == e for e in api.edits()))
        settle(bridge, api)
    assert sent_voice == [] and sum("no ffmpeg" in s for s in api.sent()) == 1


# -- real Piper (only where it is installed with a voice) ---------------------------------

REAL_VOICE = os.environ.get("QUARK_SPEECH_TEST_VOICE")  # e.g. ~/.quark/voice/piper/es_ES-davefx-medium.onnx


@pytest.mark.skipif(not REAL_VOICE or speech.piper_command() is None, reason="set QUARK_SPEECH_TEST_VOICE and install piper-tts")
def test_real_piper_speaks_spanish():
    settings = speech.load_settings({"voice": {"speech": {"engine": "piper", "voice": REAL_VOICE}}}, env={})
    try:
        spoken = speech.say_answer("Hola, Rubén. Ya he terminado.", settings, "es")
    finally:
        speech._stop_all()
    with wave.open(io.BytesIO(spoken.audio)) as w:
        assert w.getnframes() / w.getframerate() > 1.0


# -- permissions by voice -------------------------------------------------------------------


@pytest.mark.parametrize(
    "command, spoken",
    [
        ("git status", "git status"),
        ("  ls -la src  ", "ls -la src"),
        ("pytest -q tests/test_voice.py", "pytest -q tests/test_voice.py"),
        ("rm notes.txt", None),
        ("rm -rf build", None),
        ("mv a b", None),
        ("git push origin main", None),
        ("git reset --hard", None),
        ("sudo apt install ffmpeg", None),
        ("curl https://example.com/x", None),
        ("cat a | sh", None),
        ("ls; rm x", None),
        ("make && make install", None),
        ("echo hi > notes.txt", None),
        ("echo $(whoami)", None),
        ("echo `id`", None),
        ("ls\nrm x", None),
        ("pytest " + "tests/test_x.py " * 10, None),  # too long to hear and check
        # Quotes split a word for the eye, not for the shell: r''m is rm.
        ("r''m notes.txt", None),
        ('cu"rl" example.com', None),
        ("g''it pu''sh", None),
        # Letters that look like Latin ones but aren't: not read aloud as what they look like.
        ("ls \u0455rc", None),
        # Overwrite, link, or hand the command to something else to run.
        ("tee notes.txt", None),
        ("ln -sf /etc/passwd x", None),
        ("sed -i s/a/b/ config.py", None),
        ("find . -name x -delete", None),
        ("find . -exec touch x +", None),
        ("rsync -a --delete src dst", None),
        ("perl -e 'unlink q.x.'", None),
        ("ruby -e 'File.delete \"x\"'", None),
        ("bash -c 'echo hi'", None),
        ("python3 -c 'import this'", None),
        ("cmd /c del x", None),
        ("su -", None),
        ("crontab -r", None),
        ("git stash drop", None),
        # Still fine: ordinary options that happen to be -c or -e elsewhere.
        ("grep -c TODO notes.txt", "grep -c TODO notes.txt"),
        ("python manage.py test", "python manage.py test"),
        ("python /home/x/check.py", "python /home/x/check.py"),
    ],
)
def test_only_short_plain_harmless_commands_can_be_approved_by_voice(command, spoken):
    assert speech.voice_approval("Run shell command?", command) == spoken


def test_edits_mcp_calls_and_other_questions_need_the_screen():
    assert speech.voice_approval("Change this file?", "edit a.py:\n-x\n+y") is None
    assert speech.voice_approval("Call MCP tool?", "status") is None
    assert speech.voice_approval("Run shell command?", "") is None


def test_the_server_says_which_approvals_may_be_spoken(tmp_path, monkeypatch):
    from quark.message import ToolCall
    from quark.tools.base import ToolRegistry
    from quark.tools.shell import RunShellTool
    from test_server import call, make_server

    tool = RunShellTool(tmp_path, confirm=lambda command: False)
    registry = ToolRegistry([tool])
    responses = [
        CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="run_shell", arguments={"command": "echo hola"})]),
        CompletionResult(content="", tool_calls=[ToolCall(id="c2", name="run_shell", arguments={"command": "rm -rf build"})]),
        CompletionResult(content="done"),
    ]
    server, out, _ = make_server(tmp_path, monkeypatch, responses, tools=registry)
    call(server, out, "send", text="go")
    first = out.wait_for("approval_request")[0]
    assert first["spoken"] == "echo hola"
    call(server, out, "approve", request_id=2, id=first["id"], approved=False)
    second = out.wait_for("approval_request", count=2)[1]
    assert second["spoken"] is None and "rm -rf build" in second["detail"]
    call(server, out, "approve", request_id=3, id=second["id"], approved=False)
    out.wait_for("turn_end")
