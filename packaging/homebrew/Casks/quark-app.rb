cask "quark-app" do
  arch arm: "arm64", intel: "x64"

  version "0.14.0"
  sha256 arm:   "97bf22bf68ccb5bd7351c5575bfa712b95a38ba03ce20d345a812b3e614eb39c",
         intel: "7e08324bc69faf9d7105e568e619c290a0088031e9676d8a674da0b6d090c2a9"

  url "https://github.com/rmoya81/Quark/releases/download/v#{version}/Quark-#{version}-macos-#{arch}.dmg"
  name "Quark"
  desc "Desktop app for the Quark AI coding agent"
  homepage "https://rmoya81.github.io/Quark/"

  livecheck do
    url :url
    strategy :github_latest
  end

  depends_on :macos

  app "Quark.app"

  zap trash: [
    "~/Library/Application Support/io.github.rmoya81.quark",
    "~/Library/Caches/io.github.rmoya81.quark",
    "~/Library/WebKit/io.github.rmoya81.quark",
  ]

  caveats <<~EOS
    Quark.app is not notarized by Apple yet. If macOS refuses to open it, run:
      xattr -dr com.apple.quarantine "#{appdir}/Quark.app"
  EOS
end
