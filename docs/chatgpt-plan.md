# Use your ChatGPT plan

If you pay for ChatGPT (Go, Plus, Pro or Business), Quark can use that plan instead of an API key.
OpenAI offers this to open-source apps that run on your own computer or server, which is what Quark is
([OpenAI's guide for these apps](https://developers.openai.com/siwc/token-sharing-open-source)).

```bash
quark login chatgpt          # opens the browser: sign in and allow Quark to use your plan
quark --provider chatgpt     # or choose "your ChatGPT plan" in `quark init`
```

The first time, ChatGPT asks you to name the app (it suggests "Quark") and to allow it to use your
plan. Quark then uses the models your plan lists; `/model` shows them. While it does, the status line
says **Using ChatGPT plan**.

## What counts and where to see it

- Every request Quark sends counts toward your plan's usage limits, like ChatGPT itself. On Plus, the
  5-hour limit is shared with every app that uses your plan. Connecting Quark adds no allowance.
- See and limit what Quark uses in [ChatGPT settings → Usage](https://chatgpt.com/settings/usage).
  You can give Quark a weekly cap there, or turn it off.
- When a limit is reached Quark stops and says so, with that link. It never switches to an API key on
  its own.
- Quark shows no dollar cost for these requests: they're paid by the plan.

## Sign out

```bash
quark logout chatgpt   # revokes Quark's access at OpenAI and deletes the tokens here
quark login --status   # who is signed in
```

You can also disconnect Quark from ChatGPT: **Settings → Security and login**.

## Details

- **Where it signs in.** On the computer that runs Quark: the browser comes back to
  `http://127.0.0.1:1455/auth/callback` (another free port on later sign-ins). For a browser on
  another machine (a server over SSH), use `quark login chatgpt --paste` and paste the address the
  browser ended on; it fails to load, and that's expected.
- **What is saved.** `~/.quark/chatgpt-auth.json`, readable only by you: the tokens, your account's
  email, the app registration ChatGPT issued, and a random id for this computer. Tokens last one hour
  and renew on their own for as long as you keep using Quark (the renewal lasts 30 days). Nothing goes
  in logs or in your sessions.
- **More than one account.** `quark login chatgpt --new-account` adds another; the last one signed in
  is the one used.
- **Phone, Telegram, `quark web`.** They use the plan of the computer they run on: sign in there
  once.
- **What OpenAI doesn't take on this route.** A maximum answer length and temperature are not sent;
  OpenAI's own tools (image generation, file search, code interpreter) aren't offered. Quark's own
  tools, images and reasoning effort work.

## Other subscriptions

Only OpenAI publishes terms that let an app like Quark use a subscription. The others, as of
December 2026:

| Subscription | Can Quark use it? | Why |
| --- | --- | --- |
| Claude Pro / Max | No | Anthropic's terms forbid using the sign-in of these plans in any other tool. Use an API key. |
| Google AI Pro / Ultra (Gemini CLI, Antigravity) | No | Google says using Gemini CLI's sign-in from other software breaks its terms and can get the account suspended. Use an API key from AI Studio. |
| GitHub Copilot | No | GitHub supports it only in OpenCode, by agreement, and through its own Copilot SDK. The endpoint other tools use is undocumented. |
| Z.ai GLM Coding Plan, Kimi Code | Not yet | They work with an API key in a list of approved tools, and Quark isn't on those lists. |
