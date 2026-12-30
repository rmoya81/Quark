"""The terminal in Spanish, Catalan or English (quark/i18n.py, quark/locale/terminal.json)."""

import ast
import io
import json
import re
from pathlib import Path

import pytest

from quark import i18n
from quark.agent import Agent
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.tools.base import Tool, ToolRegistry

ROOT = Path(__file__).resolve().parent.parent
QUARK = ROOT / "quark"
TERMINAL = QUARK / "locale" / "terminal.json"
DESKTOP_I18N = ROOT / "desktop" / "src" / "i18n"


@pytest.fixture
def lang(monkeypatch):
    def use(code):
        monkeypatch.setenv("QUARK_LANG", code)
        i18n.set_language(None)

    return use


def test_catalog_rows_agree():
    rows = json.loads(TERMINAL.read_text(encoding="utf-8"))
    seen = set()
    for row in rows:
        assert len(row) == 3 and all(isinstance(text, str) and text for text in row), row
        assert row[0] not in seen, f"twice: {row[0]!r}"
        seen.add(row[0])
        slots = sorted(re.findall(r"\{\d+\}", row[0]))
        for other in row[1:]:
            assert sorted(re.findall(r"\{\d+\}", other)) == slots, row


def test_language_comes_from_quark_lang_then_config_then_the_computer(monkeypatch):
    from quark import config

    for name in ("QUARK_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(name, raising=False)

    def now():
        i18n.set_language(None)
        return i18n.language()

    assert now() == "en"
    monkeypatch.setenv("LANG", "ca_ES.UTF-8")
    assert now() == "ca"
    monkeypatch.setenv("LANG", "de_DE.UTF-8")  # a language Quark doesn't speak
    assert now() == "en"
    # WSL and many servers say only C.UTF-8: the language quark web was last seen in counts then.
    monkeypatch.setenv("LANG", "C.UTF-8")
    config.save_config({"web_language": "es"})
    assert now() == "es"
    config.save_config({"web_language": "es", "language": "ca"})
    assert now() == "ca"
    config.save_config({"web_language": "es", "language": "system"})
    assert now() == "es"
    monkeypatch.setenv("QUARK_LANG", "en")
    assert now() == "en"


def test_texts_and_their_parts_are_translated(lang):
    lang("es")
    assert i18n.tr("Build mode.") == "Modo Construir."
    assert i18n.tr("Note: The duo is off, so a answered (b needs /duo on).") == (
        "Nota: El dúo está apagado, así que respondió a (b necesita /duo on)."  # a row of server.json
    )
    # Line by line when the whole has no row; the spaces around a line stay.
    assert i18n.tr("Commands:\n  @file                attach a file;  exit or Ctrl+D  quit\nsomething else") == (
        "Comandos:\n  @archivo             adjunta un archivo;  exit o Ctrl+D  salir\nsomething else"
    )
    assert i18n.tr("\n[interrupted]") == "\n[interrumpido]"
    assert i18n.tr("what the model wrote") == "what the model wrote"
    lang("ca")
    assert i18n.tr("Change this file?") == "Vols canviar aquest fitxer?"
    lang("en")
    assert i18n.tr("Build mode.") == "Build mode."


def test_tool_names_and_questions_read_as_on_the_web():
    """The terminal says each tool and permission question as the web page does."""
    if not DESKTOP_I18N.is_dir():
        pytest.skip("no desktop/ sources")
    from quark.toolnames import TOOL_NAMES

    questions = {
        "Run shell command?": "question.shell", "Change this file?": "question.edit",
        "Spawn a side agent?": "question.spawn", "Call MCP tool?": "question.mcp", "Load skill?": "question.skill",
        "Load plugins?": "question.plugins", "A hook asks before running": "question.hook",
        "Install this language server for your user?": "question.lsp",
    }
    rows = {row[0]: row for row in json.loads(TERMINAL.read_text(encoding="utf-8"))}
    for code, column in (("es", 1), ("ca", 2)):
        page = json.loads((DESKTOP_I18N / f"{code}.json").read_text(encoding="utf-8"))
        for tool, english in TOOL_NAMES.items():
            assert rows[english][column] == page[f"toolname.{tool}"], (code, tool)
        for english, key in questions.items():
            assert rows[english][column] == page[key], (code, english)


def test_model_names_read_as_people_say_them(lang):
    lang("es")
    assert i18n.model_name("glm-5.3-flash:cloud") == "GLM 5.3 Flash · nube"
    assert i18n.model_name("qwen2.5-coder:7b") == "Qwen2.5 Coder · 7b"
    assert i18n.model_name("anthropic/claude-sonnet-4:latest") == "Claude Sonnet 4"
    assert i18n.provider_name("openrouter") == "OpenRouter"
    assert i18n.provider_name("strata") == "Strata"
    assert i18n.number(1234567) == "1.234.567" and i18n.number(3.5) == "3,5"
    lang("ca")
    assert i18n.model_name("glm-5.3-flash:cloud") == "GLM 5.3 Flash · núvol"
    lang("en")
    assert i18n.number(1234) == "1,234"


def test_yes_and_no_in_three_languages(lang):
    assert i18n.is_yes("s") and i18n.is_yes("Sí") and i18n.is_yes("yes")
    assert not i18n.is_yes("n") and not i18n.is_yes("")
    assert i18n.is_yes("", default=True)
    lang("es")
    assert i18n.yes_no() == "[s/N]" and i18n.yes_no(True) == "[S/n]"
    lang("en")
    assert i18n.yes_no() == "[y/N]"


# --- every text the terminal writes has its row

_SHOWN_BY = {"say", "echo", "tr", "ask", "notify", "set_status", "_add_message", "update", "Static", "Label",
             "Button", "_ask", "_ask_choice", "_ask_yes_no"}
_FILES = ("cli.py", "tui.py", "tui_profiles.py", "onboarding.py", "updates.py", "lsp/command.py")


def _template(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        slots = iter(range(1, 99))
        return ["".join(v.value if isinstance(v, ast.Constant) else "{%d}" % next(slots) for v in node.values)]
    if isinstance(node, ast.IfExp):
        return _template(node.body) + _template(node.orelse)
    return []


def _shown_texts():
    """The texts the terminal files pass to what shows them (say, tr, notify...)."""
    for name in _FILES:
        for node in ast.walk(ast.parse((QUARK / name).read_text(encoding="utf-8"))):
            called = isinstance(node, ast.Call) and (getattr(node.func, "id", None) or getattr(node.func, "attr", None))
            if called in _SHOWN_BY:
                for argument in node.args[1:] if called == "_add_message" else node.args:
                    for text in _template(argument):
                        yield name, text


def _has_row(text: str) -> bool:
    """Whether `text`, with its parts filled in, matches a row (each line, for several)."""
    probe = re.sub(r"\{\d+\}", "x1", text)
    lines = [line for line in probe.split("\n") if re.search(r"[A-Za-z]{2,}", line)]
    return all(i18n._match(line, 1, 0) is not None or i18n._match(line.strip(), 1, 0) is not None for line in lines)


# Shown as they are: names, a command's own output, Rich markup around a translated part.
_AS_IS = ("Quark", "  allow  {1}", "[green]✓ Working · {1}[/green]{2}", "[red]✗ {1}[/red]")


def test_every_text_the_terminal_shows_is_translated(lang):
    lang("es")
    untranslated = sorted({f"{name}: {text!r}" for name, text in _shown_texts()
                           if text not in _AS_IS and not text.startswith("`$") and not _has_row(text)})
    assert untranslated == [], "add these to quark/locale/terminal.json:\n" + "\n".join(untranslated)


def test_the_terminal_s_fixed_texts_are_translated(lang):
    from quark import cli, onboarding, tui, tui_profiles

    lang("es")
    choices = {**onboarding.PROVIDER_CHOICES, **onboarding.TOOL_MODES}.values()
    texts = [*(description for _, description in choices), cli._CHAT_HELP, tui.WELCOME_TEXT, tui.THINKING_TEXT, tui_profiles.PROFILES_HELP,
             *tui.COMMAND_HELP.values(), *tui.MODE_PLACEHOLDERS.values(), tui.ROLE_LABELS["user"], tui.ROLE_LABELS["system"]]
    assert [text for text in texts if not _has_row(text)] == []


# --- what it looks like


class Scripted(Provider):
    name = "fake"

    def __init__(self, responses):
        super().__init__(api_key="fake", model="glm-5.3-flash:cloud")
        self._responses = list(responses)

    def complete(self, messages, tools, system, on_delta=None):
        result = self._responses.pop(0)
        if on_delta and result.content:
            on_delta(result.content)
        return result


class ReadFile(Tool):
    name = "read_file"
    description = "reads"
    parameters = {"type": "object", "properties": {"path": {"type": "string"}}}

    def __init__(self, workspace):
        self.workspace = workspace

    def run(self, path="", **kwargs):
        return "one\ntwo"


def _agent(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path)
    registry = ToolRegistry()
    registry.register(ReadFile(tmp_path))
    responses = [
        CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "README.md"})],
                         usage={"input": 1200, "output": 10}),
        CompletionResult(content="Listo.", usage={"input": 1300, "output": 5}),
    ]
    return Agent(provider=Scripted(responses), tools=registry, session=Session("i18n"))


