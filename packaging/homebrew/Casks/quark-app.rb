cask "quark-app" do
  arch arm: "arm64", intel: "x64"

  version "0.10.0"
  sha256 arm:   "8235237c9ad74f91e42c400f57e5d9a84eefa80f4e7a5d893605acfb220e5b4f",
         intel: "d1b5b1f5569716f18ad8298cbb85a76291ca17df16277e1f940c38a87e55ad81"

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
