cask "quark-app" do
  arch arm: "arm64", intel: "x64"

  version "0.13.0"
  sha256 arm:   "f72751f7e5b95754707f0ad72d1b40b5ea95665507d2dafbb94d35fb62a60f32",
         intel: "5345fd53d685c38a0ec47b4ffc181554459ed7dfa5c2806245d7a67c933fadd9"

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
