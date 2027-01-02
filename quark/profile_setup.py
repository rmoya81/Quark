"""Adding, testing and removing provider profiles, for the setup screens of the TUI, the web
UI / desktop app and Telegram and for `/provider add`. Profiles are kept in
~/.quark/config.json ("profiles", see routing.py); an API key typed into a setup screen goes to
~/.quark/.env as QUARK_PROFILE_<NAME>_API_KEY and the profile names it with "api_key_env", so
the config file never holds a real key."""

from __future__ import annotations

import os
import re

from . import config
from .routing import MAIN_PROFILE, PROFILE_KEYS, ProfileError, build_profile_provider, load_duo_settings, load_profiles

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")

# What the setup screens offer, in order: the provider id, a label, its usual endpoint, and
# whether it needs a key. "custom" is any local OpenAI-compatible server (Strata, llama.cpp,
# vLLM, LM Studio...).
PRESETS: list[dict] = [
    {"provider": "custom", "label": "Local server (OpenAI-compatible: Strata, llama.cpp, vLLM, LM Studio)",
     "base_url": "http://127.0.0.1:8080/v1", "key": False},
    {"provider": "ollama", "label": "Ollama (local models and :cloud models)", "base_url": "http://localhost:11434/v1", "key": False},
    {"provider": "anthropic", "label": "Anthropic (Claude)", "base_url": None, "key": True},
    {"provider": "openai", "label": "OpenAI", "base_url": None, "key": True},
    {"provider": "gemini", "label": "Google Gemini", "base_url": None, "key": True},
    {"provider": "openrouter", "label": "OpenRouter", "base_url": None, "key": True},
    {"provider": "deepseek", "label": "DeepSeek", "base_url": None, "key": True},
    {"provider": "mistral", "label": "Mistral", "base_url": None, "key": True},
    {"provider": "groq", "label": "Groq", "base_url": None, "key": True},
    {"provider": "xai", "label": "xAI (Grok)", "base_url": None, "key": True},
    {"provider": "moonshot", "label": "Moonshot (Kimi)", "base_url": None, "key": True},
]
PRESET_BY_PROVIDER = {p["provider"]: p for p in PRESETS}
CONTEXT_CHOICES = (8192, 32768, 65536, 128000, 200000)


def key_env_name(name: str) -> str:
    return "QUARK_PROFILE_" + re.sub(r"[^A-Za-z0-9]", "_", name).upper() + "_API_KEY"


def set_global_env(var: str, value: str) -> None:
    """Writes VAR=value to ~/.quark/.env (replacing an older value, mode 600) and to os.environ."""
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    lines = []
    if config.GLOBAL_ENV_PATH.is_file():
        lines = [
            line
            for line in config.GLOBAL_ENV_PATH.read_text(encoding="utf-8").splitlines()
            if line.split("=", 1)[0].strip() != var
        ]
    lines.append(f"{var}={value}")
    config.GLOBAL_ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        config.GLOBAL_ENV_PATH.chmod(0o600)
    except OSError:
        pass
    os.environ[var] = value


def check_name(name: str) -> str:
    name = (name or "").strip()
    if name == MAIN_PROFILE:
        raise ProfileError("'main' is reserved for the provider Quark was started with")
    if not NAME_RE.match(name):
        raise ProfileError("A profile name is up to 40 letters, numbers, '-', '_' or '.', e.g. strata")
    return name


def clean_spec(spec: dict) -> dict:
    """The settings a profile keeps, with empty values dropped and numbers checked."""
    if not spec.get("provider"):
        raise ProfileError("Choose a provider")
    clean: dict = {}
    for key in PROFILE_KEYS:
        value = spec.get(key)
        if value is None or value == "":
            continue
        if key in ("context_window", "max_tokens"):
            value = int(value)
            if value <= 0:
                raise ProfileError(f"{key} must be a positive number")
        elif key == "request_timeout":
            value = float(value)
        elif key == "images":
            value = bool(value)
        else:
            value = str(value).strip()
        clean[key] = value
    if clean["provider"] in ("custom", "cloudflare", "azure") and not clean.get("base_url"):
        raise ProfileError(f"A {clean['provider']} profile needs the server's URL (base_url)")
    if clean.get("base_url") and not re.match(r"^https?://", clean["base_url"]):
        raise ProfileError("The URL must start with http:// or https://")
    return clean


