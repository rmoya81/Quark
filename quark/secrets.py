from __future__ import annotations

import re

REDACTED = "[redacted]"

_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"),
]

# NAME=value / "name": "value" where the name looks like a credential.
_ASSIGNMENT = re.compile(
    r"""(?ix)
    ( [\w.-]*(?:api[_-]?key|secret|token|passw(?:or)?d|credential)[\w.-]* ["']? \s* [:=] \s* ["']? )
    ( [^\s"',;]{6,} )
    """
)


def redact_secrets(text: str) -> str:
    """Mask likely API keys, tokens and passwords in text shown to the model or the user."""
    for pattern in _PATTERNS:
        text = pattern.sub(REDACTED, text)
    return _ASSIGNMENT.sub(lambda m: m.group(1) + REDACTED, text)
