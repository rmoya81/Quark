cask "quark-app" do
  arch arm: "arm64", intel: "x64"

  version "0.9.0"
  sha256 arm:   "7d709d179897cbb8d01d86573922f2f0ec40e2f591b3724fe15056a5c36dfeb1",
         intel: "5eacfaeb81a36b14c69a25cff692a18de9ebe6dd6fd7685c7c7810b02172d9dc"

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