LOCAL_HOST_RE = re.compile(r"^(https?://)(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?=[:/]|$)")


def in_wsl() -> bool:
    try:
        return "microsoft" in open("/proc/sys/kernel/osrelease", encoding="utf-8").read().lower()
    except OSError:
        return False


def windows_host_ip() -> str | None:
    """From inside WSL 2 (NAT networking), the Windows host's address: the default gateway, or
    else the nameserver WSL writes into /etc/resolv.conf."""
    try:
        for line in open("/proc/net/route", encoding="utf-8").read().splitlines()[1:]:
            fields = line.split()
            if len(fields) > 2 and fields[1] == "00000000" and fields[2] != "00000000":
                raw = bytes.fromhex(fields[2])
                return ".".join(str(b) for b in reversed(raw))
    except (OSError, ValueError):
        pass
    try:
        for line in open("/etc/resolv.conf", encoding="utf-8"):
            if line.startswith("nameserver"):
                return line.split()[1]
    except (OSError, IndexError):
        pass
    return None


WSL_HINT = (
    "Quark runs in WSL and the server is probably on Windows: make it listen on 0.0.0.0 (not only "
    "127.0.0.1) and allow its port in the Windows firewall, then use http://{host}:{port}/v1. Or turn on "
    "mirrored networking (networkingMode=mirrored in %UserProfile%\\.wslconfig, then wsl --shutdown) so "
    "127.0.0.1 works from WSL too."
)


def probe(spec: dict, api_key: str | None = None) -> dict:
    """Tries a profile before it's saved: {"ok": bool, "models": [{"id", ...}], "error": str}.
    "ok" with no models means the server answered but doesn't list them. In WSL, a local URL that
    doesn't answer is tried on the Windows host too; when that works the result carries the
    "base_url" to use instead and a "note" saying why."""
    result = _probe(spec, api_key)
    url = spec.get("base_url") or ""
    match = LOCAL_HOST_RE.match(url)
    if result["ok"] or not match or not in_wsl() or "can't connect" not in result["error"]:
        return result
    host = windows_host_ip()
    port = (re.match(r"^https?://[^/]+:(\d+)", url) or [None, "80"])[1]
    if host:
        alternative = LOCAL_HOST_RE.sub(lambda m: f"{m.group(1)}{host}", url, count=1)
        second = _probe({**spec, "base_url": alternative}, api_key)
        if second["ok"]:
            second["base_url"] = alternative
            second["note"] = (
                f"Nothing answered at {url} from WSL, but the Windows host ({host}) did: using {alternative}. "
                "That address can change when Windows restarts; mirrored networking in .wslconfig avoids it."
            )
            return second
    result["error"] += ". " + WSL_HINT.format(host=host or "WINDOWS-IP", port=port)
    return result


def _probe(spec: dict, api_key: str | None = None) -> dict:
    spec = dict(spec)
    if api_key:
        spec["api_key"] = api_key
    try:
        provider = build_profile_provider("test", clean_spec(spec))
    except (ProfileError, ValueError, RuntimeError) as exc:
        return {"ok": False, "models": [], "error": str(exc)}
    try:
        models = provider.list_models()
    except NotImplementedError:
        return {"ok": True, "models": [], "error": ""}
    except Exception as exc:  # noqa: BLE001 - the screen shows why
        return {"ok": False, "models": [], "error": _describe(exc)}
    return {"ok": True, "models": models, "error": ""}


def _describe(exc: Exception) -> str:
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        hint = " (check the API key)" if code in (401, 403) else ""
        return f"the server answered {code}{hint}"
    if isinstance(exc, httpx.ConnectError):
        return "can't connect: is the server running at that address?"
    if isinstance(exc, httpx.TimeoutException):
        return "the server didn't answer in time"
    return str(exc) or exc.__class__.__name__


