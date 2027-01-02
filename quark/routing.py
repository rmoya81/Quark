"""Named provider profiles and the worker/expert duo.

Profiles live in ~/.quark/config.json under "profiles", each a provider to switch to by name
(`/provider NAME`, `--profile NAME`) without restarting:

    "profiles": {
      "local": {"provider": "custom", "base_url": "http://127.0.0.1:8080/v1", "model": "qwen3",
                "context_window": 32768},
      "cloud": {"provider": "ollama", "model": "glm-5.3-flash:cloud", "context_window": 128000}
    }

"main" is always there: the provider Quark was started with (--provider/--model/...).

The duo ("duo" in the same file) puts two of them to work together on one conversation: a
cheap *worker* (usually local) does the routine work, and an *expert* (usually a frontier
cloud model) takes the hard turns and reviews the worker's edits:

    "duo": {
      "worker": "local",            # profile that does most turns
      "expert": "main",             # profile for hard turns and reviews (default: main)
      "review": "edits",            # "edits": the expert reviews each worker turn that changed files; "off"
      "review_fixes": 1,            # rounds in which the worker fixes what the review found
      "plan": "expert",             # Plan mode turns go to the expert ("worker" to keep them local)
      "escalate_on_failure": true,  # the expert takes over when the worker fails or gets stuck
      "worker_retry_after": 300,    # after the worker's server fails, seconds before trying it again
      "expert_keywords": ["architecture", "arquitectura", ...]  # words that send a turn to the expert
    }

The routing rule, in order, for each message:

1. `/expert <message>` always goes to the expert, `/worker <message>` always to the worker.
2. A Plan mode turn goes to the expert (unless "plan": "worker").
3. A message with one of the expert keywords (whole words, any case) goes to the expert.
4. Anything else starts on the worker. During the turn:
   - the worker can hand the turn over itself with the `ask_expert` tool when it judges the
     task beyond it;
   - if the worker's request fails (server down, error) or it gets stuck (invalid tool calls,
     the same call over and over, out of steps), the expert takes over the same turn, with
     the whole conversation so far.
5. When a turn the worker finished changed files, the expert reviews the diff. If it asks for
   changes, the worker gets one round to make them (review_fixes).

Quark doesn't "know" how hard a task is: rules 1-3 are cheap and predictable, rule 4 relies on
the worker's own judgment plus hard failure signals, and rule 5 catches what slipped through.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from . import config
from .tools.base import Tool

if TYPE_CHECKING:
    from .providers.base import Provider

MAIN_PROFILE = "main"
WORKER, EXPERT = "worker", "expert"
ROLE_LABELS = {WORKER: "worker", EXPERT: "expert"}

DEFAULT_EXPERT_KEYWORDS = (
    "architecture", "arquitectura", "design", "diseña", "diseñar", "diseño",
    "review", "revisa", "revisar", "revisión", "refactor", "refactoriza", "refactorizar",
    "debug", "depura", "depurar", "security", "seguridad", "vulnerability", "vulnerabilidad",
    "optimize", "optimiza", "optimizar", "race condition", "deadlock",
)

PROFILE_KEYS = (
    "provider", "model", "base_url", "api_key", "api_key_env", "context_window", "max_tokens",
    "images", "request_timeout", "description", "label", "catalog",
)
LOCAL_URL_RE = re.compile(r"//(localhost|127\.|0\.0\.0\.0|\[::1\]|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)")
_ANY_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"<>]+")


def hide_addresses(text: str, base_url: str | None = None) -> str:
    """`text` without URLs, nor the host of `base_url`: what a model is told about the other one
    (an error from the worker's server, say) mustn't reveal where that server is."""
    text = _ANY_URL_RE.sub("<address>", text)
    host = urlsplit(base_url or "").hostname
    if host:
        text = re.sub(re.escape(host), "<address>", text, flags=re.IGNORECASE)
    return text



ESCALATE_TOOL = "ask_expert"
ESCALATE_DESCRIPTION = (
    "Hand the rest of this task to the expert model (a stronger, more expensive model). Use it "
    "when the task is beyond you: a hard design or debugging question, code you don't "
    "understand, or after your own attempts failed. The expert continues this same turn with "
    "the whole conversation; you stop. Don't use it for routine work you can do yourself."
)

REVIEW_SYSTEM = (
    "You are the senior reviewer of changes another (smaller) model made to a codebase. "
    "Check the diff against the user's request: bugs, wrong logic, missing pieces, broken "
    "edge cases, security problems. Ignore style nits. Answer in the user's language. Start "
    "your answer with exactly one line: APPROVE if the change is correct and complete, or "
    "CHANGES if it needs fixing. After CHANGES, list each problem briefly with the file and "
    "what to do. Be concise."
)
MAX_REVIEW_DIFF = 40_000


class ProfileError(ValueError):
    pass


_WARNED: set[str] = set()


def _warn_once(message: str) -> None:
    if message not in _WARNED:
        _WARNED.add(message)
        import sys

        print(f"quark: {message}", file=sys.stderr)


def load_profiles(saved: dict | None = None) -> dict[str, dict]:
    saved = config.load_saved_config() if saved is None else saved
    profiles = saved.get("profiles") or {}
    if not isinstance(profiles, dict):
        raise ProfileError('"profiles" in ~/.quark/config.json must be an object of name -> settings')
    result = {}
    for name, spec in profiles.items():
        if not isinstance(spec, dict) or not spec.get("provider"):
            raise ProfileError(f'Profile "{name}" needs at least a "provider"')
        unknown = set(spec) - set(PROFILE_KEYS)
        if unknown:
            # A setting this version doesn't know (a typo, or one from a newer Quark) is skipped
            # with a warning: it mustn't stop Quark from starting.
            _warn_once(f'Profile "{name}": ignoring unknown setting(s) {", ".join(sorted(unknown))}')
        result[str(name)] = {k: v for k, v in spec.items() if k in PROFILE_KEYS}
    return result


def load_duo_settings(saved: dict | None = None) -> dict:
    saved = config.load_saved_config() if saved is None else saved
    duo = saved.get("duo") or {}
    if not isinstance(duo, dict):
        raise ProfileError('"duo" in ~/.quark/config.json must be an object')
    return dict(duo)


def build_profile_provider(name: str, spec: dict, extra: dict | None = None) -> "Provider":
    """A Provider from a profile's settings, resolved like the command line flags are."""
    from .providers import get_provider

    provider_name = spec["provider"]
    key = spec.get("api_key")
    if not key and spec.get("api_key_env"):
        import os

        key = os.environ.get(spec["api_key_env"], "")
        if not key:
            raise ProfileError(f'Profile "{name}": {spec["api_key_env"]} is not set')
    if extra and provider_name in extra:
        key = key or ""
    else:
        try:
            key = config.resolve_api_key(provider_name, key)
        except RuntimeError as exc:
            # "openai" at another address (Ollama, a local server) needs no OpenAI key: a profile
            # made from `quark web --provider openai --base-url …` runs without one.
            base = (spec.get("base_url") or "").lower()
            if not (provider_name == "openai" and base and "api.openai.com" not in base):
                raise ProfileError(f'Profile "{name}": {exc}') from None
            key = config.OPTIONAL_KEY_PLACEHOLDER
    provider = get_provider(
        provider_name,
        api_key=key,
        model=config.resolve_model(provider_name, spec.get("model")),
        base_url=spec.get("base_url"),
        api_version=config.resolve_azure_api_version(),
        region=config.resolve_region(),
        vertex_project=config.resolve_vertex_project(),
        extra=extra,
    )
    provider.timeout = float(spec.get("request_timeout") or config.resolve_request_timeout())
    if spec.get("request_timeout") or config.request_timeout_is_set():
        provider.stall_timeout = None
    if spec.get("max_tokens"):
        provider.max_tokens = int(spec["max_tokens"])
    if "images" in spec:
        provider.supports_images = bool(spec["images"])
    from .providers.openai import OpenAIProvider

    provider.supports_audio = config.resolve_audio(
        spec.get("audio") if isinstance(spec.get("audio"), str) else (None if "audio" not in spec else ("on" if spec["audio"] else "off")),
        provider.model,
        isinstance(provider, OpenAIProvider) and not getattr(provider, "is_ollama", False),
    )
    provider.profile = name
    return provider


class Profiles:
    """The named providers of this run, built on first use and kept (one connection pool each)."""

    def __init__(self, main: "Provider", main_window: int | None = None, specs: dict | None = None, extra: dict | None = None):
        self.specs = load_profiles() if specs is None else specs
        self.extra = extra
        main.profile = MAIN_PROFILE
        self._built: dict[str, Provider] = {MAIN_PROFILE: main}
        self._windows: dict[str, int | None] = {MAIN_PROFILE: main_window}

    def reload(self) -> None:
        """Rereads the profiles from the config (after a setup screen saved one); profiles whose
        settings changed are rebuilt on next use."""
        specs = load_profiles()
        for name in list(self._built):
            if name != MAIN_PROFILE and specs.get(name) != self.specs.get(name):
                del self._built[name]
                self._windows.pop(name, None)
        self.specs = specs

    def names(self) -> list[str]:
        return [MAIN_PROFILE, *[n for n in self.specs if n != MAIN_PROFILE]]

    def get(self, name: str) -> "Provider":
        if name in self._built:
            return self._built[name]
        if name not in self.specs:
            raise ProfileError(f"No profile named '{name}'. Profiles: {', '.join(self.names())}")
        provider = build_profile_provider(name, self.specs[name], self.extra)
        self._built[name] = provider
        return provider

    def window(self, name: str) -> int | None:
        if name in self._windows:
            return self._windows[name]
        value = self.specs.get(name, {}).get("context_window")
        return int(value) if value else None

    def set_window(self, name: str, window: int | None) -> None:
        """For this run: the context window of the model now in use under `name`."""
        self._windows[name] = window

    def describe(self, name: str) -> str:
        if name in self._built:
            provider = self._built[name]
            return f"{getattr(provider, 'name', '')} · {provider.model}"
        spec = self.specs.get(name, {})
        return f"{spec.get('provider', '?')} · {spec.get('model') or config.DEFAULT_MODELS.get(spec.get('provider', ''), '?')}"


@dataclass
class Route:
    role: str
    reason: str
    text: str


@dataclass
class Duo:
    """Which profiles are the worker and the expert, and the rules that pick between them."""

    profiles: Profiles
    worker_name: str
    expert_name: str = MAIN_PROFILE
    enabled: bool = True
    review: str = "edits"
    review_fixes: int = 1
    plan_role: str = EXPERT
    escalate_on_failure: bool = True
    keywords: tuple[str, ...] = DEFAULT_EXPERT_KEYWORDS
    # After the worker's server fails, turns go straight to the expert for this long instead
    # of paying the worker's retries every time.
    worker_retry_after: float = 300.0
    worker_down_until: float = 0.0
    stats: dict[str, int] = field(default_factory=lambda: {"worker_turns": 0, "expert_turns": 0, "escalations": 0, "reviews": 0, "fix_rounds": 0})

    @classmethod
    def from_settings(cls, profiles: Profiles, settings: dict) -> "Duo":
        if not settings.get("worker"):
            raise ProfileError('"duo" needs a "worker" profile')
        review = str(settings.get("review", "edits")).lower()
        if review not in ("edits", "off"):
            raise ProfileError('"duo.review" must be "edits" or "off"')
        plan = str(settings.get("plan", EXPERT)).lower()
        if plan not in (WORKER, EXPERT):
            raise ProfileError('"duo.plan" must be "worker" or "expert"')
        keywords = settings.get("expert_keywords")
        duo = cls(
            profiles=profiles,
            worker_name=str(settings["worker"]),
            expert_name=str(settings.get("expert") or MAIN_PROFILE),
            enabled=settings.get("enabled", True) is not False,
            review=review,
            review_fixes=max(0, int(settings.get("review_fixes", 1))),
            plan_role=plan,
            escalate_on_failure=settings.get("escalate_on_failure", True) is not False,
            worker_retry_after=float(settings.get("worker_retry_after", 300)),
            keywords=tuple(str(k).lower() for k in keywords) if isinstance(keywords, list) else DEFAULT_EXPERT_KEYWORDS,
        )
        duo.check()
        return duo

    def check(self) -> None:
        for name in (self.worker_name, self.expert_name):
            if name != MAIN_PROFILE and name not in self.profiles.specs:
                raise ProfileError(f"No profile named '{name}'. Profiles: {', '.join(self.profiles.names())}")
        if self.worker_name == self.expert_name:
            raise ProfileError("The worker and the expert must be different profiles")

    @property
    def worker(self) -> "Provider":
        return self.profiles.get(self.worker_name)

    @property
    def expert(self) -> "Provider":
        return self.profiles.get(self.expert_name)

    def provider(self, role: str) -> "Provider":
        return self.expert if role == EXPERT else self.worker

    def smallest_window(self) -> int | None:
        windows = [w for w in (self.profiles.window(self.worker_name), self.profiles.window(self.expert_name)) if w]
        return min(windows) if windows else None

    def choose(self, text: str, mode: str) -> Route:
        stripped = text.lstrip()
        for prefix, role in (("/expert", EXPERT), ("/worker", WORKER)):
            if stripped.lower().startswith(prefix) and (len(stripped) == len(prefix) or stripped[len(prefix)].isspace()):
                rest = stripped[len(prefix):].strip()
                return Route(role, f"you asked for the {role} ({prefix})", rest or text)
        wait = self.worker_down_until - time.monotonic()
        if wait > 0:
            return Route(EXPERT, f"the worker failed recently (trying it again in {max(1, round(wait / 60))} min)", text)
        if mode == "plan" and self.plan_role == EXPERT:
            return Route(EXPERT, "Plan mode", text)
        lowered = text.lower()
        for keyword in self.keywords:
            if re.search(rf"(?<!\w){re.escape(keyword)}(?!\w)", lowered):
                return Route(EXPERT, f"the message mentions '{keyword}'", text)
        return Route(WORKER, "routine work", text)

    def worker_is_down(self) -> bool:
        return self.worker_down_until > time.monotonic()

    def worker_failed(self) -> None:
        self.worker_down_until = time.monotonic() + self.worker_retry_after

    def describe_model(self, name: str) -> str:
        """One line about a profile for the models themselves: which model, through what, and
        whether it runs locally or remotely. Never includes keys or addresses: the expert is
        often a cloud model, and the worker's address is nothing it needs to know."""
        provider = self.profiles.get(name)
        model = provider.model
        via = getattr(provider, "name", "") or "?"
        url = getattr(provider, "base_url", "") or ""
        if model.endswith(":cloud") or model.endswith("-cloud"):
            where = "Ollama cloud (runs on Ollama's servers)"
        elif url and LOCAL_URL_RE.search(url):
            where = "a server on the user's own machine or network"
        elif url:
            where = "a remote server"
        else:
            where = f"the {via} API"
        line = f"profile '{name}': model {model} via the {via} provider, on {where}"
        description = self.profiles.specs.get(name, {}).get("description")
        if description:
            line += f" ({description})"
        return line

    def roster(self) -> str:
        """What both models are told about the pair, so neither invents others."""
        return (
            "\n\nModels in this conversation. These two are the only ones: don't name, count or "
            "guess at any other model, and if asked which models are in use, answer with exactly these.\n"
            f"- Worker (routine turns): {self.describe_model(self.worker_name)}.\n"
            f"- Expert (hard turns, Plan mode, /expert messages, takeovers when the worker fails or "
            f"asks, and reviews of the worker's edits): {self.describe_model(self.expert_name)}.\n"
            "Earlier assistant messages in the history may come from either of them."
        )

    def summary(self) -> str:
        state = "on" if self.enabled else "off"
        lines = [
            f"Duo {state}.\n",
            f"- worker: {self.worker_name} ({self.profiles.describe(self.worker_name)})",
            f"- expert: {self.expert_name} ({self.profiles.describe(self.expert_name)})",
            f"- review of the worker's edits: {'on' if self.review == 'edits' else 'off'}"
            + (f", {self.review_fixes} fix round(s)" if self.review == "edits" else ""),
            f"- Plan mode turns: {self.plan_role}",
            f"- expert takes over when the worker fails: {'yes' if self.escalate_on_failure else 'no'}"
            + (" (the worker is resting after a failure)" if self.worker_down_until > time.monotonic() else ""),
            "\nThis run: "
            + ", ".join(
                f"{value} {label}"
                for label, value in (
                    ("worker turn(s)", self.stats["worker_turns"]),
                    ("expert turn(s)", self.stats["expert_turns"]),
                    ("escalation(s)", self.stats["escalations"]),
                    ("review(s)", self.stats["reviews"]),
                    ("fix round(s)", self.stats["fix_rounds"]),
                )
            ),
        ]
        return "\n".join(lines)


class AskExpertTool(Tool):
    """Lets the worker hand the current turn to the expert. The agent loop does the switch."""

    name = ESCALATE_TOOL
    description = ESCALATE_DESCRIPTION
    parameters = {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "description": "Why the expert should take over, in one sentence."}
        },
        "required": ["reason"],
    }

    def __init__(self) -> None:
        self.requested: str | None = None

    def run(self, reason: str = "", **_: Any) -> str:
        self.requested = reason.strip() or "the worker asked for help"
        return "Handing over to the expert model; it continues from here."


def parse_review(text: str) -> tuple[bool, str]:
    """(approved, the review's body). Anything not clearly APPROVE counts as asking for changes,
    unless it's empty."""
    stripped = text.strip()
    if not stripped:
        return True, ""
    first, _, rest = stripped.partition("\n")
    head = first.strip().strip("*#` ").upper()
    if head.startswith("APPROVE"):
        return True, rest.strip()
    if head.startswith("CHANGES"):
        return False, rest.strip() or stripped
    return ("APPROVE" in head and "CHANGES" not in head), stripped
