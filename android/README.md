# Quark for Android

A remote control for the Quark running on your computer. The app doesn't run a model or the
agent: it shows the interface of your computer's `quark web` (the same one its browser shows),
signed in with a key of this phone's own, and adds what a browser tab can't do:

| | |
| --- | --- |
| **Pairing** | Scan the QR of **Open on your phone** (or paste the link `quark web --pair` prints). The app gets a device key (`POST /api/pair` with `"key": true`) and keeps it sealed with a key of the Android Keystore. Several computers can be paired; long-press one to rename or forget it. |
| **Notices** | On by themselves after pairing, with nothing else to install: Android only asks to allow notifications. The app has a [UnifiedPush](https://unifiedpush.org) distributor built in ([embedded FCM distributor](https://codeberg.org/UnifiedPush/android-embedded_fcm_distributor)) that registers with the phone's Google Play services the way a browser does for Web Push, with the computer's VAPID key: no Firebase project, account or key of ours. The app subscribes to `quark web`'s Web Push with that endpoint (`POST /api/push/subscribe`); notices are encrypted for this phone only (RFC 8291), so Google carries an opaque blob, and they open the conversation when tapped. A "needs your OK" notice has **Deny** and **Tell it what to do** (type the instruction in the notice): both refuse without opening the app (`POST /api/answer`). There is no Allow button on purpose: allowing needs the conversation on screen. On a phone without Google services, or if you prefer it, **Another app for notices…** in the settings switches to a UnifiedPush app such as [ntfy](https://f-droid.org/packages/io.heckel.ntfy/). Needs `cryptography` on the computer (`pipx inject quark-ai cryptography`). |
| **Without Tailscale** | A computer with `quark web --relay` ([docs/relay.md](../docs/relay.md)) shows a `quark://relay?...` QR. The app keeps a tunnel for it on `127.0.0.1` (a fixed port per computer) that carries each connection over a WebSocket to the relay and, inside, TLS 1.3 to the computer, checking the computer's public key against the pin in the QR before sending anything (`RelayTunnel.kt`, OkHttp for the WebSocket, the platform's SSLEngine for TLS). The page, notices, Deny and the widget all go through it. Android 10 or newer. |
| **Several computers** | The phone button of the page (left column) lists the paired computers to switch with one tap; a long press on the app's icon lists them too. |
| **Widget** | A home screen widget says, for each paired computer, how many permissions wait for your OK and how many conversations are working. Tap it to open the computer with something waiting; it refreshes with a notice, when you leave the app, with its own button and every 30 minutes. |
| **Approvals with fingerprint** | Optional: allowing a step asks for the fingerprint, face or screen lock first. Refusing never does. |
| **Share → Quark** | Text, links, photos, PDFs and text files shared from any app go into the composer of the conversation on screen. Nothing is sent by itself. |
| **Voice notes, photos, files** | The page's microphone and attach buttons work as in Chrome (the app asks for the microphone the first time). |
| **Updates** | The app checks GitHub Releases (at most every 6 hours) and offers a newer version in a bar above the page. It installs it only if the APK's SHA-256 matches the manifest **and it is signed with the same key as the app installed**. Android then asks to confirm. On a phone with Android's **Advanced Protection** on (or an administrator's rule against installing apps), no app may install apps from outside the Play Store: the app says so and offers the command to update it from a computer with wireless debugging (`adb install -r`), instead of the greyed-out "Install unknown apps" switch. |

Why a native shell around the server's own page, and not Tauri 2 for Android as first planned:
the interface comes from the computer, so it is always the version that matches the computer's
`quark web` and its API (no app/server version skew), there is one interface for browser,
desktop and phone, and the app is under 1 MB with no Rust or NDK build. What needs Android
itself (Keystore, UnifiedPush, the camera, the fingerprint, installing updates, Share) is a
few small Kotlin classes.

## Build

Needs JDK 17+ and the Android SDK (platform 36, build-tools 36).

```sh
cd android
./gradlew testGithubDebugUnitTest assembleGithubDebug   # app/build/outputs/apk/github/debug/app-github-debug.apk
adb install -r app/build/outputs/apk/github/debug/app-github-debug.apk
```

There are two builds (flavors) of the same app: `github`, the one on GitHub Releases, and
`fdroid`, the one F-Droid builds (see "F-Droid" below); swap `Github` for `Fdroid` in the task
names for the other. The debug build installs beside a release one (`io.github.rmoya81.quark.debug`). The app's
version is Quark's (`pyproject.toml`): 0.11.2 → version code 1102.

To try it against a `quark web` on the same computer from the emulator, set
`"web_url": "http://10.0.2.2:8765/"` and `"web_allow_hosts": ["10.0.2.2"]` in
`~/.quark/config.json`, then `quark web --pair` prints a link the emulator can use.

## Signing key

Android only installs an update signed with the **same key** as the installed app, and this
app checks it too before installing. So the release key is created once, by the maintainer,
and kept safe: **if it is lost, installed apps can't be updated any more** (everyone has to
uninstall and install again). It is never committed (`*.jks` and `keystore.properties` are in
`.gitignore`).