def save_profile(name: str, spec: dict, api_key: str | None = None) -> dict:
    """Adds or replaces a profile in ~/.quark/config.json. A typed API key goes to ~/.quark/.env.
    Returns the saved settings."""
    name = check_name(name)
    spec = dict(spec)
    if api_key:
        spec.pop("api_key", None)
        var = key_env_name(name)
        set_global_env(var, api_key.strip())
        spec["api_key_env"] = var
    clean = clean_spec(spec)
    saved = config.load_saved_config()
    profiles = dict(saved.get("profiles") or {})
    profiles[name] = clean
    saved["profiles"] = profiles
    config.save_config(saved)
    return clean


MAIN_KEYS = ("provider", "model", "base_url", "context_window")


def main_settings() -> dict:
    """What ~/.quark/config.json says about "main" (the provider Quark starts with)."""
    saved = config.load_saved_config()
    provider = saved.get("provider") or ""
    env_var = config.API_KEY_ENV_VARS.get(provider)
    return {
        "provider": provider,
        "model": saved.get("model") or config.DEFAULT_MODELS.get(provider, ""),
        "base_url": saved.get("base_url"),
        "context_window": saved.get("context_window"),
        "has_key": bool(env_var and os.environ.get(env_var, "").strip()),
    }


def save_main(spec: dict, api_key: str | None = None) -> dict:
    """Changes "main" in ~/.quark/config.json: the top-level provider, model, base_url and
    context_window, the same keys `quark init` and the setup screen write. An empty value
    removes the key (the provider's default). A typed key goes to ~/.quark/.env under the
    provider's usual variable (OPENAI_API_KEY...). Returns the saved settings."""
    clean = clean_spec({k: spec.get(k) for k in MAIN_KEYS})
    saved = config.load_saved_config()
    provider_changed = saved.get("provider") != clean["provider"]
    for key in MAIN_KEYS:
        if key in clean:
            saved[key] = clean[key]
        else:
            saved.pop(key, None)
    if "model" not in clean and provider_changed:
        saved["model"] = config.DEFAULT_MODELS.get(clean["provider"], "")
    config.save_config(saved)
    env_var = config.API_KEY_ENV_VARS.get(clean["provider"])
    if api_key and api_key.strip() and env_var:
        set_global_env(env_var, api_key.strip())
    return clean


def remove_profile(name: str) -> None:
    saved = config.load_saved_config()
    profiles = dict(saved.get("profiles") or {})
    if name not in profiles:
        raise ProfileError(f"No profile named '{name}'")
    duo = saved.get("duo") or {}
    if name in (duo.get("worker"), duo.get("expert")):
        raise ProfileError(f"'{name}' is the duo's {'worker' if duo.get('worker') == name else 'expert'}; choose another one first")
    del profiles[name]
    saved["profiles"] = profiles
    config.save_config(saved)


def save_duo(worker: str | None, expert: str | None = None, enabled: bool = True) -> dict:
    """Saves who plays each role ("duo" in the config). worker None removes the duo."""
    saved = config.load_saved_config()
    if not worker:
        saved.pop("duo", None)
        config.save_config(saved)
        return {}
    known = set(load_profiles(saved)) | {MAIN_PROFILE}
    expert = expert or MAIN_PROFILE
    for role, value in (("worker", worker), ("expert", expert)):
        if value not in known:
            raise ProfileError(f"No profile named '{value}' for the {role}")
    if worker == expert:
        raise ProfileError("The worker and the expert must be different profiles")
    duo = load_duo_settings(saved)
    duo.update({"worker": worker, "expert": expert, "enabled": bool(enabled)})
    saved["duo"] = duo
    config.save_config(saved)
    return duo


def suggest_name(spec: dict) -> str:
    """A short name for a new profile: 'local' for a local server, else from the model."""
    existing = set(load_profiles())
    url = spec.get("base_url") or ""
    model = (spec.get("model") or "").split("/")[-1].split(":")[0]
    if spec.get("provider") == "custom" and re.search(r"//(localhost|127\.|0\.0\.0\.0|\[::1\])", url):
        base = "local"
    else:
        base = re.sub(r"[^A-Za-z0-9_.-]", "-", model or spec.get("provider") or "profile")[:30] or "profile"
    name, n = base, 2
    while name in existing or name == MAIN_PROFILE:
        name, n = f"{base}-{n}", n + 1
    return name


