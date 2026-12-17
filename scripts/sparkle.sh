#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p target/tmp
file=target/tmp/sparkle-2.11.0.zip
hash=f5328479d1cc4474e22ee872b4bba05f1db736490aedf9edfa50cf07f98a6c15
if [ ! -f "$file" ]; then
    curl --proto '=https' --proto-redir '=https' -fsSL \
        https://github.com/sparkle-project/Sparkle/releases/download/2.11.0/Sparkle-for-Swift-Package-Manager.zip \
        -o "$file.part"
    mv "$file.part" "$file"
fi
echo "$hash  $file" | shasum -a 256 -c -
ditto -x -k "$file" "$1"
codesign --verify --deep --strict "$1/Sparkle.xcframework/macos-arm64_x86_64/Sparkle.framework"
