cask "quark-app" do
  arch arm: "arm64", intel: "x64"

  version "0.8.1"
  sha256 arm:   "9b19861cf2ea7c32bc5e209e82e8f80dade3c24cf7bfa932abb9e4259fac7576",
         intel: "d4f1e0357526d6ae926d6123cca1980d0b60c49ddf1e35564cebbdbff45ef92e"

  url "https://github.com/rmoya81/Quark/releases/download/v#{version}/Quark-#{version}-macos-#{arch}.dmg"
  name "Quark"
  desc "Desktop app for the Quark AI coding agent"
  homepage "https://rmoya81.github.io/Quark/"

  livecheck do
    url :url
    strategy :github_latest
  end

  depends_on macos: ">= :big_sur"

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
