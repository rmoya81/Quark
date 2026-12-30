"""The terminal in the computer's language: Spanish, Catalan or English.

Quark writes its texts in English, and the terminal (`quark chat`, the full-screen TUI, the
subcommands) shows them through tr(), which looks each one up in two catalogs of
[English, Spanish, Catalan] rows with {1}, {2}... for the parts that change:

- quark/locale/terminal.json: the terminal's own texts;
- desktop/src/i18n/server.json: what the core answers (command results, errors, notices), the
  same rows the web page uses to translate them (serverText() in desktop/src/lib/i18n.svelte.js).
  In a wheel it's at quark/locale/server.json (pyproject.toml's force-include).

A text with no row stays in English. Output meant for programs (`quark chat --json`, the ACP
and server protocols, files Quark writes) never goes through here.

The language: QUARK_LANG, else "language" in ~/.quark/config.json, else the computer's
(LC_ALL, LC_MESSAGES, LANG), else the one quark web was last seen in ("web_language": WSL
and many servers say only C.UTF-8), else English.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

LANGUAGES = ("en", "es", "ca")
_COLUMN = {"es": 1, "ca": 2}
_HERE = Path(__file__).resolve().parent
_override: str | None = None  # set_language(), for tests and `--lang`


def _code(value: object) -> str | None:
    """'es_ES.UTF-8' -> 'es', 'ca-ES' -> 'ca', 'C.UTF-8'/'POSIX' -> None ("not said")."""
    if not isinstance(value, str):
        return None
    text = value.strip().split(":")[0]  # LANGUAGE-style lists: the first one
    if not text or text.upper().startswith(("C.", "POSIX")) or text.upper() == "C":
        return None
    return text[:2].lower()


def set_language(lang: str | None) -> None:
    """Fixes the language for this process (None: back to finding it)."""
    global _override
    _override = lang if lang in LANGUAGES else None
    language.cache_clear()


@lru_cache(maxsize=1)
def language() -> str:
    if _override:
        return _override
    chosen = _code(os.environ.get("QUARK_LANG"))
    if chosen:
        return chosen if chosen in LANGUAGES else "en"
    saved = _saved()
    chosen = _code(saved.get("language")) if saved.get("language") != "system" else None
    if chosen in LANGUAGES:
        return chosen
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        chosen = _code(os.environ.get(name))
        if chosen:
            return chosen if chosen in LANGUAGES else "en"
    chosen = saved.get("web_language")
    return chosen if chosen in LANGUAGES else "en"


def _saved() -> dict:
    try:
        from . import config

        saved = config.load_saved_config()
    except Exception:  # noqa: BLE001 - a broken config is reported elsewhere; here: English
        return {}
    return saved if isinstance(saved, dict) else {}


def _catalog_files() -> list[Path]:
    files = [_HERE / "locale" / "terminal.json"]
    for server in (_HERE / "locale" / "server.json", _HERE.parent / "desktop" / "src" / "i18n" / "server.json"):
        if server.is_file():
            files.append(server)
            break
    return files


@lru_cache(maxsize=1)
def _templates() -> tuple[list[tuple[re.Pattern, list[str], list[str]]], dict[str, list[str]]]:
    """(patterns with slots, most specific first; exact texts) from the catalogs."""
    patterns, exact, seen = [], {}, set()
    for path in _catalog_files():
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for row in rows:
            if not (isinstance(row, list) and len(row) == 3 and all(isinstance(r, str) for r in row)):
                continue
            english = row[0]
            if english in seen:
                continue  # the terminal's own row wins over the server's
            seen.add(english)
            if not re.search(r"\{\d+\}", english):
                exact[english] = row
                continue
            names, parts = [], []
            for part in re.split(r"(\{\d+\})", english):
                slot = re.fullmatch(r"\{(\d+)\}", part)
                if slot:
                    names.append(slot.group(1))
                    parts.append(r"([\s\S]*?)")
                else:
                    parts.append(re.escape(part))
            patterns.append((re.compile("".join(parts) + r"\Z"), names, row))
    patterns.sort(key=lambda p: -len(re.sub(r"\{\d+\}", "", p[2][0])))
    return patterns, exact


def _match(text: str, column: int, depth: int) -> str | None:
    patterns, exact = _templates()
    row = exact.get(text)
    if row is not None:
        return row[column]
    # A text of several lines matches only a row of several lines: "Project memory: {1}" mustn't
    # swallow the lines after it, which have rows of their own (tr() goes line by line then).
    several = depth == 0 and "\n" in text.strip()
    for pattern, names, row in patterns:
        if several and "\n" not in row[0].strip():
            continue
        found = pattern.match(text)
        if not found:
            continue
        parts = {}
        for name, part in zip(names, found.groups()):
            parts[name] = (_match(part, column, depth + 1) if depth < 2 else None) or part
        return re.sub(r"\{(\d+)\}", lambda m: parts.get(m.group(1), ""), row[column])
    return None


def tr(text: str, lines: bool = True) -> str:
    """`text` in the terminal's language. `lines`: when the whole doesn't match, translate it
    line by line (a command's result); off for what a program printed."""
    column = _COLUMN.get(language())
    if not column or not isinstance(text, str) or not text.strip():
        return text
    whole = _match(text, column, 0)
    if whole is not None:
        return whole
    if not lines or "\n" not in text:
        # Keep the spaces around it ("\n[interrupted]", "  · Read a file"): match the words.
        core = text.strip()
        if core != text:
            inner = _match(core, column, 0)
            if inner is not None:
                start = text.index(core)
                return text[:start] + inner + text[start + len(core):]
        return text
    return "\n".join(tr(line, lines=False) for line in text.split("\n"))


# The line Momentum adds under its final answer (quark/momentum.py report()), translated part by
# part the way the web page does it (localizeMomentum in desktop/src/lib/i18n.svelte.js, with the
# momentum.* rows of its en/es/ca catalogs). Kept here rather than in a catalog: rows such as
# "{1}s" would match far more than this line.
_MOMENTUM_LINE = re.compile(r"(^|\n)— ([^:\n]+): ([^\n]*)$")
_MOMENTUM_WORDS = {
    "es": {
        "criteria": "{done}/{n} criterios cumplidos", "proven": "{done}/{n} requisitos con prueba",
        "passed": "comprobación {check} superada", "failed": "comprobación {check} fallida",
        "not run": "comprobación {check} sin ejecutar", "blocked": "bloqueado",
        "minutes": "{m} min {s} s", "seconds": "{s} s", "step": "{n} paso, {time}", "steps": "{n} pasos, {time}",
        "stopped": "parado: {reason}", "open": "criterios {criteria} aún pendientes",
        "unproven": "requisitos {criteria} sin prueba",
        "no file was changed": "no se cambió ningún archivo",
        "the check still fails": "la comprobación sigue fallando",
        "the time limit": "el límite de tiempo",
        "step limit": "el límite de pasos ({})", "time limit": "el límite de tiempo ({})",
        "cost limit": "el límite de gasto ({})",
        "no progress after a change of approach": "sin avances tras cambiar de enfoque",
        "idle": "{} pasos sin avances",
    },
    "ca": {
        "criteria": "{done}/{n} criteris complerts", "proven": "{done}/{n} requisits amb prova",
        "passed": "comprovació {check} superada", "failed": "comprovació {check} fallida",
        "not run": "comprovació {check} sense executar", "blocked": "bloquejat",
        "minutes": "{m} min {s} s", "seconds": "{s} s", "step": "{n} pas, {time}", "steps": "{n} passos, {time}",
        "stopped": "aturat: {reason}", "open": "criteris {criteria} encara pendents",
        "unproven": "requisits {criteria} sense prova",
        "no file was changed": "no s'ha canviat cap fitxer",
        "the check still fails": "la comprovació continua fallant",
        "the time limit": "el límit de temps",
        "step limit": "el límit de passos ({})", "time limit": "el límit de temps ({})",
        "cost limit": "el límit de despesa ({})",
        "no progress after a change of approach": "sense avenços després de canviar d'enfocament",
        "idle": "{} passos sense avenços",
    },
}


def _momentum_part(part: str, words: dict[str, str]) -> str:
    if m := re.fullmatch(r"(\d+)/(\d+) criteria met", part):
        return words["criteria"].format(done=m[1], n=m[2])
    if m := re.fullmatch(r"(\d+)/(\d+) requirements proven", part):
        return words["proven"].format(done=m[1], n=m[2])
    if m := re.fullmatch(r"check (`[^`]*`) (passed|failed|not run)", part):
        return words[m[2]].format(check=m[1])
    if part == "blocked":
        return words["blocked"]
    if m := re.fullmatch(r"(\d+) steps?, (?:(\d+)m )?(\d+)s", part):
        time = words["minutes"].format(m=m[2], s=m[3]) if m[2] else words["seconds"].format(s=m[3])
        return words["step" if m[1] == "1" else "steps"].format(n=m[1], time=time)
    if m := re.fullmatch(r"stopped: (.*)", part):
        reason = m[1]
        if reason in words:
            reason = words[reason]
        elif r := re.fullmatch(r"criteria (.+) still open", reason):
            reason = words["open"].format(criteria=r[1])
        elif r := re.fullmatch(r"requirements (.+) without proof", reason):
            reason = words["unproven"].format(criteria=r[1])
        elif r := re.fullmatch(r"the (step|time|cost) limit \((.+)\)", reason):
            reason = words[f"{r[1]} limit"].format(r[2])
        elif r := re.fullmatch(r"(\d+) steps without progress", reason):
            reason = words["idle"].format(r[1])
        return words["stopped"].format(reason=reason)
    return part


# The lines Quark itself writes when it ends a turn before the model finished (quark/agent.py:
# "Stopped at the step limit (120) before the work was finished.", "[stopped by the user]"…).
# Only these lines are translated: the model's own text around them stays as it wrote it.
_STOP_LINE = re.compile(r"^(?:Stopped[ :].*|Reached the maximum number of tool iterations.*|\[stopped by the user\])$")


def stop_lines(text: str, lang: str | None = None) -> str:
    """`text` with Quark's own "stopped" lines in the terminal's language (or `lang`)."""
    code = lang or language()
    column = _COLUMN.get(code)
    if not column or not isinstance(text, str) or ("Stopped" not in text and "Reached the maximum" not in text and "[stopped by" not in text):
        return text
    return "\n".join(
        (_match(line, column, 0) or line) if _STOP_LINE.match(line) else line for line in text.split("\n")
    )


def momentum_line(text: str, lang: str | None = None) -> str:
    """`text` (an answer, or a streamed piece of one) with Momentum's closing line, and Quark's
    own "stopped" lines, in the terminal's language (or `lang`); anything else as it was."""
    text = stop_lines(text, lang)
    words = _MOMENTUM_WORDS.get(lang or language())
    if not words or not isinstance(text, str) or "— " not in text:
        return text
    return _MOMENTUM_LINE.sub(
        lambda m: f"{m[1]}— {m[2]}: " + " · ".join(_momentum_part(p, words) for p in m[3].split(" · ")), text, count=1
    )


def number(value: float) -> str:
    """1234 -> '1,234' and 3.5 -> '3.5' in English; '1.234' and '3,5' in Spanish and Catalan."""
    text = f"{value:,}"
    if language() == "en":
        return text
    return text.replace(",", "\0").replace(".", ",").replace("\0", ".")


def say(*values, **options) -> None:
    """print(), with each text (or error) in the terminal's language."""
    print(*(tr(str(v)) if isinstance(v, (str, Exception)) else v for v in values), **options)


def ask(prompt: str) -> str:
    """input(), with the question in the terminal's language."""
    return input(tr(prompt))


def is_yes(answer: str, default: bool = False) -> bool:
    """A [y/N] answer in any of the three languages: y/yes, s/sí/si, empty = `default`."""
    answer = answer.strip().lower()
    if not answer:
        return default
    return answer in ("y", "yes", "s", "si", "sí")


def yes_no(default: bool = False) -> str:
    """'[y/N]' as the terminal's language writes it: '[s/N]' in Spanish and Catalan."""
    yes = "y" if language() == "en" else "s"
    return f"[{yes.upper()}/n]" if default else f"[{yes}/N]"


# ---------------------------------------------------------------- model names for people

# Words in model ids that are names, written as their makers write them (the same table as
# MODEL_WORDS in desktop/src/lib/store.svelte.js, so a model reads alike everywhere).
MODEL_WORDS = {
    "glm": "GLM", "gpt": "GPT", "qwen": "Qwen", "llama": "Llama", "claude": "Claude", "gemini": "Gemini",
    "gemma": "Gemma", "mistral": "Mistral", "mixtral": "Mixtral", "deepseek": "DeepSeek", "kimi": "Kimi",
    "grok": "Grok", "phi": "Phi", "codestral": "Codestral", "devstral": "Devstral", "coder": "Coder",
    "oss": "OSS", "vl": "VL", "moe": "MoE",
}
PROVIDER_NAMES = {
    "anthropic": "Anthropic", "openai": "OpenAI", "ollama": "Ollama", "gemini": "Gemini", "openrouter": "OpenRouter",
    "mistral": "Mistral", "groq": "Groq", "xai": "xAI", "deepseek": "DeepSeek", "fireworks": "Fireworks",
    "together": "Together", "cerebras": "Cerebras", "huggingface": "Hugging Face", "moonshot": "Moonshot",
    "chatgpt": "ChatGPT", "azure": "Azure", "bedrock": "Bedrock", "vertex": "Vertex", "cloudflare": "Cloudflare",
}
_CLOUD = {"en": "cloud", "es": "nube", "ca": "núvol"}


def model_name(model: str | None) -> str:
    """'glm-5.3-flash:cloud' -> 'GLM 5.3 Flash · nube': the id is for machines."""
    if not model:
        return ""
    base, _, tag = str(model).partition(":")
    base = base.split("/")[-1]  # "anthropic/claude-…" on OpenRouter
    words = []
    for word in (w for w in re.split(r"[-_]+", base) if w):
        lower = word.lower()
        if lower in MODEL_WORDS:
            words.append(MODEL_WORDS[lower])
        elif re.fullmatch(r"\d+(\.\d+)?[bkm]", word, re.I):
            words.append(word.upper())  # 7b -> 7B
        elif word[0].isdigit():
            words.append(word)  # versions and dates as they are
        else:
            words.append(word[0].upper() + word[1:])
    where = "" if not tag or tag == "latest" else (_CLOUD[language()] if tag == "cloud" else tag)
    return " ".join(words) + (f" · {where}" if where else "")


def provider_name(name: str | None) -> str:
    """'openrouter' -> 'OpenRouter'; a profile of yours ('strata') -> 'Strata'."""
    if not name:
        return ""
    return PROVIDER_NAMES.get(name.lower(), name[0].upper() + name[1:])
