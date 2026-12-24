"""Sharing a conversation: /share and /export html write one web page that opens without
installing anything, and the page and the Markdown hide keys, tokens and private addresses."""

import json
import re
from pathlib import Path

from quark import config
from quark.message import Message, ToolCall
from quark.secrets import ShareRedactor, configured_hosts, known_secrets
from quark.session import Session

KEY = "sk-proj-abcdefghijklmnopqrstuvwxyz0123456789"
ODD_KEY = "q7Lw!odd-shaped-secret"  # matches no pattern: only known because it is configured
BOT = "7351122334:AAHk1dfJzX9sQbG2eYw8pQ3rT5uV7wXyZaB"


def _configure(home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({
        "provider": "custom",
        "base_url": "http://strata.casa.lan:8081/v1",
        "profiles": {"nube": {"api_key": ODD_KEY, "base_url": "https://api.openai.com/v1"}},
    }))
    (home / "telegram.json").write_text(json.dumps({"token": BOT, "chat_id": 12345}))
    (home / "web-token").write_text("W" * 43)
    (home / ".env").write_text(f"OPENAI_API_KEY={KEY}\nQUARK_PROVIDER=openai\n")


def _conversation(tmp_path, monkeypatch) -> Session:
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    session = Session("charla")
    session.append(Message(role="user", content=f"mi clave es {ODD_KEY}, mira `config.py` <script>alert(1)</script>"))
    session.append(Message(role="assistant", content="", tool_calls=[
        ToolCall(id="c1", name="run_shell", arguments={"command": f"curl -H 'Authorization: Bearer {KEY}' http://strata.casa.lan:8081/v1/models"}),
    ]))
    session.append(Message(role="tool", content=f"TOKEN={BOT}\n{Path.home()}/proyectos/quark\nmi-pc.tail1234.ts.net 192.168.1.20", tool_call_id="c1", name="run_shell"))
    session.append(Message(role="assistant", content=(
        "## Resultado\n\nFunciona **bien**. Ver [docs](https://example.com) y [mal](javascript:alert(1)).\n\n"
        "```python\nprint('<b>hola</b>')\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n- uno\n- dos"
    )))
    session.append(Message(role="user", content="gracias", images=[{"media_type": "image/png", "data": "iVBORw0KGgo="}]))
    session.save()
    return session


def test_known_secrets_come_from_quark_files_env_and_project(tmp_path):
    home = tmp_path / "home"
    _configure(home)
    (tmp_path / "proyecto").mkdir()
    (tmp_path / "proyecto" / ".env").write_text("DB_PASSWORD='hunter2hunter2'\n# NOTE=whatever\n")
    found = known_secrets(home, tmp_path / "proyecto", environ={"MY_SERVICE_TOKEN": "tok-123456789", "PATH": "/usr/bin"})
    assert {ODD_KEY, BOT, "W" * 43, KEY, "hunter2hunter2", "tok-123456789"} <= found
    assert "/usr/bin" not in found and "openai" not in found and "12345" not in found
    assert configured_hosts(home) == {"strata.casa.lan"}


def test_redactor_hides_everything_and_counts(tmp_path):
    hide = ShareRedactor([ODD_KEY], ["strata.casa.lan"], "/home/ruben")
    text = hide(f"{ODD_KEY} {KEY} {BOT} http://strata.casa.lan:8081 10.0.0.7 100.101.1.2 pc.tail9.ts.net /home/ruben/x /home/rubenx")
    for secret in (ODD_KEY, KEY, BOT, "strata.casa.lan", "10.0.0.7", "100.101.1.2", "ts.net", "/home/ruben/"):
        assert secret not in text
    assert "~/x" in text and "/home/rubenx" in text
    assert hide.hidden == 7



