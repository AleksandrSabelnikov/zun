"""Generate a Homebrew cask and, for signed updates, a Sparkle feed."""
import base64
import hashlib
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = "https://github.com/AleksandrSabelnikov/zun"
SPARKLE = "http://www.andymatuschak.org/xml-namespaces/sparkle"


def sha256(dmg):
    digest = hashlib.sha256()
    with dmg.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def generate(dmg, version, build, signature=None):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or not re.fullmatch(r"[1-9]\d*", build):
        raise ValueError("Invalid version")
    if dmg.name != f"ZUN-{version}-arm64.dmg" or (signature is not None and len(base64.b64decode(signature, validate=True)) != 64):
        raise ValueError("Unexpected archive name or Ed25519 signature")
    url = f"{REPO}/releases/download/v{version}/{dmg.name}"
    casks = dmg.parent / "Casks"
    casks.mkdir()
    auto_updates = "  auto_updates true\n" if signature else ""
    (casks / "zun.rb").write_text(f'''cask "zun" do
  version "{version}"
  sha256 "{sha256(dmg)}"

  url "{REPO}/releases/download/v#{{version}}/ZUN-#{{version}}-arm64.dmg",
      verified: "github.com/aleksandrsabelnikov/zun/"
  name "ZUN"
  desc "Local AI inference from the macOS menu bar"
  homepage "{REPO}"

{auto_updates}  depends_on arch: :arm64
  depends_on macos: ">= 27"
  depends_on formula: "python@3.14"

  app "ZUN.app"
end
''')
    if not signature:
        return
    site = dmg.parent / "site"
    site.mkdir()
    ET.register_namespace("sparkle", SPARKLE)
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = "ZUN"
    item = ET.SubElement(channel, "item")
    ET.SubElement(item, "title").text = f"ZUN {version}"
    for key, value in [("version", build), ("shortVersionString", version), ("minimumSystemVersion", "27.0")]:
        ET.SubElement(item, f"{{{SPARKLE}}}{key}").text = value
    ET.SubElement(item, "enclosure", {
        "url": url, "length": str(dmg.stat().st_size), "type": "application/octet-stream",
        f"{{{SPARKLE}}}edSignature": signature,
    })
    ET.indent(root)
    ET.ElementTree(root).write(site / "appcast.xml", encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    generate(Path(sys.argv[1]), *sys.argv[2:])
