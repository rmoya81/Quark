#!/bin/sh
# Installs or updates Quark as a systemd service on a Debian, Ubuntu or Raspberry Pi OS server
# (docs/server.md). Run as root:
#
#   sudo sh deploy/systemd/install.sh                  # quark-ai[server] from PyPI
#   sudo sh deploy/systemd/install.sh --from .         # this checkout instead
#   sudo sh deploy/systemd/install.sh --relay          # also your own relay (quark-relay)
#   sudo /opt/quark/install.sh --update                # later: the newest version, then restart
#
# It makes a system user `quark` (home /var/lib/quark), a virtual environment in /opt/quark
# owned by root (so the agent can't change Quark itself), the settings file /etc/quark/quark.env
# and the service quark-web, which starts at boot.
set -eu

SOURCE=""
UPDATE=0
RELAY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --from) SOURCE="$2"; shift 2 ;;
    --update) UPDATE=1; shift ;;
    --relay) RELAY=1; shift ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

if [ "$(id -u)" != 0 ]; then
  echo "Run it as root (sudo)." >&2
  exit 1
fi
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p /etc/quark

# Where Quark comes from: remembered, so --update reinstalls from the same place.
if [ -n "$SOURCE" ]; then
  case "$SOURCE" in
    /*|.*) SOURCE="$(cd "$SOURCE" && pwd)[server]" ;;
  esac
  echo "$SOURCE" > /etc/quark/install-source
elif [ -f /etc/quark/install-source ]; then
  SOURCE=$(cat /etc/quark/install-source)
else
  SOURCE="quark-ai[server]"
  echo "$SOURCE" > /etc/quark/install-source
fi

if [ "$UPDATE" = 1 ]; then
  echo "Updating Quark from $SOURCE ..."
  /opt/quark/bin/pip install --quiet --upgrade "$SOURCE"
  /opt/quark/bin/quark --version
  systemctl restart quark-web
  if systemctl is-enabled --quiet quark-relay 2>/dev/null; then systemctl restart quark-relay; fi
  echo "Done: quark-web restarted. Paired phones stay signed in."
  exit 0
fi

if command -v apt-get >/dev/null 2>&1; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    python3 python3-venv bubblewrap ca-certificates git openssh-client ripgrep >/dev/null
else
  echo "No apt-get: install python3 (3.10+), python3-venv, bubblewrap and git yourself." >&2
fi

if ! id quark >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /var/lib/quark --shell /bin/sh quark
fi
install -d -o quark -g quark -m 0700 /var/lib/quark /var/lib/quark/projects

python3 -m venv /opt/quark
/opt/quark/bin/pip install --quiet --upgrade pip
/opt/quark/bin/pip install --quiet --upgrade "$SOURCE"
install -m 0755 "$HERE/../quark-server.sh" /opt/quark/bin/quark-server
install -m 0755 "$0" /opt/quark/install.sh

if [ ! -f /etc/quark/quark.env ]; then
  install -m 0640 -o root -g quark "$HERE/quark.env.example" /etc/quark/quark.env
  echo "Wrote /etc/quark/quark.env: put your model and API key there."
fi
install -m 0644 "$HERE/quark-web.service" /etc/systemd/system/quark-web.service
if [ "$RELAY" = 1 ]; then
  install -m 0644 "$HERE/quark-relay.service" /etc/systemd/system/quark-relay.service
fi
systemctl daemon-reload
systemctl enable --now quark-web
if [ "$RELAY" = 1 ]; then systemctl enable --now quark-relay; fi
/opt/quark/bin/quark --version
echo
echo "quark-web is running and starts at boot. Next:"
echo "  sudo nano /etc/quark/quark.env && sudo systemctl restart quark-web"
echo "  sudo -u quark /opt/quark/bin/quark-server pair      # QR for the phone"
echo "  journalctl -u quark-web -f                          # its log"
