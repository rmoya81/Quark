cask "quark-app" do
  arch arm: "arm64", intel: "x64"

  version "0.11.1"
  sha256 arm:   "76bd1ec8788170e774e6c7880488c2f61dd127c9bc5a100358a2aef03888fcf4",
         intel: "040ce3c213223ba2baa64cd5fc840c655bbd474241e8b010e65367c96d8571bd"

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
