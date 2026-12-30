from __future__ import annotations

import getpass
import re
import socket

REDACTED = "[redacted]"

_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    # Quark's own: a paired phone's device key and a webhook's secret (only their hashes are
    # kept on disk, so they can't be found among the configured values).
    re.compile(r"\bqd_[A-Za-z0-9_-]{32,}"),
    re.compile(r"\bwhk_[A-Za-z0-9_-]{24,}"),
]

# NAME=value / "name": "value" where the name looks like a credential.
_ASSIGNMENT = re.compile(
    r"""(?ix)
    # The name starts where a word does: tried from inside a long run of letters (minified code,
    # base64) the match took time growing with the square of its length (20,000 characters: 10 s).
    (?<![\w.-])
    ( [\w.-]*(?:api[_-]?key|secret|token|passw(?:or)?d|credential)[\w.-]* ["']? \s* [:=] \s* ["']? )
    ( [^\s"',;]{6,} )
    """
)


def redact_secrets(text: str) -> str:
    """Mask likely API keys, tokens and passwords in text shown to the model or the user."""
    for pattern in _PATTERNS:
        text = pattern.sub(REDACTED, text)
    return _ASSIGNMENT.sub(lambda m: m.group(1) + REDACTED, text)


# What a shared conversation must not carry even when it doesn't look like a key: the values
# you actually configured (they can be any shape), your home folder and private addresses.
_SECRET_NAME = re.compile(r"(?i)(api[_-]?key|secret|token|passw(?:or)?d|credential|authorization|auth|cookie|private)")
_TELEGRAM_TOKEN = re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b")
_TAILNET_HOST = re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.ts\.net\b", re.I)
_PRIVATE_IP = re.compile(
    r"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d{1,3}\.\d{1,3}\b"
)
MIN_KNOWN_SECRET = 8  # shorter configured values ("ollama", "1") would hide ordinary words


def _values_named_like_secrets(data, found: set[str], secret_parent: bool = False) -> None:
    if isinstance(data, dict):
        for key, value in data.items():
            _values_named_like_secrets(value, found, secret_parent or bool(_SECRET_NAME.search(str(key))))
    elif isinstance(data, list):
        for value in data:
            _values_named_like_secrets(value, found, secret_parent)
    elif isinstance(data, str) and secret_parent:
        value = data.strip()
        if value.lower().startswith(("bearer ", "basic ")):
            value = value.split(None, 1)[1]
        if len(value) >= MIN_KNOWN_SECRET:
            found.add(value)


def _env_file_secrets(path, found: set[str]) -> None:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    for line in lines:
        name, sep, value = line.strip().removeprefix("export ").partition("=")
        if sep and not name.startswith("#") and _SECRET_NAME.search(name):
            value = value.strip().strip("'\"")
            if len(value) >= MIN_KNOWN_SECRET:
                found.add(value)


# Addresses saved in config.json that aren't named base_url/url: the relay, the web address
# the phone uses, the ntfy topic (whose name is all it takes to read and send your notices).
_ADDRESS_KEYS = ("base_url", "url", "web_url", "web_relay", "web_notify")


def _notify_topic(config_dir, found: set[str]) -> None:
    """The ntfy topic in "web_notify": on a public server, knowing it is reading your notices."""
    import json
    from pathlib import Path
    from urllib.parse import urlsplit

    try:
        value = json.loads((Path(config_dir) / "config.json").read_text(encoding="utf-8")).get("web_notify")
    except (OSError, ValueError, AttributeError):
        return
    if not isinstance(value, str) or not value.strip():
        return
    value = value.strip()
    found.add(value)
    topic = urlsplit(value).path.strip("/")
    if len(topic) >= MIN_KNOWN_SECRET:
        found.add(topic)


def known_secrets(config_dir, workspace=None, environ=None) -> set[str]:
    """The secret values configured on this machine: keys and tokens in Quark's own files
    (config.json, telegram.json, mcp.json, .env, the quark web token…), in the project's .env
    and in environment variables named like secrets. Values, never names."""
    import json
    import os
    from pathlib import Path

    found: set[str] = set()
    environ = os.environ if environ is None else environ
    for name, value in environ.items():
        if _SECRET_NAME.search(name) and len(value.strip()) >= MIN_KNOWN_SECRET:
            found.add(value.strip())
    config_dir = Path(config_dir)
    if config_dir.is_dir():
        for path in config_dir.glob("*.json"):
            try:
                _values_named_like_secrets(json.loads(path.read_text(encoding="utf-8")), found)
            except (OSError, ValueError):
                continue
        for path in list(config_dir.glob("*token*")) + list(config_dir.glob("*key*")):
            if path.is_file() and path.suffix not in (".json", ".pub") and path.stat().st_size < 4096:
                try:
                    value = path.read_text(encoding="utf-8").strip()
                except (OSError, UnicodeDecodeError):
                    continue
                if len(value) >= MIN_KNOWN_SECRET:
                    found.add(value)
        _env_file_secrets(config_dir / ".env", found)
        _notify_topic(config_dir, found)
    if workspace:
        _env_file_secrets(Path(workspace) / ".env", found)
    return found


