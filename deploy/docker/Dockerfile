# Quark on a server (a VPS, a Raspberry Pi): `quark web` for the phone, with the computer off.
# Built from this checkout by deploy/compose.yaml; see docs/server.md.
#
#   docker compose -f deploy/compose.yaml up -d --build
#
# QUARK_VERSION=0.12.0 (a build arg) installs that release from PyPI instead of the checkout.

FROM python:3.12-slim AS build
ARG QUARK_VERSION=""
COPY . /src
RUN python -m venv /opt/quark \
 && if [ -n "$QUARK_VERSION" ]; then \
      /opt/quark/bin/pip install --no-cache-dir "quark-ai[server]==$QUARK_VERSION"; \
    else \
      /opt/quark/bin/pip install --no-cache-dir "/src[server]"; \
    fi \
 && /opt/quark/bin/quark --version

FROM python:3.12-slim
# What the agent's run_shell needs to work on code (git, ssh for pushes, ripgrep for search)
# and bubblewrap for its sandbox. tini reaps the commands' children.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      bubblewrap ca-certificates curl git less openssh-client procps ripgrep tini \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 1000 --shell /bin/bash quark \
 && mkdir -p /workspace && chown quark:quark /workspace
COPY --from=build /opt/quark /opt/quark
COPY deploy/docker/entrypoint.sh /usr/local/bin/quark-server
ENV PATH="/opt/quark/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    QUARK_UPDATE_COMMAND="git pull && docker compose -f deploy/compose.yaml up -d --build" \
    QUARK_PORT=8765
USER quark
WORKDIR /workspace
VOLUME ["/home/quark", "/workspace"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/manifest.webmanifest' % os.environ.get('QUARK_PORT','8765'), timeout=4)"
ENTRYPOINT ["tini", "--", "quark-server"]
