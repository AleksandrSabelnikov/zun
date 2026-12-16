#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p target
stage=$(mktemp -d target/zun-menu.XXXXXXXX)
trap 'rm -rf "$stage"' EXIT
app="$stage/ZUN.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$app/Contents/Frameworks" "$app/Contents/Helpers"
frameworks="$app/Contents/Frameworks"
cp LICENSE "$app/Contents/Resources/LICENSE"
engine=target/zun-metal/release/cli
if [ "${ZUN_DISTRIBUTION:-0}" = 1 ]; then
    engine=target/zun-metal-dist/release/cli
fi
test -x "$engine"
identity=${ZUN_SIGN_IDENTITY:--}
version=${ZUN_VERSION:-0.1.0}
build=${ZUN_BUILD:-1}
echo "$version" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$'
echo "$build" | grep -Eq '^[1-9][0-9]*$'
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleExecutable</key><string>ZunMenu</string>
  <key>CFBundleIdentifier</key><string>io.github.aleksandrsabelnikov.zun</string>
  <key>CFBundleName</key><string>ZUN</string>
  <key>CFBundleIconFile</key><string>ZUN.icns</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>CFBundleShortVersionString</key><string>0.1.0</string>
  <key>LSMinimumSystemVersion</key><string>27.0</string>
  <key>SUFeedURL</key><string>https://aleksandrsabelnikov.github.io/zun/appcast.xml</string>
  <key>SUEnableAutomaticChecks</key><false/>
  <key>SUAutomaticallyUpdate</key><false/>
  <key>SUAllowsAutomaticUpdates</key><false/>
  <key>SURequireSignedFeed</key><true/>
  <key>LSUIElement</key><true/>
</dict></plist>
PLIST
plist="$app/Contents/Info.plist"
plutil -replace CFBundleShortVersionString -string "$version" "$plist"
plutil -replace CFBundleVersion -string "$build" "$plist"
set --
if [ "$identity" != - ]; then
    python3 -I scripts/build_guard.py --gentle --cool
    sh scripts/sparkle.sh "$stage/sparkle"
    ditto "$stage/sparkle/Sparkle.xcframework/macos-arm64_x86_64/Sparkle.framework" "$frameworks/Sparkle.framework"
    cp "$stage/sparkle/LICENSE" "$app/Contents/Resources/Sparkle-LICENSE"
    set -- -D ZUN_UPDATES
    public_key=$("$stage/sparkle/bin/generate_keys" --account io.github.aleksandrsabelnikov.zun -p)
    test -n "$public_key"
    plutil -insert SUPublicEDKey -string "$public_key" "$plist"
fi
plutil -lint "$app/Contents/Info.plist"
# swiftc spawns its frontend in a separate process group. Run each job
# directly so the guard owns the compiler instead of its driver.
sdk=$(xcrun --sdk macosx --show-sdk-path)
bin=$(dirname "$(xcrun --find swiftc)")
guard() {
    python3 -I scripts/build_guard.py --release-build "$@"
}
cache=target/zun-menu-cache
mkdir -p "$cache"
cached() {
    output=$1
    key=$2
    shift 2
    if [ ! -f "$cache/$output" ] || [ "$(cat "$cache/$output.key" 2>/dev/null)" != "$key" ]; then
        guard "$@" -o "$stage/$output"
        mv "$stage/$output" "$cache/$output"
        echo "$key" > "$cache/$output.key"
    fi
}
rust_version=$(rustc +stable -Vv)
rust_key=$(shasum -a 256 zun.rs benchmarks/plan.py benchmarks/run.py scripts/power.py scripts/build-zun-menu.sh)
cached zun "$rust_version $rust_key $version" rustc +stable --edition 2024 -C codegen-units=1 -C strip=symbols \
    --remap-path-prefix="$HOME=/build" --remap-path-prefix="$PWD=/src/zun" zun.rs
cp "$cache/zun" "$app/Contents/Helpers/zun"
mark_key=$(shasum -a 256 apps/zun-menu/Mark.swift scripts/build-zun-menu.sh)
swift_key="$(shasum -a 256 apps/zun-menu/*.swift scripts/build-zun-menu.sh scripts/sparkle.sh) $*"
# Mark has no dependencies on the panel. Keep its module name for Swift linkage
# and load its declarations as a secondary source only when compiling the panel.
cached Mark.o "$sdk $bin $mark_key" "$bin/swift-frontend" -frontend -c apps/zun-menu/Mark.swift \
    -parse-as-library -module-name ZunMenu -target arm64-apple-macosx27.0 -sdk "$sdk" \
    -enable-objc-interop -Onone
if [ "$identity" != - ]; then
    set -- "$@" -F "$frameworks"
fi
cached ZunMenu.o "$sdk $bin $swift_key" "$bin/swift-frontend" -frontend -c \
    -primary-file apps/zun-menu/ZunMenu.swift apps/zun-menu/Mark.swift "$@" \
    -parse-as-library -module-name ZunMenu -target arm64-apple-macosx27.0 -sdk "$sdk" \
    -enable-objc-interop -Onone
cached ZunMenu "$sdk $bin $swift_key" "$bin/clang" "$cache/Mark.o" "$cache/ZunMenu.o" -isysroot "$sdk" -target arm64-apple-macosx27.0 \
    -F "$frameworks" -rpath @executable_path/../Frameworks \
    -L "$bin/../lib/swift/macosx" -L "$sdk/usr/lib/swift" -rpath /usr/lib/swift
cp "$cache/ZunMenu" "$app/Contents/MacOS/ZunMenu"
guard "$app/Contents/MacOS/ZunMenu" --export-icons "$stage/ZUN.iconset"
guard /usr/bin/iconutil -c icns "$stage/ZUN.iconset" -o "$app/Contents/Resources/ZUN.icns"
cp "$engine" "$app/Contents/Helpers/zun-metal"
sign() {
    if [ "$identity" = - ]; then
        codesign --force --sign - "$1"
    else
        codesign --force --timestamp --options runtime --sign "$identity" "$1"
    fi
}
sparkle="$frameworks/Sparkle.framework/Versions/B"
if [ "$identity" != - ]; then
    for item in "$sparkle"/XPCServices/*.xpc "$sparkle/Autoupdate" "$sparkle/Updater.app" "$frameworks/Sparkle.framework"; do
        sign "$item"
    done
fi
sign "$app/Contents/Helpers/zun"
sign "$app/Contents/Helpers/zun-metal"
sign "$app"
codesign --verify --deep --strict "$app"
if [ -e target/ZUN.app ]; then
    test "$(plutil -extract CFBundleIdentifier raw target/ZUN.app/Contents/Info.plist)" = io.github.aleksandrsabelnikov.zun
    mv target/ZUN.app "$stage/previous.app"
fi
mv "$app" target/ZUN.app || {
    if [ -d "$stage/previous.app" ]; then mv "$stage/previous.app" target/ZUN.app; fi
    exit 1
}
echo "Ready: open target/ZUN.app"