def describe_profiles(current: str | None = None, duo: dict | None = None) -> list[dict]:
    """The saved profiles for a setup screen: name, settings (no keys), and role."""
    duo = duo if duo is not None else load_duo_settings()
    rows = []
    for name, spec in load_profiles().items():
        role = "worker" if duo.get("worker") == name else "expert" if duo.get("expert") == name else None
        rows.append(
            {
                "name": name,
                "provider": spec.get("provider"),
                "model": spec.get("model") or config.DEFAULT_MODELS.get(spec.get("provider", ""), ""),
                "base_url": spec.get("base_url"),
                "context_window": spec.get("context_window"),
                "has_key": bool(spec.get("api_key_env") or spec.get("api_key")),
                "role": role,
                "current": name == current,
            }
        )
    return rows


# -- Settings › Models: providers (connections) and who runs each role ------------------------
#
# The screens speak of providers ("Ollama", "Strata at 192.168.1.10") and of the model each role
# uses; profiles stay underneath. A connection is what several profiles may share: the provider,
# its address and its key. Choosing a model for a role picks, or makes, the profile for it.

SETTINGS_SAVED = "models_from_settings"


def mark_saved_from_settings(saved: dict | None = None) -> dict:
    """Once models are chosen in Settings, those win over --provider/--model/--base-url given to
    `quark web`/`quark serve` when the computer starts it (server.Server._try_build)."""
    saved = config.load_saved_config() if saved is None else saved
    saved[SETTINGS_SAVED] = True
    config.save_config(saved)
    return saved


def main_spec(saved: dict | None = None) -> dict:
    saved = config.load_saved_config() if saved is None else saved
    provider = saved.get("provider") or config.resolve_provider(None)
    spec = {"provider": provider, "model": saved.get("model") or config.DEFAULT_MODELS.get(provider, "")}
    for key in ("base_url", "api_key_env", "context_window"):
        if saved.get(key):
            spec[key] = saved[key]
    if saved.get("main_label"):
        spec["label"] = saved["main_label"]
    if saved.get("main_catalog"):
        spec["catalog"] = saved["main_catalog"]
    return spec


_LOCAL_HOSTS = ("127.0.0.1", "0.0.0.0", "[::1]", "::1")


def _server_url(url: str | None) -> str:
    """An address as the server it points at: no trailing "/", any spelling of this computer
    ("127.0.0.1", "0.0.0.0") as localhost, lower case."""
    url = (url or "").strip().rstrip("/").lower()
    for host in _LOCAL_HOSTS:
        url = url.replace(f"//{host}:", "//localhost:").replace(f"//{host}/", "//localhost/")
        if url.endswith(f"//{host}"):
            url = url[: -len(host)] + "localhost"
    return url


def _is_ollama_url(url: str | None) -> bool:
    return ":11434" in _server_url(url)


def server_of(spec: dict) -> tuple[str, str]:
    """(provider, address) of the server a spec talks to. "openai" pointed at an address that
    isn't OpenAI's is really Ollama (port 11434) or a local server: `quark web --provider openai
    --base-url http://localhost:11434/v1` and Ollama added in Settings are the same place."""
    from .providers import OLLAMA_DEFAULT_BASE_URL

    provider = spec.get("provider") or ""
    url = _server_url(spec.get("base_url"))
    if provider == "ollama":
        return "ollama", url or _server_url(OLLAMA_DEFAULT_BASE_URL)
    if provider in ("openai", "custom") and url and "api.openai.com" not in url:
        return ("ollama" if _is_ollama_url(url) else "custom"), url
    return provider, url


def connection_key(spec: dict) -> tuple:
    return (*server_of(spec), spec.get("api_key_env") or "")


