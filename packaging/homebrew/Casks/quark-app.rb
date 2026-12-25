cask "quark-app" do
  arch arm: "arm64", intel: "x64"

  version "0.14.1"
  sha256 arm:   "ef96ae2bbfcff8316951d2a342f5278556930f01791cf67fdc2091441308a7cc",
         intel: "58463795a58727ef258e6c5910cb4ceb7baed8757c722e12c0822d60582a6e1f"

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
