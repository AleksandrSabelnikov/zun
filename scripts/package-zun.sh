#!/bin/sh
# Only --release submits the DMG for Apple notarization. No GitHub uploads.
set -eu
cd "$(dirname "$0")/.."
app=target/ZUN.app
plist="$app/Contents/Info.plist"
mode=${1:---preview}
case "$mode" in
    --preview|--github|--release) ;;
    *) echo "usage: sh scripts/package-zun.sh [--preview|--github|--release]" >&2; exit 2 ;;
esac
codesign --verify --deep --strict "$app"
test "$(plutil -extract CFBundleIdentifier raw "$plist")" = io.github.aleksandrsabelnikov.zun
version=$(plutil -extract CFBundleShortVersionString raw "$plist")
build=$(plutil -extract CFBundleVersion raw "$plist")
echo "$version" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$'
echo "$build" | grep -Eq '^[1-9][0-9]*$'
stage=$(mktemp -d target/zun-dist.XXXXXXXX)
trap 'rm -rf "$stage"' EXIT
mkdir "$stage/mount" "$stage/artifacts"
dest=target/ZUN-$version-$build
name=ZUN-$version-arm64
if [ "$mode" = --release ]; then
    : "${ZUN_SIGN_IDENTITY:?Developer ID required}" "${ZUN_NOTARY_PROFILE:?notarytool keychain profile required}"
    codesign --verify -R 'anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists' "$app"
    sh scripts/sparkle.sh "$stage/sparkle"
    account=io.github.aleksandrsabelnikov.zun
    test "$(plutil -extract SUPublicEDKey raw "$plist")" = "$("$stage/sparkle/bin/generate_keys" --account "$account" -p)"
elif [ "$mode" = --github ]; then
    test ! -e "$app/Contents/Frameworks/Sparkle.framework" || {
        echo "Use --release for a Sparkle build" >&2; exit 1
    }
    dest=$dest-github
else
    dest=$dest-preview
    name=$name-preview
fi
test ! -e "$dest" || { echo "Already exists: $dest" >&2; exit 1; }
ditto "$app" "$stage/mount/ZUN.app"
contents="$stage/mount/ZUN.app/Contents"
codesign --verify --deep --strict "$stage/mount/ZUN.app"
test -s "$contents/Resources/ZUN.icns"
for binary in MacOS/ZunMenu Helpers/zun Helpers/zun-metal; do
    test -x "$contents/$binary"
    lipo "$contents/$binary" -verify_arch arm64
    if [ "$mode" != --preview ] && LC_ALL=C grep -aFq "$HOME/" "$contents/$binary"; then
        echo "Local paths in $binary; rebuild with ZUN_DISTRIBUTION=1" >&2
        exit 1
    fi
done
help=$(MIRAI_FILE_LOG=0 "$contents/Helpers/zun-metal" server --help)
for flag in --zun-quiet --zun-profile --zun-inkling-v1; do
    case "$help" in
        *"$flag"*) ;;
        *) echo "Incompatible bundled engine: missing $flag" >&2; exit 1 ;;
    esac
done
ln -s /Applications "$stage/mount/Applications"
dmg="$stage/artifacts/$name.dmg"
python3 -I scripts/build_guard.py --release-build hdiutil create -quiet -fs HFS+ -volname ZUN \
    -srcfolder "$stage/mount" -format UDZO -imagekey zlib-level=1 "$dmg"
if [ "$mode" = --release ]; then
    codesign --sign "$ZUN_SIGN_IDENTITY" --timestamp "$dmg"
    xcrun notarytool submit "$dmg" --keychain-profile "$ZUN_NOTARY_PROFILE" --wait
    xcrun stapler staple "$dmg"
    xcrun stapler validate "$dmg"
    spctl --assess --type open --context context:primary-signature "$dmg"
fi
hdiutil verify -quiet "$dmg"
sha=$(shasum -a 256 "$dmg" | cut -d' ' -f1)
echo "$sha  $name.dmg" > "$dmg.sha256"
if [ "$mode" = --release ]; then
    signature=$("$stage/sparkle/bin/sign_update" --account "$account" -p "$dmg")
    python3 -I scripts/release_metadata.py "$dmg" "$version" "$build" "$signature"
    "$stage/sparkle/bin/sign_update" --account "$account" "$stage/artifacts/site/appcast.xml"
    "$stage/sparkle/bin/sign_update" --account "$account" --verify "$stage/artifacts/site/appcast.xml"
elif [ "$mode" = --github ]; then
    python3 -I scripts/release_metadata.py "$dmg" "$version" "$build"
fi
if [ "$mode" != --preview ]; then
    ruby -c "$stage/artifacts/Casks/zun.rb"
fi
mv "$stage/artifacts" "$dest"
echo "$dest/$name.dmg"
