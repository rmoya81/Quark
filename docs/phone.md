# Quark on your phone

Quark keeps running on your computer, and your phone becomes a screen for it. You see the same
conversations live, send messages, answer permissions and get a notice when it needs you. Your
code and your keys never leave the computer.

There are two ways in, and they can be used together:

| | `quark web` on the phone | [Telegram](telegram.md) |
| --- | --- | --- |
| What you see | The same interface as on the computer, in the [Android app](#3-install-it-as-an-app) or installed from Chrome | A chat with a bot |
| Needs | A private connection to the computer ([Tailscale](https://tailscale.com) or similar) | A Telegram bot; nothing to open on the computer |
| Notices | ntfy or Web Push, when nobody is looking | Telegram's own |

This page covers the first. Both can be on the same conversation at once: a message from either
goes to the same agent.

## 1. Reach the computer privately

`quark web` only listens on the computer itself. To reach it from the phone without opening it to
the network, put [Tailscale](https://tailscale.com/kb/1312/serve) in front of it. Tailscale is free
for personal use, and only your own devices can connect.

```bash
# on the computer, once Tailscale is installed and signed in there and on the phone
tailscale serve --bg --https=8444 http://127.0.0.1:8765
quark web --allow-host my-pc.example.ts.net
```

Can't use Tailscale? An optional, self-hosted [relay](relay.md) gets the phone in without it,
encrypted end to end so the relay can't read anything.

`my-pc.example.ts.net` is the computer's name in your tailnet, as shown by `tailscale status`.
To avoid typing the flags every time, put both settings in `~/.quark/config.json`:

```json
{
  "web_allow_hosts": ["my-pc.example.ts.net"],
  "web_url": "https://my-pc.example.ts.net:8444"
}
```

!!! warning "Not on the internet"
    Don't use `tailscale funnel` (public) for `quark web`. Whoever can reach the page can try to
    sign in, and a signed-in device can make the agent work on your computer.

## 2. Sign the phone in

On the computer, open `quark web` at `localhost` and press **Open on your phone**. It shows a QR
code. Scan it with the phone's camera and the phone is signed in.

- The code works **once**, for **5 minutes**, and doesn't contain your access token. The phone gets
  a **key of its own**.
- The same window lists the signed-in devices, each with **Sign out**, which cuts that one off at once
  and leaves the others signed in. Lost a phone? Sign it out there, or run
  `quark web --revoke ID` (`quark web --devices` lists them).
- A key unused for 90 days stops working by itself (`"web_device_days"`; 0 keeps them).
- `quark web --new-token` signs out every browser and device at once.

## 3. Install it as an app

**The Android app** (Android 9 or newer) is the easiest: download
[quark-android.apk](https://github.com/rmoya81/Quark/releases/latest/download/quark-android.apk)
from the latest release on the phone, open it and allow installing it. Then scan the QR of
**Open on your phone** with the app. It shows the same interface, and adds notices with nothing
else to install, **Deny** right from the notice, several computers, a home screen widget,
**Share → Quark** from other apps, and updates itself from GitHub Releases. More in
[its README](https://github.com/rmoya81/Quark/blob/main/android/README.md).

Or install the page itself as an app, on any phone. Quark then opens from its own icon, full screen, and stays signed in. When the computer can't be
reached (asleep, Tailscale off), it says so and tries again every 15 seconds.

=== "Android"

    Without the app, in Chrome: menu **⋮ → Add to Home screen → Install**, or the install button at the bottom of
    the sidebar.

=== "iPhone and iPad"

    In **Safari**: **Share** (the square with an arrow; in the **···** menu if you don't see it) →
    **Add to Home Screen**, with **Open as Web App** on. Quark's **Install** button in the sidebar
    says the same. Then always open Quark from that icon: on iPhone, notices only reach the
    installed app (iOS 16.4 or later).

    - **Pair in Safari first, then add it.** Since iOS 17.2 the new app takes Safari's sign-in with
      it. On an older iPhone, or if the app opens signed out, it shows a box to **paste a pairing
      link**: make a QR with **Open on your phone** (or run `quark web --pair`), copy its link
      without opening it (in the Camera, touch and hold the link under the QR, then **Copy**) and
      paste it there. Opening the link instead would use the code up in Safari.
    - iOS may ask for the **microphone** again each time the app is opened.
    - A notice that arrives while Quark is on screen is shown and closed at once, without a sound:
      Safari ends the notices for good when a push shows nothing. If the iPhone drops them anyway,
      opening Quark turns them back on by itself (while they're still allowed in Settings).

## 4. Get notices

A notice comes when a task **needs your OK**, **finishes** or **fails**, and only when no screen is
showing that conversation. It says what happened, never what was said. Tapping it opens the
conversation.

=== "Web Push (in the installed app)"

    Tap the bell in the sidebar and allow notifications. The notices are encrypted for that phone
    only. It needs the `cryptography` package on the computer:

    ```bash
    pipx inject quark-ai cryptography      # or: pip install "quark-ai[push]"
    ```

=== "ntfy (any phone)"

    ```bash
    quark web --notify new
    ```

    It prints a private topic. Install the [ntfy](https://ntfy.sh) app, tap **+** and subscribe to
    that topic. On the public ntfy server, anyone who knows the topic can read the notices. That's
    why they say only what happened, not which folder or task, and their link only opens the
    conversation on a phone that is already signed in. With your own server, or if the names don't
    worry you, `"web_notify_names": true` in `~/.quark/config.json` adds them. Your own server:
    `quark web --notify https://ntfy.example.com/my-topic`.

## Using it

- **Approve from the phone.** A permission shows as a card with Allow, Deny, Always in this chat,
  Always in this project and **Tell it what to do**. With **Tell it what to do** you refuse, and
  what you write goes to the model.
- **Close the app whenever you like.** The reply goes on on the computer. When you come back, the
  conversation is where it got to.
- **Same conversation everywhere.** Open on the computer and the phone at once, it's one agent
  that both show live. `quark tui` and the Telegram bot join it too, instead of starting a second
  one.
- **Talk instead of typing.** The 🎤 button records a voice note and turns it into text on the
  computer (see [voice notes](getting-started.md#voice-notes)). It needs HTTPS, which
  `tailscale serve` gives.
- **Photos** are shrunk on the phone before they're sent.

## Keep `quark web` running

So the phone always finds it, run it as a service. On Linux:

```ini
# ~/.config/systemd/user/quark-web.service
[Unit]
Description=Quark web
After=network-online.target

[Service]
ExecStart=%h/.local/bin/quark --workspace %h/projects/my-app --shell-mode ask web
Restart=on-failure

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now quark-web
loginctl enable-linger "$USER"     # keeps it running when you're logged out
```

While it runs, `quark web` also runs your [scheduled tasks and webhooks](schedule.md).

To use Quark with the computer off, run it on a VPS or a Raspberry Pi instead: see
[Quark on a server](server.md).

## For app developers

Everything the page does goes through a documented HTTP API: pairing, the event stream with
replay, permissions and notices. See the [remote API](remote-api.md).