def test_redactor_hides_the_shell_prompt_but_not_plain_words():
    hide = ShareRedactor(user="ruben", machine="PTMOYAR.local")
    text = hide("ruben@PTMOYAR:~/proyectos$ ls\nruben@ptmoyar.local:/x$ pwd\n[ruben@PTMOYAR ~]$")
    assert "ruben@" not in text.lower() and text.count("user@host") == 3
    assert hide.hidden == 3
    plain = "PTMOYAR is up; ruben wrote it; mail ruben@example.com or ana.ruben@PTMOYAR.io"
    assert hide(plain) == plain
    assert ShareRedactor(user="dev", machine="ubuntu")("ubuntu and dev, dev@ubuntu-2") == "ubuntu and dev, dev@ubuntu-2"


def test_for_machine_knows_this_user_and_computer(monkeypatch):
    import getpass
    import socket

    monkeypatch.setattr(getpass, "getuser", lambda: "ana")
    monkeypatch.setattr(socket, "gethostname", lambda: "portatil")
    assert ShareRedactor.for_machine()("ana@portatil:~$ make") == "user@host:~$ make"

def test_share_page_opens_alone_hides_secrets_and_escapes(tmp_path, monkeypatch):
    from quark.export import export_command

    _configure(config.CONFIG_DIR)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    session = _conversation(tmp_path, monkeypatch)
    message = export_command(session, "html", tmp_path)
    assert "charla.html" in message and "Hid " in message and "any browser" in message
    page = (tmp_path / "charla.html").read_text(encoding="utf-8")
    for secret in (ODD_KEY, KEY, BOT, "strata.casa.lan", "192.168.1.20", "tail1234", str(Path.home()) + "/"):
        assert secret not in page, secret
    # Nothing to fetch and nothing to run: no scripts, no outside resources, a strict policy.
    assert "<script" not in page.lower()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "default-src 'none'" in page
    assert not re.search(r"""(src|href)=["'](?!data:|https://example\.com)""", page)
    assert 'href="https://example.com"' in page and "javascript:" not in page.split("</style>")[1].replace("[mal](javascript:alert(1))", "")
    # Markdown came out as HTML.
    assert "<strong>bien</strong>" in page and "<table>" in page and "<li>uno</li>" in page
    assert "&lt;b&gt;hola&lt;/b&gt;" in page and '<span class="lang">python</span>' in page
    assert '<details class="tool"><summary>run_shell' in page
    assert 'src="data:image/png;base64,iVBORw0KGgo="' in page
    assert "key(s), token(s) or private address(es) were hidden" in page


def test_share_is_html_and_markdown_hides_too_but_json_keeps_all(tmp_path, monkeypatch):
    from quark.commands import share_command
    from quark.export import export_command

    _configure(config.CONFIG_DIR)
    session = _conversation(tmp_path, monkeypatch)

    class FakeAgent:
        workspace = tmp_path

    FakeAgent.session = session
    assert "charla.html" in share_command(FakeAgent(), "")
    assert (tmp_path / "charla.html").is_file()
    export_command(session, "md", tmp_path)
    markdown = (tmp_path / "charla.md").read_text(encoding="utf-8")
    assert ODD_KEY not in markdown and BOT not in markdown and "strata.casa.lan" not in markdown
    note = export_command(session, "json", tmp_path)
    assert "not for sharing" in note
    assert ODD_KEY in (tmp_path / "charla.json").read_text(encoding="utf-8")


def test_a_cut_tool_call_never_leaves_half_a_key(tmp_path, monkeypatch):
    from quark.export import export_markdown

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    session = Session("larga")
    session.append(Message(role="user", content="hola"))
    long_key = "sk-" + "a" * 300
    session.append(Message(role="assistant", content="", tool_calls=[ToolCall(id="c", name="run_shell", arguments={"command": "x " + long_key})]))
    text = export_markdown(session, ShareRedactor())
    assert "aaaaaaaaaa" not in text


def test_server_exports_another_saved_conversation_as_a_page(tmp_path, monkeypatch):
    from quark.export import saved_session

    session = _conversation(tmp_path, monkeypatch)
    loaded = saved_session(session.directory, "charla")
    assert len(loaded.messages) == len(session.messages)
    import pytest

    with pytest.raises(FileNotFoundError):
        saved_session(session.directory, "no-existe")
    with pytest.raises(ValueError):
        saved_session(session.directory, "../fuera")