def configured_hosts(config_dir) -> set[str]:
    """Host names of the model servers in config.json (base_url, also in profiles) and of the
    relay, the web address and a self-hosted ntfy server, except the
    public ones every provider shares: where your own server lives is nobody else's business."""
    import json
    from pathlib import Path
    from urllib.parse import urlsplit

    hosts: set[str] = set()

    def walk(data):
        if isinstance(data, dict):
            for key, value in data.items():
                if key in _ADDRESS_KEYS and isinstance(value, str):
                    host = urlsplit(value).hostname
                    if host and host not in ("localhost", "127.0.0.1") and not _PUBLIC_API_HOST.search(host):
                        hosts.add(host)
                else:
                    walk(value)
        elif isinstance(data, list):
            for value in data:
                walk(value)

    for name in ("config.json", "mcp.json", "telegram.json"):
        try:
            walk(json.loads((Path(config_dir) / name).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return hosts


_PUBLIC_API_HOST = re.compile(
    r"(?i)(^|\.)(ntfy\.sh|openai\.com|anthropic\.com|googleapis\.com|openrouter\.ai|mistral\.ai|groq\.com|x\.ai|deepseek\.com|"
    r"fireworks\.ai|together\.xyz|cerebras\.ai|azure\.com|cloudflare\.com|huggingface\.co|moonshot\.(ai|cn)|github\.com)$"
)


def _user_name() -> str | None:
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - no name to hide, then
        return None


class ShareRedactor:
    """Hides what a conversation must not carry when it leaves your machine: anything that
    looks like a key or token, the values you really configured (whatever their shape), your
    home folder's path, your user and computer names as a shell prompt shows them ("you@pc")
    and the addresses of your private servers. Counts what it hid."""

    def __init__(self, secrets=(), hosts=(), home: str | None = None, user: str | None = None,
                 machine: str | None = None):
        # Longest first, so a value that contains another one is hidden whole.
        self.secrets = sorted({s for s in secrets if s}, key=len, reverse=True)
        self.hosts = sorted({h for h in hosts if h}, key=len, reverse=True)
        self.home = home.rstrip("/\\") if home and len(home.rstrip("/\\")) > 1 else None
        self.hidden = 0
        # Only the pair, never either name alone: "ubuntu" or "dev" also turn up as plain words.
        self.prompt = None
        if user and machine:
            short = re.escape(machine.split(".")[0])
            self.prompt = re.compile(rf"(?<![\w.@-]){re.escape(user)}@{short}(?:\.[\w-]+)*(?![\w@-])", re.I)

    @classmethod
    def for_machine(cls, workspace=None) -> "ShareRedactor":
        from pathlib import Path

        from . import config

        return cls(
            known_secrets(config.CONFIG_DIR, workspace),
            configured_hosts(config.CONFIG_DIR),
            str(Path.home()),
            _user_name(),
            socket.gethostname(),
        )

    def _sub(self, pattern, replacement, text: str) -> str:
        text, count = pattern.subn(replacement, text)
        self.hidden += count
        return text

    def __call__(self, text: str) -> str:
        if not text:
            return text
        for value in self.secrets:
            if value in text:
                self.hidden += text.count(value)
                text = text.replace(value, REDACTED)
        for pattern in _PATTERNS + [_TELEGRAM_TOKEN]:
            text = self._sub(pattern, REDACTED, text)
        text = self._sub(_ASSIGNMENT, lambda m: m.group(1) + REDACTED, text)
        for host in self.hosts:
            text = self._sub(re.compile(re.escape(host), re.I), "<private-host>", text)
        if self.prompt is not None:
            text = self._sub(self.prompt, "user@host", text)
        text = self._sub(_TAILNET_HOST, "<private-host>", text)
        text = self._sub(_PRIVATE_IP, "<private-ip>", text)
        if self.home:
            # Your user name is in it; "~" says the same to whoever reads the conversation.
            for home in {self.home, self.home.replace("\\", "\\\\")}:  # also as written in JSON
                text = re.sub(re.escape(home) + r"(?![\w.-])", "~", text)
        return text
