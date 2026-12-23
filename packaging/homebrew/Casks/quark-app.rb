cask "quark-app" do
  arch arm: "arm64", intel: "x64"

  version "0.12.0"
  sha256 arm:   "03af545dc7a9d197782440576289954bc7aa943970f925be91158f6f5e30676f",
         intel: "6284ae1cf936227bce1138a3561d6933613bf85b5ee2cb02a7d439f25157f0a1"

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
