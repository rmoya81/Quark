cask "quark-app" do
  arch arm: "arm64", intel: "x64"

  version "0.15.0"
  sha256 arm:   "b56ef0f55920e011c4042bab29440d4f5cb8e2a30e399fbcff264ff19dbfbe51",
         intel: "41d3eb218ec5f7ea8ae583e422b6b820e76621845ed49ab3c3e8394dc8d6ab00"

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
