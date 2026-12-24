# Quark on a server (computer off)

[On your phone](phone.md), Quark normally runs on your computer, so the computer has to be on.
To use it with the computer off, run it on a small server instead: a VPS, a Raspberry Pi at
home, any always-on Linux machine. The phone (and any browser) then controls the server's
Quark exactly as it would your computer's.

`deploy/` in the repository has two ways to do it, with the same safe defaults:

- **Docker** (`deploy/compose.yaml`): one command, easy to update and to remove.
- **systemd** (`deploy/systemd/install.sh`): no Docker, a service that starts at boot.

What the agent works on lives on the server: clone your projects there (the folder is
`/workspace` in Docker, `/var/lib/quark/projects` with systemd). Your computer's files and
keys are not involved.

## Safe defaults

| | |
| --- | --- |
| **Not on the internet** | `quark web` listens on the server's `127.0.0.1` only. Nothing in `deploy/` opens a port for it. The phone gets in through Tailscale or through the relay, never directly. |
| **No privileges** | It runs as its own user, `quark`, with no capabilities. In Docker the system is read-only; with systemd the service can write only `/var/lib/quark`. Quark itself is owned by root, so the agent can't change it. |
| **Commands need your OK** | `run_shell` starts in `ask` mode (change it in Settings), inside the [bubblewrap sandbox](reference.md): a command can write only in its project, and can't read `~/.quark` (the access token, device keys, the relay key) or the API keys. |
| **Signed-in devices** | The same as on a computer: pairing codes that work once for 5 minutes, a key for each phone, sign-out with `quark web --revoke`. |

## How the phone gets in

Pick one, or both:

- **[Tailscale](https://tailscale.com) on the server** (recommended). Install it on the server and on the phone, then:

    ```bash
    tailscale funnel status          # note the ports listed there: they are public
    sudo tailscale serve --bg --https=8444 http://127.0.0.1:8765
    tailscale funnel status          # 8444 must not be listed
    ```

    and set `QUARK_WEB_URL` to the address `tailscale serve status` shows
    (`https://my-server.example.ts.net:8444`).

    !!! warning "Funnel"
        Use a port that Funnel doesn't publish. Funnel is turned on per port (443, 8443 or
        10000), so `tailscale serve` on a port that already has Funnel puts `quark web` on the
        internet, and on 443 it also takes the place of what that port served before. Quark
        refuses requests that arrive through Funnel (except [webhooks](schedule.md)), but don't
        rely on that alone.

- **The [relay](relay.md)**, for a phone without Tailscale. It is end to end encrypted: the relay
  can't read anything. You can run your own on the same server (below); then set `QUARK_RELAY`
  to its `wss://` address. Only the relay is public, behind HTTPS; `quark web` still isn't.

## With Docker

You need Docker with Compose (`curl -fsSL https://get.docker.com | sh` on a Pi or a VPS).

```bash
git clone https://github.com/rmoya81/Quark.git && cd Quark
cp deploy/.env.example deploy/.env
nano deploy/.env                     # the model and its key; QUARK_WEB_URL or QUARK_RELAY
docker compose -f deploy/compose.yaml up -d --build
```

To pair the phone, print a QR in the terminal (over `ssh` is fine) and scan it, with the Quark
app or the phone's camera:

```bash
docker compose -f deploy/compose.yaml exec quark quark-server pair
```

Your own relay on the same server, with a domain that points at it and ports 80 and 443 open
(Caddy gets the certificate by itself):

```bash
# in deploy/.env
QUARK_RELAY=wss://relay.example.com
QUARK_RELAY_DOMAIN=relay.example.com
```

```bash
docker compose -f deploy/compose.yaml --profile relay --profile relay-https up -d
```

Everything Quark keeps (token, paired phones, the relay key, conversations) is in the
`quark-home` volume, and your projects are in `quark-projects`: both survive restarts and
updates. The containers start again by themselves after a crash or a reboot.

**Update:**

```bash
git pull && docker compose -f deploy/compose.yaml up -d --build
```

Paired phones stay signed in. The update button in `quark web` shows this command instead of
updating by itself, because the container's files are replaced from outside. To pin a release
from PyPI instead of the checkout, set `QUARK_VERSION` in `deploy/.env` (a release that includes
this package) and change it to update.

**Other commands:** `docker compose -f deploy/compose.yaml logs -f quark` (the log),
`... exec quark quark web --devices` (signed-in phones), `... exec quark quark web --revoke ID`.

## With systemd

On Debian, Ubuntu or Raspberry Pi OS:

```bash
git clone https://github.com/rmoya81/Quark.git && cd Quark
sudo sh deploy/systemd/install.sh            # add --relay for your own relay on this server
sudo nano /etc/quark/quark.env               # the model and its key; QUARK_WEB_URL or QUARK_RELAY
sudo systemctl restart quark-web
sudo -u quark /opt/quark/bin/quark-server pair    # QR for the phone
```

It installs `quark-ai[server]` from PyPI into `/opt/quark` (`--from .` installs this checkout
instead), makes the `quark` user (home `/var/lib/quark`) and the `quark-web` service, which starts
at boot and again after a crash. With `--relay`, put an HTTPS proxy such as Caddy in front of
`127.0.0.1:8790` (see `deploy/docker/Caddyfile`).

**Update:** `sudo /opt/quark/install.sh --update` (from the same place it was installed from).
Log: `journalctl -u quark-web -f`.

## Using a computer's browser too

From a laptop, the simplest is an SSH tunnel: the page then counts as "this computer", so it can
show the pairing QR and manage devices.

```bash
ssh -L 8765:127.0.0.1:8765 my-server
# then open the address with the token from the log:
#   docker compose -f deploy/compose.yaml logs quark | grep token
#   journalctl -u quark-web | grep token
```

With Tailscale, the `QUARK_WEB_URL` address works in any browser of yours too.

## The model

The server needs a model it can reach. The simplest is a cloud provider and its API key
(`QUARK_PROVIDER` and, for example, `ANTHROPIC_API_KEY`). A Raspberry Pi is too small to run a
useful local model, but it can use one running elsewhere on your network: `QUARK_PROVIDER=custom`
with `QUARK_BASE_URL=http://192.168.1.20:11434/v1` (Ollama, llama.cpp…). The model can also be
changed later in the browser.

## Sandbox

The log says `Sandbox: on (bubblewrap)` when it works. bubblewrap needs to make user namespaces:

- **Docker:** `compose.yaml` allows that with a seccomp profile (`deploy/docker/seccomp-userns.json`:
  Docker's default plus the namespace calls, as Podman's default does) and
  `systempaths=unconfined`, so bubblewrap can mount a `/proc` of its own. The container still
  has no capabilities. On **Ubuntu 23.10 or later** as the host, AppArmor may block user namespaces
  inside containers; if the log says the sandbox can't run, allow it on the host with
  `sudo sysctl kernel.apparmor_restrict_unprivileged_userns=0` (put it in `/etc/sysctl.d/` to keep it).
- **systemd:** Debian, Raspberry Pi OS and Ubuntu allow it to bubblewrap out of the box.

If it can't run, Quark warns in the log and runs commands without it: the container (or the
service's user) is then the only boundary, and a command could read `~/.quark`. Keep `run_shell`
in `ask` mode then, or set `QUARK_SHELL_SANDBOX=0` to silence the warning once you have decided so.

!!! note "Raspberry Pi"
    The image is built from `python:3.12-slim` and Debian packages, which exist for 64-bit ARM,
    so the same commands work on a Pi with a 64-bit system. It has been tried on x86-64 only
    so far.