def test_quark_own_keys_ntfy_topic_relay_and_web_address_are_hidden(tmp_path):
    # A paired phone's key and a webhook secret are only kept hashed, so they must be caught by
    # their shape; the ntfy topic is all it takes to read the notices; the relay and the web
    # address say where your computer is reached from.
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text(json.dumps({
        "web_notify": "https://ntfy.sh/quark-ruben-8f3k2m9x",
        "web_relay": "wss://rele.midominio.es/quark",
        "web_url": "https://casa.midominio.es:8444",
    }))
    device = "qd_" + "Ab3_-" * 9
    hook = "whk_" + "Zx9-_" * 6
    hide = ShareRedactor(known_secrets(home, environ={}), configured_hosts(home), None)
    text = hide(
        f"curl -H 'X-Device: {device}' https://casa.midominio.es:8444/api/state\n"
        f"curl -d hola https://ntfy.sh/quark-ruben-8f3k2m9x; topic quark-ruben-8f3k2m9x\n"
        f"POST /hook/{hook}  relay wss://rele.midominio.es/quark"
    )
    for secret in (device, hook, "quark-ruben-8f3k2m9x", "rele.midominio.es", "casa.midominio.es"):
        assert secret not in text, secret
    assert "ntfy.sh" not in configured_hosts(home)  # the public server is no secret, the topic is


def test_page_speaks_the_language_asked_and_can_leave_tools_out(tmp_path, monkeypatch):
    from quark.export import export_text

    session = _conversation(tmp_path, monkeypatch)
    page = export_text(session, "html", ShareRedactor(), "es")
    assert '<html lang="es">' in page and "<h2>Tú</h2>" in page and "Conversación de Quark" in page
    assert '<details class="tool">' in page
    only = export_text(session, "html", ShareRedactor(), "ca", tools=False)
    assert '<html lang="ca">' in only and "<h2>Tu</h2>" in only and "Sense les eines" in only
    assert '<details class="tool">' not in only and "run_shell" not in only
    assert "<strong>bien</strong>" in only  # what Quark said stays
    markdown = export_text(session, "md", ShareRedactor(), "es", tools=False)
    assert "## Tú" in markdown and "Herramienta" not in markdown and "Resultado de" not in markdown


def test_share_options_and_language_fallback(monkeypatch):
    from quark.export import split_share_options
    from quark.export_html import share_language

    assert split_share_options("solo") == ([], False, None)
    assert split_share_options("html --lang es out.html") == (["html", "out.html"], True, "es")
    assert split_share_options("--no-tools --lang=ca") == ([], False, "ca")
    monkeypatch.setenv("LANG", "ca_ES.UTF-8")
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_MESSAGES", raising=False)
    assert share_language(None) == "ca" and share_language("es-ES") == "es"
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    assert share_language(None) == "en"


def test_server_saves_to_a_path_only_outside_quark_web(tmp_path, monkeypatch):
    import argparse

    from quark.server import RequestError, Server

    session = _conversation(tmp_path, monkeypatch)

    class FakeAgent:
        workspace = tmp_path

    FakeAgent.session = session
    server = Server.__new__(Server)
    server.args = argparse.Namespace()
    server._require_agent = lambda: FakeAgent()
    target = tmp_path / "guardada.html"
    result = server.m_export("html", lang="es", tools=False, path=str(target))
    assert result["path"] == str(target) and "content" not in result
    assert "Conversación de Quark" in target.read_text(encoding="utf-8")
    import pytest

    with pytest.raises(RequestError):
        server.m_export("html", path="relativa.html")
    server.args.web_core = True
    with pytest.raises(RequestError):
        server.m_export("html", path=str(tmp_path / "otra.html"))
    assert "content" in server.m_export("html")