def _has_key(spec: dict) -> bool:
    if spec.get("api_key") or (spec.get("api_key_env") and os.environ.get(spec["api_key_env"], "").strip()):
        return True
    var = config.API_KEY_ENV_VARS.get(spec.get("provider") or "")
    return bool(var and os.environ.get(var, "").strip())


def list_connections(saved: dict | None = None, main: dict | None = None) -> list[dict]:
    """main (`main`: what runs now, when it isn't what is saved) and every profile, grouped by
    connection, main's first."""
    saved = config.load_saved_config() if saved is None else saved
    specs = {MAIN_PROFILE: main or main_spec(saved), **load_profiles(saved)}
    groups: dict[tuple, dict] = {}
    for name, spec in specs.items():
        key = connection_key(spec)
        group = groups.get(key)
        if group is None:
            preset = PRESET_BY_PROVIDER.get(key[0] or spec.get("provider") or "")
            group = groups[key] = {
                "id": name,
                "provider": key[0] or spec.get("provider"),
                "base_url": spec.get("base_url"),
                "has_key": _has_key(spec),
                "needs_key": bool(preset and preset["key"]) or (
                    not preset and key[0] not in config.PROVIDERS_WITHOUT_REQUIRED_KEY
                ),
                "profiles": [],
                "models": [],
                # The name given to it in Settings; else a local server is best known by the
                # name it was saved under ("strata").
                "label": spec.get("label") or (name if name != MAIN_PROFILE and key[0] == "custom" else None),
                # Added from the list of every provider (models.dev): its id there, for its logo
                # and its models' prices.
                "catalog": spec.get("catalog"),
            }
        group["profiles"].append(name)
        if spec.get("label") and not group.get("named"):
            group["label"], group["named"] = spec["label"], True
        elif group["label"] is None and name != MAIN_PROFILE and key[0] == "custom":
            group["label"] = name
        model = spec.get("model") or config.DEFAULT_MODELS.get(spec.get("provider") or "", "")
        if model and model not in group["models"]:
            group["models"].append(model)
    for group in groups.values():
        group.pop("named", None)
    return list(groups.values())


def profile_for(source: str, model: str, saved: dict | None = None, main_ok: bool = True) -> str:
    """The profile that runs `model` on the connection of profile `source`: that one when it
    already has the model, another of the same connection that has it, or a new one. With
    `main_ok` False never "main" (a flow step keeps its model when main changes)."""
    saved = config.load_saved_config() if saved is None else saved
    specs = {MAIN_PROFILE: main_spec(saved), **load_profiles(saved)}
    if source not in specs:
        raise ProfileError(f"No provider profile named '{source}'")
    src = specs[source]
    model = (model or "").strip() or src.get("model") or ""
    if (src.get("model") or "") == model and (main_ok or source != MAIN_PROFILE):
        return source
    key = connection_key(src)
    for name, spec in specs.items():
        if connection_key(spec) == key and (spec.get("model") or "") == model and (main_ok or name != MAIN_PROFILE):
            return name
    spec = {k: src[k] for k in ("provider", "base_url", "api_key_env") if src.get(k)}
    # "openai" started with Ollama's address has no OpenAI key to give a new profile.
    spec["provider"] = server_of(src)[0] or spec["provider"]
    spec["model"] = model
    name = suggest_name(spec)
    save_profile(name, spec)
    return name


def set_main_model(source: str, model: str) -> dict:
    """The one model (and the duo's "main"): `model` of the connection of profile `source`,
    written as the top-level provider settings."""
    saved = config.load_saved_config()
    specs = {MAIN_PROFILE: main_spec(saved), **load_profiles(saved)}
    if source not in specs:
        raise ProfileError(f"No provider profile named '{source}'")
    src = specs[source]
    model = (model or "").strip() or src.get("model") or ""
    clean = save_main(
        {
            "provider": src["provider"],
            "base_url": src.get("base_url"),
            "model": model,
            # The window belongs to the model it was set for.
            "context_window": src.get("context_window") if (src.get("model") or "") == model else None,
        }
    )
    saved = config.load_saved_config()
    if src.get("api_key_env"):
        saved["api_key_env"] = src["api_key_env"]
    elif source != MAIN_PROFILE:
        saved.pop("api_key_env", None)
    if source != MAIN_PROFILE:
        # The provider's name and its place in the list of every provider go along with it.
        for key, value in (("main_label", src.get("label")), ("main_catalog", src.get("catalog"))):
            if value:
                saved[key] = value
            else:
                saved.pop(key, None)
    mark_saved_from_settings(saved)
    return clean


