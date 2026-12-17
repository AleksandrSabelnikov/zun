"""Generate Homebrew and Pages files; only signed updates get a Sparkle feed."""
import base64
import hashlib
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = "https://github.com/AleksandrSabelnikov/zun"
HOME = "https://aleksandrsabelnikov.github.io/zun/"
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
  homepage "{HOME}"

{auto_updates}  depends_on arch: :arm64
  depends_on macos: ">= 27"
  depends_on formula: "python@3.14"

  app "ZUN.app"
end
''')
    site = render_site(dmg, version, signed=bool(signature), homebrew=True)
    if not signature:
        return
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


def render_site(dmg, version, *, signed, homebrew):
    site = dmg.parent / "site"
    site.mkdir()
    source = Path(__file__).resolve().parents[1] / "site"
    for asset in ("index.html", "zun.css", "ZUN.svg", "panel-light.png", "panel-dark.png"):
        shutil.copyfile(source / asset, site / asset)
    index = site / "index.html"
    page = index.read_text().replace(f'href="{REPO}/releases"', f'href="{REPO}/releases/latest"')
    download = (
        f'<p id="download"><a href="{REPO}/releases/tag/v{version}">ZUN {version} · GitHub ↗</a>'
        f'<br><code>{dmg.name}</code></p>'
    )
    if not signed:
        download += (
            '<p lang="ru">Без Developer ID и нотариального заверения Apple. macOS может заблокировать открытие. Обновления — вручную через GitHub.</p>'
            '<p lang="en">No Developer ID or Apple notarization. macOS may block the app. Update manually via GitHub.</p>'
        )
    if homebrew:
        download += (
            '<pre><code>brew tap aleksandrsabelnikov/zun https://github.com/AleksandrSabelnikov/zun.git\n'
            'brew install --cask aleksandrsabelnikov/zun/zun</code></pre>'
        )
    page, count = re.subn(r'<p id="download">.*?</p>', lambda _: download, page)
    if count != 1:
        raise ValueError("Missing download section")
    index.write_text(page)
    return site


def pages(dmg):
    match = re.fullmatch(r"ZUN-(\d+\.\d+\.\d+)-arm64\.dmg", dmg.name)
    if not match:
        raise ValueError("Invalid DMG name")
    version = match[1]
    checksum = Path(f"{dmg}.sha256").read_text().strip()
    sha = sha256(dmg)
    if checksum != f"{sha}  {dmg.name}":
        raise ValueError("DMG checksum mismatch")
    feed = dmg.parent / "appcast.xml"
    cask = Path("Casks/zun.rb")
    homebrew = cask.is_file() and f'sha256 "{sha}"' in cask.read_text()
    if feed.exists():
        enclosure = ET.parse(feed).find("./channel/item/enclosure")
        if (enclosure is None or enclosure.get("url") != f"{REPO}/releases/download/v{version}/{dmg.name}"
                or enclosure.get("length") != str(dmg.stat().st_size)
                or not enclosure.get(f"{{{SPARKLE}}}edSignature")):
            raise ValueError("Feed does not match DMG")
    site = render_site(dmg, version, signed=feed.exists(), homebrew=homebrew)
    if feed.exists():
        shutil.copyfile(feed, site / "appcast.xml")


if __name__ == "__main__":
    if sys.argv[1] == "--pages":
        pages(Path(sys.argv[2]))
    else:
        generate(Path(sys.argv[1]), *sys.argv[2:])