def test_a_chat_turn_in_spanish(tmp_path, monkeypatch, capsys, lang):
    from quark.cli import _ChatTurn

    lang("es")
    _ChatTurn(stream=True).run(_agent(tmp_path, monkeypatch), "lee el README")
    out, err = capsys.readouterr()
    assert out.strip() == "Listo."
    assert "· Leer archivo: README.md" in err
    assert "2.500 de entrada · 15 de salida" in err


def test_chat_json_stays_in_english(tmp_path, monkeypatch, lang):
    """`quark chat --json` is for programs: the same events whatever the language."""
    from quark import headless

    def events(code):
        lang(code)
        out = io.StringIO()
        headless.run_json_turn(_agent(tmp_path / code, monkeypatch), "x", provider_name="fake", out=out)
        return [{k: v for k, v in json.loads(line).items() if k not in ("id", "duration_ms")} for line in out.getvalue().splitlines()]

    assert events("es") == events("en")


async def test_the_full_screen_header_in_spanish(tmp_path, monkeypatch, lang):
    from quark.tui import QuarkTUI

    lang("es")
    app = QuarkTUI(agent=_agent(tmp_path, monkeypatch), provider_label="ollama/glm-5.3-flash:cloud")
    async with app.run_test() as pilot:
        assert app.sub_title.startswith("Construir · GLM 5.3 Flash · nube (Ollama) · ")
        app._handle_command("/plan")
        await pilot.pause()
        assert app.sub_title.startswith("Planificar · ")
        assert app.query(".bubble.system .label").last().render().plain == "Sistema"