def add_connection(spec: dict, api_key: str | None = None) -> str:
    """A provider added in Settings › Providers: saved as a profile named as asked (a local
    server: «strata»), else after its provider."""
    wanted_name = str(spec.get("name") or "").strip()
    spec = {k: v for k, v in spec.items() if k in ("provider", "base_url", "model", "context_window", "label", "catalog") and v}
    provider = spec.get("provider") or ""
    if not spec.get("model"):
        spec["model"] = config.DEFAULT_MODELS.get(provider, "") or None
    saved = config.load_saved_config()
    profiles = load_profiles(saved)
    # Already there (same provider at the same address): a new key replaces its key, no copy.
    wanted = server_of(spec)
    for name, have in {MAIN_PROFILE: main_spec(saved), **profiles}.items():
        if server_of(have) == wanted:
            if api_key and api_key.strip():
                if name == MAIN_PROFILE:
                    var = have.get("api_key_env") or config.API_KEY_ENV_VARS.get(provider)
                    if var:
                        set_global_env(var, api_key.strip())
                else:
                    save_profile(name, {k: v for k, v in profiles[name].items() if k not in ("api_key", "api_key_env")}, api_key)
            return name
    existing = set(profiles) | {MAIN_PROFILE}
    base = re.sub(r"[^A-Za-z0-9_.-]", "-", (wanted_name or provider or "provider"))[:30] or "provider"
    name, n = base, 2
    while name in existing:
        name, n = f"{base}-{n}", n + 1
    save_profile(name, spec, api_key)
    return name


def edit_connection(profile: str, base_url: str | None = None, api_key: str | None = None,
                    label: str | None = None) -> list[str]:
    """Changes a provider in place: every profile of its connection (main's too) gets the new
    address, key or name, so the models and roles that run on it keep running on it. `None`
    leaves a setting as it is; an empty label drops the name. Returns the profiles changed."""
    saved = config.load_saved_config()
    group = next((g for g in list_connections(saved) if profile in g["profiles"]), None)
    if group is None:
        raise ProfileError(f"No provider profile named '{profile}'")
    provider = group["provider"] or ""
    url = None
    if base_url is not None:
        url = base_url.strip()
        if not url:
            raise ProfileError("Write the server's address")
        moved = server_of({"provider": provider, "base_url": url})
        for other in list_connections(saved):
            if other["id"] != group["id"] and server_of({"provider": other["provider"], "base_url": other["base_url"]}) == moved:
                raise ProfileError("Another provider already uses that address")
    key = (api_key or "").strip() or None
    name = None if label is None else (label.strip()[:40] or "")
    profiles = dict(saved.get("profiles") or {})
    for member in group["profiles"]:
        if member == MAIN_PROFILE:
            if url is not None:
                saved["base_url"] = url
            if name is not None:
                if name:
                    saved["main_label"] = name
                else:
                    saved.pop("main_label", None)
            if key:
                var = saved.get("api_key_env") or config.API_KEY_ENV_VARS.get(saved.get("provider") or provider)
                if var:
                    set_global_env(var, key)
            continue
        spec = dict(profiles[member])
        if url is not None:
            spec["base_url"] = url
        if name is not None:
            if name:
                spec["label"] = name
            else:
                spec.pop("label", None)
        if key:
            var = key_env_name(member)
            set_global_env(var, key)
            spec.pop("api_key", None)
            spec["api_key_env"] = var
        profiles[member] = clean_spec(spec)
    saved["profiles"] = profiles
    config.save_config(saved)
    mark_saved_from_settings()
    return list(group["profiles"])


