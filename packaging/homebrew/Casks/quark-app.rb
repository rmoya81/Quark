cask "quark-app" do
  arch arm: "arm64", intel: "x64"

  version "0.17.0"
  sha256 arm:   "08f3e95f6227da515690efb14e84b831df57efa79cb7513cd5c6bfd6b50b81ee",
         intel: "1715113a75d1639f9c1aadd0c18e724409e2e3b44dedf5e447e9e272f8a21b85"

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
