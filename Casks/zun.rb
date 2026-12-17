cask "zun" do
  version "0.1.0"
  sha256 "9bbfde6235f8d230a85973756bedd49811bad4f62bcf03848c18935a1353e972"

  url "https://github.com/AleksandrSabelnikov/zun/releases/download/v#{version}/ZUN-#{version}-arm64.dmg",
      verified: "github.com/aleksandrsabelnikov/zun/"
  name "ZUN"
  desc "Local AI inference from the macOS menu bar"
  homepage "https://github.com/AleksandrSabelnikov/zun"

  depends_on arch: :arm64
  depends_on macos: ">= 27"
  depends_on formula: "python@3.14"

  app "ZUN.app"
end
