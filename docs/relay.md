# Phone access without Tailscale: the relay

[Tailscale](phone.md#1-reach-the-computer-privately) is still the recommended way to reach
`quark web` from your phone. When you can't use it (a work computer, a network that blocks it,
a phone where you don't want a VPN), Quark can go through a **relay** instead: a small server
that both the computer and the phone dial out to. Nothing is opened on the computer, and the
relay **can't read or change anything**: the phone and the computer talk TLS 1.3 to each other
through it.

The relay is off unless you turn it on, and Quark runs no public relay: you host your own (a
small VPS, a Raspberry Pi with a domain, anything that can take a WebSocket). [Quark on a server](server.md)
packages one, with Caddy for HTTPS, next to a server's `quark web`.

```
 phone ── WebSocket ──► relay ◄── WebSocket ── computer (quark web)
   └─────────────── TLS 1.3, end to end ───────────────┘
```

## Set it up

Install the extra packages on the relay server and on the computer:

```bash
pip install "quark-ai[relay]"     # websockets, cryptography and segno (the QR in the terminal)
```

**On the server**, run the relay behind HTTPS. With [Caddy](https://caddyserver.com) (automatic
certificates):

```bash
quark relay serve --port 8790      # listens on 127.0.0.1:8790
```

```
# /etc/caddy/Caddyfile
relay.example.com {
    reverse_proxy 127.0.0.1:8790
}
```

Without a proxy, `quark relay serve --host 0.0.0.0 --port 443 --cert fullchain.pem --key privkey.pem`
serves `wss://` itself. Plain `ws://` works too (the content is encrypted end to end anyway), but
then anyone on the network sees which room you use and when.

**On the computer:**

```bash
quark web --relay wss://relay.example.com
```

It's saved as `"web_relay"` in `~/.quark/config.json`, so next time `quark web` is enough;
`quark web --relay off` turns it off. `quark relay status` shows the setting and this computer's
pin.

**On the phone:** "Open on your phone" in `quark web` (or `quark web --pair`) shows a QR with a
`quark://relay?...` link. Scan it with the Quark app: the phone doesn't need Tailscale. If
Tailscale is also set up, "Open on your phone" has a second choice with the Tailscale address (for
a browser, or a phone with Tailscale on), and `quark web --pair` prints both links, each saying
which it is, and draws the relay's QR. One code, it works once, through either.

On a laptop, the same link works with a browser:

```bash
quark relay connect 'quark://relay?url=...'    # then open the address it prints
```

## What the relay can and can't do

The computer has a certificate of its own (made once, kept in `~/.quark/relay.json`, mode 0600).
The QR carries the SHA-256 of its public key (the *pin*); the phone checks it before it sends a
single byte, so a relay that puts its own certificate in the middle gets nothing. Inside the
encrypted tunnel is the usual `quark web`: pairing codes that work once for 5 minutes, a key for
each device, sign-out with `quark web --revoke`.

| A hostile relay (or whoever controls it) | |
| --- | --- |
| **Sees** | The computer's and the phone's IP addresses, the room id, when they talk and how much. |
| **Can** | Refuse to carry anything, or cut connections. Then use Tailscale. |
| **Can't** | Read or change what goes through (TLS 1.3). Pretend to be your computer (the phone checks the pin). Use the agent: inside the tunnel it still needs a device key or a fresh pairing code. Make your computer connect anywhere else. |

Other details:

- The computer proves to the relay it owns its room (the relay checks the hash of a secret only
  the computer has), so someone who saw the QR can't take the computer's place on an honest relay.
- What arrives through the relay is never treated as "this computer": it can't make pairing QRs or
  manage devices with a page's cookie, its `Host` must be the phone's local tunnel and its `Origin`
  must match.
- The phone's tunnel listens on `127.0.0.1` only. Another app on the phone can connect to it, but
  without the app's cookie it only gets the sign-in wall.
- `quark relay reset` makes a new room and certificate: every phone paired through the relay
  needs a new QR. Do it if the computer's `~/.quark/relay.json` may have leaked.
- Limits: 32 connections at once per computer, 64 per room on the relay, 2,000 rooms, 1 MiB per
  message, 10 seconds for the computer to answer.

Notices (Web Push, ntfy) don't go through the relay: they work as they do with Tailscale.

## Under the hood

- Relay protocol (all WebSockets, binary messages): the computer waits on `/v1/listen/<room>`
  with `X-Quark-Room-Key`; a phone opens `/v1/connect/<room>`; the relay tells the computer
  `{"open": id}` and the computer opens `/v1/accept/<room>/<id>`; from then on the relay copies
  messages both ways.
- TLS: the `ssl` module (OpenSSL) over memory buffers on the computer and in `quark relay
  connect`; the platform's `SSLEngine` in the Android app. TLS 1.3 only, a P-256 certificate.
- Code: `quark/relay.py`. Tests, hostile relays included: `tests/test_relay.py`.
