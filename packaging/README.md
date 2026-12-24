# Packaging

Package manager definitions for Quark. They are kept here so they're versioned with the code; the copies that users install from live in a Homebrew tap, in `microsoft/winget-pkgs` and in F-Droid's `fdroiddata`.

| Path | What | Published to |
|---|---|---|
| `homebrew/Formula/quark.rb` | The `quark` CLI, built from the PyPI sdist in its own virtualenv | tap `rmoya81/homebrew-quark` |
| `homebrew/Casks/quark-app.rb` | The desktop app (`Quark.app`, Apple Silicon and Intel) | tap `rmoya81/homebrew-quark` |
| `winget/manifests/r/rmoya81/Quark/<version>/` | `rmoya81.Quark`: the standalone `quark.exe` (portable, adds `quark` to `PATH`) | `microsoft/winget-pkgs` |
| `winget/manifests/r/rmoya81/Quark/Desktop/<version>/` | `rmoya81.Quark.Desktop`: the desktop app's NSIS installer (per user) | `microsoft/winget-pkgs` |
| `fdroid/metadata/io.github.rmoya81.quark.yml` | The Android app, built by F-Droid from source (the `fdroid` flavor) | `fdroid/fdroiddata` |
| `signpath/` | Code signing of `quark-windows-x64.exe` through SignPath | SignPath.io |

## After each release

Once a release is fully out (PyPI, and the GitHub Release with the desktop builds and `quark-windows-x64.exe`):

```bash
python scripts/update_packaging.py          # the version in pyproject.toml, or give one: 0.11.1
```

