cask "quark-app" do
  arch arm: "arm64", intel: "x64"

  version "0.17.1"
  sha256 arm:   "71909d57f503d237a1c959d145aa8ee2e9e0045ee659f5469663e3e8a192bbb0",
         intel: "5bd83d7b4ba5c63847f515cf2109b9b22ece931d64757a2ea036fc1a9c4f67b0"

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