1. Create it (on your own computer, once):

   ```sh
   keytool -genkeypair -keystore ~/.android-keys/quark-release.jks -alias quark \
           -keyalg RSA -keysize 4096 -validity 10000 -dname "CN=Quark"
   ```

   Keep a copy of the `.jks` file and its password somewhere safe (a password manager, an
   encrypted USB stick), like the desktop updater key.

2. Local release builds: create `android/keystore.properties` (ignored by git):

   ```properties
   storeFile=/home/you/.android-keys/quark-release.jks
   storePassword=…
   keyAlias=quark
   keyPassword=…
   ```

   then `./gradlew assembleGithubRelease`.

3. Releases on GitHub: add four repository secrets (Settings → Secrets and variables → Actions):

   | Secret | Value |
   | --- | --- |
   | `ANDROID_KEYSTORE_BASE64` | `base64 -w0 ~/.android-keys/quark-release.jks` |
   | `ANDROID_KEYSTORE_PASSWORD` | the store password |
   | `ANDROID_KEY_ALIAS` | `quark` |
   | `ANDROID_KEY_PASSWORD` | the key password |

   On a version bump, `release.yml` calls `android.yml`, which builds the signed APK and
   attaches `quark-android.apk`, `quark-android.apk.sha256` and `quark-android.json` (the update
   manifest, `scripts/update_manifest.py`) to the release. Without the secrets the release
   simply has no APK.
   If that step fails on a release that's already out, fix it on main and attach the APK
   by hand: Actions → Android app → Run workflow, with the tag (e.g. `v0.11.0`).

## Updates

The app reads `https://github.com/rmoya81/Quark/releases/latest/download/quark-android.json`:

```json
{"version": "0.11.0", "versionCode": 1100,
 "apk": "https://github.com/rmoya81/Quark/releases/download/v0.11.0/quark-android.apk",
 "sha256": "…", "cert": "…", "notes": "…", "minSdk": 28}
```

The APK must come from `https://github.com/rmoya81/Quark/releases/download/`. Before
installing, the app checks the SHA-256, that it is this app with that higher version code, and
that every signer of the APK is a signer of the installed app (and the manifest's `cert`).
[Obtainium](https://github.com/ImranR98/Obtainium) can also follow the releases.

## F-Droid

F-Droid builds the app from source and signs it with its own key. It takes no library that
talks to Google's services and no app that updates itself, so it builds the `fdroid` flavor:

| | `github` (GitHub Releases) | `fdroid` (F-Droid) |
| --- | --- | --- |
| Notices | Built-in distributor (Google's push), or a UnifiedPush app | A UnifiedPush app such as [ntfy](https://f-droid.org/packages/io.heckel.ntfy/); the app offers to get it |
| Updates | Itself, from GitHub Releases | F-Droid |
| Permissions it doesn't have | | `c2dm.RECEIVE`, `REQUEST_INSTALL_PACKAGES` |

The flavor's extras live in `app/src/github/` and in `githubImplementation(...)`; the code asks
`BuildConfig.SELF_UPDATE`. CI builds, tests and lints both and checks that the F-Droid APK has
neither the Google library nor those permissions. Store texts and pictures (English, Spanish)
are in `fastlane/metadata/android/`, where F-Droid reads them. The `fdroiddata` metadata and how
to submit it: `packaging/README.md`, "F-Droid".