It reads the SHA-256 of the PyPI sdist and of each release asset (GitHub's `digest`), points the formula, the cask and the winget manifests at that version, and stops if `pyproject.toml` has a dependency the formula has no resource for. Commit the result. Pushing it runs the **Packaging** workflow (`.github/workflows/packaging.yml`), which installs all of it for real: the formula on macOS and Linux (build, `brew test`, `brew audit --strict --online`, a turn against a scripted model), the cask on macOS, and both winget packages on Windows (`winget validate`, install, run, Apps & features entry, uninstall). Then publish to the tap and to winget as below. F-Droid notices new versions by itself.

## Homebrew

Once the tap exists, users install with:

```bash
brew tap rmoya81/quark
brew trust rmoya81/quark                       # Homebrew 7 loads third-party taps only once trusted
brew install quark                             # CLI
brew install --cask quark-app                  # desktop app
```

`quark update` knows a Homebrew install and runs `brew upgrade quark`.

### First time: create the tap

1. Create a **public** repository named `homebrew-quark` under `rmoya81` (the `homebrew-` prefix is what makes `rmoya81/quark` work), empty.
2. Copy `homebrew/Formula/` and `homebrew/Casks/` into it, commit and push.
3. Check it (on a Mac if you have one; the Packaging workflow already does the same on GitHub's macOS and Linux runners):

   ```bash
   brew tap rmoya81/quark && brew trust rmoya81/quark
   brew install --build-from-source rmoya81/quark/quark && brew test rmoya81/quark/quark
   brew install --cask rmoya81/quark/quark-app
   ```

The cask's app isn't notarized, so macOS asks the first time it opens; the cask's caveats tell users how to allow it. Homebrew's own `homebrew/cask` only takes signed and notarized apps (it disables the rest since September 2026), so the desktop app stays in the tap until it is notarized.

### New version

`python scripts/update_packaging.py`, then copy both files to the tap. When Quark's dependencies change, regenerate the formula's `resource` blocks first: in the tap, `brew update-python-resources rmoya81/quark/quark` (it skips PyPI uploads from the last 24 hours, so run it a day after the release), and copy the formula back here.

`homebrew/homebrew-core` (plain `brew install quark`, no tap) needs a project with some reach (around 75 stars or forks, or 30 watchers) and a name that isn't taken there (`quark` is free as of December 2026); try it once the tap has users.

## winget

Once accepted, users install with:

```powershell
winget install rmoya81.Quark           # CLI (quark.exe)
winget install rmoya81.Quark.Desktop   # desktop app
```

`quark update` knows a winget install and tells the user to run `winget upgrade --id rmoya81.Quark`.

### Submit

The manifests use schema 1.28.0, the one `winget-pkgs`' own tools write. On Windows, with an up-to-date winget and [`wingetcreate`](https://github.com/microsoft/winget-create) (`winget install wingetcreate`):

```powershell
git clone https://github.com/rmoya81/Quark; cd Quark\packaging\winget\manifests\r\rmoya81\Quark
$v = "0.11.1"   # the folder that's there
winget validate --manifest $v
winget validate --manifest Desktop\$v
# Submit: opens a pull request on microsoft/winget-pkgs from your account (a fork is made for you)
wingetcreate submit --token <a GitHub token with public_repo> $v
```

**Submit only `rmoya81.Quark` for now.** In the Packaging workflow the desktop installer installs silently on its own (and registers the Apps & features entry its manifest names), but through `winget install --manifest` on GitHub's Windows runner it never finishes. Until that is understood, `rmoya81.Quark.Desktop` stays here unsubmitted; try `winget install --manifest Desktop\$v` on your own PC (with `winget settings --enable LocalManifestFiles` as admin) before submitting it.

Microsoft's pipeline scans each installer. Unsigned binaries are accepted, but a SmartScreen or Defender flag on a new, unsigned file can delay the review; reply on the pull request if a moderator asks.

### New version

Once both packages are in `winget-pkgs`, either submit the folders `scripts/update_packaging.py` wrote (as above), or let `wingetcreate` write them:

```powershell
wingetcreate update rmoya81.Quark --version <x.y.z> --urls https://github.com/rmoya81/Quark/releases/download/v<x.y.z>/quark-windows-x64.exe --submit --token <token>
wingetcreate update rmoya81.Quark.Desktop --version <x.y.z> --urls https://github.com/rmoya81/Quark/releases/download/v<x.y.z>/Quark-<x.y.z>-windows-x64-setup.exe --submit --token <token>
```

## F-Droid

F-Droid builds the app itself, from this repository's tags, and signs it with its own key. It builds the `fdroid` flavor (`android/README.md`, "F-Droid"): no Google push library and no self-update. Store texts and pictures come from `android/fastlane/metadata/android/`.

`fdroid/metadata/io.github.rmoya81.quark.yml` is the file for `fdroiddata`. Its first build entry must name the **first release whose tag has the `fdroid` flavor** (it says 0.13.0 / 1300: change both numbers, the commit (the tag's full commit hash: fdroiddata refuses tags or branches there) and `CurrentVersion`/`CurrentVersionCode` if that release is another one). After that F-Droid finds new versions by itself: it reads `versionCode` and `version` from the release's `quark-android.json` and builds tag `v<version>`.

Checked with F-Droid's own tools (`fdroidserver`, December 2026): `fdroid lint` and `fdroid rewritemeta` leave it unchanged, `fdroid build --on-server` builds it from source (the scanner finds no problems) and `fdroid checkupdates --auto` adds the next version's build.

### Submit

F-Droid's merge request template (December 2026) asks for an app **actively maintained in public for at least six months**; Quark has been public since 2026-12-04, so submit from June 2027 or ask for an exception in the request. It also asks to turn on [reproducible builds](https://f-droid.org/docs/Reproducible_Builds) from the first version if at all (they can't be turned on later); that needs a signed `fdroid`-flavor APK in each release, which the release workflow doesn't make yet.

1. Sign in to GitLab and fork https://gitlab.com/fdroid/fdroiddata.
2. In the fork, on a new branch, add `metadata/io.github.rmoya81.quark.yml` (this file) and push.
3. Open a merge request to `fdroiddata` with the "App inclusion" template. Its pipeline builds the app; answer the reviewers there. Inclusion usually takes days to weeks.

The app from F-Droid and the one from GitHub Releases have the same id but different signatures: switching from one to the other needs an uninstall (and pairing again).

## Windows code signing (SignPath)

`quark-windows-x64.exe` can be signed for free by the [SignPath Foundation](https://signpath.org/) (the certificate names "SignPath Foundation" as publisher). `windows-exe.yml` already has the steps; they stay off until the repository has the variable and secret below, and only release builds are signed. Each signing request waits until you approve it in SignPath (up to an hour); if it isn't approved in time, the release gets the unsigned exe and a warning, and re-running that job signs it.

1. Apply at https://signpath.org/apply (repository https://github.com/rmoya81/Quark, MIT). The conditions are at https://signpath.org/terms; the README's "Code signing policy" section is what they ask for, with the roles (committer, reviewer, approver: you) and the privacy policy.
2. Use multi-factor sign-in on both GitHub and SignPath (they require it).
3. Once accepted, in SignPath: a project `quark`, linked to the GitHub repository as a trusted build system; an artifact configuration `quark-exe` with the contents of `signpath/artifact-configuration.xml`; a signing policy `release-signing` with you as approver.
4. In GitHub (Settings → Secrets and variables → Actions): the variable `SIGNPATH_ORGANIZATION_ID` (your SignPath organization id) and the secret `SIGNPATH_API_TOKEN` (a SignPath API token of a CI user with submitter rights). Different slugs go in the variables `SIGNPATH_PROJECT_SLUG`, `SIGNPATH_SIGNING_POLICY_SLUG` and `SIGNPATH_ARTIFACT_CONFIGURATION_SLUG`.
5. In the README, swap the "Code signing policy" first paragraph for the line in the comment above it.

The desktop app's installers are not covered yet: Tauri signs them during its own build (`bundle.windows.signCommand`) and the updater's `.sig` files are made from the signed files, which needs SignPath called from inside that build. That is the next step once the exe works.