def test_momentum_s_closing_line_reads_as_on_the_web(lang):
    """The line under a Momentum answer, part by part, with the web page's own words."""
    line = "Hecho.\n\n— Momentum: 2/3 requirements proven · check `pytest -q` failed · 1 step, 1m 05s · stopped: requirements R2-R3 without proof"
    lang("es")
    assert i18n.momentum_line(line) == (
        "Hecho.\n\n— Momentum: 2/3 requisitos con prueba · comprobación `pytest -q` fallida · 1 paso, 1 min 05 s"
        " · parado: requisitos R2-R3 sin prueba"
    )
    assert i18n.momentum_line("\n\n— Momentum: blocked · 12 steps, 9s · stopped: the step limit (120)") == (
        "\n\n— Momentum: bloqueado · 12 pasos, 9 s · parado: el límite de pasos (120)"
    )
    lang("ca")
    assert i18n.momentum_line("— Momentum: 3/3 criteria met · 4 steps, 2m 00s · stopped: the check still fails") == (
        "— Momentum: 3/3 criteris complerts · 4 passos, 2 min 00 s · aturat: la comprovació continua fallant"
    )
    lang("en")
    assert i18n.momentum_line(line) == line
    # The words are the web's (momentum.* in desktop/src/i18n), so both say the same.
    for code, words in i18n._MOMENTUM_WORDS.items():
        web = json.loads((DESKTOP_I18N / f"{code}.json").read_text(encoding="utf-8"))
        for ours, key in (("criteria", "criteria"), ("proven", "proven"), ("blocked", "blocked"),
                          ("passed", "check.passed"), ("failed", "check.failed"), ("not run", "check.notrun"),
                          ("minutes", "minutes"), ("seconds", "seconds"), ("step", "steps_one"), ("steps", "steps_other"),
                          ("stopped", "stopped"), ("open", "stop.open"), ("unproven", "stop.unproven"),
                          ("no file was changed", "stop.noChange"), ("the check still fails", "stop.checkFails"),
                          ("the time limit", "stop.time"), ("no progress after a change of approach", "stop.noProgress")):
            assert words[ours] == web[f"momentum.{key}"], (code, ours)


def test_quark_s_own_stop_lines_are_translated_and_the_model_s_text_is_not(lang):
    # Seen on Rubén's phone (2026-12-30): "Stopped at the step limit (120) before the work was
    # finished." and "parado: the step limit (120)" stayed in English in a Spanish interface.
    answer = (
        "Stopped: the ball keeps going.\nStopped at 48 steps without progress before the work was finished."
        "\n\n— Momentum: 140 steps, 10m 50s · stopped: 48 steps without progress"
    )
    lang("es")
    assert i18n.momentum_line(answer) == (
        "Stopped: the ball keeps going.\nParado antes de terminar el trabajo: 48 pasos sin avances."
        "\n\n— Momentum: 140 pasos, 10 min 50 s · parado: 48 pasos sin avances"
    )
    assert i18n.momentum_line("Stopped at the step limit (120) before the work was finished.") == (
        "Parado antes de terminar el trabajo: el límite de pasos (120)."
    )
    assert i18n.momentum_line("Reached the maximum number of tool iterations without a final answer.") == (
        "Se llegó al máximo de pasos sin una respuesta final."
    )
    assert i18n.momentum_line("Half done\n[stopped by the user]") == "Half done\n[parado por el usuario]"
    lang("ca")
    assert i18n.momentum_line("Stopped at the time limit (60 min) in the middle of a reply, before the work was finished.") == (
        "Aturat a mitja resposta, abans d'acabar la feina: el límit de temps (60 min)."
    )
    lang("en")
    assert i18n.momentum_line(answer) == answer


def test_a_momentum_turn_ends_with_its_line_in_spanish(capsys, lang):
    from quark.cli import _ChatTurn

    lang("es")
    turn = _ChatTurn(stream=True)
    turn.delta("Hecho.")
    turn.delta("\n\n— Momentum: 1/1 requirements proven · 3 steps, 4s")
    turn.finish("Hecho.\n\n— Momentum: 1/1 requirements proven · 3 steps, 4s")
    out = capsys.readouterr().out
    assert out.strip() == "Hecho.\n\n— Momentum: 1/1 requisitos con prueba · 3 pasos, 4 s"
