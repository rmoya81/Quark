# Packaging

Package manager definitions for Quark. They are kept here so they're versioned with the code; the copies that users install from live in a Homebrew tap and in `microsoft/winget-pkgs`.

| Path | What | Published to |
|---|---|---|
| `homebrew/Formula/quark.rb` | The `quark` CLI, built from the PyPI sdist in its own virtualenv | tap `rmoya81/homebrew-quark` |
| `homebrew/Casks/quark-app.rb` | The desktop app (`Quark.app`, Apple Silicon and Intel) | tap `rmoya81/homebrew-quark` |
| `winget/manifests/r/rmoya81/Quark/<version>/` | `rmoya81.Quark`: the standalone `quark.exe` (portable, adds `quark` to `PATH`) | `microsoft/winget-pkgs` |
| `winget/manifests/r/rmoya81/Quark/Desktop/<version>/` | `rmoya81.Quark.Desktop`: the desktop app's NSIS installer (per user) | `microsoft/winget-pkgs` |

## Homebrew

Once the tap exists, users install with:

```bash
brew install rmoya81/quark/quark          # CLI
brew install --cask rmoya81/quark/quark-app   # desktop app
```

### First time: create the tap

1. Create a **public** repository named `homebrew-quark` under `rmoya81` (the `homebrew-` prefix is what makes `rmoya81/quark` work).
2. Copy `homebrew/Formula/` and `homebrew/Casks/` into it, commit and push.
3. Check it on a Mac:

   ```bash
   brew tap rmoya81/quark
   brew install --build-from-source rmoya81/quark/quark
   brew test rmoya81/quark/quark
   brew audit --strict --online rmoya81/quark/quark
   brew install --cask rmoya81/quark/quark-app
   brew audit --cask --strict --online rmoya81/quark/quark-app
   ```

The cask's app isn't notarized, so macOS may refuse to open it the first time; the cask's caveats tell users how to allow it. Homebrew's own `homebrew/cask` only takes signed and notarized apps, so the desktop app stays in the tap until it is notarized.

### New version

```bash
brew bump-formula-pr --url <new sdist URL from PyPI> rmoya81/quark/quark
brew bump-cask-pr --version <x.y.z> rmoya81/quark/quark-app
```

or edit `version`/`url`/`sha256` by hand. When Quark's dependencies change, regenerate the formula's `resource` blocks with `brew update-python-resources rmoya81/quark/quark`. Copy the result back here.

`homebrew/homebrew-core` (plain `brew install quark`) needs a project with some reach (around 75 stars or forks, or 30 watchers) and a name that isn't taken there; try it once the tap has users.

## winget

Once accepted, users install with:

```powershell
winget install rmoya81.Quark           # CLI (quark.exe)
winget install rmoya81.Quark.Desktop   # desktop app
```

### Submit

On Windows, with [`wingetcreate`](https://github.com/microsoft/winget-create) (`winget install wingetcreate`):

```powershell
git clone https://github.com/rmoya81/Quark; cd Quark\packaging\winget\manifests\r\rmoya81\Quark
winget validate --manifest 0.10.0
winget validate --manifest Desktop\0.10.0
# Test locally (needs: winget settings --enable LocalManifestFiles, as admin)
winget install --manifest 0.10.0
winget install --manifest Desktop\0.10.0
# Submit: opens a pull request on microsoft/winget-pkgs from your account
wingetcreate submit --token <a GitHub token with public_repo> 0.10.0
wingetcreate submit --token <a GitHub token with public_repo> Desktop\0.10.0
```

Microsoft's pipeline scans each installer. Unsigned binaries are accepted, but a SmartScreen or Defender flag on a new, unsigned file can delay the review; reply on the pull request if a moderator asks.

### New version

```powershell
wingetcreate update rmoya81.Quark --version <x.y.z> --urls https://github.com/rmoya81/Quark/releases/download/v<x.y.z>/quark-windows-x64.exe --submit --token <token>
wingetcreate update rmoya81.Quark.Desktop --version <x.y.z> --urls https://github.com/rmoya81/Quark/releases/download/v<x.y.z>/Quark-<x.y.z>-windows-x64-setup.exe --submit --token <token>
```

Copy the new manifests back here afterwards.
