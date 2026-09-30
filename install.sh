#!/usr/bin/env bash
# Sets up Quark: a Python venv, the package (editable, with dev deps), and a .env
# you can fill in. Safe to re-run — it never overwrites an existing .env.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

REQUIRED_MAJOR=3
REQUIRED_MINOR=10

if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 not found. Install Python ${REQUIRED_MAJOR}.${REQUIRED_MINOR}+ first." >&2
    exit 1
fi

PY_VERSION="$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
PY_MAJOR="${PY_VERSION%%.*}"
PY_MINOR="${PY_VERSION##*.}"
if [ "$PY_MAJOR" -lt "$REQUIRED_MAJOR" ] || { [ "$PY_MAJOR" -eq "$REQUIRED_MAJOR" ] && [ "$PY_MINOR" -lt "$REQUIRED_MINOR" ]; }; then
    echo "Error: Python ${REQUIRED_MAJOR}.${REQUIRED_MINOR}+ required, found ${PY_VERSION}." >&2
    exit 1
fi
echo "Using Python ${PY_VERSION}."

if [ ! -d .venv ]; then
    echo "Creating virtual environment in .venv ..."
    python3 -m venv .venv
else
    echo ".venv already exists, reusing it."
fi

echo "Installing quark (editable) with dev dependencies ..."
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -e ".[dev]"

if [ ! -f .env ]; then
    cp .env.example .env
    echo "Created .env from .env.example — edit it and add your API key(s)."
else
    echo ".env already exists, leaving it untouched."
fi

cat <<'EOF'

Done. Next steps:
  source .venv/bin/activate
  $EDITOR .env            # add ANTHROPIC_API_KEY and/or OPENAI_API_KEY
  quark chat "hola"
EOF