def connection_uses(names: list[str], saved: dict | None = None) -> list[dict]:
    """What runs on the profiles `names` (one provider): main, the duo's roles, flow steps."""
    from .flows import load_flows

    saved = config.load_saved_config() if saved is None else saved
    uses: list[dict] = []
    if MAIN_PROFILE in names:
        uses.append({"kind": "main"})
    duo = load_duo_settings(saved)
    if duo.get("worker"):
        if duo["worker"] in names:
            uses.append({"kind": "worker"})
        if (duo.get("expert") or MAIN_PROFILE) in names:
            uses.append({"kind": "expert"})
    for flow, spec in load_flows(saved).items():
        for step in spec["steps"]:
            if (step.get("profile") or MAIN_PROFILE) in names:
                uses.append({"kind": "step", "flow": flow, "step": step.get("name") or ""})
    return uses


def replace_connection(profile: str, source: str, model: str) -> list[str]:
    """Removes the provider of profile `profile` after moving everything that runs on it (main,
    the duo's roles, flow steps) to `model` of the provider of profile `source`."""
    from .flows import load_flows

    saved = config.load_saved_config()
    groups = list_connections(saved)
    group = next((g for g in groups if profile in g["profiles"]), None)
    if group is None:
        raise ProfileError(f"No provider profile named '{profile}'")
    names = list(group["profiles"])
    if source in names:
        raise ProfileError("Choose a model from another provider")
    model = (model or "").strip()
    if not model:
        raise ProfileError("Choose the model that takes its place")
    if MAIN_PROFILE in names:
        set_main_model(source, model)
    saved = config.load_saved_config()
    duo = load_duo_settings(saved)
    if duo.get("worker"):
        worker, expert = duo["worker"], duo.get("expert") or MAIN_PROFILE
        if worker in names:
            worker = profile_for(source, model, main_ok=False)
        if expert in names and expert != MAIN_PROFILE:
            expert = profile_for(source, model, main_ok=False)
        if worker == expert:
            # One model can't be both: the expert stays, or main takes that place.
            expert = MAIN_PROFILE if worker != MAIN_PROFILE else None
        if expert is None:
            save_duo(None)
        else:
            save_duo(worker, expert, duo.get("enabled", True) is not False)
    saved = config.load_saved_config()
    flows = load_flows(saved)
    changed = False
    for spec in flows.values():
        for step in spec["steps"]:
            name = step.get("profile") or MAIN_PROFILE
            # A step that follows main ("main", no model of its own) goes where main went.
            if name in names and not (name == MAIN_PROFILE and not step.get("model")):
                step["profile"] = profile_for(source, model, main_ok=False)
                step["model"] = model
                changed = True
    if changed:
        saved = config.load_saved_config()
        saved["flows"] = flows
        config.save_config(saved)
    saved = config.load_saved_config()
    profiles = dict(saved.get("profiles") or {})
    removed = [n for n in names if n != MAIN_PROFILE and n in profiles]
    for name in removed:
        profiles.pop(name, None)
    saved["profiles"] = profiles
    mark_saved_from_settings(saved)
    return removed


def remove_connection(profile: str) -> list[str]:
    """Removes every profile of the connection `profile` belongs to. Refused while main, the
    duo or a flow uses it. Returns the removed names."""
    from .flows import profiles_in_use

    saved = config.load_saved_config()
    group = next((g for g in list_connections(saved) if profile in g["profiles"]), None)
    if group is None:
        raise ProfileError(f"No provider profile named '{profile}'")
    if MAIN_PROFILE in group["profiles"]:
        raise ProfileError("This provider runs the main model: choose a model from another provider first")
    duo = load_duo_settings(saved)
    flows = profiles_in_use(saved)
    for name in group["profiles"]:
        if name in (duo.get("worker"), duo.get("expert")):
            role = "worker" if duo.get("worker") == name else "expert"
            raise ProfileError(f"This provider runs the {role}: choose another model for it first")
        if name in flows:
            raise ProfileError(f"This provider runs a step of the flow '{flows[name][0]}': change that step first")
    profiles = dict(saved.get("profiles") or {})
    for name in group["profiles"]:
        profiles.pop(name, None)
    saved["profiles"] = profiles
    config.save_config(saved)
    return group["profiles"]
